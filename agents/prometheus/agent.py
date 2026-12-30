import sys
import json
import logging
import re
from core.ticket_key import TICKET_KEY
import os
import ast
import uuid
from datetime import datetime
from typing import Dict, Any
import core.network_fix

# ✅ Core Configuration & LLM
from core.config import settings
from core.tool_result import is_success_output
from core.llm_client import query_qwen_with_retry, LLMQueryError
from core.utils import DualLogger, agent_log_path
from core.parser import extract_all_jsons as _extract_all_jsons, sanitize_json_input

# ✅ Core Tools
from core.tools.jira_ops import get_jira_issue

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - [Prometheus] %(message)s')
logger = logging.getLogger("Prometheus")

# contract อยู่ใน repo ของโปรเจกต์ (.olympus/contracts/) บน branch ที่ Hephaestus จะ resume —
# Prometheus เขียนลง clone ของตัวเอง แล้ว publish commit+push ก่อนลง KB (core/contract_store.py)
from core.contract_store import (DESIGN_BRANCH_AGENT, DESIGN_JOB_ID, contract_dir,  # noqa: E402
                                 delivered_contracts)

_DESIGN_WORKSPACE_KEY = None   # การ์ดที่ clone ถูก checkout ไว้บน branch ของมันแล้วในโปรเซสนี้


def _ensure_design_workspace(issue_key: str) -> str:
    """Check the writer's clone out on the card's branch — the SAME branch Hephaestus will resume
    (feature/<KEY>-hephaestus-*): the newest one still ahead of main, else a fresh
    feature/<KEY>-hephaestus-design from origin/main. So the contract commit lands where the
    code will be written, and a revision lands on top of the code that already exists.
    Once per card per process: a second save (validation round-trip) must not re-run the
    checkout under the file it just wrote."""
    global _DESIGN_WORKSPACE_KEY, _SOURCE_FETCHED
    key = (issue_key or "").strip().upper().replace("-DESIGN", "")
    if not key:
        raise ValueError("the contract needs a ticket key before it can be placed in a repo")
    if _DESIGN_WORKSPACE_KEY == key:
        return settings.AGENT_WORKSPACE
    from core.tools.git_ops import git_setup_workspace
    out = str(git_setup_workspace(key, agent_name=DESIGN_BRANCH_AGENT, job_id=DESIGN_JOB_ID))
    if out.startswith("❌"):
        raise RuntimeError(out)
    print(out[:400])
    _DESIGN_WORKSPACE_KEY = key
    _SOURCE_FETCHED = True
    return settings.AGENT_WORKSPACE


def _delivered(issue_key: str) -> dict:
    """{KEY: contract} on the project's origin/main — what already ships (empty when no key)."""
    key = (issue_key or "").strip().upper()
    if not key:
        return {}
    return {k: c for k, c, _t in delivered_contracts(key)}


def _current_branch() -> str:
    from core.tools.git_ops import run_git_cmd
    try:
        return run_git_cmd("git branch --show-current", cwd=settings.AGENT_WORKSPACE,
                           check=False).strip() or "?"
    except Exception:  # noqa: BLE001
        return "?"

JSON_BLOCK_START = "```json"
JSON_BLOCK_END = "```"

REQUIRED_KEYS = ["ticket", "summary", "endpoints", "request", "success",
                 "error_contract", "business_rules", "edge_cases",
                 "worked_examples", "files_to_touch", "out_of_scope"]

# SQL ที่หลุดเข้า worked_examples — ตัวอย่างคือ input ของ Python ไม่ใช่ของ Postgres (PLRS-11)
_SQL_IN_EXAMPLE_RE = re.compile(r"NOW\s*\(\s*\)|INTERVAL\s+'|CURRENT_(?:DATE|TIMESTAMP)", re.IGNORECASE)
# วันที่ absolute ใน worked_examples — match seed NOW()-relative ไม่ได้ (PLRS-25 date "2023-10-05")
# ⚠️ ห้ามปิดท้ายด้วย \b: ใน ISO timestamp "2023-10-05T14:48:00Z" ตัวถัดจาก "05" คือ "T" ซึ่งเป็น word
# char เหมือนกัน → ไม่มี word boundary → guard หลุด (PLRS-22 ผ่าน gate ไปทั้งที่ hardcode เวลาปี 2023).
# ใช้ negative lookahead กันแค่ตัวเลข/ขีดต่อท้าย เพื่อไม่ตัดกลางเลขชุดยาว
_ABS_DATE_RE = re.compile(r"\b\d{4}-\d{2}-\d{2}(?![\d-])")

# `html_contains` entries are asserted LITERALLY by the robot suite, so a placeholder in one is an
# assertion that can never hold. PLRS-48 shipped
# `"html_contains": ["COMPLETED", "<the duration in minutes, as a number>"]` — Athena copied the
# angle-bracket text into a test case, and the value it stood for (a number that changes every run)
# was never checked at all. A real HTML literal DOES contain '<' (`<div id="x"`), so the tell is not
# the bracket: it is a first word that is not an HTML tag.
# Captures the tag-ish word and whatever follows it up to '>' (or end, since assertions are often
# an unterminated opening tag like `<div id="x"`). A tag name alone is not enough to clear an entry:
# `<a number>` starts with the real tag `a`. What follows must be empty or look like attributes.
_ANGLE_RE = re.compile(r"<\s*/?\s*([A-Za-z][\w-]*)([^>]*)>?")
_HTML_TAGS = {
    "a", "abbr", "article", "aside", "b", "body", "br", "button", "canvas", "caption", "code",
    "col", "dd", "details", "dialog", "div", "dl", "dt", "em", "fieldset", "figure", "footer",
    "form", "h1", "h2", "h3", "h4", "h5", "h6", "head", "header", "hr", "html", "i", "iframe",
    "img", "input", "label", "legend", "li", "link", "main", "meta", "nav", "ol", "option", "p",
    "path", "picture", "pre", "script", "section", "select", "small", "span", "strong", "style",
    "summary", "svg", "table", "tbody", "td", "template", "textarea", "tfoot", "th", "thead",
    "time", "title", "tr", "u", "ul", "video",
}

# rules_code เป็น field บังคับ "เมื่อ feature คำนวณผลลัพธ์" — validator จะ exec แล้วตรวจ worked_examples
# Banned-construct guard lives in core.rules_sandbox (single source of truth shared with Themis's
# review gate) so the two can never drift and dead-end the design loop.
from core.rules_sandbox import RULES_BANNED as _RULES_BANNED, lookup_table_oracle


# ==============================================================================
# 🛠️ AGENT SPECIFIC TOOLS
# ==============================================================================
_SOURCE_FETCHED = False


def read_source_file(path: str) -> str:
    """Read a file straight out of the dev repo's origin/main — no working tree involved.

    PLRS-73's contract invented element ids — `#estimate-result` for a template whose real
    div is `#estimate`, and a made-up `#booking-result` where the page's `#result` is ALSO
    where PLRS-47's confirm-pay fragment lands. An agent following that contract verbatim
    would have broken a shipped flow. Ids, error strings, and attributes of anything you
    EXTEND are facts sitting in a file; this is the tool that reads the file, so the
    contract can quote instead of guess.

    `git show origin/main:<path>` rather than checking a workspace out: the first version
    of this went through git_setup_workspace and served a tree three commits behind, so
    PLRS-76 was told static/sandbox_scenarios.json did not exist and designed a schema for
    a file that was sitting in main all along. A read that can be stale is worse than no
    read — it is a wrong answer wearing the costume of a verified one. This form has no
    working tree to go stale, and no pip install on the way.
    """
    global _SOURCE_FETCHED
    from core.tools.git_ops import run_git_cmd
    workspace = settings.AGENT_WORKSPACE
    if not os.path.isdir(os.path.join(workspace, ".git")):
        from core.tools.git_ops import git_setup_workspace
        print(str(git_setup_workspace("design-read", agent_name="prometheus"))[:120])
        _SOURCE_FETCHED = True
    elif not _SOURCE_FETCHED:
        run_git_cmd("git fetch --quiet origin main", cwd=workspace, check=False)
        _SOURCE_FETCHED = True

    rel = str(path).strip().lstrip("/").replace("\\", "/")
    # check=False returns stdout only, so a missing path comes back EMPTY rather than raising
    out = run_git_cmd(f'git show "origin/main:{rel}"', cwd=workspace, check=False)
    if not str(out or "").strip():
        listing = run_git_cmd(f'git ls-tree --name-only origin/main "{os.path.dirname(rel) or "."}/"',
                              cwd=workspace, check=False)
        return (f"❌ '{rel}' is not in origin/main.\n"
                f"Files in that directory:\n{str(listing)[:800]}\n"
                f"DO NOT invent this file's contents or shape. Either read the correct path from "
                f"the listing above, or — if the file genuinely does not exist yet — say so in the "
                f"contract explicitly (name the schema YOU are defining and that the file is to be "
                f"created), never describe a file you could not read as though you had read it.")
    return str(out)

def _check_html_literals(contract: dict) -> list:
    """Every `html_contains` entry is asserted verbatim — so it must BE the rendered text.

    Two kinds of placeholder get written instead, and both produce a test that proves nothing:
    an angle-bracket description (`<the duration in minutes, as a number>`) and a template slot
    (`เกินมา {billable_min} นาที`). Neither string is ever on the page. The fix is always the same:
    assert the STABLE part — the label or prefix — and let the test compute the varying value.
    """
    errors = []

    def scan(where: str, success):
        if not isinstance(success, dict):
            return
        entries = success.get("html_contains")
        if isinstance(entries, str):
            entries = [entries]
        if not isinstance(entries, list):
            return
        for entry in entries:
            if not isinstance(entry, str):
                continue
            bad = next((m.group(1) for m in _ANGLE_RE.finditer(entry)
                        if m.group(1).lower() not in _HTML_TAGS
                        or (m.group(2).strip(" /") and "=" not in m.group(2))), None)
            slot = re.search(r"\{[^{}]{2,}\}", entry)
            if bad is None and slot is None:
                continue
            shown = entry if len(entry) <= 60 else entry[:57] + "…"
            stable = re.split(r"[<{]", entry, 1)[0].strip()
            errors.append(
                f"{where}.html_contains has a PLACEHOLDER, not page text: {shown!r}. This string "
                f"is asserted literally by the test suite, so it can never match — and the value "
                f"it stands for ends up unchecked. Assert the stable text that IS rendered"
                + (f" (here: {stable!r})" if stable else "")
                + " and leave the varying number to the test's own arithmetic.")

    scan("success", contract.get("success"))
    for i, ep in enumerate(contract.get("endpoints") or []):
        if isinstance(ep, dict):
            scan(f"endpoints[{i}] ({ep.get('method')} {ep.get('path')}) success", ep.get("success"))
    return errors


# "Delegates to POST /owners (PLRS-9)" — the phrase a wrapper card uses to name the handler it
# reuses. The ticket in parentheses is optional; without it the endpoint index resolves the owner.
_DELEGATES_RE = re.compile(
    r"delegat\w*\s+to\s+(GET|POST|PUT|PATCH|DELETE)\s+(/[^\s,;)'\"]+)"
    rf"(?:\s*\(({TICKET_KEY})\))?", re.IGNORECASE)


def _check_delegated_errors(contract: dict) -> list:
    """A card that delegates inherits the handler's ENTIRE error surface, not the parts it recalls.

    PLRS-49 wrapped three delivered handlers in web forms and declared 3 of their 7 error strings.
    The four it dropped were the plainest ones — submit the form with a blank field — and because
    Athena's coverage gate requires one Negative row per DECLARED (status, detail), the undeclared
    four would have shipped with no test at all. Silently: the card looks complete, every declared
    error is covered, and nothing reports the gap.

    So: every `detail` string of every endpoint this contract says it delegates to must be either
    declared here, or waived by name with a reason.
    """
    text = json.dumps(contract, ensure_ascii=False)
    targets = {}   # (METHOD, path) -> ticket hint
    for m in _DELEGATES_RE.finditer(text):
        method, path, ticket = m.group(1).upper(), m.group(2).rstrip("."), m.group(3)
        from core.contract_compat import normalize_path
        targets[(method, normalize_path(path))] = ticket
    if not targets:
        return []

    index = _endpoint_index()
    declared = {str(e.get("body", {}).get("detail"))
                for e in (contract.get("error_contract") or [])
                if isinstance(e, dict) and isinstance(e.get("body"), dict)}
    waived = contract.get("inherited_errors_waived") or {}
    if not isinstance(waived, dict):
        return ["'inherited_errors_waived' must be an object mapping the error string to the "
                "reason that error cannot be reached from this card."]

    me = str(contract.get("ticket") or "").strip()
    # Resolve to the source CONTRACT, not the source endpoint. A delivered contract usually covers
    # several endpoints (PLRS-4 defines POST /lots AND POST /lots/{id}/spots) and its error entries
    # do not carry a structured endpoint, so attributing every string to each delegated path would
    # blame the spots handler for the lot form's "Owner ID is required". Contract granularity is
    # the finest split the data actually supports.
    sources = {}   # ticket -> [delegated endpoint labels]
    for (method, path), hint in sorted(targets.items()):
        owners = [hint] if hint else index.get(f"{method} {path}", [])
        for owner in owners[:1]:                       # freshest contract defines the surface
            if owner and owner != me:
                sources.setdefault(owner, []).append(f"{method} {path}")

    # Keyed by (detail, ticket): the SAME string can be inherited from two different contracts —
    # "Name is required" guards both the owner form and the lot form — and collapsing them to one
    # line hides half the work. Declaring it once satisfies this gate, but the author has to SEE
    # that two forms produce it, because each form needs its own Negative case downstream.
    missing = {}   # (detail, "TICKET via METHOD /path") -> None
    delivered = _delivered(me)
    for owner, eps in sorted(sources.items()):
        src = delivered.get(owner)
        if not isinstance(src, dict):
            continue                                   # unknown target is the compat gate's job
        for e in src.get("error_contract") or []:
            if not isinstance(e, dict) or not isinstance(e.get("body"), dict):
                continue
            detail = e["body"].get("detail")
            if isinstance(detail, str) and detail not in declared and detail not in waived:
                missing[(detail, f"{owner} via {', '.join(eps)}")] = None

    if not missing:
        return []
    lines = "\n".join(f"     - {d!r}  ← from {where}" for d, where in sorted(missing))
    shared = "   NOTE: a string above is listed for more than one handler — each form reaches it " \
             "through its own route, so each needs its own case downstream. Name the form in the " \
             "'condition' of each entry.\n" if len({d for d, _ in missing}) < len(missing) else ""
    return [
        f"{len(missing)} inherited error(s) neither declared nor waived:\n{lines}\n" + shared
        + "   Delegating inherits the WHOLE error surface: a blank form field reaches the same "
          "validation the JSON API runs, and the page shows that exact string. Athena writes one "
          "Negative case per DECLARED (status, detail), so anything left out ships untested "
          "— silently, which is worse than failing here.\n"
          "   Add each to 'error_contract' with the detail string COPIED EXACTLY. The status is "
          "your card's own — a [WEB] card answers 200 and renders the string inline, even where "
          "the JSON API returns 400/409 — but the string itself is never reworded.\n"
          "   If a form genuinely cannot produce one, waive it by name:\n"
          "   \"inherited_errors_waived\": {\"<the error string>\": \"<why no input can reach it>\"}"]


# "#owner-result", or the literal "self" for a fragment that REPLACES itself. A self-poller
# (hx-swap="outerHTML" + hx-trigger="every 30s") has no separate target by design — PLRS-46's
# availability span and PLRS-48's overstay div both work that way — so demanding an anchor there
# would force a fake one into the template.
def _check_declared_field_types(contract: dict) -> list:
    """A field naming a real column must declare the type that column actually has.

    PLRS-104 round 1 typed vehicle_id 'integer' while vehicles.id is a uuid. Nothing downstream
    could catch it: Hephaestus's unit tests run on SQLite, where CHAR(36) compares happily, so 445
    tests passed and Postgres returned 500 on the first malformed id. The pipeline had ALREADY paid
    for this on PLRS-86 — Artemis found it against real QA — and the only thing carrying the lesson
    forward was a person remembering to write it into the next contract. Now the schema says it.
    """
    ticket = str(contract.get("ticket") or "")
    if not ticket:
        return []
    from core.schema_gate import check_declared_types

    errors = []
    errors.extend(check_declared_types(contract.get("request"), ticket, "request"))
    for i, endpoint in enumerate(contract.get("endpoints") or []):
        if isinstance(endpoint, dict):
            errors.extend(check_declared_types(
                endpoint.get("request"), ticket,
                f"endpoints[{i}] {endpoint.get('method', '')} {endpoint.get('path', '')}".strip()))
    return errors


def _check_files_to_touch(contract: dict) -> list:
    """A Python module in files_to_touch has to DEFINE something.

    PLRS-99 and PLRS-104 both named `src/web/pages.py`. That file was 848 lines until PLRS-94
    split it, and what is left is eleven lines of re-exports — it defines nothing at all. The path
    exists, so an existence check waves it through, and the agent handed the work either edits a
    file that cannot hold it or spends a round discovering the split. Naming an aggregator is the
    tell; the fix is to name the module that actually holds the behaviour.

    Best-effort in both directions: a file that cannot be read is not reported (the contract may
    legitimately name a file this card CREATES), and only .py files are judged — a template or a
    JSON fixture defines nothing by nature.
    """
    files = contract.get("files_to_touch")
    if not isinstance(files, list):
        return []

    errors = []
    for entry in files:
        if not isinstance(entry, str):
            continue
        # entries are sometimes annotated ("src/main.py check_password handler") — take the path
        path = entry.strip().split()[0] if entry.strip() else ""
        if not path.endswith(".py"):
            continue
        try:
            source = read_source_file(path)
        except Exception:
            continue
        if not source or source.lstrip().startswith("❌"):
            continue  # not in origin/main — this card may be creating it
        if re.search(r"^\s*(?:async\s+def|def|class)\s+\w", source, re.MULTILINE):
            continue
        errors.append(
            f"files_to_touch names '{path}', which defines nothing — it is {len(source.splitlines())} "
            f"lines of imports and re-exports. Behaviour cannot live there. Read the directory and "
            f"name the module that actually defines the endpoint or handler this card changes "
            f"(src/web/pages.py in particular was split into per-domain modules by PLRS-94: auth, "
            f"bookings, lots, sessions, checkin_gps, owner, staff, sandbox, profile).")
    return errors


def _check_files_to_touch_language(contract: dict) -> list:
    """files_to_touch must be in the repo's OWN language.

    ONODE-2 (2 Nov 2026), the first contract for a TypeScript repo: Prometheus named
    `src/routers/passes.py` and `src/main.py` — the layout every example it ever saw used —
    for a repo that has no Python at all. Hephaestus followed the repo, not the hint, but the
    contract is committed as the spec, and the next card that reads it inherits the guess.

    The implementer's stack toolchain says which code extensions this repo writes
    (`code_exts`, core/toolchain.py); a code file outside them is refused, and the refusal lists
    the repo's real code files so the next try can name them. A stack that declares no
    `code_exts` is not judged.
    """
    files = contract.get("files_to_touch")
    if not isinstance(files, list):
        return []
    from core.roles import stack_for
    from core.toolchain import _SOURCE_EXTS, load
    stack = stack_for("Prometheus", contract.get("ticket"))
    tc = load("Hephaestus", stack)
    own = tuple(tc.code_exts)
    if not own:
        return []
    wrong = []
    for entry in files:
        path = entry.strip().split()[0] if isinstance(entry, str) and entry.strip() else ""
        ext = os.path.splitext(path)[1].lower()
        if ext in _SOURCE_EXTS and ext != ".sql" and ext not in own:
            wrong.append(path)
    if not wrong:
        return []
    real = []
    try:
        from core.tools.git_ops import run_git_cmd
        # the CARD's clone, by key — not "whatever repo the context points at"
        ws = settings.workspace_for("Prometheus", contract.get("ticket"))
        listing = run_git_cmd("git ls-tree -r --name-only origin/main", cwd=ws, check=False)
        real = [p for p in str(listing or "").splitlines() if p.endswith(own)][:30]
    except Exception:  # noqa: BLE001 — the listing is a help, never the verdict
        pass
    return [f"files_to_touch names {wrong}, but this repo's stack is '{stack}' — its code is "
            f"{list(own)} under {tc.source_label()}. Name the repo's real files (read_source_file "
            f"to check them) or new files in its own language. "
            + (f"Code files on origin/main: {real}" if real else "")]


def _check_smoke_pairing(contract: dict) -> list:
    """Hermes's deploy smoke calls endpoints[0] with worked_examples[0]. They must be the same
    endpoint.

    The existing primary-endpoint rule compares endpoints[0] against the top-level `request`, and
    PLRS-49 slipped past it with `"request": {}` — nothing to disagree with. But its
    worked_examples[0] was `{"name": "Somchai", "email": …}`, an example of POST /web/owner/register,
    while endpoints[0] was the GET page. The smoke fetched the empty form and asserted "Somchai"
    against it, the deploy failed, and the advisor read a coherent app as broken code.

    So compare the pair the smoke actually uses.
    """
    eps = [e for e in (contract.get("endpoints") or []) if isinstance(e, dict)]
    examples = [w for w in (contract.get("worked_examples") or []) if isinstance(w, dict)]
    if not eps or not examples:
        return []

    # The smoke asserts ONLY when the first example carries html_contains. Everywhere else the
    # example is an oracle payload (derivable aggregates for rules_code), never an HTTP body, so
    # comparing input keys to a request shape would flag a dozen perfectly good contracts.
    expected = examples[0].get("expected")
    anchors = expected.get("html_contains") if isinstance(expected, dict) else None
    if isinstance(anchors, str):
        anchors = [anchors]
    if not isinstance(anchors, list) or not anchors:
        return []

    def declared(ep):
        s = ep.get("success") if isinstance(ep.get("success"), dict) else {}
        got = s.get("html_contains") or []
        if not got and ep is eps[0]:
            top = contract.get("success") if isinstance(contract.get("success"), dict) else {}
            got = top.get("html_contains") or []
        return [got] if isinstance(got, str) else list(got)

    first_anchors = declared(eps[0])
    missing = [a for a in anchors if isinstance(a, str)
               and not any(a in d for d in first_anchors)]
    if not missing:
        return []

    # Undeclared anchors on endpoints[0] are NOT evidence: PLRS-46 declares none and its example
    # expects the lot name and price, which that page really does render. The tell is a SECOND
    # endpoint whose request shape is exactly this example's input — then the example plainly
    # describes that endpoint, and pairing it with endpoints[0] is a mistake, not an omission.
    ex_keys = set(examples[0].get("input") or {}) if isinstance(examples[0].get("input"), dict) else set()
    owner = next((f"{e.get('method')} {e.get('path')}" for e in eps[1:]
                  if ex_keys and isinstance(e.get("request"), dict)
                  and ex_keys <= set(e["request"])), None)
    # Only a resolved owner counts. Tempting alternative — "endpoints[0] declares anchors and the
    # example's are not among them" — is wrong: `html_contains` lists what MUST appear, not
    # everything rendered. PLRS-49's register fragment declares "ลงทะเบียนแล้ว" and also prints the
    # owner's name, so that rule flagged a pair whose smoke passes. An under-declared success is
    # not evidence of a mismatch.
    if not owner:
        return []

    sig = f"{eps[0].get('method')} {eps[0].get('path')}"
    return [
        f"worked_examples[0] expects {missing} from endpoints[0], which does not render it.\n"
        f"     endpoints[0]       = {sig} — declares {first_anchors or 'no html anchors'}\n"
        + (f"     that expectation matches {owner}\n" if owner else "")
        + f"   Hermes's deploy smoke calls endpoints[0] and asserts worked_examples[0]'s "
          f"html_contains against the response, so this pair alone decides GO / NO-GO. Mismatched, "
          f"it asserts one endpoint's output against another's: PLRS-49 fetched the empty owner "
          f"FORM and looked for 'Somchai', the deploy was refused, and the advisor reported healthy "
          f"application code as broken.\n"
        + (f"   Move {owner} to endpoints[0], or make worked_examples[0] an example of {sig}."
           if owner else
           f"   Make worked_examples[0] an example of {sig}, or put the endpoint it describes first.")]


_ANCHOR_RE = re.compile(r"^(#[A-Za-z][\w-]*|self)$")


def _check_htmx_wiring(contract: dict) -> list:
    """On a [WEB] card the element ids ARE an interface — three agents have to agree on them.

    Hephaestus writes `hx-target="#owner-result"` in the template, Athena asserts that same string
    in a test case, and neither reads the other's output. On PLRS-49 the contract named no ids at
    all: Athena invented `owner-register-form` / `lot-create-form` / `spots-add-form`, Hephaestus
    gave its forms no id whatsoever, and three assertions could never pass. The fragment targets
    only matched because both happened to pick the obvious name — a coin flip, not a contract.

    So a card that ships fragments must name each target up front.
    """
    eps = [e for e in (contract.get("endpoints") or []) if isinstance(e, dict)]
    if not any(str(e.get("path", "")).startswith("/web/") for e in eps):
        return []                                   # not a [WEB] card

    wiring_keys = set(contract.get("htmx_wiring") or {}) \
        if isinstance(contract.get("htmx_wiring"), dict) else set()
    # A fragment endpoint is any non-GET, anything named …-fragment, OR anything the author put in
    # htmx_wiring. That last clause matters: a GET search that swaps its results into an anchor is
    # a fragment endpoint by behaviour and by neither of the first two tests — PLRS-23's
    # `GET /web/staff/search` declared form_fields that nothing then checked, because the whole gate
    # returned early on an empty fragment list.
    fragment_eps = [k for k in
                    (f"{str(e.get('method','')).upper()} {e.get('path')}" for e in eps)
                    if k in wiring_keys] + \
                   [f"{str(e.get('method','')).upper()} {e.get('path')}" for e in eps
                    if (str(e.get("method", "")).upper() not in ("GET", "HEAD")
                        or "fragment" in str(e.get("path", "")).lower())
                    and f"{str(e.get('method','')).upper()} {e.get('path')}" not in wiring_keys]
    if not fragment_eps:
        return []                                   # pages only, nothing swaps

    wiring = contract.get("htmx_wiring")
    if not isinstance(wiring, dict) or not wiring:
        return [
            "[WEB] card ships fragments but declares no 'htmx_wiring'. The element ids are the "
            "interface between the template, the fragment and the test — leave them unnamed and "
            "each agent invents its own, which is how PLRS-49 ended up asserting three form ids "
            "that were never written.\n"
            "   Add, for every endpoint that returns a fragment:\n"
            '   "htmx_wiring": {' + ", ".join(f'"{k}": {{"hx_target": "#…", "hx_swap": "innerHTML"}}'
                                              for k in fragment_eps[:2]) + ", …}"]

    by_key = {f"{str(e.get('method','')).upper()} {e.get('path')}": e for e in eps}
    problems = []
    for key in fragment_eps:
        entry = wiring.get(key)
        if not isinstance(entry, dict):
            problems.append(f"   - '{key}' has no entry (keys must be exactly \"METHOD /path\")")
            continue
        target = entry.get("hx_target")
        if not isinstance(target, str) or not _ANCHOR_RE.match(target.strip()):
            problems.append(f"   - '{key}' needs an 'hx_target' like \"#owner-result\" "
                            f"(got {target!r})")

        # THE FORM'S FIELDS MUST BE RECEIVABLE BY THE ENDPOINT IT POSTS TO.
        # PLRS-49 described "an add-spots form with fields lot_id and codes" in the page's prose,
        # and declared the endpoint as POST /web/owner/lots/{id}/spots taking {codes}. Those two
        # cannot both be true: hx-post is a static attribute, so a lot_id typed at submit time
        # never reaches the path. Hephaestus implemented the contradiction literally and shipped a
        # form that POSTed to the text "/web/owner/lots/{lot_id}/spots" — a dead button that every
        # test missed, because tests call routes and only a browser presses buttons.
        fields = entry.get("form_fields")
        ep = by_key.get(key)
        if fields is None or not isinstance(ep, dict):
            continue
        if not isinstance(fields, list):
            problems.append(f"   - '{key}' has a 'form_fields' that is not a list")
            continue
        req = ep.get("request") if isinstance(ep.get("request"), dict) else {}
        path_params = set(re.findall(r"\{(\w+)\}", str(ep.get("path", ""))))
        for field in fields:
            if not isinstance(field, str) or field in req:
                continue
            hint = (f" — it is a PATH parameter of this endpoint ({sorted(path_params)}), and a "
                    f"form cannot put a typed value into the path without JS. Give the form an "
                    f"endpoint that takes it in the BODY."
                    if path_params and (field in path_params
                                        or field.endswith("_id") and "id" in path_params)
                    else ". Either add it to this endpoint's 'request', or point the form at the "
                         "endpoint that does accept it.")
            problems.append(f"   - '{key}' collects form field {field!r}, which the endpoint "
                            f"cannot receive{hint}")
    if problems:
        return ["'htmx_wiring' does not cover every fragment endpoint:\n" + "\n".join(problems)
                + "\n   Whatever you name here is what Hephaestus writes into the template and "
                  "what Athena asserts — it only works if all three read the same value."]
    return []


# A status code stated as an OUTCOME: after an arrow, or after returns/answers/status/HTTP.
# The window is short on purpose — "40 baht", "300 seconds", "128 metres" and wall code "1234"
# all live in this prose, and none of them follow one of those words.
_PROSE_STATUS = re.compile(
    r"(?:→|->|\breturns?\b|\banswers?\b|\bstatus\b|\bHTTP\b)[^0-9]{0,30}?([1-5][0-9]{2})(?![\w.%])",
    re.I)
# A sentence explaining what does NOT happen is describing a mistake, not prescribing behaviour:
# "a form whose action contains a literal {lot_id} ... the server answers 422" is a warning.
_PROSE_COUNTERFACTUAL = re.compile(
    r"\b(cannot|can't|must not|never|would|instead|not a|no longer|used to)\b", re.I)
# "ONODE-29 TC-021" — a named row of a card (its card key captured)
_OTHER_ROW = re.compile(r"\b([A-Z][A-Z0-9]+-\d+)\s+TC-\d+")


def _check_prose_statuses(contract: dict) -> list:
    """business_rules and edge_cases must not prescribe a status the contract never declares.

    This is the split-a-card gate. When PLRS-50 was cut into 50/71/72 the endpoints, the
    files and the out_of_scope list were narrowed, and business_rules and edge_cases were
    left describing the whole original card — including "the subscribe endpoint is
    idempotent: return the existing subscription (200)" sitting beside an error_contract
    that declared 409 for that very condition. Athena wrote both: one case expecting two
    201s and another expecting a 409 for the same request. Artemis found the contradiction
    at runtime and resolved it by rewriting a test.

    A status appearing in the prose and nowhere in `success` or `error_contract` is the
    machine-visible symptom of a section that was not narrowed with the rest.
    """
    declared = set()
    success = contract.get("success")
    if isinstance(success, dict) and isinstance(success.get("status"), int):
        declared.add(success["status"])
    for ep in contract.get("endpoints") or []:
        if isinstance(ep, dict) and isinstance(ep.get("success"), dict) \
                and isinstance(ep["success"].get("status"), int):
            declared.add(ep["success"]["status"])
    for err in contract.get("error_contract") or []:
        if isinstance(err, dict) and isinstance(err.get("status"), int):
            declared.add(err["status"])
    if not declared:
        return []

    problems = []
    for field in ("business_rules", "edge_cases"):
        for item in contract.get(field) or []:
            text = str(item)
            if _PROSE_COUNTERFACTUAL.search(text):
                continue
            # a rule about ANOTHER card's delivered row ("ONODE-29 TC-021 (breaker OPEN → 503) is
            # retired") quotes that row's status, not an outcome of this card (ONODE-40, 8 Nov 2026:
            # a test-maintenance card was refused five times for narrating the rows it retires)
            own = str(contract.get("ticket") or "").upper()
            if any(k.upper() != own for k in _OTHER_ROW.findall(text)):
                continue
            for found in _PROSE_STATUS.findall(text):
                if int(found) not in declared:
                    problems.append(
                        f"{field} states an outcome of HTTP {found}, but the contract declares "
                        f"only {sorted(declared)} — either add {found} to 'error_contract' "
                        f"(or 'success'), or delete the rule. If this rule came from a card that "
                        f"was SPLIT, it belongs to the other half: narrowing 'endpoints', "
                        f"'files_to_touch' and 'out_of_scope' is not enough, every section has to "
                        f"be narrowed with them.\n     → {text[:160]}")
    return problems


_SHARED_STATE_RE = re.compile(
    r"circuit[ -]?breaker|rate[ -]?limit|throttl|process[ -]wide|singleton|global counter|"
    r"in-memory (?:cache|counter)|shared (?:counter|state)|lockout", re.IGNORECASE)


def _check_shared_state(contract) -> list:
    """State one request leaves for the NEXT (a breaker, a rate limiter, a lockout, an in-memory
    counter) must say how the parallel QA suite stays independent of it.

    ONODE-15's process-wide circuit breaker counted every gateway failure; the API suite's own
    tests mock gateway failures in parallel, opened it, and every other test got 503 — the whole
    regression went red on main. The contract never had to answer "what does this do to the tests
    running beside each other?". Now it does: `shared_state: [{"what", "qa_isolation"}]`."""
    if not isinstance(contract, dict):
        return []
    text = json.dumps({k: contract.get(k) for k in ("summary", "business_rules", "edge_cases",
                                                    "error_contract", "files_to_touch")},
                      ensure_ascii=False)
    m = _SHARED_STATE_RE.search(text)
    if not m:
        return []
    rows = contract.get("shared_state")
    ok = isinstance(rows, list) and rows and all(
        isinstance(r, dict) and str(r.get("what") or "").strip() and str(r.get("qa_isolation") or "").strip()
        for r in rows)
    if ok:
        return []
    return [f"the contract keeps state across requests ('{m.group(0)}') but has no `shared_state` "
            f"entry saying how the PARALLEL QA suite stays independent of it. Add "
            f"\"shared_state\": [{{\"what\": \"<the state>\", \"qa_isolation\": \"<how>\"}}] — e.g. "
            f"the QA deployment sets its threshold out of the suite's reach (an env var in the QA "
            f"compose) and the behaviour itself is proven by unit tests, or the state is keyed so "
            f"one test cannot move another's (ONODE-15: the suite opened its own breaker, 503 everywhere)."]


def _check_performance(contract) -> list:
    """The optional `performance` budgets are well-formed and name this card's endpoints
    (core/perf_budget) — Artemis proves them with k6, so a malformed one is unprovable."""
    from core.perf_budget import validate
    return validate(contract)


def _undeclared_example_fields(contract) -> list:
    """A success worked_example may only carry fields the success body declares.

    ONODE-12 round 5: the oracle put the HTTP code in `"status": 201`, the body's own `status`
    field ("ACTIVE") then had nowhere to go, so it became `"status_field": "ACTIVE"` — a field the
    API never returns. Themis, Athena and gate 3 all passed it; only Hermes's smoke caught it,
    after the merge. `expected` is the response BODY; the HTTP status is never one of its keys."""
    if not isinstance(contract, dict):
        return []
    # Only where the declaration is unambiguous: ONE endpoint whose success body is a structured
    # object. Multi-endpoint cards, pages (html_contains) and prose bodies keep examples that
    # describe other endpoints or rendered state — probed against the 56 delivered contracts,
    # the broad form flagged 8 of them, none a real defect.
    eps = contract.get("endpoints") or []
    body = (contract.get("success") or {}).get("body") if isinstance(contract.get("success"), dict) else None
    if len(eps) != 1 or not isinstance(body, dict) or "html_contains" in body:
        return []
    declared = set(body)
    if not all(re.fullmatch(r"[A-Za-z_]\w*", k) for k in declared):
        return []        # not a field list (PLRS-59: '<unchanged>', a header)
    errors = []
    for i, w in enumerate(contract.get("worked_examples") or [], 1):
        exp = w.get("expected") if isinstance(w, dict) else None
        if not isinstance(exp, dict) or "detail" in exp or "html_contains" in exp \
                or isinstance(exp.get("body"), dict):
            continue     # an error example / a page / an {status, body} error shape
        extra = sorted(k for k in exp if k not in declared)
        st = exp.get("status")
        if isinstance(st, int) and 100 <= st <= 599 and "status" in declared:
            extra = sorted(set(extra) | {f"status={st} (an HTTP code in the body's own status field)"})
        if extra:
            errors.append(
                f"worked_examples[{i}].expected carries {extra}, which the success body never "
                f"declares (declared: {sorted(declared)}). `expected` is the response BODY exactly "
                f"as the API returns it — the HTTP status is not one of its keys, and a body field "
                f"keeps its declared name (a body `status` holds its own value, e.g. \"ACTIVE\"; "
                f"never rename it to dodge a clash).")
    return errors


# what an endpoint may be: an HTTP route, or SCRIPT — a command an operator runs (ONODE-17)
_ENDPOINT_METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS", "SCRIPT")


def _example_reaches_qa(contract, index: int) -> bool:
    """Does worked_examples[index] sit at the acceptance layer (its id is `both`/`acceptance` in
    `test_layers`)? A contract whose layers cannot be read is judged the old, strict way."""
    try:
        from core.test_obligations import id_of, obligations
        oid = id_of(contract, "worked_examples", index)
        ob = next((o for o in obligations(contract) if o.id == oid), None)
        return bool(ob.acceptance) if ob is not None else True
    except Exception:  # noqa: BLE001
        return True


# the wall clock, read by an oracle: datetime.now() / utcnow() / today(), date.today(), time.time()
_WALL_CLOCK_RE = re.compile(r"\b(?:datetime|date)\s*\.\s*(?:now|utcnow|today)\s*\(|\btime\s*\.\s*time\s*\(|"
                            r"\bdatetime\s*\.\s*datetime\s*\.\s*(?:now|utcnow|today)\s*\(")


def _check_oracle_clock(contract) -> list:
    """`rules_code` must not read the wall clock: the time a rule compares against is INPUT.

    An oracle that calls datetime.now() agrees with its examples today and stops agreeing on a
    date nobody chose — a pass bought on 2026-11-01 for one month is "ACTIVE" at the save and
    "EXPIRED" when Themis re-runs the same code in December. It is the other half of letting a
    unit-layer example state its dates (ONODE-58): the date goes in, and so does `now`."""
    src = contract.get("rules_code") if isinstance(contract, dict) else None
    if not isinstance(src, str) or not src.strip():
        return []
    try:
        from core.rules_sandbox import _strip_comments_and_strings
        code = _strip_comments_and_strings(src)
    except Exception:  # noqa: BLE001
        code = src
    m = _WALL_CLOCK_RE.search(code)
    if not m:
        return []
    return [f"rules_code reads the wall clock (`{m.group(0).strip()}…`). The oracle must give the same "
            f"answer whenever it is run: put the time the rule compares against into EVERY example's "
            f"`input` as an explicit key (e.g. \"now\": \"2026-03-15T08:30:00Z\") and read it from "
            f"`payload` — the service injects its clock the same way, so the unit tests can pin it."]


def _validate_contract(contract) -> list:
    """ตรวจโครง Design Contract — generic (ไม่รู้ business rule ของ ticket ไหน)
    คืน list ของ error strings (ว่าง = ผ่าน)"""
    errors = []
    if not isinstance(contract, dict):
        return ["The contract must be a single JSON object with the required keys."]

    for key in REQUIRED_KEYS:
        if key not in contract:
            errors.append(f"missing required key '{key}'.")

    # `modifies` (own `cases`, other cards' `cards`) must parse: a mis-shaped declaration would
    # read downstream as "nothing declared", and the rewrite it meant to allow would be refused
    # (core/amend_scope, 6 Nov 2026)
    try:
        from core.agent_context import get_issue_key as _gik
        from core.amend_scope import problems as _amend_problems
        errors += _amend_problems(contract, _gik())
    except Exception:  # noqa: BLE001 — the shape check is help, never a crash
        pass
    errors += _own_cases_exist(contract)

    eps = contract.get("endpoints")
    if not isinstance(eps, list) or not eps:
        errors.append("'endpoints' must be a non-empty list of {method, path}.")
    else:
        for i, ep in enumerate(eps):
            if not isinstance(ep, dict) or "method" not in ep or "path" not in ep:
                errors.append(f"endpoints[{i}] must have both 'method' and 'path'.")
            elif str(ep.get("method", "")).upper() not in _ENDPOINT_METHODS:
                errors.append(
                    f"endpoints[{i}].method {ep.get('method')!r} is neither an HTTP method nor "
                    f"SCRIPT. A card whose deliverable is not an HTTP route (an operator script, a "
                    f"migration tool) declares it as {{\"method\": \"SCRIPT\", \"path\": "
                    f"\"<repo path of the script>\"}} — the deploy then skips its HTTP smoke.")

        # endpoints[0] IS the primary — the one the top-level `request` and `success` describe,
        # and the one Hermes's deploy smoke calls with the first happy worked_example. A card that
        # lists a GET page first while its top-level request holds form fields sends the smoke to
        # the wrong endpoint: PLRS-48 listed `GET /web/checkin` first, so the smoke fetched the
        # empty FORM and asserted the check-in RESULT's anchors against it. The deploy failed on a
        # contract ordering mistake, and the advisor read it as broken application code.
        first = eps[0] if isinstance(eps[0], dict) else {}
        req = contract.get("request")
        if (isinstance(req, dict) and req
                and str(first.get("method", "")).upper() in ("GET", "HEAD", "DELETE")):
            body_taking = [f"{e.get('method')} {e.get('path')}" for e in eps
                           if isinstance(e, dict)
                           and str(e.get("method", "")).upper() not in ("GET", "HEAD", "DELETE")]
            errors.append(
                f"endpoints[0] is {first.get('method')} {first.get('path')}, which takes no body, "
                f"but the top-level 'request' describes one ({sorted(req)[:4]}). endpoints[0] is "
                f"the PRIMARY endpoint: it is what 'request' and 'success' document and what the "
                f"deploy smoke calls with your first happy worked_example. Put the endpoint that "
                f"actually receives that request first"
                + (f" — e.g. {body_taking[0]}." if body_taking else "."))

    errc = contract.get("error_contract")
    if not isinstance(errc, list):
        errors.append("'error_contract' must be a list (use [] only if the endpoint truly has no error path).")
    elif not errc:
        # A sweep endpoint or a cross-cutting middleware genuinely has no 4xx path — but an EMPTY
        # error_contract is indistinguishable from a forgotten one, so the downstream gate rejects it.
        # Make the emptiness a STATED DECISION: one sentence naming why no input can fail.
        reason = contract.get("no_error_cases_reason")
        if not isinstance(reason, str) or len(reason.strip()) < 20:
            errors.append(
                "'error_contract' is empty. If the endpoint truly has NO error path (a sweep, a "
                "cross-cutting middleware), say so explicitly: add "
                "\"no_error_cases_reason\": \"<one sentence naming why no input can fail>\" "
                "(>= 20 chars). Otherwise list the error cases.")
    else:
        for i, e in enumerate(errc):
            if not isinstance(e, dict):
                errors.append(f"error_contract[{i}] must be an object.")
                continue
            for k in ("condition", "status", "body"):
                if k not in e:
                    errors.append(f"error_contract[{i}] missing '{k}'.")

            # THE MESSAGE LIVES IN body.detail — ALWAYS, including on a [WEB] card.
            # Every downstream gate keys on it: Athena's coverage check requires one Negative row
            # per (status, detail), and Themis re-checks the same pairs. A body that carries the
            # string under any other name reads as "an error with no message", so NOTHING is
            # required and the errors ship untested — silently, which is worse than the
            # unsatisfiable version. PLRS-48 declared all TEN that way (`html_contains`), with
            # ten perfectly correct strings that no gate could see. A web page still DECLARES
            # `detail`; the TEST asserts it via `HTML contains [...]`.
            body = e.get("body")
            if isinstance(body, dict) and "detail" not in body:
                alias = next((k for k in ("html_contains", "message", "error", "text", "msg")
                              if k in body), None)
                if alias:
                    value = body[alias]
                    shown = value[0] if isinstance(value, list) and value else value
                    errors.append(
                        f"error_contract[{i}] puts the message under '{alias}' — it MUST be "
                        f"`\"body\": {{\"detail\": \"{shown}\"}}`, on web cards too. Every gate "
                        f"downstream matches on (status, detail); under any other key the error "
                        f"looks message-less and nothing downstream is required to test it. The "
                        f"page still SHOWS this string — that is the test's job, not the "
                        f"contract's shape.")
                else:
                    errors.append(
                        f"error_contract[{i}] has no 'detail' in its body. State the EXACT "
                        f"message the endpoint returns: \"body\": {{\"detail\": \"<message>\"}}.")

            # A description is not a message: "HTML fragment containing the API's 'Lot not found'"
            # is prose ABOUT the message, and no test can assert it. PLRS-46 shipped exactly that
            # and its Athena round dead-ended rewriting one cell five ways.
            detail = body.get("detail") if isinstance(body, dict) else None
            if isinstance(detail, str):
                quoted = re.findall(r"['\"]([^'\"]{3,})['\"]", detail)
                if quoted and len(detail) > len(quoted[0]) + 12:
                    errors.append(
                        f"error_contract[{i}]'s detail is a DESCRIPTION, not the message: "
                        f"{detail[:70]!r}… The message is the quoted part — use "
                        f"\"detail\": \"{quoted[0]}\" and move the explanation into 'condition'. "
                        f"A test asserts this string literally, so it must BE the string.")

    ex = contract.get("worked_examples")
    if not isinstance(ex, list) or len(ex) < 3:
        errors.append("'worked_examples' must have AT LEAST 3 entries (normal + boundary + error).")
    else:
        for i, w in enumerate(ex):
            if not isinstance(w, dict) or "input" not in w or "expected" not in w:
                errors.append(f"worked_examples[{i}] must have both 'input' and 'expected'.")
                continue
            # NO SQL INSIDE AN EXAMPLE. worked_examples feed `expected(payload)` — pure Python.
            # A value like "NOW() - INTERVAL '120 seconds'" forces rules_code to hand-parse SQL
            # text (PLRS-11 wrote a mini SQL parser, then looped 7 saves because the parser and
            # the example could never agree). Time state belongs in the example as a NUMBER.
            blob = json.dumps(w, ensure_ascii=False)
            # NO ABSOLUTE CALENDAR DATE IN AN EXAMPLE either. A literal like "2023-10-05" can never
            # match a NOW()-relative seed, so the smoke/tests query a day with zero rows (PLRS-25's
            # rules_code hardcoded "utilization = 75 if date == 2023-10-05" to paper over it). The
            # rules-as-code oracle takes DERIVABLE aggregates (bookings/fees/penalties/…), never a
            # date; the date lives only in setup as NOW() ± INTERVAL and in a test as "today".
            # …IN AN EXAMPLE THAT REACHES QA (16 Nov 2026). The rule above was written when every
            # worked example became a QA row. Since the test layers (2 Nov) a worked example is the
            # UNIT layer by default: the developer's test pins the clock and feeds the date in. So
            # a rule that IS date arithmetic states its dates. ONODE-58 ("expires_at = created_at +
            # months calendar months; 31 Jan + 1 month = 28 Feb") was refused three times for the
            # card's own examples and ended BLOCKED — there is no relative way to say "31 January".
            # Refused now only where it still breaks: an example the contract puts at acceptance.
            dm = _ABS_DATE_RE.search(blob)
            if dm and _example_reaches_qa(contract, i):
                errors.append(
                    f"worked_examples[{i}] contains an absolute date ({dm.group(0)}) and the contract "
                    f"puts this example at the ACCEPTANCE layer (`test_layers`) — it can never "
                    f"match a NOW()-relative seed, so the check runs against an empty day. Either "
                    f"leave the example at the unit layer (the default for a worked example: the "
                    f"developer's test pins the clock, and an absolute date is fine there), or make "
                    f"it derivable without a date: a report example's INPUT is the aggregates "
                    f"(bookings, fees, penalties, …) and its EXPECTED the computed value. QA seeds "
                    f"use NOW() ± INTERVAL; a test sends 'today' at run time.")
            m = _SQL_IN_EXAMPLE_RE.search(blob)
            if m:
                errors.append(
                    f"worked_examples[{i}] contains SQL ({m.group(0)}) — an example is INPUT TO "
                    f"PYTHON (`expected(payload)`), never SQL. Express time state as a NUMERIC "
                    f"relative offset the rule can compare directly, e.g. "
                    f"\"expires_in_sec\": -120 (already expired) / 180 (still locked), or "
                    f"\"start_to_now_min\": 16. Keep NOW()/INTERVAL for `setup`/`teardown` SQL only.")

    errors += _check_oracle_clock(contract)

    for list_key in ("business_rules", "edge_cases", "files_to_touch", "out_of_scope"):
        if list_key in contract and not isinstance(contract[list_key], list):
            errors.append(f"'{list_key}' must be a list.")

    errors.extend(_check_html_literals(contract))
    errors.extend(_guarded(_check_files_to_touch, contract))
    errors.extend(_guarded(_check_files_to_touch_language, contract))
    errors.extend(_guarded(_check_declared_field_types, contract))
    errors.extend(_guarded(_check_delegated_errors, contract))
    errors.extend(_guarded(_check_htmx_wiring, contract))
    errors.extend(_guarded(_check_smoke_pairing, contract))
    errors.extend(_guarded(_check_prose_statuses, contract))
    errors.extend(_guarded(_undeclared_example_fields, contract))
    errors.extend(_guarded(_check_performance, contract))
    errors.extend(_guarded(_check_app, contract))
    errors.extend(_guarded(_check_shared_state, contract))

    return errors


def _check_worked_examples(contract: dict) -> list:
    """Executable gate: exec the contract's own rules_code and verify EVERY worked_example
    against it. worked_examples are the oracle Hephaestus/Athena trust — an LLM-computed
    example that contradicts the rules poisons both. Generic — no ticket-specific logic.
    คืน list ของ error strings (ว่าง = ผ่าน / หรือไม่มี rules_code = ข้าม)"""
    rules_code = contract.get("rules_code")
    examples = contract.get("worked_examples", [])
    if not rules_code or not isinstance(rules_code, str):
        # ไม่มี rules_code — ตรวจไม่ได้ (feature ที่ไม่ได้คำนวณผล ไม่ต้องมีก็ได้)
        return []

    # the ONE shared scan (core.rules_sandbox.first_banned: comments and strings blanked first).
    # This file kept its own raw substring scan after the shared one was fixed, so a 429 detail
    # "too many requests" was "forbidden construct 'requests'" — ONODE-20's design was refused 11
    # times and died at max steps on a string the contract REQUIRES the rule to return.
    from core.rules_sandbox import first_banned
    banned = first_banned(rules_code)
    if banned:
        return [f"rules_code contains forbidden construct '{banned.strip()}' — must be pure "
                f"computation (no imports except re/math, no I/O)."]

    ns = {}
    try:
        exec(rules_code, ns)  # noqa: S102 — banned-token guarded, sandboxed by convention
    except Exception as e:
        return [f"rules_code crashed on load: {type(e).__name__}: {e}"]

    fn = ns.get("expected")
    if not callable(fn):
        return ["rules_code must define a function with signature `def expected(payload):` "
                "(exactly one parameter, a dict)."]

    errors = []
    verified = 0
    for i, w in enumerate(examples):
        if not isinstance(w, dict):
            continue
        payload = w.get("input")
        stated = w.get("expected")
        # `expected: null` (and an explicit 4xx/detail shape) is how an ERROR-contract example
        # declares "the oracle does not model this one" — the established form across delivered
        # contracts (PLRS-4/5/9/14), so a None from rules_code is correct there.
        opts_out = stated is None or (
            isinstance(stated, dict) and (
                "detail" in stated
                or any(str(stated.get(k, "")).startswith(("4", "5")) for k in ("status", "code"))))
        try:
            computed = fn(payload)
        except Exception as e:
            errors.append(
                f"worked_examples[{i}] rules_code raised {type(e).__name__} on input {payload!r}. "
                f"`expected(payload)` must take ONE dict and read fields with payload.get(...); "
                f"do NOT use named parameters — inputs that lack a key must fall through to `return None`.")
            continue
        if computed is None:
            # Skipping a None was an unconditional escape hatch, and PLRS-56 walked straight
            # through it: all three examples passed `input: {}`, so expected() returned None
            # every time, every comparison was skipped, and the gate reported success having
            # verified NOTHING — while rules_code quietly hardcoded its own reservation rows.
            # A None is only meaningful when the example declares itself an error case.
            if not opts_out:
                errors.append(
                    f"worked_examples[{i}] ({payload!r}): rules_code returns None, but the example "
                    f"states a SUCCESS result {stated!r}. None is reserved for error cases (write "
                    f"`\"expected\": null`); make expected() actually compute this example.")
            continue
        verified += 1
        # เทียบเฉพาะ key ที่ stated ระบุ (stated อาจมี status/body wrapper ของ error case)
        if isinstance(stated, dict) and isinstance(computed, dict):
            for k, v in computed.items():
                if k in stated and stated[k] != v:
                    errors.append(
                        f"worked_examples[{i}] ({payload!r}): '{k}' says {stated[k]!r} but your own "
                        f"rules_code computes {v!r} — fix the example (or the rule) to match.")
                elif k not in stated:
                    errors.append(
                        f"worked_examples[{i}] ({payload!r}): rules_code produces '{k}'={v!r} but the "
                        f"example omits it — add it.")

    # A gate that checked nothing must not report success: if rules_code exists, at least one
    # example has to actually exercise it (see the empty-input case above).
    if not errors and examples and verified == 0:
        errors.append(
            "rules_code was never exercised — every worked_example opted out. At least one "
            "example must feed real inputs and compare against a computed result, otherwise the "
            "contract ships an oracle nobody verified.")
    return errors


def _render_markdown(contract: dict) -> str:
    """สร้าง .md อ่านง่ายสำหรับมนุษย์ / review — JSON คือ source of truth"""
    lines = [f"# Design Contract — {contract.get('ticket', '?')}", "",
             f"> {contract.get('summary', '')}", ""]

    def section(title, body):
        lines.append(f"## {title}")
        lines.append(body)
        lines.append("")

    eps = "\n".join(f"- `{e.get('method','')} {e.get('path','')}`" for e in contract.get("endpoints", []))
    section("Endpoints", eps or "_none_")
    section("Request", "```json\n" + json.dumps(contract.get("request", {}), indent=2, ensure_ascii=False) + "\n```")
    section("Success", "```json\n" + json.dumps(contract.get("success", {}), indent=2, ensure_ascii=False) + "\n```")

    errc = "\n".join(
        f"- **{e.get('condition','')}** → `{e.get('status','')}` `{json.dumps(e.get('body',{}), ensure_ascii=False)}`"
        for e in contract.get("error_contract", []))
    section("Error contract", errc or "_none_")
    section("Business rules", "\n".join(f"- {r}" for r in contract.get("business_rules", [])) or "_none_")
    section("Edge cases", "\n".join(f"- {c}" for c in contract.get("edge_cases", [])) or "_none_")

    ex = "\n".join(
        f"- `{json.dumps(w.get('input'), ensure_ascii=False)}` → `{json.dumps(w.get('expected'), ensure_ascii=False)}`"
        for w in contract.get("worked_examples", []))
    section("Worked examples (oracle)", ex)
    section("Files to touch", "\n".join(f"- {f}" for f in contract.get("files_to_touch", [])) or "_none_")
    section("Out of scope (regression guard)", "\n".join(f"- {o}" for o in contract.get("out_of_scope", [])) or "_none_")
    return "\n".join(lines)


_REVISION_KEEPS = ("test_layers", "modifies", "ui", "performance", "shared_state", "qa_env", "schema_changes",
                   "smoke_expectation", "retired_ui_text", "no_error_cases_reason", "app")


def _check_revision_drops(contract: dict) -> list:
    """A REVISION carries every top-level key of the published contract forward.

    ONODE-16 (6 Nov 2026): the revision that declared `modifies.cases` for one row left out
    `test_layers` ({"E11": "unit", …} — a breaker only a unit test can open). Downstream that
    read as "E11 is acceptance", Athena's Covers gate made her add a QA row nobody can run, and
    the suite went red on it. A key that must go is set to its empty value explicitly (`{}`,
    `[]`, `null`) — never left out, because an absent key is indistinguishable from a forgotten
    one. Only the keys that change what other agents are HELD to are checked (`_REVISION_KEEPS`)."""
    key = str(contract.get("ticket") or "").strip().upper()
    if not key:
        from core.agent_context import get_issue_key
        key = str(get_issue_key() or "").strip().upper()
    if not key:
        return []
    try:
        from core.tools.apollo_client import get_design_contract
        published = get_design_contract(key)
    except Exception:  # noqa: BLE001 — no published copy readable = a first version
        return []
    if not isinstance(published, dict) or not published:
        return []
    dropped = [k for k in _REVISION_KEEPS if k in published and k not in contract]
    return [f"'{k}' is in the PUBLISHED contract ({_short(published[k])}) but absent from this "
            f"revision — carry it forward verbatim, or set it explicitly to its empty value if this "
            f"revision retires it on purpose" for k in dropped]


def _cited_ids(text: str, ids) -> list:
    """The obligation ids a free-text line names (`B6`, `B4/B6`, `[E2]`), in `ids` order."""
    return [i for i in ids if re.search(rf"(?<![A-Za-z0-9]){re.escape(i)}(?![0-9])", text or "")]


def _check_notes_follow_rules(contract: dict) -> list:
    """A note that speaks for a rule changes when the rule does (25 Dec 2026, ONODE-94 r11).

    The published contract carried a note: "TC-022 already carries the ONODE-94 expectation …
    exactly what B4/B6 require, so no test-design change is needed". The r11 revision re-wrote B6
    ("one row per gateway CALL, not per txn_id") and carried the note forward word for word; the
    test designer read the note, not the rule, and changed nothing — the row that hid a real bug
    (updateOutcome rewrote every row of the txn_id) stayed. Refused: a note carried UNCHANGED from
    the published contract that names an obligation this revision re-words or retires. Rewrite
    the note to say what is true under the new rule, or drop it."""
    key = str(contract.get("ticket") or "").strip().upper()
    if not key:
        from core.agent_context import get_issue_key
        key = str(get_issue_key() or "").strip().upper()
    if not key:
        return []
    try:
        from core.tools.apollo_client import get_design_contract
        from core.test_obligations import obligations
        published = get_design_contract(key)
        if not isinstance(published, dict) or not published:
            return []
        norm = lambda s: " ".join(str(s or "").split())  # noqa: E731
        before = {o.id: norm(o.text) for o in obligations(published)}
        after = {o.id: norm(o.text) for o in obligations(contract)}
    except Exception:  # noqa: BLE001 — unreadable = nothing to compare
        return []
    changed = [i for i in before if after.get(i) != before[i]]
    if not changed:
        return []

    def _notes(c):
        n = c.get("notes")
        return [n] if isinstance(n, str) else [x for x in (n or []) if isinstance(x, str)]

    carried = {norm(n) for n in _notes(published)}
    out = []
    for note in _notes(contract):
        if norm(note) not in carried:
            continue
        hit = _cited_ids(note, changed)
        if hit:
            what = ", ".join(f"{i} ({'retired' if i not in after else 're-worded'})" for i in hit)
            out.append(f"note carried unchanged from the published contract cites {what}: "
                       f"{_short(note)} — a reader takes the note's word for the rule; rewrite it "
                       f"for the rule as it now reads, or remove it")
    return out


def _athena_workspace() -> str:
    """The test designer's QA clone ({qa-repo}_Athena) — read-only here, `git show origin/main`."""
    qa_repo = settings.QA_REPO_URL.split("@")[-1].split("/")[-1].replace(".git", "")
    return os.path.join(settings.BASE_WORKSPACE_DIR, f"{qa_repo}_Athena")


def _delivered_csvs() -> dict:
    """{KEY: rows} for every test design on QA's origin/main (the test designer's clone, read-only)."""
    from core.artifact_diff import delivered_rows
    from core.tools.git_ops import run_git_cmd
    ws = _athena_workspace()
    names = run_git_cmd("git ls-tree -r --name-only origin/main test_designs", cwd=ws, check=False)
    out = {}
    for n in (names or "").splitlines():
        n = n.strip()
        if n.startswith("test_designs/") and n.endswith(".csv") and "fatal" not in n:
            rows, found = delivered_rows(ws, n)
            if found:
                out[os.path.basename(n)[:-4].upper()] = rows
    return out


def _default_hint(fake: dict) -> str:
    """An answer that sits in a `payload.get("<key>", <answer>)` DEFAULT is an input the examples
    never send (24 Dec 2026, ONODE-94: `plate = payload.get("plate", "AB1")` — the designer read the
    refusal as "you may not echo the plate" and gave up). Say which keys to move into the examples."""
    import re as _re
    keys = []
    for line in fake.get("answer_lines") or []:
        for m in _re.finditer(r"\.get\(\s*[\"']([^\"']+)[\"']\s*,\s*[^)]+\)", str(line)):
            if m.group(1) not in keys:
                keys.append(m.group(1))
    if not keys:
        return ""
    return ("\n  • the answer comes from a DEFAULT: " + ", ".join(f"`payload.get(\"{k}\", …)`" for k in keys)
            + " — the worked examples never send " + ", ".join(f"`{k}`" for k in keys) + ". Put "
            + ", ".join(f"`{k}`" for k in keys) + " into EVERY worked example's `input` and read it with "
            "`payload[\"…\"]` (no default): an echoed input is not a looked-up answer. Branching on a "
            "scenario input (`charge`, `lookup`) is fine once the answers are echoed or computed.")


def _own_cases_exist(contract: dict) -> list:
    """`modifies.cases` names rows of THIS card's delivered CSV — every one must be on QA's
    origin/main (24 Dec 2026, ONODE-96). The card amended ONODE-16 TC-015; its contract put
    "TC-015" in `modifies.cases` (its own CSV, which did not exist) instead of `modifies.cards`.
    Nothing objected, the card was not seen as test maintenance, the developer was sent to change
    the app repo, and gate 3 refused his diff twice for missing the QA row. Fails open without the
    QA clone."""
    mod = contract.get("modifies") if isinstance(contract.get("modifies"), dict) else {}
    cases = [str(c).strip() for c in (mod.get("cases") or []) if str(c).strip()]
    key = str(contract.get("ticket") or "").strip().upper()
    if not cases or not key:
        return []
    try:
        csvs = _delivered_csvs()
    except Exception:  # noqa: BLE001
        return []
    # only a card with NOTHING on main yet: a delivered card's later revision carries `modifies`
    # forward, and rows it declared may since have been retired (11 delivered ONODE contracts)
    if not csvs or key in csvs or key in _delivered(key):
        return []
    missing = cases
    where = f"this card has no test design on QA main yet (test_designs/{key}.csv does not exist)"
    text = " ".join(str(v) for v in (contract.get("summary"), contract.get("notes")) if v)
    named = sorted({m.group(1).upper() for m in re.finditer(r"\b([A-Z][A-Z0-9]+-\d+)\s+(?:TC-\d+)", text)
                    if m.group(1).upper() != key and m.group(1).upper() in csvs})
    hint = f" — this contract names {', '.join(named)}'s rows" if named else ""
    return [f"'modifies.cases' {missing}: {where}. `modifies.cases` is THIS card's own delivered rows; a row "
            f"of ANOTHER card goes in \"modifies\": {{\"cards\": {{\"<THAT-KEY>\": [\"TC-…\"]}}}}{hint}. A card "
            f"whose whole deliverable is other cards' rows is test maintenance: no developer round."]


def _check_rows_a_header_breaks(contract: dict) -> list:
    """contract.delivered_rows_affected: a change this contract makes to an endpoint that already
    ships breaks the delivered rows that relied on the old answer. Those rows are named here, at the
    save, so this card's round amends them (`modifies.cards`) in the SAME PR as the code, instead of
    a run after the merge finding other cards red. Two kinds: a request header this contract newly
    requires (ONODE-42, 9 Nov 2026: rows calling the endpoint without it), and a response field it
    transforms (ONODE-88, 20 Dec 2026: the plate masked; 10 rows of 6 cards expected it in clear and
    main stayed red for a round). Fails open without the QA clone."""
    from core.amend_scope import (changed_fields, required_headers, rows_missing_header,
                                  rows_reading_changed_field)
    key = str(contract.get("ticket") or "").strip().upper()
    delivered = _delivered(key)
    headers_req = required_headers(contract, delivered)
    fields_ch = changed_fields(contract, delivered)
    if not headers_req and not fields_ch:
        return []
    try:
        csvs = _delivered_csvs()
    except Exception:  # noqa: BLE001 — a check that cannot run is not a finding
        return []
    out = []
    missing = rows_missing_header(contract, delivered, csvs) if headers_req else {}
    if missing:
        headers = sorted({h for hs in headers_req.values() for h in hs})
        own = missing.pop(key, None)
        if missing:
            out.append(f"delivered rows call the endpoint without {', '.join(headers)} and will answer the new "
                       f"error once this card ships: " + "; ".join(f"{k}: {', '.join(v)}" for k, v in sorted(missing.items()))
                       + f". Declare them so this card's round amends them (they send the header, their "
                       f"expectation unchanged): \"modifies\": {{\"cards\": {json.dumps(dict(sorted(missing.items())))}}}"
                       f" — merged with any cards already declared.")
        if own:
            out.append(f"this card's own delivered rows {own} call it without {', '.join(headers)}: declare "
                       f"them in \"modifies\": {{\"cases\": {json.dumps(own)}}}.")
    reading = rows_reading_changed_field(contract, delivered, csvs) if fields_ch else {}
    if reading:
        what = "; ".join(f"{m} {p} {name}: was \"{old}\", now \"{new}\""
                         for (m, p), fs in sorted(fields_ch.items()) for name, (old, new) in sorted(fs.items()))
        own = reading.pop(key, None)
        if reading:
            out.append(f"this contract changes a response field that already ships ({what}). These delivered rows "
                       f"expect the old value in that answer and will turn red once this card ships: "
                       + "; ".join(f"{k}: {', '.join(v)}" for k, v in sorted(reading.items()))
                       + f". Declare them so this card's round amends them in the same PR as the code, and say in "
                       f"the contract what each must now expect: \"modifies\": {{\"cards\": "
                       f"{json.dumps(dict(sorted(reading.items())))}}} — merged with any cards already declared. "
                       f"If the field does NOT change, say so in its description (\"unchanged\").")
        if own:
            out.append(f"this card's own delivered rows {own} expect the old value of the field it changes "
                       f"({what}): declare them in \"modifies\": {{\"cases\": {json.dumps(own)}}}.")
    return out


def _check_layers_vs_delivered(contract: dict) -> list:
    """A revision that moves an obligation to the UNIT layer (`test_layers`), or removes it, must
    declare in `modifies.cases` every DELIVERED acceptance row of this card whose `Covers` would
    then cite only unit ids (or ids that no longer exist) — so the test designer may drop or
    re-aim them. ONODE-29 (7 Nov 2026): the revision moved B7–B13 to unit; five delivered rows
    cited only those; Athena's Covers gate refused the file and her amend-scope gate refused the
    edit, and three rounds ended BLOCKED on a gap only this contract could open. Fails open when
    the delivered CSV cannot be read (a first version, no QA clone)."""
    key = str(contract.get("ticket") or "").strip().upper()
    if not key:
        from core.agent_context import get_issue_key
        key = str(get_issue_key() or "").strip().upper()
    if not key:
        return []
    try:
        from core.artifact_diff import delivered_rows
        from core.test_obligations import acceptance_review, obligations
        rows, found = delivered_rows(_athena_workspace(), f"test_designs/{key}.csv")
        if not found or not rows or not obligations(contract):
            return []
        covers = {}
        for i, row in enumerate(rows, 1):
            if isinstance(row, dict):
                case = str(row.get("CaseID") or "").strip() or f"row {i}"
                covers[case] = str(row.get("Covers") or "").strip()
        if not any(covers.values()):
            return []                                   # a legacy 8-column CSV: nothing to judge
        r = acceptance_review(contract, covers, exempt=[])
    except Exception:  # noqa: BLE001 — a check that cannot run is not a finding
        return []
    stranded = sorted({c for c, _ in r.get("unit_only") or []} | {c for c, _ in r.get("unknown") or []})
    mods = contract.get("modifies") if isinstance(contract.get("modifies"), dict) else {}
    declared = {str(c) for c in (mods.get("cases") or [])}
    missing = [c for c in stranded if c not in declared]
    if not missing:
        return []
    return [f"delivered rows {missing} of test_designs/{key}.csv would fail the Covers gate under THIS "
            f"revision — the ids they cite are now unit-layer or gone. Declare them in "
            f"\"modifies\": {{\"cases\": {json.dumps(missing)}}} so the test designer may drop or re-aim them; "
            f"without that her save refuses the edit and her Covers gate refuses the file."]


def _check_changed_vs_delivered(contract: dict) -> list:
    """An obligation whose TEXT a revision changes changes what the delivered rows citing it must
    assert — those rows go into `modifies.cases`, so the test designer re-checks them (she may
    leave one unchanged). ONODE-29 r21 (7 Nov 2026): the revision corrected the masking rule (B7)
    from "last 4 characters" to "'****' + the last 2"; the two delivered rows citing it still
    expected the old form, Artemis automated them verbatim, and the suite went red against correct
    code. Ids are matched by text (assign_ids), so a changed text under the SAME id is exactly this
    case. Fails open without a delivered CSV or a published contract."""
    key = str(contract.get("ticket") or "").strip().upper()
    if not key:
        from core.agent_context import get_issue_key
        key = str(get_issue_key() or "").strip().upper()
    if not key:
        return []
    try:
        from core.tools.apollo_client import get_design_contract
        from core.artifact_diff import delivered_rows
        from core.test_obligations import covers_ids, obligations
        published = get_design_contract(key)
        if not isinstance(published, dict) or not published:
            return []
        before = {o.id: o.text for o in obligations(published)}
        after = {o.id: o.text for o in obligations(contract)}
        changed = {i for i, t in after.items() if i in before and " ".join(before[i].split()) != " ".join(t.split())}
        if not changed:
            return []
        rows, found = delivered_rows(_athena_workspace(), f"test_designs/{key}.csv")
        if not found or not rows:
            return []
    except Exception:  # noqa: BLE001
        return []
    mods = contract.get("modifies") if isinstance(contract.get("modifies"), dict) else {}
    declared = {str(c) for c in (mods.get("cases") or [])}
    hit = {}
    for r in rows:
        case = str(r.get("CaseID") or "").strip()
        ids = set(covers_ids(r.get("Covers"))) & changed
        if case and ids and case not in declared:
            hit[case] = sorted(ids)
    if not hit:
        return []
    cases = sorted(hit)
    named = ", ".join(f"{c} ({'/'.join(v)})" for c, v in sorted(hit.items()))
    return [f"this revision changes the text of {sorted(set(i for v in hit.values() for i in v))}, which delivered rows "
            f"{named} of test_designs/{key}.csv cite — what "
            f"they must assert may have changed. Add them to \"modifies\": {{\"cases\": {json.dumps(cases)}}} "
            f"(with the cases already declared) so the test designer re-checks them."]


_NOT_A_BEHAVIOUR = re.compile(
    # the label before the document kind is free: "NEW (runbook):", "D2 (runbook):" (ONODE-78), "Runbook:"
    r"^\s*(?:(UNCHANGED|AMENDMENT)\b|(?:NEW|[A-Za-z]{0,4}\d{0,3})\s*\(\s*(runbook|docs?|documentation)\b"
    r"|(runbook|documentation)\s*:)", re.I)
# Not checked here: a rule that restates ANOTHER card's delivered obligation (ONODE-78 B6, "the existing
# audit line (ONODE-35 B9) already records…"). Measured on ONODE's 35 delivered contracts (20 Nov 2026),
# every wording test either named real new rules that cite the card they build on, or missed — fixed at
# its source instead (agents/aegis/skills/10-defense-playbook.md).


def _check_rules_are_behaviours(contract: dict) -> list:
    """Every business rule is an OBLIGATION somebody must prove with a test (B = acceptance, or unit
    through test_layers). A statement that is not a behaviour — "UNCHANGED: …" (a regression guard),
    "AMENDMENT (this round): …" (a note about the revision), "NEW (runbook): …" (a document to write)
    — cannot be proven, and it blocks whoever is asked to: ONODE-32 (7 Nov 2026) put four of them in
    business_rules, Hephaestus's Definition of Done demanded a unit test citing each, and the round
    ended after three identical refusals. They belong in `out_of_scope` (unchanged behaviour other
    cards' tests already pin), `notes` (the amendment) and `files_to_touch` (the runbook)."""
    out = []
    for i, r in enumerate(contract.get("business_rules") or []):
        m = _NOT_A_BEHAVIOUR.match(str(r))
        if not m:
            continue
        kind = (m.group(1) or m.group(2) or m.group(3) or "").upper()
        where = {"UNCHANGED": "out_of_scope (a regression guard — the delivered tests of the card that owns it already pin it)",
                 "AMENDMENT": "notes (what this revision does is not a behaviour to test)"}.get(kind, "files_to_touch (a document is a deliverable, not a behaviour)")
        out.append(f"business_rules[{i}] '{str(r)[:90]}…' is not a behaviour a test can prove — move it to {where}")
    return out


def _check_ids_stable(contract: dict) -> list:
    """Obligation ids are POSITIONAL (E<n> = error_contract[n-1], B<n> = business_rules[n-1],
    X<n>, W<n>), and every delivered test row cites them. A revision that inserts, removes or
    reorders an item silently re-labels every item after it: ONODE-29 r8 (7 Nov 2026) "restored"
    `test_layers` by id while the rules had been reordered since, so B7 (unit: the rate limiter)
    became the masking rule (acceptance), the delivered rows' Covers pointed at other rules, and
    the test designer was refused eight times. A revision may APPEND items and may change an
    item's wording in place; an id whose text no longer resembles the published one is named."""
    key = str(contract.get("ticket") or "").strip().upper()
    if not key:
        from core.agent_context import get_issue_key
        key = str(get_issue_key() or "").strip().upper()
    if not key:
        return []
    try:
        from core.tools.apollo_client import get_design_contract
        from core.test_obligations import obligations
        published = get_design_contract(key)
        if not isinstance(published, dict) or not published:
            return []
        before = {o.id: str(o.text or "") for o in obligations(published)}
        after = {o.id: str(o.text or "") for o in obligations(contract)}
    except Exception:  # noqa: BLE001
        return []
    import difflib

    def sim(a, b):
        return difflib.SequenceMatcher(None, a.lower(), b.lower()).ratio()

    # a SHIFT, not a rewording: the published text now sits under another id, or the text now
    # under this id is another published item's. An in-place rewrite that resembles nothing
    # else is the author's call (r12: B13, a note about "this revision", is reworded every time
    # and was refused five times by a plain similarity threshold).
    retired = {str(r) for r in ((contract.get("obligation_ids") or {}).get("retired") or [])} \
        if isinstance(contract.get("obligation_ids"), dict) else set()
    moved, gone = [], []
    for oid, text in before.items():
        if oid not in after:
            if oid not in retired:
                gone.append(oid)
            continue
        if sim(text, after[oid]) >= 0.5:
            continue
        elsewhere = next((o for o, t in after.items() if o != oid and o[0] == oid[0] and sim(t, text) >= 0.8), None)
        came_from = next((o for o, t in before.items() if o != oid and o[0] == oid[0] and sim(t, after[oid]) >= 0.8), None)
        if elsewhere or came_from:
            moved.append(f"{oid}: its published text is now at {elsewhere or '?'} and {oid} now carries "
                         f"{came_from or 'other text'}. Published {oid} = \"{text[:400]}\"")
    if not moved and not gone:
        return []
    out = []
    if moved:
        out.append("obligation ids are positional and the delivered tests cite them — this revision re-labels:\n    "
                   + "\n    ".join(moved[:6]) + (f"\n    +{len(moved) - 6} more" if len(moved) > 6 else "")
                   + "\n  Keep every published item at its position (reword in place if you must), APPEND new "
                   "items at the end, and retire an item by leaving its text with '(retired)' rather than deleting it.")
    if gone:
        out.append("published obligation ids missing from this revision — an item is retired in place, never removed "
                   "(the delivered rows that cite it would point at nothing):\n    "
                   + "\n    ".join(f"{oid} = \"{before[oid][:400]}\"" for oid in gone[:8]))
    return out


def _check_unit_layers_kept(contract: dict) -> list:
    """An id the published contract put in the UNIT layer stays there unless the revision says
    otherwise EXPLICITLY (`"E13": "both"` / `"acceptance"`). ONODE-29 r13 (7 Nov 2026): asked to
    add B8/B10/B13 to test_layers, the revision wrote only those three and dropped E12, E13 and
    X1–X10 — so the rate limiter (E13, not inducible on the functional stack) and ten edge cases
    silently became acceptance obligations, and the test designer was asked for rows nobody can
    run. An omission is indistinguishable from a decision; the decision has to be written."""
    key = str(contract.get("ticket") or "").strip().upper()
    if not key:
        from core.agent_context import get_issue_key
        key = str(get_issue_key() or "").strip().upper()
    if not key:
        return []
    try:
        from core.tools.apollo_client import get_design_contract
        published = get_design_contract(key)
    except Exception:  # noqa: BLE001
        return []
    if not isinstance(published, dict) or not published:
        return []
    before = published.get("test_layers") if isinstance(published.get("test_layers"), dict) else {}
    after = contract.get("test_layers") if isinstance(contract.get("test_layers"), dict) else {}
    was_unit = sorted(i for i, v in before.items() if str(v).strip().lower() == "unit")
    dropped = [i for i in was_unit if i not in after]
    if not dropped:
        return []
    return [f"published unit-layer ids missing from this revision's test_layers: {dropped} — carry them forward "
            f"({json.dumps({i: 'unit' for i in dropped})}); to move one back to QA, set it explicitly to "
            f"\"both\" or \"acceptance\" — an omission makes it an acceptance obligation nobody may be able to run"]


def _check_acceptance_kept(contract: dict) -> list:
    """A revision keeps the ACCEPTANCE layer. ONODE-29 r6 (7 Nov 2026): told that five delivered
    rows were stranded by a layer move, the revision moved all 35 obligations to `unit` and
    declared every stranded row — the stranded-rows gate was satisfied, the card lost its QA
    round entirely ("no acceptance obligations") and a regression red went unexplained.
    Refused: a revision that empties the published acceptance set, or moves more than half of
    it to the unit layer. An id QA truly cannot induce moves one at a time, with its reason."""
    key = str(contract.get("ticket") or "").strip().upper()
    if not key:
        from core.agent_context import get_issue_key
        key = str(get_issue_key() or "").strip().upper()
    if not key:
        return []
    try:
        from core.tools.apollo_client import get_design_contract
        from core.test_obligations import obligations
        published = get_design_contract(key)
        if not isinstance(published, dict) or not published:
            return []
        # an id the contract itself says QA cannot show is MOVED BY RULE (contract.acceptance_on_qa),
        # not a judgement this gate weighs — ONODE-35's revision had to move four
        from core.test_obligations import not_on_qa
        delivered = _delivered(key)
        forced = set(not_on_qa(contract, delivered))
        # an error restated UNCHANGED from a delivered card is that card's to prove (24 Dec 2026,
        # ONODE-94: 19 of 19 published acceptance ids were such errors, and the revision that
        # stamped them inherited was refused here three times)
        from core.test_obligations import inherited_errors
        forced |= set(inherited_errors(contract, delivered))
        # …judged on the PUBLISHED contract too: once a revision has moved an id to unit, the revised
        # contract no longer lists it as an acceptance id QA cannot reach, so the move it was forced
        # to make looked like a choice (24 Dec 2026, ONODE-95: 12 of 13 rules of a SCRIPT-only card
        # had to move, and the two gates refused every patch between them)
        forced |= set(not_on_qa(published, delivered))
        before = [o.id for o in obligations(published) if o.acceptance and o.id not in forced]
        after = {o.id for o in obligations(contract) if o.acceptance}
    except Exception:  # noqa: BLE001
        return []
    if not before:
        return []
    moved = [i for i in before if i not in after]
    if not moved:
        return []
    if not after:
        return [f"this revision leaves NO acceptance obligation — the published contract had {len(before)} "
                f"({', '.join(before[:12])}{'…' if len(before) > 12 else ''}). A card does not lose its QA round in a "
                f"revision: keep the published layers and move an id to `unit` only when QA cannot induce it "
                f"(fault-only, environment-only), one at a time."]
    if len(moved) * 2 > len(before):
        return [f"this revision moves {len(moved)} of the {len(before)} published acceptance obligations to the "
                f"unit layer ({', '.join(moved[:12])}{'…' if len(moved) > 12 else ''}) — more than half. Keep the "
                f"published layers; move an id only when QA cannot induce it, one at a time, with its reason."]
    return []


def _short(value) -> str:
    try:
        s = json.dumps(value, ensure_ascii=False)
    except (TypeError, ValueError):
        s = str(value)
    return s if len(s) <= 90 else s[:87] + "…"


def _check_endpoint_compat(contract: dict) -> list:
    """A contract that reuses a delivered endpoint may not silently redefine it.
    Implementation is shared with Themis's design review — see core.contract_compat."""
    from core.contract_compat import check_endpoint_compat
    return check_endpoint_compat(contract, _delivered(contract.get("ticket") or ""))


def _check_schema(contract: dict) -> list:
    """Validate every setup/teardown statement against the project's live schema.
    Implementation is shared with Athena's row check — see core.schema_gate."""
    from core.schema_gate import (load_live_schema, load_fk_map, check_sql,
                                  check_fk_completeness, dryrun_sql,
                                  validate_schema_changes, augment_schema)
    schema = load_live_schema(contract.get("ticket") or "")
    if schema is None:
        return []
    errors = []
    # migration ritual: declared schema_changes must be additive+idempotent; once valid, the
    # static checks below treat the new columns as existing (Hermes applies them at deploy)
    schema_changes = contract.get("schema_changes") or []
    errors += validate_schema_changes(schema_changes, contract.get("breaking_changes"))
    if not errors and schema_changes:
        schema = augment_schema(schema, schema_changes)
    for section in ("setup", "teardown"):
        errors += check_sql(contract.get(section) or [], section, schema)
    # the whole setup list is one batch: children may not reference parents it never seeds
    errors += check_fk_completeness(contract.get("setup") or [], "setup",
                                    load_fk_map(contract.get("ticket") or ""))
    # definitive: only when the static checks pass, EXECUTE teardown+setup in a rolled-back
    # transaction — catches semantically-dead SQL no parser can (PLRS-20 RETURNING-alias).
    # schema_changes run FIRST inside the same rolled-back txn, so setup referencing a
    # ritual-created column validates before the migration has landed.
    if not errors:
        errors += dryrun_sql(contract.get("ticket") or "",
                             contract.get("teardown") or [], contract.get("setup") or [],
                             pre=schema_changes)

    # PATH PARAM ⇒ setup REQUIRED: an endpoint like GET /sessions/{id}/overstay reads an EXISTING
    # row — with an empty `setup` the deploy smoke resolves {id}->1 against an empty QA db and the
    # happy path 404s unconditionally (PLRS-18 shipped setup: []). Machine-check what the skill
    # already mandates.
    if not contract.get("setup"):
        param_paths = [ep.get("path", "") for ep in contract.get("endpoints", [])
                       if "{" in ep.get("path", "")]
        if param_paths:
            errors.append(
                f"setup: EMPTY, but endpoint(s) {param_paths} take a path parameter — the smoke "
                f"test resolves it to id 1 against an empty QA database and the happy path can "
                f"only 404. Add `setup` SQL that seeds the referenced row AND its FK parents "
                f"(parents first), and a matching TRUNCATE ... CASCADE `teardown`.")
    return errors


# JSON ไม่มี union type — `{...} | null` ทำให้ literal_eval โยน "<ast.BinOp object at 0x...>" ซึ่ง
# บอกอะไรไม่ได้เลย โมเดลเลยแก้ไม่ถูกและวนจนตัน (PLRS-22 วน 11 รอบด้วย error เดียวกันเป๊ะ)
_TYPE_UNION_RE = re.compile(r"[}\]\"']\s*\|\s*(?:null|none|\{|\[|\")", re.IGNORECASE)


def _parse_error_hint(raw: str, err: Exception) -> str:
    """Turn an opaque parser exception into the one sentence that names the actual mistake.

    A parse error the model cannot act on is worse than no error — it re-emits the same block
    until max_steps. Every hint here must say WHAT to write instead, not just what is wrong.
    """
    text = raw if isinstance(raw, str) else ""
    hints = []
    if _TYPE_UNION_RE.search(text) or "BinOp" in str(err):
        hints.append(
            "💡 JSON has no `|` operator — a union type like `{\"id\": \"int\"} | null` is not a "
            "JSON value, it is Python syntax, which is why the parser reports a BinOp. Describe a "
            "nullable shape as a STRING instead: "
            "\"session\": \"object {id, lot_id, spot_id, driver, start, end, checkin_at} — null "
            "when there is no active session\".")
    if re.search(r"[\"']\s*\+\s*[\"'\w(]|\.repeat\s*\(|\.join\s*\(|\*\s*\d+\s*[,}\]]", text):
        hints.append(
            "💡 JSON has no expressions — `\"/passes/\" + \"1\".repeat(200)` (or `\"x\" * 200`) is "
            "code, not a value. A long value is described by its LENGTH as an input field of its own "
            "(`\"id_length\": 200`, `\"id_char\": \"1\"`) next to the templated path "
            "(`\"path\": \"/passes/{id}\"`); never build or type the value itself.")
    if re.search(r"^\s*(//|#)", text, re.MULTILINE):
        hints.append("💡 JSON has no comments — delete every `//` and `#` line from the block.")
    if re.search(r",\s*[}\]]", text):
        hints.append("💡 A trailing comma before `}` or `]` is not valid JSON — remove it.")
    return ("\n" + "\n".join(hints)) if hints else ""


def _schema_vocabulary(contract: dict) -> set:
    """Closed column vocabularies (CHECK … IN) of the card's project's delivered schema — a fake-
    oracle exemption (core/migrations.check_vocabulary). Empty on any failure: never looser."""
    key = str((contract or {}).get("ticket") or "").strip().upper()
    if not key:
        return set()
    try:
        from core import migrations as mg
        return mg.check_vocabulary(key)
    except Exception as e:  # noqa: BLE001
        logger.warning(f"schema vocabulary for {key} unreadable: {e}")
        return set()


def _guarded(check, *args):
    """Run one gate; a crash inside it must not hide the gates that already reported.

    A structurally broken contract can make a later gate raise (rules_code absent,
    worked_examples not a list). Before all gates ran together that was harmless — the
    structural gate had already returned. Now it would lose the whole report.
    """
    try:
        return check(*args)
    except Exception as e:                       # noqa: BLE001 — any gate crash is just "skipped"
        logger.warning(f"gate {getattr(check, '__name__', check)} crashed: {e}")
        return None


def _oracle_hints(contract: dict) -> str:
    """The two dead ends that repeat (PLRS-20 warned_at / PLRS-21 user_id,orders)."""
    hints = []
    wx = contract.get("worked_examples", []) if isinstance(contract, dict) else []
    try:
        txt = json.dumps(wx)
    except (TypeError, ValueError):
        txt = ""
    if any(isinstance(w, dict) and not w.get("input") for w in wx):
        hints.append(
            "💡 If the outcome depends on DB STATE (a row exists? a flag set? minutes since "
            "start?), the state must appear as EXPLICIT keys in EVERY example's input (e.g. "
            "{\"status\": \"CONFIRMED\", \"checked_in\": false, \"start_to_now_min\": 16}) — "
            "an empty {} input can never derive a non-empty answer.")
    if any(tok in txt for tok in ('"user_id"', '"orders"', '"order_id"', '"users"')):
        hints.append(
            "🚫 `users`/`orders`/`user_id` are the PAYMENT project's entities — they do not "
            "exist in THIS project. Every noun in your examples must come from THIS ticket "
            "and THIS project's schema.")
    return ("\n" + "\n".join(hints)) if hints else ""


def _check_schema_versioned(contract: dict) -> list:
    """contract.schema_versioned — only in a project that declares `migrations`: every schema
    change carries its undo, and a change main already carries is not rewritten (core/migrations)."""
    from core import migrations as mg
    key = str(contract.get("ticket") or "").strip().upper()
    if not key:
        return []
    cfg = mg.declared(key)
    if not cfg:
        return []
    try:
        ws = settings.workspace_for("Prometheus", key)
    except Exception:  # noqa: BLE001
        ws = ""
    return mg.contract_problems(key, contract, cfg, ws if os.path.isdir(os.path.join(ws, ".git")) else "")


def _check_unit_tests_declared(contract: dict) -> list:
    """contract.unit_tests_on_main — a delivered test the card declares it rewrites
    (`modifies.unit_tests`) is a test file that is on origin/main of the project repo."""
    from core import contract_gap as cg
    if not cg.unit_tests_declared(contract):
        return []
    key = str(contract.get("ticket") or "").strip().upper()
    try:
        ws = settings.workspace_for("Prometheus", key)
    except Exception:  # noqa: BLE001
        ws = ""
    try:
        from core.toolchain import active
        tc = active(workspace=ws, agent="Hephaestus")
    except Exception:  # noqa: BLE001
        tc = None
    return cg.declared_problems(contract, cg.main_reader(ws),
                                (lambda p: tc.classify(p) == "test") if tc else None)


def _check_fk_vs_deletes(contract: dict) -> list:
    """contract.fk_vs_parent_deletes — a foreign key this contract adds meets every DELETE of the
    parent table in the project's source on origin/main (core/fk_deletes)."""
    from core import fk_deletes as fk
    if not fk.new_foreign_keys(contract.get("schema_changes")):
        return []
    key = str(contract.get("ticket") or "").strip().upper()
    try:
        ws = settings.workspace_for("Prometheus", key)
    except Exception:  # noqa: BLE001
        ws = ""
    return fk.problems(contract, lambda t: fk.parent_deletes(ws, t))


def _check_fix_covers_replay(contract: dict) -> list:
    """contract.fix_covers_replay — a FIX card's contract names, in an obligation, what the
    finding's evidence requests send (core/security_probe.fix_coverage_problems)."""
    from core import security_probe as sp
    key = str(contract.get("ticket") or "").strip().upper()
    out = []
    for f in (sp.open_fix_findings(key) if key else []):
        out += sp.fix_coverage_problems(f, contract)
    return out


def _check_answers_developer_gap(contract: dict) -> list:
    """revision.answers_developer_gap — a revision requested by the developer's contract gap
    declares the delivered tests the gap names, or changes the obligations it names."""
    from core import contract_gap as cg
    key = str(contract.get("ticket") or "").strip().upper()
    waiting = cg.pending(key) if key else []
    if not waiting:
        return []
    from core.test_obligations import obligations
    return cg.unanswered(waiting, contract, {o.id: o.text for o in obligations(contract)})


def _policy_gate(gid: str, fn, contract, advisory: list) -> list:
    """Run one registered gate under the project's policy (core/policy): [] when the role does not
    declare it or the project turned it off; its findings as a NOTE (into `advisory`) when the
    project made it advisory; its findings as refusals otherwise. A team relaxes a gate in its own
    repo (`.olympus/project.json` "policy") — never by editing Olympus."""
    try:
        from core.roles import load_role
        if gid not in load_role("Prometheus").guardrails:
            return []
    except Exception:  # noqa: BLE001
        pass
    from core.policy import mode_for
    mode = mode_for(gid, str(contract.get("ticket") or "") if isinstance(contract, dict) else None)
    if mode == "off":
        return []
    found = _guarded(fn, contract)
    if found:
        from core.guard_fires import fired   # OLY-52
        fired(gid, "advisory" if mode == "advisory" else "block",
              key=str(contract.get("ticket") or "") if isinstance(contract, dict) else None)
    if found and mode == "advisory":
        advisory.extend(f"[{gid}] {f}" for f in found)
        return []
    return found


def save_design_contract(filename: str, content) -> str:
    """Validate the design contract JSON and persist it (JSON + rendered Markdown)."""
    contract, parse_error = _parse_contract_arg(content)
    if parse_error is not None:
        return (f"❌ Contract Validation Failed (1 error(s)). Fix and call save_design_contract "
                f"again:\n  - could not parse the JSON block: {parse_error}"
                f"{_parse_error_hint(content, parse_error)}")
    # IDS BELONG TO THE CODE. Every obligation gets the id that belongs to its text — carried from
    # the published version, new for a new item, retired for one that is gone — BEFORE any gate
    # reads the contract (core/test_obligations.assign_ids, 7 Nov 2026).
    id_report = {}
    if isinstance(contract, dict):
        try:
            from core.tools.apollo_client import get_design_contract as _gdc_ids
            _pub = _gdc_ids(str(contract.get("ticket") or filename.rsplit(".", 1)[0]).strip().upper())
        except Exception:  # noqa: BLE001 — a first version, or the KB unreachable: positional ids
            _pub = None
        from core.test_obligations import assign_ids, carry_layers
        contract, id_report = assign_ids(contract, _pub if isinstance(_pub, dict) else None)
        # an item replaced in place (new text → new id) keeps the layer of the one it replaces
        contract, _layer_notes = carry_layers(contract, _pub if isinstance(_pub, dict) else None)
        if _layer_notes:
            id_report = dict(id_report or {}, layers=_layer_notes)
        # an error restated UNCHANGED from a delivered card is that card's to prove (24 Dec 2026,
        # the user's choice A after ONODE-94) — derived here by the code, never taken from the text
        try:
            from core.test_obligations import inherited_errors
            _inh = inherited_errors(contract, _delivered(str(contract.get("ticket") or "")))
        except Exception as e:  # noqa: BLE001 — main unreadable: nothing inherited (strict)
            logger.warning(f"inherited errors not derived: {e}")
            _inh = {}
        contract = dict(contract)
        if _inh:
            contract["inherited"] = _inh
            id_report = dict(id_report or {}, inherited=_inh)
        else:
            contract.pop("inherited", None)

    # ── ALL FOUR GATES RUN, THEN REPORT ONCE ──────────────────────────────────────────────────
    # These used to early-return one at a time, so a contract with a structural slip AND a bad
    # oracle AND wrong SQL cost FOUR full LLM round trips to discover — the model fixed one thing,
    # resubmitted, and met the next gate for the first time. PLRS-22 burned its whole step budget
    # that way without ever seeing the complete picture. Now every gate runs and the model gets
    # one list. Later gates are guarded: a structural failure can make them raise (no rules_code,
    # worked_examples not a list), and a crash there must not swallow the findings we already have.
    sections = []
    advisory = []      # findings of gates the project set to advisory (core/policy)

    structural = _validate_contract(contract)
    if structural:
        sections.append(("Contract structure", structural, None))

    oracle_errors = _guarded(_check_worked_examples, contract)
    if oracle_errors:
        sections.append((
            "Worked examples vs rules_code", oracle_errors,
            "Your worked_examples (the oracle) disagree with your own rules_code — fix the "
            "examples or the rule so every example matches." + _oracle_hints(contract)))

    fake = _guarded(lookup_table_oracle, contract, _schema_vocabulary(contract))
    if fake:
        # THE LINES IT RESTS ON (16 Nov 2026). The record of what rounds cost (python -m
        # core.worked --costly ONODE) put this refusal second: 49 tries, two rounds got past it,
        # five never did. ONODE-29's round re-wrote its validation twelve times — the refusal named
        # values ('12', 'car') and never the line, so nothing said which code to change. Half of
        # those refusals were the detector's own mistake (an allow-list read as a key; fixed in
        # core/rules_sandbox); the other half is this text.
        def _quoted(lines):
            return "".join(f"\n      {ln}" for ln in (lines or []))
        sections.append((
            "Fake oracle",
            [f"`rules_code` branches on the example input value(s): {fake['keys']}"
             + _quoted(fake.get("key_lines")),
             f"…and returns answers spelled out verbatim in the source: {fake['answers']}"
             + _quoted(fake.get("answer_lines"))],
            "It LOOKS UP the answer instead of COMPUTING it, so it agrees with your examples by "
            "construction and the executable gate proves nothing. Rewrite `expected(payload)` so "
            "it DERIVES the answer:\n"
            "  • put the DB state the rule reads into every example's `input` as explicit keys "
            "(e.g. {\"plate\": \"KK1234\", \"session_status\": \"ACTIVE\", \"lot_id\": 7}) — do "
            "NOT embed a mock table of rows inside the function;\n"
            "  • return values COMPUTED or ECHOED from that input — never a DB-assigned id and "
            "never a wall-clock timestamp (rule C);\n"
            "  • an answer that is a LABEL you made up to name the case (\"outcome\": \"new\") is "
            "not what the endpoint returns: return the endpoint's own status and body fields, "
            "computed from the input. A constant the response spec itself fixes (a currency, a "
            "status word) stops counting once the endpoint's `success` quotes it.\n"
            "The lines quoted above are the whole evidence — change THOSE lines. Checking which "
            "values are allowed (`if vehicle not in (\"car\", \"motorcycle\"): return None`) and "
            "bounds (`months > 12`) are validation; they are not what this refusal is about, and "
            "rewriting them changes nothing." + _default_hint(fake)))

    schema_errors = _guarded(_check_schema, contract)
    if schema_errors:
        sections.append((
            "Schema (setup/teardown SQL)", schema_errors,
            "Rewrite the SQL against the REAL schema listed above."))

    drop_errors = _policy_gate("revision.keeps_keys", _check_revision_drops, contract, advisory)
    if drop_errors:
        sections.append((
            "Revision drops keys of the published contract", drop_errors,
            "A revision keeps EVERY top-level key of the published contract: copy `test_layers`, "
            "`modifies`, `ui`, `performance`, `schema_changes`, … forward verbatim unless this revision "
            "changes them on purpose — then keep the key and change its value. To retire one, set it "
            "to its empty value explicitly; never leave it out."))

    rule_errors = _policy_gate("contract.rules_are_behaviours", _check_rules_are_behaviours, contract, advisory)
    if rule_errors:
        sections.append((
            "Business rules that are not behaviours", rule_errors,
            "Every business rule becomes a test obligation. A statement nobody can test goes where it belongs; "
            "in a revision, retire it with revise_design_contract and add it to that key with `set`."))

    stable_errors = _policy_gate("revision.ids_stable", _check_ids_stable, contract, advisory)
    if stable_errors:
        sections.append((
            "Revision re-labels obligations", stable_errors,
            "E<n>/B<n>/X<n>/W<n> are positions. A revision appends; it never inserts, removes or reorders."))

    note_errors = _policy_gate("revision.notes_follow_rules", _check_notes_follow_rules, contract, advisory)
    if note_errors:
        sections.append((
            "Notes that speak for a rule this revision changes", note_errors,
            "Agents downstream read `notes` as the designer's word. A note written for the old rule now tells "
            "them the opposite of the contract — set `notes` again in this revision with the note rewritten or gone."))

    unit_errors = _policy_gate("revision.unit_layers_kept", _check_unit_layers_kept, contract, advisory)
    if unit_errors:
        sections.append((
            "Revision drops unit-layer ids", unit_errors,
            "test_layers is carried forward entry by entry; a change of layer is written, never implied."))

    kept_errors = _policy_gate("revision.acceptance_kept", _check_acceptance_kept, contract, advisory)
    from core.test_obligations import acceptance_not_on_qa
    on_qa_errors = _policy_gate("contract.acceptance_on_qa",
                                lambda c: acceptance_not_on_qa(c, _delivered(str(c.get("ticket") or ""))),
                                contract, advisory)
    if kept_errors:
        sections.append((
            "Revision removes the acceptance layer", kept_errors,
            "The test layers are a contract with QA: a revision keeps them. Fix the stranded rows by "
            "declaring them in `modifies.cases`, never by moving everything to `unit`."))
    from core.test_obligations import qa_env_gaps
    qa_env_errors = _policy_gate("contract.qa_env_declared", qa_env_gaps, contract, advisory)
    if qa_env_errors:
        sections.append((
            "Configuration the QA stack must run with", qa_env_errors,
            "A variable the service fails closed without is SET on the functional QA stack; its "
            "not-set behaviour is a unit test's (test_layers `unit`)."))
    from core.declared_constraints import problems as _fk_problems
    fk_errors = _policy_gate("contract.declared_keys_created", _fk_problems, contract, advisory)
    if fk_errors:
        sections.append((
            "A foreign key the rules declare that no statement creates", fk_errors,
            "The rules say the schema HAS this key; schema_changes (or the delivered changelog) must create "
            "it, with its undo in schema_rollback. ONODE-74 and ONODE-95 both declared one and shipped only "
            "the DROP of the old key."))
    from core.qa_isolation import problems as _iso_problems
    iso_errors = _policy_gate("contract.qa_isolation_set", _iso_problems, contract, advisory)
    if iso_errors:
        sections.append((
            "A QA-isolation claim the QA compose does not make true", iso_errors,
            "shared_state[].qa_isolation and qa_env name the variables the functional QA stack sets; each "
            "must be one the project's QA compose (origin/main) really sets, spelled as it is there. "
            "ONODE-106 wrote 'a high RATE_LIMIT value': no such variable, the merged deploy halted. Name "
            "the existing variable — a new one is an infra change a person makes in the compose first."))
    from core.blocked_by import problems as _blocked_problems
    blocked_errors = _policy_gate("contract.blocked_by_evidence", _blocked_problems, contract, advisory)
    if blocked_errors:
        sections.append((
            "What the card waits on must be shown, and must open", blocked_errors,
            "`blocked_by` says the card waits on something: each entry needs a `reason` and `evidence` that "
            "OPENS — a file:lines in the project repo, a card key, a commit or a URL. Point at where the "
            "blocker is written; a pointer that does not open is treated as made up. Not blocked? Drop the key."))
    if on_qa_errors:
        sections.append((
            "Acceptance obligations the QA stack cannot show", on_qa_errors,
            "Your own shared_state.qa_isolation keeps this behaviour off the functional QA stack, so "
            "an acceptance row for it can never pass there. Put each id in test_layers as `unit` "
            "(and, on a revision, declare the delivered rows that only covered it in modifies.cases)."))

    changed_errors = _policy_gate("revision.declares_changed_rows", _check_changed_vs_delivered, contract, advisory)
    if changed_errors:
        sections.append((
            "Revision changes obligations delivered tests cite", changed_errors,
            "A changed rule is a changed test: declare the rows that cite it in `modifies.cases`."))

    stranded_errors = _policy_gate("revision.declares_stranded_rows", _check_layers_vs_delivered, contract, advisory)
    if stranded_errors:
        sections.append((
            "Revision strands delivered test rows", stranded_errors,
            "A test layer you move to `unit` (or an id you remove) takes the acceptance rows that cite it "
            "with it: name those rows in `modifies.cases` in this same revision."))

    from core.oracle_agreement import disagreements as _oracle_disagreements
    oracle_errors = _policy_gate("contract.delivered_oracles_agree",
                                 lambda c: _oracle_disagreements(c, _delivered(str(c.get("ticket") or ""))),
                                 contract, advisory)
    if oracle_errors:
        sections.append((
            "Worked examples the delivered cards compute differently", oracle_errors,
            "A rule another card already owns (a price, a discount) is that card's: copy what its oracle "
            "computes — get_design_contract(<card>) — into your examples and rules_code. If this card "
            "CHANGES that rule on purpose, declare the card's affected rows in `modifies.cards`."))

    version_errors = _policy_gate("contract.schema_versioned", _check_schema_versioned, contract, advisory)
    if version_errors:
        sections.append((
            "Schema changes this project could not version", version_errors,
            "This project keeps its database schema as versioned changes (one file per card, each change "
            "with the statement that undoes it). `schema_rollback[i]` undoes `schema_changes[i]`."))

    fk_errors = _policy_gate("contract.fk_vs_parent_deletes", _check_fk_vs_deletes, contract, advisory)
    if fk_errors:
        sections.append((
            "A foreign key this card adds blocks a delete the project already does", fk_errors,
            "A new foreign key makes every existing DELETE of its parent table fail once a child row exists. "
            "Decide what happens to the child row at each such place, and write it down."))

    unit_test_errors = _policy_gate("contract.unit_tests_on_main", _check_unit_tests_declared, contract, advisory)
    if unit_test_errors:
        sections.append((
            "Delivered tests this card declares it rewrites", unit_test_errors,
            "`modifies.unit_tests` names test files of the project repo that are ALREADY on origin/main and "
            "whose expectations this card changes: {\"<path>\": \"<what it asserts after this card>\"}."))

    fix_errors = _policy_gate("contract.fix_covers_replay", _check_fix_covers_replay, contract, advisory)
    if fix_errors:
        sections.append((
            "This fix card does not address its finding", fix_errors,
            "A security fix card is done when the finding's replay stops showing the hole. The replay sends "
            "specific requests; a contract that never mentions what they send fixes something else."))

    gap_errors = _policy_gate("revision.answers_developer_gap", _check_answers_developer_gap, contract, advisory)
    if gap_errors:
        sections.append((
            "The developer's contract gap is still open", gap_errors,
            "The developer ended his round because an obligation asks for the opposite of what delivered "
            "tests assert. This revision exists to resolve exactly that."))

    header_errors = _policy_gate("contract.delivered_rows_affected", _check_rows_a_header_breaks, contract, advisory)
    if header_errors:
        sections.append((
            "Delivered tests this card breaks", header_errors,
            "A requirement this card adds to an endpoint that already ships reaches every delivered "
            "test of it. The card that changes the behaviour amends those tests in its own round."))

    compat_errors = _guarded(_check_endpoint_compat, contract)
    if compat_errors:
        sections.append((
            "Backward compatibility (endpoint already ships)", compat_errors,
            "You are EXTENDING an endpoint, not designing a new one. Open the earlier contract "
            "with get_design_contract(<that ticket>) and copy its `success.body` and its error "
            "`detail` strings VERBATIM, then add what this ticket asks for alongside them. Renaming "
            "a field or rewording a message breaks every delivered test that asserts it."))

    if sections:
        total = sum(len(items) for _, items, _ in sections)
        parts = [f"❌ Contract REJECTED — {total} problem(s) across {len(sections)} check(s). "
                 f"The contract was NOT saved. Fix EVERY section below in ONE rewrite, then call "
                 f"save_design_contract again."]
        for title, items, advice in sections:
            parts.append(f"\n── {title} ──")
            parts.extend(f"  - {i}" for i in items)
            if advice:
                parts.append(advice)
        return "\n".join(parts)

    if not filename.endswith(".json"):
        filename = filename.rsplit(".", 1)[0] + ".json"

    # BLAST RADIUS — for a contract, "delivered" means PUBLISHED to the KB, not "a file exists on
    # disk": a retry of the same card legitimately rewrites its own unpublished draft. Comparing
    # against the published version is what makes the report meaningful rather than noisy.
    # Never blocking — an amended contract is a normal thing; an amendment nobody noticed is not.
    diff_line = ""
    try:
        from core.artifact_diff import diff_by_key, format_diff
        from core.tools.apollo_client import get_design_contract
        published = get_design_contract(contract.get("ticket") or filename[:-5])
        diff_line = format_diff("Change vs the PUBLISHED contract",
                                diff_by_key(published or {}, contract),
                                baseline_existed=bool(published))
    except Exception as de:  # noqa: BLE001 — reporting must never fail a valid save
        logger.warning(f"contract diff report unavailable: {de}")

    try:
        json_path, md_path = _persist_contract(contract, filename)
    except Exception as e:  # noqa: BLE001 — a clone/checkout failure is a config problem, not a contract one
        return (f"❌ The contract is valid but could not be placed in the project's repo: {e}\n"
                f"   This is an environment problem (repo URL, token, network), not something to "
                f"fix in the contract. Do not retry blindly — report it.")

    adv_line = ("   ℹ️ advisory (project policy) — not blocking:\n" + "\n".join(f"     - {a}" for a in advisory[:10]) + "\n") \
        if advisory else ""
    ids_line = adv_line
    if id_report:
        ids_line = adv_line + (f"   obligation ids: {id_report.get('carried', 0)} carried from the published version"
                    + (f", new {id_report['new']}" if id_report.get("new") else "")
                    + (f", retired {id_report['retired']}" if id_report.get("retired") else "") + "\n"
                    + (f"   layers kept: {'; '.join(id_report['layers'])} (set test_layers to change one)\n"
                       if id_report.get("layers") else ""))
    return (f"✅ Design Contract saved: {json_path} (branch {_current_branch()})\n"
            f"   ({len(contract.get('error_contract', []))} error cases, "
            f"{len(contract.get('worked_examples', []))} worked examples, "
            f"{len(contract.get('edge_cases', []))} edge cases)\n" + ids_line
            + (diff_line + "\n" if diff_line else "")
            + f"   Rendered: {md_path}\n"
            f"   Next: publish_design_contract — commits + pushes it on this branch, then KB + "
            f"Jira sub-ticket; Hephaestus resumes this very branch, Athena reads the KB.")


_REVISION_KEYS = ("ticket", "set", "append", "replace", "retire")


def _apply_revision(published: dict, changes: dict):
    """The published contract + a patch → (merged contract, errors).

    `set`     {top-level key: value}; `test_layers` is merged ENTRY BY ENTRY (a layer moves by
              being written, an omission changes nothing); every other key is replaced whole.
    `append`  {list field: [items]} — new rules / errors / edge cases / worked examples, at the end.
    `replace` {obligation id: item} — reword or reshape one item in place.
    `retire`  [obligation ids] — remove those items (their ids are recorded as retired).
    A revision is a patch because re-emitting 20 KB of JSON from a compacted memory is how
    ONODE-29's revisions dropped keys, dropped layers and re-ordered the rules (7 Nov 2026)."""
    from core.test_obligations import _KINDS, obligations
    if not isinstance(published, dict) or not published:
        return None, ["no PUBLISHED contract to revise — a first version uses save_design_contract"]
    if not isinstance(changes, dict):
        return None, ["changes must be an object with any of: set, append, replace, retire"]
    unknown = sorted(k for k in changes if k not in _REVISION_KEYS)
    if unknown:
        return None, [f"unknown change key(s) {unknown} — use set / append / replace / retire"]
    merged = json.loads(json.dumps(published, ensure_ascii=False))
    errors = []
    fields = {k: f for k, f, _ in _KINDS}
    where = {}
    for kind, field, _ in _KINDS:
        for i, o in enumerate([o for o in obligations(published) if o.kind == kind]):
            where[o.id] = (field, i)
    for oid in (changes.get("retire") or []):
        if str(oid) not in where:
            errors.append(f"retire: {oid} is not an obligation of the published contract")
    for oid, item in (changes.get("replace") or {}).items():
        if str(oid) not in where:
            errors.append(f"replace: {oid} is not an obligation of the published contract")
    for field, items in (changes.get("append") or {}).items():
        # any LIST key may be appended to (notes, out_of_scope, files_to_touch, …) — ONODE-32 r3: append
        # to `notes` was refused, the model used `set` instead, replaced the list whole and lost the
        # literals it had added the turn before, ten times
        if not isinstance(items, list):
            errors.append(f"append: {field} needs a list")
        elif field not in fields.values() and published.get(field) is not None and not isinstance(published.get(field), list):
            errors.append(f"append: {field!r} is not a list in the published contract — use set")
    sets = changes.get("set") or {}
    if not isinstance(sets, dict):
        errors.append("set must be an object of top-level keys")
        sets = {}
    for k in sets:
        if k in fields.values() or k == "obligation_ids":
            errors.append(f"set: {k} is an obligation list — change it with append / replace / retire, never whole")
    if errors:
        return None, errors
    def _shaped(field, item):
        # an item sent as a JSON-ENCODED string where the field holds objects (ONODE-23, 9 Nov 2026:
        # every worked example came as "{\"input\": …}" and the structure gate refused them three
        # times) is that object — decoded, never guessed: a string that does not decode stays as sent
        if isinstance(item, str) and any(isinstance(x, dict) for x in published.get(field) or []):
            try:
                obj = json.loads(item)
            except ValueError:
                return item
            return obj if isinstance(obj, dict) else item
        return item
    for oid, item in (changes.get("replace") or {}).items():
        field, i = where[str(oid)]
        merged[field][i] = _shaped(field, item)
    retire = {str(o) for o in (changes.get("retire") or [])}
    for kind, field, _ in _KINDS:
        drop = sorted((i for o, (f, i) in where.items() if f == field and o in retire), reverse=True)
        for i in drop:
            del merged[field][i]
    for field, items in (changes.get("append") or {}).items():
        merged.setdefault(field, [])
        merged[field] = list(merged[field]) + [_shaped(field, x) for x in items]
    for k, v in sets.items():
        if k == "test_layers" and isinstance(v, dict) and isinstance(merged.get("test_layers"), dict):
            merged["test_layers"] = {**merged["test_layers"], **{str(a): b for a, b in v.items()}}
        elif k == "modifies" and isinstance(v, dict) and isinstance(merged.get("modifies"), dict):
            # `modifies.cards` merges CARD BY CARD — a card already declared stays declared unless
            # the patch names it with an empty list. ONODE-32 r6 (7 Nov 2026): the published contract
            # declared ONODE-8 TC-014; a run found ONODE-10/12 red too, the revision `set` modifies to
            # those two, ONODE-8 fell out, and the next run was red on ONODE-8 — one revision wasted.
            # `cases` (the card's own delivered rows) is replaced whole, as before.
            mod = dict(merged["modifies"])
            for mk, mv in v.items():
                if mk == "cards" and isinstance(mv, dict) and isinstance(mod.get("cards"), dict):
                    cards = dict(mod["cards"])
                    for ck, cv in mv.items():
                        if cv:
                            cards[str(ck)] = cv
                        else:
                            cards.pop(str(ck), None)
                    mod["cards"] = cards
                elif mk == "unit_tests" and isinstance(mv, dict) and isinstance(mod.get("unit_tests"), dict):
                    # path by path, like cards: a declared test stays; "" removes it
                    tests = dict(mod["unit_tests"])
                    for tk, tv in mv.items():
                        if str(tv or "").strip():
                            tests[str(tk)] = tv
                        else:
                            tests.pop(str(tk), None)
                    mod["unit_tests"] = tests
                else:
                    mod[mk] = mv
            merged["modifies"] = mod
        else:
            merged[k] = v
    merged["ticket"] = str(changes.get("ticket") or published.get("ticket") or "").strip().upper() or merged.get("ticket")
    return merged, []


def revise_design_contract(changes) -> str:
    """REVISE the published contract with a patch — set / append / replace / retire — and save
    the result through the same gates as save_design_contract. Send only what changes."""
    if isinstance(changes, str):
        changes, err = _parse_contract_arg(changes)
        if err is not None:
            return f"❌ revise_design_contract: the changes JSON could not be parsed: {err}"
    key = str((changes or {}).get("ticket") or "").strip().upper()
    if not key:
        from core.agent_context import get_issue_key
        key = str(get_issue_key() or "").strip().upper()
    if not key:
        return "❌ revise_design_contract: no ticket — pass \"ticket\": \"<KEY>\" in the changes"
    try:
        from core.tools.apollo_client import get_design_contract as _gdc_rev
        published = _gdc_rev(key)
    except Exception as e:  # noqa: BLE001
        return f"❌ revise_design_contract: the published contract could not be read: {e}"
    merged, errors = _apply_revision(published if isinstance(published, dict) else None, changes)
    if errors:
        return "❌ revise_design_contract refused:\n" + "\n".join(f"  - {e}" for e in errors)
    touched = {k: (len(v) if isinstance(v, (list, dict)) else 1) for k, v in (changes or {}).items() if k != "ticket"}
    out = save_design_contract(f"{key}.json", merged)
    if out.startswith("✅"):
        return f"🩹 patch applied to the published {key} ({touched}) → " + out
    # A refused patch applies NOTHING. ONODE-69 r4: the first patch declared three test files and
    # re-worded a rule; a structure check refused it; the second patch carried only the fix for
    # that check, passed, and was published without the declaration the revision existed for.
    return ("🩹 NOTHING of this patch was applied — the published contract is unchanged. Send the WHOLE patch "
            "again with revise_design_contract: every set / append / replace / retire you intended "
            f"({', '.join(touched) or 'none named'}), with the problem below fixed. A patch that carries only "
            "the fix loses everything else you sent.\n"
            + out.replace("then call save_design_contract again", "then call revise_design_contract again"))


def _persist_contract(contract: dict, filename: str) -> tuple:
    """Write <KEY>.json + <KEY>.md into the writer's clone on the card's branch; (json, md).

    Separate from the validators so the placement can be exercised against a simulated origin
    without the LLM-grade gates (evals/test_contract_in_repo.py)."""
    key = str(contract.get("ticket") or "").strip() or (
        filename[:-5] if filename.endswith(".json") else filename)
    _ensure_design_workspace(key)
    os.makedirs(contract_dir(), exist_ok=True)
    json_path = os.path.join(contract_dir(), filename)
    md_path = json_path[:-5] + ".md"
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(contract, f, indent=2, ensure_ascii=False)
    with open(md_path, "w", encoding="utf-8") as f:
        f.write(_render_markdown(contract))
    return json_path, md_path


def _endpoint_index() -> dict:
    """{"GET /lots/{}": "PLRS-8", …} — every delivered endpoint and the card that defines it.

    Several cards can touch one endpoint — POST /bookings was created by PLRS-5, extended by
    PLRS-55, then re-frozen by PLRS-12 — and the caller wants the CURRENT surface, so the most
    recently DESIGNED contract wins. Ticket number is not that order: PLRS-12 is a backlog card
    designed after PLRS-55 despite the lower number, and filename sort is pure string luck. The
    commit date of the file on the project's origin/main is the signal that tracks when the
    design actually landed (file mtime did that job while contracts lived in a loose folder).

    Returns {signature: [ticket, …]} with the freshest first, so a caller can name the others
    instead of silently hiding them.
    """
    from core.contract_compat import endpoint_keys
    index = {}
    from core.agent_context import get_issue_key
    for ticket, contract, _committed_at in delivered_contracts(get_issue_key() or ""):
        # delivered_contracts is newest-first by commit date
        for method, path in endpoint_keys(contract):
            index.setdefault(f"{method} {path}", []).append(ticket)
    return index


def get_design_contract(issue_key: str) -> str:
    """Read the DELIVERED surface of an earlier card — the only ground truth for what already ships.

    Accepts EITHER a ticket key ("PLRS-5") OR an endpoint path ("/sessions/checkin",
    "POST /bookings"). The path form exists because the ticket key is usually the thing you do not
    know: PLRS-48 needed the check-in and check-out contracts, could only look cards up by number,
    and burned its entire step budget guessing — PLRS-20, 21, 22, 24, 25, 45, 46, 47 — never
    reaching PLRS-14/15, the two it actually wanted.

    Returns the compatibility-relevant sections only — endpoints, request, success, error_contract,
    business_rules. rules_code and worked_examples belong to THAT card's oracle, not to this one,
    and would just burn context.
    """
    raw = (issue_key or "").strip()
    key = raw.upper().replace("-DESIGN", "")

    # ── endpoint lookup: "/sessions/checkin", "POST /bookings", "GET /lots/{id}" ──────────────
    also_defined_by = []
    if "/" in raw:
        from core.contract_compat import normalize_path
        index = _endpoint_index()
        wanted_method, _, wanted_path = raw.rpartition(" ")
        target = normalize_path(wanted_path)
        method = wanted_method.strip().upper()
        hits = [tickets for sig, tickets in index.items()
                if sig.split(" ", 1)[1] == target and (not method or sig.startswith(method + " "))]
        if not hits:
            listing = "\n".join(f"  {sig}  ->  {', '.join(t)}" for sig, t in sorted(index.items()))
            return (f"❌ No delivered contract defines '{raw}'. Every endpoint on file:\n{listing}\n"
                    f"If yours is not listed, it is NEW — design it fresh, nothing to stay "
                    f"compatible with.")
        tickets = [t for group in hits for t in group]
        key, also_defined_by = tickets[0], tickets[1:]

    contract = _delivered(key).get(key)
    if not isinstance(contract, dict):
        listing = "\n".join(f"  {sig}  ->  {t}" for sig, t in sorted(_endpoint_index().items()))
        return (f"❌ No design contract for '{key}'. Do NOT guess ticket numbers — look the "
                f"ENDPOINT up instead, e.g. get_design_contract(\"/sessions/checkin\"). "
                f"Everything on file:\n{listing}")

    view = {k: contract[k] for k in
            ("ticket", "summary", "endpoints", "request", "success", "error_contract",
             "business_rules", "schema_changes")
            if k in contract}
    others = (f"\n   ℹ️ {', '.join(also_defined_by)} also define this endpoint (older designs of "
              f"the same surface); {key} is the most recent. Read them only if you need the history."
              if also_defined_by else "")
    return (f"✅ Delivered contract {key} — this is what ALREADY SHIPS. Field names and error "
            f"`detail` strings below are asserted verbatim by delivered tests; reuse them exactly "
            f"and add your new ones alongside.{others}\n"
            + json.dumps(view, ensure_ascii=False, indent=2))


from core.tools.apollo_client import publish_design_contract

TOOLS = {
    "get_jira_issue": get_jira_issue,
    "get_design_contract": get_design_contract,
    "read_source_file": read_source_file,
    "save_design_contract": save_design_contract,
    "revise_design_contract": revise_design_contract,
    "publish_design_contract": publish_design_contract,
}


from core.guard_runtime import run_tool  # noqa: E402  (guardrails run from the role file)


def execute_tool_dynamic(tool_name: str, args: Dict[str, Any]) -> Dict[str, Any]:
    if tool_name not in TOOLS:
        valid = ", ".join(TOOLS.keys())
        return {"success": False,
                "output": f"Error: Unknown tool '{tool_name}'. Valid tools: {valid}, task_complete."}
    try:
        raw_result = str(TOOLS[tool_name](**args))
        is_success = is_success_output(raw_result)
        return {"success": is_success, "output": raw_result}
    except Exception as e:
        return {"success": False, "output": f"Error executing {tool_name}: {e}"}


# ==============================================================================
# 🧩 HELPERS
# ==============================================================================
def extract_contract_block(text: str) -> str:
    """คืน ```json block สุดท้ายที่เป็น object ของ design contract"""
    for block in reversed(re.findall(r"```(?:json)?\s*\n(.*?)```", text, re.DOTALL)):
        block = block.strip()
        if block.startswith("{") and ('"endpoints"' in block or '"worked_examples"' in block or '"ticket"' in block):
            return block
    return ""


def extract_rules_code_block(text: str) -> str:
    """คืน ```python block ที่นิยาม expected() — rules_code แบบ detached.
    Content-detachment: โค้ด Python หลายบรรทัดอยู่ใน block แยก ไม่ต้อง escape ใน JSON เลย."""
    for block in reversed(re.findall(r"```python\s*\n(.*?)```", text, re.DOTALL)):
        if "def expected" in block:
            return block.strip()
    return ""


def _parse_contract_str(s: str):
    """parse contract JSON block -> dict (json ก่อน, ast fallback). None ถ้าพัง."""
    try:
        return json.loads(s)
    except json.JSONDecodeError:
        try:
            obj = ast.literal_eval(s)
            return obj if isinstance(obj, dict) else None
        except (ValueError, SyntaxError):
            return None


# ==============================================================================
# 🧠 SYSTEM PROMPT
# ==============================================================================
# skills = neutral files + the active stack's files, joined in filename order
# (agents/prometheus/role.md, skills/stacks/<stack>/) — see core/roles.py
from core.roles import (load_role as _load_role, prompt_head as _prompt_head,  # noqa: E402
                        joined_skills as _joined_skills, stack_for_task as _stack_for_task)


def build_system_prompt(stack: str = None) -> str:
    """The system prompt for one stack (core/roles.py). Default stack = the old prompt."""
    if stack is None:
        stack = _load_role("Prometheus").stack.get("default")
    _SKILLS = _joined_skills("Prometheus", stack)
    _ROLE_HEAD = _prompt_head("Prometheus", stack)
    return f"""
{_ROLE_HEAD}

{_SKILLS}

*** 🛠️ TOOL SIGNATURES (STRICT) ***
Use these EXACT argument names:
1. `get_jira_issue(issue_key)`
2. `get_design_contract(issue_key)` — read an EARLIER card's delivered contract (its endpoints, request/success shapes, and exact error `detail` strings). Call this whenever your ticket touches an endpoint that already exists.
   ⚠️ **Look it up by ENDPOINT, not by guessing ticket numbers** — you usually do not know which card owns a behaviour: `get_design_contract("/sessions/checkin")` or `get_design_contract("POST /bookings")`. Guessing numbers is how PLRS-48 burned its whole step budget. Any miss prints the full endpoint -> ticket index, so ONE wrong call tells you every answer.
3. `read_source_file(path)` — read a file from the dev repo's CURRENT main (path relative to repo root, e.g. "templates/booking_new.html" or "src/routers/sessions.py"). **MANDATORY for a [WEB] card or any card EXTENDING an existing handler/template**: element ids, hx-* attributes, and error strings in your contract must be QUOTED from the real file, never invented. A contract that names an id the page does not have sends Hephaestus to rename a div that a shipped feature already posts into.
4. `save_design_contract(filename, content)` — filename = "<TICKET>.json"; put the contract in the JSON block below, NOT in args.
   FIRST VERSIONS ONLY. Obligation ids (W/E/X/B) are assigned by the system and travel with each item's text
   across revisions — never renumber, never re-order to "fix" an id.
4b. `revise_design_contract(changes)` — A REVISION IS A PATCH on the published contract, never a rewrite:
   {{"ticket": "<KEY>", "set": {{"test_layers": {{"B8": "unit"}}, "modifies": {{...}}}}, "append": {{"business_rules": ["…"], "notes": ["…"]}},
   "replace": {{"B7": "reworded rule"}}, "retire": ["X3"]}} — only the keys that change. `set.test_layers` merges entry by
   entry and `set.modifies.cards` card by card (a card already declared stays; `"<KEY>": []` removes it); the lists (rules, errors, edge cases, examples) change only through append / replace / retire. The result
   passes every gate save_design_contract runs, then publish_design_contract as usual.
5. `publish_design_contract(issue_key)` — after the contract is saved, publish it to Apollo's knowledge base so Hephaestus and Athena can consume it. issue_key = the parent ticket (e.g. "SCRUM-29").
6. `task_complete(summary)`

*** ⚡ WORKFLOW ORDER ***
get_jira_issue -> [get_design_contract for each endpoint you are EXTENDING] -> [read_source_file for each file you are EXTENDING] -> save_design_contract (until it passes) -> publish_design_contract -> task_complete

*** ⚡ READ BUDGET (HARD) ***
Reads are counted. An identical read is refused (the answer is already in your history), and past 2/3 of your step budget with nothing saved EVERY read is refused — missing details are yours to DECIDE and record, that is what an architect does. Plan reads up front: one Jira read, the delivered contracts you extend, the files you extend, then WRITE.

*** ⚡ CORRECT FORMAT ***
{{ "action": "save_design_contract", "args": {{ "filename": "SCRUM-29.json" }} }}

{JSON_BLOCK_START}
{{
  "ticket": "SCRUM-29",
  "summary": "...",
  "endpoints": [{{ "method": "POST", "path": "/check-password" }}],
  "request": {{ "password": "string" }},
  "success": {{ "status": 200, "body": {{ "score": "int 0-4", "strength": "Weak|Medium|Strong", "feedback": "list of strings" }} }},
  "error_contract": [{{ "condition": "password missing or null", "status": 400, "body": {{ "detail": "Password is required" }} }}],
  "business_rules": ["+1 if length >= 8", "..."],
  "edge_cases": ["length exactly 8", "empty string", "'; DROP TABLE users;--"],
  "worked_examples": [{{ "input": {{ "password": "Password1!" }}, "expected": {{ "score": 4, "strength": "Strong", "feedback": [] }} }}],
  "rules_code": "LAST_CODE_BLOCK",
  "files_to_touch": ["src/main.py check_password handler"],
  "out_of_scope": ["the shared RequestValidationError handler used by /checkout must keep its own messages"]
}}
{JSON_BLOCK_END}

*** rules_code — DETACHED CODE BLOCK (never inline in JSON) ***
In the contract JSON put   "rules_code": "LAST_CODE_BLOCK"   (literal placeholder).
Then AFTER the JSON block, provide the real Python in a SEPARATE python code block —
natural multi-line code defining expected(payload); do NOT escape newlines or quotes,
do NOT put the code inside the JSON. The system substitutes it in automatically.

The `worked_examples` above must AGREE with what `rules_code` computes — the system verifies this on save.

RESPONSE FORMAT: ONE JSON action per turn. Wait for the tool result before the next action.
"""


SYSTEM_PROMPT = build_system_prompt()



# ==============================================================================
# 🚀 AGENT LOOP
# ==============================================================================
_READ_TOOLS = ("get_jira_issue", "get_design_contract", "read_source_file")

# the identical save rejection, counted in ONE place for every way a save can be refused
MAX_IDENTICAL_REJECTIONS = 6


def _count_rejection(text, last: str, count: int):
    """(signature, how many times in a row) for a save rejection's text."""
    # a memory address (`<ast.Constant object at 0x…>`) differs on every call: ONODE-78's identical
    # parse refusal never counted as identical and ran 22 times to max_steps (20 Nov 2026)
    sig = re.sub(r"\s+", " ", re.sub(r"0x[0-9a-fA-F]+", "0x…", str(text)))[:400]
    return (sig, count + 1) if sig == last else (sig, 1)


def _flip_flop(sigs) -> int:
    """How many of the last save rejections alternate between exactly TWO problem sets (0 = none).

    ONODE-102 (26 Dec 2026) was refused seven times and never stopped: the additive schema gate
    refused its `ADD CONSTRAINT … FOREIGN KEY`, the declared-keys gate refused the contract without
    it, and the designer went back and forth — no two rejections in a row identical, so the
    identical-rejection counter stayed at 1. Two checks that refuse each other's fix are a gate's
    problem (or the card's), never the designer's next rewrite. OLY-60."""
    tail = list(sigs or [])[-MAX_IDENTICAL_REJECTIONS:]
    if not tail:
        return 0
    start = len(tail) - 1          # the alternating suffix tail[start:]
    for j in range(len(tail) - 2, -1, -1):
        if tail[j] == tail[j + 1] or (j + 2 < len(tail) and tail[j] != tail[j + 2]):
            break
        start = j
    n = len(tail) - start
    return n if n >= 4 and len(set(tail[start:])) == 2 else 0


def _flip_flop_escalation(n: int) -> str:
    return (f"⚠️ THE LAST {n} REJECTIONS ALTERNATE BETWEEN TWO CHECKS: fixing what one names brings "
            f"back what the other names. Read both problems above side by side. If no contract can "
            f"satisfy both, do not rewrite again — call task_complete with a summary starting "
            f"\"BLOCKED: two checks refuse each other\" and quote both; a person decides which gate or "
            f"which part of the card has to move. It is accepted as a BLOCKED verdict.")


def _stopped_on_flip_flop(n: int, sigs) -> str:
    a, b = list(dict.fromkeys(list(sigs)[-n:]))[:2]
    return (f"❌ BLOCKED — two checks refused each other's fix {n}× in a row (fixing one brought back "
            f"the other); the round was stopped — a gate or the card has to move, not another rewrite. "
            f"Rejection A: {a[:400]} … Rejection B: {b[:400]}")


def _rejection_escalation(n: int) -> str:
    return (f"⚠️ THIS IS REJECTION #{n} WITH THE IDENTICAL PROBLEMS. "
            f"You are rewriting the whole contract each turn and putting the same "
            f"defect back. Do NOT retype it from memory again. Instead:\n"
            f"  1. Take the contract you just sent, exactly as it was.\n"
            f"  2. Change ONLY the fields the errors above name — nothing else, not "
            f"the summary, not the rules, not the examples that were never mentioned.\n"
            f"  3. Before sending, re-read those specific fields and confirm the "
            f"error no longer applies to them.\n"
            f"If an error names a value you cannot find, or you are sure the rule is "
            f"right and the gate is wrong, call task_complete with a summary saying so "
            f"and stop — it is accepted now, as a BLOCKED verdict a person reads. A sixth "
            f"identical attempt costs the round and delivers nothing.")


def _shorten_runs(text: str) -> str:
    """The reply as kept in history, every long run of one character folded: a cut reply of 8192
    tokens of 'ก' would otherwise ride every later call (and be copied from)."""
    from core.parser import shown_unreadable
    return shown_unreadable(text)


def _cut_reply_message(content: str) -> str:
    """What the designer is told when a save arrives with no readable contract block."""
    from core.parser import cut_in_a_block, typed_long_value
    if not cut_in_a_block(content):
        return "Error: the design contract JSON block was missing below the action."
    run = typed_long_value(content)
    why = ""
    if run:
        ch, n = run
        why = (f" It ended inside a run of {n} × {ch!r} — a long value was being TYPED out. Never type a "
               f"long value: describe it by its length. A length boundary is an input of its own, e.g. "
               f"`\"reason_length\": 201` (with `\"reason_char\": \"{ch}\"` if the character matters), and "
               f"rules_code judges `reason_length` — the test builds the string (`'{ch}'.repeat(201)`).")
    return ("Error: your reply was CUT at the output limit — the ```json block never closed, so nothing "
            "was saved." + why + " Send the whole contract again, shorter.")


def _stopped_on_rejection(n: int, last: str) -> str:
    return (f"❌ BLOCKED — the save was rejected with the same problems {n}× in a row; the round was "
            f"stopped (the gate or the card, not another rewrite, is what has to move). "
            f"Last rejection: {str(last)[:600]}")

# A literal the CARD puts in quotes: a button caption, an error string, a JSON field, a path.
# Only tokens WITHOUT whitespace are treated as requirements — a quoted Thai phrase like
# 'ที่เก็บ subscription' is narrative, while 'ลองดู', 'expect_status' and '/bookings' are things
# the delivery must contain. Measured across all 27 live cards before being turned on.
# BACKTICKS COUNT TOO: PLRS-85's card wrote every requirement in `...` (`/web/signup`, `users`,
# `plrs_session`) — the quote-only pattern saw ZERO literals, and the contract shipped with a
# different path set, an ALTER on a table the card forbade touching, and no users table at all.
_CARD_LITERAL = re.compile(r"[\"']([^\"'\s]{3,60})[\"']|`([^`]{3,80})`")


def _card_literal_tokens(description: str):
    """Requirement tokens from quoted/backticked card text.

    Quoted text keeps the original rule: whitespace-free only. Backticked text may be a
    phrase (`GET /web/signup`) — from those, keep the whitespace-free sub-tokens that are
    SHAPED like requirements (contain '/' or '_'): the path survives, the verb is dropped,
    and a backticked Thai phrase contributes nothing.
    """
    # A backslash before a quote ESCAPES the quote; it is never part of the literal. A card that
    # quotes a JSON body inside a string (`"body": "{\"error\":\"Bad Request\"}"` — every fix card
    # the blue team writes carries its replay evidence that way) gave the literals `error\`,
    # `message\`, `statusCode\`: strings no contract can contain. ONODE-68 (16 Nov 2026) was
    # refused for them 21 times in a row, to max_steps, with the three words in the contract.
    description = re.sub(r"\\+([\"'])", r"\1", str(description or ""))
    for quoted, ticked in _CARD_LITERAL.findall(description):
        if quoted:
            yield quoted
        elif ticked:
            if not any(ch.isspace() for ch in ticked):
                yield ticked
            else:
                for token in ticked.split():
                    if 3 <= len(token) <= 60 and ("/" in token or "_" in token):
                        yield token


def _check_card_literals(contract: dict, description: str) -> list:
    """Every literal the card quotes must appear somewhere in the contract.

    PLRS-75's card specified 403 "Sandbox mode is not enabled"; the contract came back with
    `error_contract: []` and no gate at all — on an endpoint that deletes the database.
    PLRS-76's card specified a "ลองดู" button per step, a "เริ่มใหม่ทั้งหมด" reset button, the
    step fields (narrative/method/path/expect_status) and the "ยังไม่มีสถานการณ์ให้ลอง" empty
    state; the contract kept none of them and described a read-only list of cards instead.
    Both times the contract passed every structural gate while quietly delivering less than
    the card asked for, and both times a human had to notice.
    """
    if not description:
        return []
    # Compare against the contract's TEXT, not its JSON encoding. json.dumps escapes every
    # double quote, so a literal containing one — `name="reservation_id">`, which is exactly
    # how a [WEB] card writes an anchor — could never match anything, and PLRS-89 burned a
    # whole round being told to add a string it had already written.
    def _strings(node):
        if isinstance(node, str):
            yield node
        elif isinstance(node, dict):
            for k, v in node.items():
                yield str(k)
                yield from _strings(v)
        elif isinstance(node, (list, tuple)):
            for v in node:
                yield from _strings(v)
        elif node is not None:
            yield str(node)

    contract_text = "\n".join(_strings(contract))
    missing = sorted({
        literal for literal in _card_literal_tokens(description)
        if any(ch.isalnum() for ch in literal) and literal not in contract_text
    })
    if not missing:
        return []
    return [f"the card quotes {len(missing)} literal(s) that appear NOWHERE in your contract: "
            f"{missing}. Each one is something the delivery must contain — a button caption, an "
            f"error string, a JSON field, a path. Put it in the section that owns it "
            f"(error_contract / business_rules / edge_cases / worked_examples / htmx_wiring), or, "
            f"if the card was merely narrating rather than specifying (evidence, a quoted bug "
            f"body, an example of the old behaviour), say so in `notes` — a list of plain "
            f"sentences that names the string; notes are read by people and are never a test "
            f"obligation. Do NOT put narration in business_rules: every business rule is an "
            f"obligation QA must prove with a test case (ONODE-12: three narration rules no "
            f"test could cover blocked the whole test design). Do not silently deliver less "
            f"than the card asks."]


_REQUEST_BODY_HEADING = re.compile(r"request\s+(?:body|payload)", re.I)


def _parse_contract_arg(content):
    """The contract argument as a dict, or (None, error) — ONE parse for the save path and the gates.

    save_design_contract used to own this inline; the request-surface gate below needs the same
    dict, and a second copy of "try json then ast" is exactly the two-lists-of-the-same-truth
    that drifts (constitution 1). Both callers share this one.
    """
    if not isinstance(content, str):
        return content, None
    try:
        return json.loads(content), None
    except json.JSONDecodeError as je:
        try:
            return ast.literal_eval(content), None
        except (ValueError, SyntaxError):
            # JSON's own error names the line and column; literal_eval's is "malformed node or
            # string … <ast.Constant object at 0x…>", which names nothing. ONODE-78 (20 Nov 2026)
            # got that 22 times for `"path": "/passes/" + "1".repeat(200)` and never found it.
            lines = content.splitlines()
            at = lines[je.lineno - 1].strip()[:200] if 0 < je.lineno <= len(lines) else ""
            return None, f"{je.msg} at line {je.lineno} column {je.colno}" + (f": `{at}`" if at else "")


def _card_request_fields(description: str) -> set:
    """Field names the CARD declares in a request body — empty set if it declares none.

    Reads the JSON object following a "Request Body"/"Request Payload" heading. An empty set
    means the gate below does not apply: a card that never declared a body cannot be
    contradicted by one. The skip is PRINTED at the call site, because a guard that silently
    never fires is indistinguishable from a guard that passes.
    """
    out = set()
    for m in _REQUEST_BODY_HEADING.finditer(description):
        start = description.find("{", m.end(), m.end() + 200)
        if start == -1:
            continue
        depth, end = 0, -1
        for i in range(start, len(description)):
            if description[i] == "{":
                depth += 1
            elif description[i] == "}":
                depth -= 1
                if depth == 0:
                    end = i + 1
                    break
        if end == -1:
            continue
        block = description[start:end]
        parsed, _err = _parse_contract_arg(block)
        if isinstance(parsed, dict):
            out |= {str(k) for k in parsed}
            continue
        # Unparsable block: take every quoted key in it. A WIDER card set can only make this
        # gate quieter — never produce a false rejection.
        out |= set(re.findall(r'"([A-Za-z_][\w.]*)"\s*:', block))
    return out


def _check_request_surface(contract, description: str) -> list:
    """The contract must not add a request field the card never declared.

    SCRUM-5's card declared exactly five request fields and said the rate comes from the
    exchange API ("must fetch the current price from the Exchange API"). The contract added a
    sixth, `exchange_rate`, as REQUIRED — so the CALLER would set the price it pays — and then
    added two 400 rows to defend it. Every structural gate passed: the field had a type, a
    constraint and error rows, and the oracle consumed it. Athena and Artemis would then have
    written tests that POST the field, and the whole chain would have gone green on a hole in
    the pricing — agents shipping green and wrong.
    The motive is always the same: rules_code may not do I/O, so a value the handler was
    supposed to FETCH gets pulled into the request to keep the oracle pure. It never had to
    be: rules-as-code (B) already says the oracle's input is not the HTTP body (the
    user_id -> DB -> total_spend lookup is upstream of the rule and out of its scope).
    This is the INVERSE of _check_card_literals — that one catches a contract delivering LESS
    than the card, this one a contract quietly widening the card's API surface.

    MEASURED REACH (31 Oct 2026, swept over all 50 saved contracts against their live cards):
    only 2 cards declare a parseable request body — SCRUM-5, caught, and SCRUM-29, passed.
    Zero false positives, and 48 cards out of scope. That is not a weakness of the gate: a
    card that never wrote down its request shape leaves NOTHING to compare a contract
    against, so no machine can tell a widened surface from an intended one. The 48 are a gap
    in how cards are written, not in how they are checked.
    """
    card_fields = _card_request_fields(description or "")
    if not card_fields or not isinstance(contract, dict):
        return []
    bodies = [contract.get("request")]
    bodies += [ep.get("request") for ep in (contract.get("endpoints") or [])
               if isinstance(ep, dict)]
    extra = sorted({str(k) for b in bodies if isinstance(b, dict) for k in b} - card_fields)
    if not extra:
        return []
    return [f"your request shape adds {len(extra)} field(s) the card never declared: {extra}. "
            f"The card's own Request Body lists exactly {sorted(card_fields)}. A field the card "
            f"does not list is a value the CALLER would control — if it is something the handler "
            f"must FETCH (a rate, a clock, a balance), keep it out of `request` AND out of "
            f"`error_contract`, and let `rules_code` take it as an input key instead: "
            f"rules-as-code (B) allows the oracle's input to differ from the HTTP body. If the "
            f"field genuinely belongs in the API, the CARD has to say so first — amend the Jira "
            f"description; do not widen the contract alone."]


def _read_guard(action: str, args: dict, step_no: int, max_steps: int,
                contract_saved: bool, seen_reads: dict) -> str | None:
    """Refusal text for a read that should not run, or None to let it through.

    PLRS-71 spent 13 of 15 steps on get_design_contract — four keys fetched twice, plus
    endpoints the card never touches — and hit max_steps with nothing saved. Reading is
    preparation, and preparation that consumes the budget IS the failure, so an identical
    read is answered from history and past 2/3 of the budget with nothing saved every
    read is refused. Allowed reads are recorded in seen_reads as a side effect.
    """
    if action not in _READ_TOOLS:
        return None
    read_key = f"{action}:{json.dumps(args, sort_keys=True, ensure_ascii=False)}"
    if read_key in seen_reads:
        prev = seen_reads[read_key]
        # "The result is in your history above" used to be a LIE after compact_history
        # squashed it — PLRS-83 round 2 re-requested pages.py 12 straight turns because the
        # content really was gone. Serve the cached result once instead of insisting.
        snippet = (prev.get("snippet") or "").strip()
        # Serve the WHOLE cached read, never a prefix — a truncated "here it is again" starves
        # the model into asking a third time (that is what killed Hephaestus on PLRS-85).
        replay = (f"\nThe transcript is compacted mid-run, so here is that result again — do "
                  f"NOT request it a third time:\n{snippet}\n" if snippet else " ")
        return (f"❌ REFUSED: you already called this exact tool with these exact args at "
                f"step {prev['step']}.{replay}"
                f"Your NEXT reply must be the save_design_contract action with the full "
                f"JSON block below it — no more reads.")
    if step_no > (max_steps * 2) // 3 and not contract_saved:
        return (f"❌ REFUSED: step {step_no} of {max_steps} and no contract saved — reading "
                f"is over. You have everything you fetched in the history above; missing "
                f"details are yours to DECIDE and record in the contract (that is the "
                f"architect's job). Respond with save_design_contract and the full JSON "
                f"block, nothing else.")
    seen_reads[read_key] = {"step": step_no, "snippet": ""}
    return None


def _themis_verdict(issue_key: str) -> dict | None:
    """Run the tier-2 reviewer on the just-published contract and hand back its verdict.

    Themis restores nothing on its way out — it sets CURRENT_AGENT_NAME to itself — so the
    caller's identity is saved and put back, otherwise every later Prometheus call would
    resolve Themis's model and workspace.
    """
    if not issue_key:
        return None
    previous = settings.CURRENT_AGENT_NAME
    try:
        from agents.themis.agent import review_design
        # pre_ui: Iris has not had her turn — a UI card is allowed to have no `ui` section here
        # (ONODE-24, 6 Nov 2026: demanding it made Prometheus fabricate one and loop)
        return review_design(issue_key, pre_ui=True)
    finally:
        settings.CURRENT_AGENT_NAME = previous


# =============================================================================
# 🧭 THE LOOP AS A GRAPH — shared runtime in core/loop_graph.py (every agent, 1 Nov 2026)
# =============================================================================
# The `for step in range(max_steps):` body below was lifted VERBATIM into _turn(); its exits
# became exceptions (Done / Halt / Next) and the state is packed back from locals in one place.
# A round halted by an external cause (LLM outage, token cap, crash, kill) resumes at the same
# turn: run_prometheus_task(task, job_id=<old>, resume=True). See core/loop_graph.py.
from core.loop_graph import Done, Halt, Next, pack_locals  # noqa: E402
from core.loop_graph import run_loop as _run_loop, checkpoint_state as _checkpoint_state  # noqa: E402

_STATE_KEYS = ('history', 'contract_saved', 'contract_published', 'final_result', 'no_action_turns', 'max_no_action', 'refused_reads_in_a_row', 'last_save_rejection', 'repeated_rejections', 'rejection_sigs', 'seen_reads', 'card_description')
_EXTRA_KEYS = ()


def checkpoint_state(job_id: str) -> dict:
    """The saved state of a job (empty dict if none) — for tooling and evals."""
    return _checkpoint_state("prometheus", _turn, _STATE_KEYS, job_id, _EXTRA_KEYS)


def _apps_brief(task: str) -> str:
    """A repo with several apps (monorepo): the designer picks the card's app — every later agent
    works in that app's stack. '' for a single-app repo (the prompt stays as it was)."""
    m = re.search(TICKET_KEY, str(task or "").upper())
    if not m:
        return ""
    try:
        from core.roles import declared_project
        apps = declared_project(m.group(0)).get("apps_declared") or []
    except Exception:  # noqa: BLE001
        return ""
    if len(apps) < 2:
        return ""
    return (f"\n\n📱 This project's repo holds several apps: {apps}. Set the contract's top-level "
            f"\"app\" to the ONE this card changes (a card that needs two apps is two cards). "
            f"files_to_touch must lie under that app's root; Hephaestus, Athena, Artemis and Hermes "
            f"work in that app's stack.")


def _check_app(contract) -> list:
    """With several apps declared, `app` is required and must be one of them."""
    if not isinstance(contract, dict):
        return []
    key = str(contract.get("ticket") or "").upper()
    try:
        from core.roles import declared_project
        apps = declared_project(key).get("apps_declared") or [] if key else []
    except Exception:  # noqa: BLE001
        return []
    if len(apps) < 2:
        return []
    app = contract.get("app")
    if app not in apps:
        return [f"this repo declares several apps {apps}: set top-level \"app\" to the one this "
                f"card changes (got {app!r})."]
    return []


def _initial_state(task: str, job_id: str, max_steps: int) -> dict:
    history = [
        {"role": "system", "content": build_system_prompt(_stack_for_task("Prometheus", task))},
        {"role": "user", "content": task + _apps_brief(task)},
    ]
    contract_saved = False
    contract_published = False
    final_result = "Prometheus finished without an explicit summary."

    no_action_turns = 0
    max_no_action = int(os.getenv("MAX_NO_ACTION_TURNS", "3"))
    refused_reads_in_a_row = 0
    last_save_rejection, repeated_rejections = None, 0
    rejection_sigs = []  # every save rejection's signature this round, for _flip_flop (OLY-60)
    seen_reads = {}  # guarded by _read_guard — see its docstring for the PLRS-71 story
    card_description = ""  # filled by the first get_jira_issue; see _check_card_literals
    st = {k: v for k, v in locals().items() if k in _STATE_KEYS}

    st.update(step=0, max_steps=max_steps, job_id=job_id, done=False, result=None, halted=None)
    return st


def _turn(st: dict) -> dict:
    """One turn of the loop — the body of the old `for step in range(max_steps):`."""
    st = dict(st)
    st["halted"] = None
    history = st["history"]
    contract_saved = st["contract_saved"]
    contract_published = st["contract_published"]
    final_result = st["final_result"]
    no_action_turns = st["no_action_turns"]
    max_no_action = st["max_no_action"]
    refused_reads_in_a_row = st["refused_reads_in_a_row"]
    last_save_rejection = st["last_save_rejection"]
    repeated_rejections = st["repeated_rejections"]
    rejection_sigs = list(st.get("rejection_sigs") or [])  # absent in a checkpoint before OLY-60
    seen_reads = st["seen_reads"]
    card_description = st["card_description"]
    step = st["step"]
    max_steps = st["max_steps"]
    job_id = st["job_id"]

    _advance = True   # a halted turn did not happen: it is replayed on resume, not counted
    try:
        print(f"\n🔄 Thinking (Step {step + 1})...")
        # ร่าง contract ที่โดน gate ตีกลับ = JSON เต็มใบ (~5KB) ต่อครั้ง — PLRS-24 สะสม 10 ร่าง
        # ก่อนผ่าน; บีบช่วงกลางเหลือ digest (ผล gate บรรทัดดังยังอยู่ครบใน digest)
        from core.history_trim import compact_history
        history = compact_history(history, agent="Prometheus")
        try:
            content = query_qwen_with_retry(
                history,
                agent="Prometheus",
                temperature=0.0,
                think=False,
            )
        except LLMQueryError as e:
            raise Halt(f"LLM query failed after retries: {e}")

        print(f"🤖 Prometheus: {content[:100].replace(os.linesep, ' ')}...")

        tool_calls = _extract_all_jsons(sanitize_json_input(content))
        if not tool_calls:
            # NO-PROGRESS CAP — see the same guard in Athena. Re-asking is worth doing a
            # couple of times (a model that rambled once will usually comply); repeating it
            # twenty times just spends the budget on the same answer.
            no_action_turns += 1
            if no_action_turns >= max_no_action:
                print(f"❌ FAILED: {no_action_turns} turns with no action JSON — ending the "
                      f"round rather than re-asking until max_steps.")
                raise Done(f"❌ Stalled: {no_action_turns} consecutive turns produced no action JSON.")
            # Do NOT feed the full ramble back: PLRS-83 died replaying an identical 8k-token
            # analysis twice because the first copy sat in history as a template. Keep only the
            # tail (whatever conclusion it reached) and demand JSON-first so the next turn
            # cannot spend its whole output budget thinking before the action.
            history.append({"role": "assistant",
                            "content": "[analysis without an action — truncated]\n…"
                                       + content[-1200:]})
            history.append({"role": "user",
                            "content": "Your reply contained no action JSON (it may have been cut "
                                       "off by the output limit). Do NOT restart the analysis. "
                                       "Put the single action JSON on the FIRST line of your "
                                       "reply, then any code block it references. E.g. "
                                       '{ "action": "save_design_contract", "args": { ... } }'})
            raise Next()
        no_action_turns = 0

        tool_call = tool_calls[0]
        action = tool_call.get("action")
        args = tool_call.get("args", {}) or {}

        if action == "task_complete":
            if not contract_saved and repeated_rejections >= 3:
                # The escalation below told the model "say so in task_complete and stop" — and
                # this branch then refused the task_complete. ONODE-29: a correct oracle was
                # refused 10 times by one gate, the model asked to stop at #9 and #10, was sent
                # back both times, and the round died at max_steps saying nothing. A BLOCKED
                # verdict naming the gate is the honest exit; a person reads it, not a dead log.
                final_result = ("❌ BLOCKED — save_design_contract rejected the same problems "
                                f"{repeated_rejections}× in a row; the model stopped on purpose. "
                                f"Last rejection: {str(last_save_rejection)[:300]} … "
                                f"Model: {args.get('summary') or args.get('result') or ''}")
                print(f"⛔ BLOCKED after {repeated_rejections} identical save rejections")
                raise Done(final_result)
            if not contract_saved:
                history.append({"role": "assistant", "content": json.dumps(tool_call, ensure_ascii=False)})
                history.append({"role": "user", "content":
                    "❌ REJECTED: no design contract saved yet. Call save_design_contract "
                    "(with the JSON block) FIRST, then publish_design_contract, then task_complete."})
                print("🚫 blocked task_complete: no contract saved yet")
                raise Next()
            if not contract_published:
                history.append({"role": "assistant", "content": json.dumps(tool_call, ensure_ascii=False)})
                history.append({"role": "user", "content":
                    "❌ REJECTED: the contract is saved but NOT published. Call "
                    "publish_design_contract(issue_key) so Hephaestus and Athena can consume it, "
                    "then task_complete."})
                print("🚫 blocked task_complete: contract not published yet")
                raise Next()
            final_result = args.get("summary") or args.get("result") or final_result
            print(f"\n✅ TASK COMPLETE.")
            raise Done(final_result)

        if action == "save_design_contract":
            detached = extract_contract_block(content)
            if detached:
                # content-detachment for rules_code: the contract JSON stays clean by using
                # "rules_code": "LAST_CODE_BLOCK"; the real Python lives in a separate ```python
                # block. Substitute it here so no multi-line code is ever escaped inside JSON.
                contract_obj = _parse_contract_str(detached)
                code = extract_rules_code_block(content)
                if isinstance(contract_obj, dict) and code:
                    rc = str(contract_obj.get("rules_code", "")).strip()
                    if "def expected" not in rc:  # placeholder / empty → inject the code block
                        contract_obj["rules_code"] = code
                        print("🔗 injected rules_code from detached ```python block")
                args["content"] = contract_obj if contract_obj is not None else detached
            elif "content" not in args or len(str(args.get("content", ""))) < 10:
                # A CUT REPLY IS NOT A MISSING BLOCK. ONODE-72 (19 Nov 2026): a length-boundary example
                # ("reason" of 201 characters) was TYPED, the model kept typing ก until the 8192-token
                # output cap, the fence never closed — and the loop said "the block was missing" twelve
                # times, none counted, until max_steps. Say what happened, name the run that caused it,
                # and count it with every other save refusal.
                missing = _cut_reply_message(content)
                last_save_rejection, repeated_rejections = _count_rejection(
                    missing, last_save_rejection, repeated_rejections)
                rejection_sigs.append(last_save_rejection)
                flips = _flip_flop(rejection_sigs)
                if repeated_rejections >= MAX_IDENTICAL_REJECTIONS:
                    print(f"⛔ BLOCKED: the same save rejection {repeated_rejections}× — the round is stopped")
                    raise Done(_stopped_on_rejection(repeated_rejections, last_save_rejection))
                if flips >= MAX_IDENTICAL_REJECTIONS:
                    print(f"⛔ BLOCKED: two save rejections alternated {flips}× — the round is stopped")
                    raise Done(_stopped_on_flip_flop(flips, rejection_sigs))
                if repeated_rejections >= 3:
                    missing = f"{missing}\n\n" + _rejection_escalation(repeated_rejections)
                elif flips:
                    missing = f"{missing}\n\n" + _flip_flop_escalation(flips)
                print("⚠️ " + missing.splitlines()[0][:160])
                history.append({"role": "assistant", "content": _shorten_runs(content)})
                history.append({"role": "user", "content": missing})
                raise Next()

        if action == "revise_design_contract" and isinstance(args.get("changes"), dict):
            # the same content detachment on the patch path: `set: {"rules_code": "LAST_CODE_BLOCK"}`
            # with the Python in a ```python block. ONODE-23 (9 Nov 2026): the placeholder reached the
            # rules-as-code gate verbatim (NameError) three times and the revision ended BLOCKED.
            sets = args["changes"].get("set")
            if isinstance(sets, dict) and "rules_code" in sets and "def expected" not in str(sets["rules_code"]):
                code = extract_rules_code_block(content)
                if code:
                    sets["rules_code"] = code
                    print("🔗 injected rules_code from detached ```python block (revision)")

        refusal = _read_guard(action, args, step + 1, max_steps, contract_saved, seen_reads)
        if refusal:
            # Same fail-fast contract as the no-action cap: a model that ignores the
            # refusal twice will ignore it ten times (PLRS-83 round 2 burned 12 steps
            # re-issuing one refused read) — end the round instead of draining max_steps.
            refused_reads_in_a_row += 1
            if refused_reads_in_a_row >= 3:
                print(f"❌ FAILED: {refused_reads_in_a_row} consecutive refused reads — "
                      f"ending the round rather than replaying the refusal until max_steps.")
                raise Done(f"❌ Stalled: {refused_reads_in_a_row} consecutive refused reads "
                        f"({action} {str(args)[:80]}) with no contract saved.")
            print(f"🚫 read refused: {action} {str(args)[:60]}")
            history.append({"role": "assistant",
                            "content": json.dumps({"action": action, "args": args}, ensure_ascii=False)})
            history.append({"role": "user", "content": refusal})
            raise Next()
        refused_reads_in_a_row = 0

        print(f"🔧 Executing: {action}")
        res = run_tool("Prometheus", action, args, execute_tool_dynamic, step=step, max_steps=max_steps)
        result_for_ai = res["output"]

        # SAME REJECTION, AGAIN. save_design_contract rewrites the WHOLE contract every time,
        # so a model fixing one section can reintroduce the defect it fixed last turn and get
        # back a rejection it has already read. PLRS-104 came back with the identical four
        # problems five times and then hit max_steps with nothing saved. The full text was in
        # its history each time — repeating it a sixth time is not what is missing.
        if action in ("save_design_contract", "revise_design_contract") and not res.get("success"):
            last_save_rejection, repeated_rejections = _count_rejection(
                result_for_ai, last_save_rejection, repeated_rejections)
            rejection_sigs.append(last_save_rejection)
            flips = _flip_flop(rejection_sigs)
            if repeated_rejections >= MAX_IDENTICAL_REJECTIONS:
                print(f"⛔ BLOCKED: the same save rejection {repeated_rejections}× — the round is stopped")
                raise Done(_stopped_on_rejection(repeated_rejections, last_save_rejection))
            if flips >= MAX_IDENTICAL_REJECTIONS:
                print(f"⛔ BLOCKED: two save rejections alternated {flips}× — the round is stopped")
                raise Done(_stopped_on_flip_flop(flips, rejection_sigs))
            if repeated_rejections >= 3:
                result_for_ai = f"{result_for_ai}\n\n" + _rejection_escalation(repeated_rejections)
                print(f"⚠️ same save rejection ×{repeated_rejections} — escalated the re-ask")
            elif flips:
                result_for_ai = f"{result_for_ai}\n\n" + _flip_flop_escalation(flips)
                print(f"⚠️ two save rejections alternate ×{flips} — told the designer to stop or report")

        # Cache read results so a repeat request can be answered with the content itself —
        # after compact_history squashes the original, "it's in your history" stops being true.
        if action in _READ_TOOLS:
            _rk = f"{action}:{json.dumps(args, sort_keys=True, ensure_ascii=False)}"
            if _rk in seen_reads:
                seen_reads[_rk]["snippet"] = str(result_for_ai)[:60000]

        # Remember the card's own words — the literals check below compares against them.
        # ONLY the description: the tool's own envelope keys ('issue_key', 'assignee', …)
        # are quoted in its repr and would otherwise be read as card requirements.
        if action == "get_jira_issue" and res.get("success"):
            try:
                import ast
                parsed = ast.literal_eval(str(res.get("raw_output", res["output"])))
                card_description = str(parsed.get("description", "")) if isinstance(parsed, dict) else ""
            except (ValueError, SyntaxError):
                card_description = ""

        if action == "save_design_contract" and res.get("success"):
            literal_problems = _guarded(_check_card_literals,
                                        args.get("content"), card_description)
            # Opposite direction: a contract that ADDS a request field the card never
            # declared. Printed either way — a guard nobody can see fire is a guard
            # nobody notices has stopped firing.
            _parsed, _ = _parse_contract_arg(args.get("content"))
            _card_fields = _guarded(_card_request_fields, card_description or "")
            if not _card_fields:
                print("ℹ️ request-surface gate: card declares no request body "
                      "— not applicable")
            else:
                surface_problems = _guarded(_check_request_surface, _parsed, card_description)
                print(f"{'🚫' if surface_problems else '✅'} request-surface "
                      f"gate: card declares {len(_card_fields)} field(s)")
                literal_problems = (literal_problems or []) + (surface_problems or [])
            if literal_problems:
                result_for_ai = ("❌ REJECTED — the contract is structurally valid but does "
                                 "not carry what the card asks for:\n"
                                 + "\n".join(literal_problems)
                                 + "\nSave again with those covered.")
                print("🚫 rejected: card literals missing from the contract")
                # THE SAME COUNTER AS EVERY OTHER SAVE REJECTION. This one is raised after the save
                # tool itself succeeded, so the counter above (`not res.get("success")`) never saw
                # it: ONODE-68 was refused 21 times with identical text — no escalation, no BLOCKED
                # exit — until max_steps.
                last_save_rejection, repeated_rejections = _count_rejection(
                    result_for_ai, last_save_rejection, repeated_rejections)
                if repeated_rejections >= MAX_IDENTICAL_REJECTIONS:
                    print(f"⛔ BLOCKED: the same save rejection {repeated_rejections}× — the round is stopped")
                    raise Done(_stopped_on_rejection(repeated_rejections, last_save_rejection))
                if repeated_rejections >= 3:
                    result_for_ai = f"{result_for_ai}\n\n" + _rejection_escalation(repeated_rejections)
                    print(f"⚠️ same save rejection ×{repeated_rejections} — escalated the re-ask")
                history.append({"role": "assistant", "content": content})
                history.append({"role": "user", "content": f"Tool Output ({action}): {result_for_ai}"})
                raise Next()
            contract_saved = True
        # A PATCH THAT SAVED IS A SAVE. ONODE-32 r6: revise_design_contract saved and published, then
        # task_complete was refused "no contract saved yet" (only save_design_contract set the flag);
        # the model re-did the revision and tried a whole-contract save that the gates rejected.
        # The literal gates already passed on the published version; the revision gates ran inside.
        if action == "revise_design_contract" and res.get("success"):
            contract_saved = True
        if action == "publish_design_contract" and res.get("success"):
            # THEMIS REVIEWS BEFORE THE ROUND CAN END. The reviewer was wired only into the
            # A2A chain, so every card driven a different way (a manual run, an MCP call)
            # skipped the tier-2 gate entirely — and a rejection inside the chain merely
            # logged and dead-ended, never reaching the agent that could fix it. Putting the
            # review here fixes both: it runs however the agent was launched, and a REJECT
            # comes back as the next thing Prometheus reads, with the gaps to close.
            verdict = _guarded(_themis_verdict, args.get("issue_key"))
            if verdict and not verdict.get("approved"):
                contract_published = False
                gaps = "\n".join(f"  - {g}" for g in (verdict.get("gaps") or []))
                result_for_ai = (f"⛔ THEMIS REJECTED the published contract: "
                                 f"{verdict.get('summary')}\n{gaps}\n"
                                 f"Fix these in the contract and save + publish again. "
                                 f"Do NOT call task_complete until Themis approves.")
                print(f"⛔ Themis REJECT: {verdict.get('summary')}")
            else:
                contract_published = True
                if verdict:
                    print("✅ Themis APPROVED the contract")
        print(f"📄 Result: {str(result_for_ai)[:300]}...")

        # non-save turns: เก็บเฉพาะ action ที่รันจริง (กัน mid-turn hallucination ปนใน history)
        if action != "save_design_contract":
            history.append({"role": "assistant",
                            "content": json.dumps({"action": action, "args": args}, ensure_ascii=False)})
        else:
            history.append({"role": "assistant", "content": content})
        history.append({"role": "user", "content": f"Tool Output ({action}): {result_for_ai}"})
    except Done as d:
        st["done"] = True
        st["result"] = d.value
    except Halt as h:
        st["halted"] = str(h)
        _advance = False
    except Next:
        pass
    finally:
        pack_locals(st, locals(), _STATE_KEYS, step, _advance)

    return st


def run_prometheus_task(task: str, job_id: str = None, max_steps: int = 25,
                        resume: bool = False, follow_up: str = ""):
    # 25, up from 15: PLRS-71 round 2 saved at step 14 and published at 15 — a run doing
    # everything RIGHT (guarded reads, one gate round-trip) fits 15 with zero slack, and a
    # single gate rejection costs a full draft. The read guard keeps the extra room from
    # being spent on more reading.
    job_id = job_id or str(uuid.uuid4())[:8]
    # The branch checkout is cached per card for ONE run (a save round-trip must not re-checkout
    # under the file it just wrote) — never across runs. ONODE-31 (8 Nov 2026): the chain's first
    # round checked out feature/ONODE-31-hephaestus-design, PR #49 merged it, and the revision in
    # the SAME process reused that checkout: the revised contract (E13 → unit, modifies.cases)
    # was pushed onto the merged PR's branch, Hephaestus started a fresh branch from main, and the
    # revision never reached main. A new run chooses its branch again (`_unused_branch_name` then
    # moves it to -r2). A resumed run keeps it: its saved file may not be published yet.
    global _DESIGN_WORKSPACE_KEY
    if not resume or follow_up:
        _DESIGN_WORKSPACE_KEY = None
    log_filename = agent_log_path("prometheus", job_id=job_id, task=task)

    dual_logger = DualLogger(log_filename)
    sys.stdout = dual_logger
    try:
        print("=" * 50)
        print("🔥 Launching Prometheus (Solution Architect)...")
        print(f"▶️ [Worker] Starting Job {job_id}")
        print(f"📅 Time: {datetime.now()}")
        print(f"📋 Task: {task}")
        print("=" * 50 + "\n")

        # --- the loop, as a graph (core/loop_graph.py) ---------------------------------
        final = _run_loop(agent="prometheus", job_id=job_id, max_steps=max_steps, task=task,
                          state_keys=_STATE_KEYS, extra_keys=_EXTRA_KEYS,
                          initial_state=_initial_state, turn=_turn, resume=resume, follow_up=follow_up,
                          resume_hint=f"run_prometheus_task(task, job_id={job_id!r}, resume=True)")
        if "refused" in final:
            return final["refused"]
        if final.get("done"):
            return final.get("result")
        if final.get("halted"):
            return None
        contract_saved = final.get("contract_saved")
        contract_published = final.get("contract_published")
        final_result = final.get("final_result")
        # Saved AND published = the deliverable exists and downstream agents can consume it.
        # PLRS-71 round 2 published on its literal last step, then had no step left for
        # task_complete — reporting that as failure was false and would have sent a human
        # to redo finished work.
        if contract_saved and contract_published:
            print("✅ Contract saved and published — budget ran out only before task_complete.")
            return final_result if final_result != "Prometheus finished without an explicit summary." \
                else "Contract saved and published (run ended at max_steps before task_complete)."
        print("❌ FAILED: Max steps reached.")
        return "Failed: Maximum steps reached."

    finally:
        if 'dual_logger' in locals():
            dual_logger.close()
