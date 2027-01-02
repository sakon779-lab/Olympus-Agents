import json
import logging
import re
from core.ticket_key import TICKET_KEY
import os
import sys
import time
import uuid
from datetime import datetime
from typing import Dict, Any, List
import core.network_fix

# ✅ Core Configuration & LLM
from core.config import settings
from core.tool_result import is_success_output
from core.llm_client import query_qwen_with_retry, LLMQueryError
from core.utils import DualLogger, agent_log_path
from core.parser import (extract_all_jsons as _extract_all_jsons, sanitize_json_input,
                         is_degenerate_repetition as _is_degenerate_repetition)

# ✅ Core Tools
from core.tools.file_ops import read_file, list_files, write_file, append_file
from core.tools.git_ops import git_setup_workspace, git_commit, git_push, create_pr, git_pull, git_refresh_auth
from core.tools.cmd_ops import run_command
from core.tools.jira_ops import get_jira_issue

# 🧠 RAG Tool (นำเข้าสมองที่เราเพิ่งสร้าง)
from knowledge_base.vector_store import search_robot_keywords

# Logging Setup
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - [Artemis] %(message)s')
logger = logging.getLogger("Artemis")


# ==============================================================================
# 🛠️ AGENT SPECIFIC TOOLS
# ==============================================================================
def _runs_sql(cell) -> bool:
    """Does a Prerequisites / Post-Assertions / Teardown cell run SQL? `Execute SQL: None` does not
    (ONODE-53, 9 Nov 2026: three browser rows carried it, the spec guard demanded a `db` fixture for
    SQL that does not exist, and the round ended BLOCKED on a cell that says "nothing")."""
    text = str(cell or "")
    for m in re.finditer(r"execute sql\s*[:—–-]?\s*(.*)", text, re.IGNORECASE):
        rest = m.group(1).strip().strip("\"'`").strip()
        if rest and not re.match(r"(none|n/?a|-|—|nothing|null)\b\.?$", rest, re.IGNORECASE):
            return True
    return False


def _csv_expectations(csv_path: str) -> dict:
    """What each CSV row demands: {CaseID: {statuses, details, body_keys}}.

    Only what can be read mechanically. A row whose ExpectedResult never says
    "HTTP nnn" contributes no status set and is simply not checked — the gate stays
    quiet where it cannot be certain.
    """
    import csv as _csv
    out = {}
    with open(csv_path, encoding="utf-8-sig") as f:
        for row in _csv.DictReader(f):
            case_id = (row.get("CaseID") or "").strip().upper()
            if not case_id:
                continue
            expected = row.get("ExpectedResult") or ""
            body_keys, body_values = set(), {}
            for blob in re.findall(r"JSON contains\s*\{(.*?)\}", expected, re.S):
                body_keys |= {k for k in re.findall(r"'(\w+)'\s*:", blob)}
                # literal values the row states: a number, or a quoted string with no <placeholder>
                for k, num in re.findall(r"'(\w+)'\s*:\s*(-?\d+(?:\.\d+)?)\b", blob):
                    body_values.setdefault(k, set()).add(num)
                for k, txt in re.findall(r"'(\w+)'\s*:\s*'([^'<>]{1,80})'", blob):
                    body_values.setdefault(k, set()).add(txt)
            pre, post, down = (row.get(k) or "" for k in ("PreRequisites", "Post-Assertions", "Teardown"))
            out[case_id] = {
                # the row's world: SQL it seeds / checks / removes, external replies it arms
                "sql_pre": _runs_sql(pre),
                "sql_post": _runs_sql(post),
                "sql_teardown": _runs_sql(down),
                "mock": bool(re.search(r"\bMock\s+(GET|POST|PUT|PATCH|DELETE)\b", pre, re.I)),
                "statuses": set(re.findall(r"HTTP\s+(\d{3})", expected)),
                # a detail carrying a <placeholder> is not a literal the suite can contain
                "details": [d for d in re.findall(r"'detail'\s*:\s*'([^']+)'", expected)
                            if "<" not in d],
                "body_keys": body_keys,
                "body_values": body_values,
                # a database rule the row proves by a refused direct write
                "constraints": re.findall(r"SQL rejected by constraint '(\w+)'", expected, re.I),
                # …and a direct write the database TAKES, proven by reading back its effect (OLY-55)
                "sql_accepted": bool(re.match(r"\s*SQL accepted\s*$", expected, re.I)),
                # a mobile row: the texts the person must see on the device
                "screen": [s.strip() for blob in re.findall(r"Screen shows\s*\[(.*?)\]", expected,
                                                            re.S | re.I)
                           for s in re.findall(r"""['"](.*?)['"]""", blob) if s.strip()],
                # ...and the texts the row says are NOT on the screen (6 Nov 2026)
                "screen_hides": [s.strip() for blob in re.findall(r"Screen hides\s*\[(.*?)\]", expected,
                                                                  re.S | re.I)
                                 for s in re.findall(r"""['"](.*?)['"]""", blob) if s.strip()],
                # a Layout row (DECO-86, 2 Jan 2027): its viewport and checks, kept whole for
                # core.layout_checks.spec_gaps
                "layout": (row.get("Steps") or "", expected) if _is_layout(expected) else None,
            }
    return out


def _is_layout(expected) -> bool:
    from core.layout_checks import is_layout
    return is_layout(expected)


def _check_flow_fidelity(flow_dir: str, workspace: str) -> list:
    """Maestro twin of _check_spec_fidelity: one flow per CSV row, named <CaseID>.yaml, that
    launches the app fresh and asserts every text the row says the screen shows, verbatim.
    [] when the card has no CSV (nothing to judge)."""
    key = os.path.basename(os.path.normpath(flow_dir)).upper()
    csv_path = os.path.join(workspace, "test_designs", f"{key}.csv")
    if not os.path.isfile(csv_path):
        return []
    want = _csv_expectations(csv_path)
    try:
        from core.visual import load_visual
        visual_shots = next((g["shots"] for g in load_visual(workspace) if "maestro" in g["shots"]), None)
    except ValueError:
        visual_shots = None
    flows = {}
    if os.path.isdir(flow_dir):
        for f in os.listdir(flow_dir):
            if f.lower().endswith((".yaml", ".yml")):
                with open(os.path.join(flow_dir, f), encoding="utf-8") as fh:
                    flows[os.path.splitext(f)[0].upper()] = fh.read()
    problems = []
    for case_id, w in want.items():
        body = flows.get(case_id)
        if body is None:
            problems.append(f"{case_id}: in the CSV but no flow {case_id}.yaml — every row is one flow")
            continue
        if not re.search(r"launchApp", body):
            problems.append(f"{case_id}: the flow never launches the app (launchApp, clearState: true)")
        for text in w.get("screen", []):
            if text not in body or "assertVisible" not in body:
                problems.append(f"{case_id}: the CSV says the screen shows '{text}' — the flow never "
                                f"asserts it (assertVisible: \"{text}\")")
        for text in w.get("screen_hides", []):
            if not re.search(r"assertNotVisible:\s*['\"]?" + re.escape(text), body):
                problems.append(f"{case_id}: the CSV says the screen hides '{text}' — the flow never "
                                f"asserts its absence (assertNotVisible: \"{text}\")")
        # visual regression (5 Nov 2026): when the repo declares a visual gate, every flow ends
        # with its picture — flat name <KEY>-<CaseID> under the gate's shots folder
        if visual_shots and not re.search(rf"takeScreenshot:\s*\S*{re.escape(key)}-{re.escape(case_id)}\b", body):
            problems.append(f"{case_id}: the repo compares screenshots — end the flow with "
                            f"`takeScreenshot: {key}-{case_id}` (a bare name — the gate's "
                            f"--test-output-dir puts it under {visual_shots}/)")
    for extra in sorted(set(flows) - set(want)):
        problems.append(f"{extra}: a flow with no CSV row — the CSV is the command, not a hint")
    return problems


def _robot_section(robot_text: str, header: str) -> dict:
    """{name: body} for a *** ... *** section — entries start at column 0, bodies are indented."""
    parts = re.split(rf"(?mi)^\*+\s*{header}\s*\*+\s*$", robot_text)
    if len(parts) < 2:
        return {}
    block = re.split(r"(?m)^\*+\s*\w", parts[1])[0]
    entries, current = {}, None
    for line in block.splitlines():
        if line.strip() and not line[0].isspace():
            current = line.strip()
            entries[current] = []
        elif current:
            entries[current].append(line)
    return {k: "\n".join(v) for k, v in entries.items()}


def _robot_cases(robot_text: str) -> dict:
    """{CaseID: body text}, with the bodies of any locally-defined keyword the case calls.

    A case may hand its status check to a keyword — `Assert Exactly One Winner` owns the
    201/409 in PLRS-12 — and reading only the case body would call that a missing
    assertion. Two levels of resolution is enough for how these suites are written.
    """
    keywords = _robot_section(robot_text, "Keywords")
    lowered = {k.lower(): v for k, v in keywords.items()}

    def _expand(body: str, depth: int = 2) -> str:
        if depth <= 0:
            return body
        called = []
        for line in body.splitlines():
            token = line.strip().split("    ")[0].strip()
            # a keyword call may be assigned: ${x}=    Some Keyword    arg
            if token.startswith("$") or token.startswith("["):
                parts = [p for p in line.strip().split("    ") if p]
                token = parts[1].strip() if len(parts) > 1 else ""
            hit = lowered.get(token.lower())
            if hit:
                called.append(_expand(hit, depth - 1))
        return body + "\n" + "\n".join(called)

    cases = {}
    for name, body in _robot_section(robot_text, "Test Cases").items():
        match = re.match(r"(TC-\d+)", name, re.I)
        if match:
            cases[match.group(1).upper()] = _expand(body)
    return cases


def _check_csv_fidelity(robot_path: str, workspace: str) -> list:
    """The suite must assert what the CSV says, not what the app happens to do.

    PLRS-50 shipped a fully green suite in which TC-005 asserted 422 under a name
    ending "returns_400", TC-007 and TC-008 asserted 201 under the same kind of name,
    and TC-001 quietly dropped a response field the CSV required. Three of those were
    real defects in the app and one was a contradiction in the contract; all four were
    erased by moving the expectation. A red test that names a defect is the deliverable
    here, so this refuses the DELIVERY, never the run.
    """
    ticket = os.path.splitext(os.path.basename(robot_path))[0]
    csv_path = os.path.join(workspace, "test_designs", f"{ticket}.csv")
    if not os.path.exists(csv_path):
        return []
    try:
        with open(robot_path, encoding="utf-8") as f:
            robot_text = f.read()
        expectations = _csv_expectations(csv_path)
        cases = _robot_cases(robot_text)
    except Exception as e:                      # a parse failure must not block delivery
        logger.warning(f"CSV fidelity check skipped: {e}")
        return []

    problems = []
    for case_id, want in expectations.items():
        body = cases.get(case_id)
        if body is None:
            problems.append(f"{case_id}: in the CSV but not in the suite — every CaseID must be automated")
            continue

        # Only the contradiction is reported, never mere thinness. A case may assert MORE
        # statuses than the CSV names — a 201 to set up the 409 is normal — and it may
        # assert none in its own body because a keyword owns the check (Assert Exactly One
        # Winner). What cannot be excused is asserting statuses of which the CSV names not
        # one: that is the expectation having been moved to wherever the app landed.
        got = set(re.findall(r"Status Should Be\s+(\d{3})", body))
        got |= {s for s in re.findall(r"expected_status\s*=\s*(\d{3})", body)}
        if want["statuses"] and got and not (got & want["statuses"]):
            problems.append(
                f"{case_id}: the CSV expects HTTP {'/'.join(sorted(want['statuses']))} "
                f"but the test asserts {'/'.join(sorted(got))} — and never the expected one")

        # Strings and field names are searched across the WHOLE suite, since the assertion
        # may live in a shared keyword. Absent from the entire file means genuinely absent.
        for detail in want["details"]:
            if detail not in robot_text:
                problems.append(f"{case_id}: the CSV expects the error detail '{detail}' "
                                f"— that string appears nowhere in the suite")
        for key in sorted(want["body_keys"] - {"detail"}):
            if key not in robot_text:
                problems.append(f"{case_id}: the CSV requires '{key}' in the response body "
                                f"— the suite never looks at that field")
    return problems


_SPEC_CASE = re.compile(r"""\btest(?:\.only)?\(\s*[`'"]\s*(TC-\d+)""", re.I)


def _spec_cases(spec_text: str) -> dict:
    """{CaseID: body text} of a Playwright spec — each `test("TC-001 …", …)` up to the next."""
    hits = list(_SPEC_CASE.finditer(spec_text))
    return {m.group(1).upper(): spec_text[m.start(): hits[i + 1].start() if i + 1 < len(hits) else len(spec_text)]
            for i, m in enumerate(hits)}


# A request whose JSON Content-Type rides with a STRING `data` (ONODE-46, 9 Nov 2026): Playwright
# JSON-encodes that string, so `data: "{bad"` goes out as the valid JSON `"{bad"` and the route
# answers its own validation error. Artemis read the four red rows as an app defect; the app
# answered the real bytes correctly (400 "request body must be valid JSON"). Raw bytes are a Buffer.
_JSON_CT = re.compile(r"""["']content-type["']\s*:\s*["'][^"']*json""", re.IGNORECASE)
_STRING_DATA = re.compile(r"""\bdata\s*:\s*(?:["'`]|[A-Za-z_]\w*\s*\()""")


def raw_string_json_bodies(spec_text: str) -> list:
    """Request option blocks that send a JSON Content-Type with `data:` given as a string literal
    or a string-returning call — what Playwright re-encodes. `Buffer.from(...)` is the raw form."""
    out = []
    for m in re.finditer(r"\.(?:post|put|patch|fetch|delete)\(\s*[^,]+,\s*\{", spec_text):
        depth, j = 1, m.end()
        while j < len(spec_text) and depth:
            depth += {"{": 1, "}": -1}.get(spec_text[j], 0)
            j += 1
        block = spec_text[m.end():j]
        dm = _STRING_DATA.search(block)
        if _JSON_CT.search(block) and dm and not re.match(r"data\s*:\s*Buffer\.", block[dm.start():]):
            line = spec_text[:m.start()].count("\n") + 1
            out.append(line)
    return out


def _check_spec_fidelity(spec_path: str, workspace: str) -> list:
    """The Playwright twin of _check_csv_fidelity — and the one place the row's WORLD is checked.

    A spec is free-form TypeScript, so nothing forced a row's PreRequisites, Post-Assertions and
    Teardown to become code: a stateful row could be "automated" as one HTTP call and a status
    check, green, with the database never looked at and the external service never stubbed. Robot
    had keywords for both (DatabaseLibrary, Arm Mock Expectation); Playwright had a sentence. The
    helpers now live in the QA repo (resources/playwright/fixtures.ts: `db`, `mock`) and this
    holds every case to its row: SQL in the row → the case uses `db`, a query in Post-Assertions →
    it reads (`db.value` / `db.rows`), a `Mock …` in PreRequisites → it calls `mock.arm(`.
    Plus the Robot checks: every CaseID automated, no moved status, every detail and body field."""
    ticket = re.sub(r"\.(spec|test)\.[cm]?[jt]sx?$", "", os.path.basename(spec_path), flags=re.I)
    csv_path = os.path.join(workspace, "test_designs", f"{ticket}.csv")
    if not os.path.exists(csv_path):
        return []
    try:
        with open(spec_path, encoding="utf-8") as f:
            spec_text = f.read()
        expectations = _csv_expectations(csv_path)
    except Exception as e:                      # a parse failure must not block delivery
        logger.warning(f"spec fidelity check skipped: {e}")
        return []
    cases = _spec_cases(spec_text)
    # hooks (beforeEach/afterEach) serve every case in the file
    shared = "\n".join(re.findall(r"test\.(?:before|after)Each\([\s\S]*?\n\s*\}\);", spec_text))

    problems = []
    for line in raw_string_json_bodies(spec_text):
        problems.append(f"line {line}: a JSON Content-Type with `data:` as a STRING — Playwright JSON-encodes "
                        f"that string, so the server receives a valid JSON string, never the bytes you wrote "
                        f"(`data: \"{{bad\"` arrives as `\"{{bad\"`). Send raw bytes: `data: Buffer.from(\"{{bad\")`. "
                        f"Until then a red row here is the TEST, not the app.")
    # the other direction: a test whose row is no longer in the CSV (a retired row — ONODE-32 r8,
    # 8 Nov 2026: Athena retired TC-011, its test stayed on QA main, and the round said "green")
    for case_id in sorted(set(cases) - set(expectations)):
        problems.append(f"{case_id}: a test in the spec with no row in test_designs/{ticket}.csv — "
                        f"the row was retired or never existed; delete the test (the CSV is the spec)")
    for case_id, want in expectations.items():
        body = cases.get(case_id)
        if body is None:
            problems.append(f"{case_id}: in the CSV but not in the spec — every CaseID must be a "
                            f"test whose title starts with it")
            continue
        scope = body + "\n" + shared
        got = set(re.findall(r"status\(\)\s*\)\s*\.toBe\(\s*(\d{3})", body))
        if want["statuses"] and got and not (got & want["statuses"]):
            problems.append(f"{case_id}: the CSV expects HTTP {'/'.join(sorted(want['statuses']))} "
                            f"but the test asserts {'/'.join(sorted(got))} — and never the expected one")
        for detail in want["details"]:
            if detail not in spec_text:
                problems.append(f"{case_id}: the CSV expects the error detail '{detail}' — that "
                                f"string appears nowhere in the spec")
        for key in sorted(want["body_keys"] - {"detail"}):
            if key not in spec_text:
                problems.append(f"{case_id}: the CSV requires '{key}' in the response body — the "
                                f"spec never looks at that field")
        # the VALUE the row states, in this case's own test (ONODE-23 TC-015, 8 Nov 2026: the row
        # said price 500, the test asserted the app's 1500 and called the row the defect — a test
        # that disagrees with its row is a dispute, never a quiet rewrite)
        for key, values in sorted((want.get("body_values") or {}).items()):
            if key == "detail":
                continue
            # only where a value is ASSERTED: a matcher line (.toBe / .toEqual / .toMatchObject /
            # .toContain …) or an object literal's `key: value`, comments stripped — the 500 that
            # TC-015's comment and assertion message quoted is not an assertion of 500
            code = re.sub(r"//[^\n]*", "", body)
            # a line that IS a string (an expect() message argument) asserts nothing
            asserting = "\n".join(ln for ln in code.splitlines()
                                  if not ln.lstrip().startswith(('"', "'", "`"))
                                  and re.search(r"\.to[A-Z]\w*\(|\b\w+\s*:\s*\S", ln))
            if not any(re.search(r"(?<![\w.])" + re.escape(v) + r"(?![\w.])", asserting) for v in values):
                problems.append(f"{case_id}: the CSV expects {key} = {sorted(values)[0]!r} but this test never "
                                f"asserts that value — if the row is wrong, dispute it (dispute_test_row); "
                                f"never assert a different value than the row")
        # an expectation guarded by a condition proves nothing: it passes whether or not the
        # behaviour happens (ONODE-23 TC-014: "IF the app answers 503 it carries the detail")
        if re.search(r"\bif\s*\([^)]*status\(\)", body):
            problems.append(f"{case_id}: the test asserts under an `if (...status()...)` — a conditional "
                            f"expectation passes whatever the app does. Assert the row's status "
                            f"unconditionally, or dispute the row if the stack cannot produce it")
        if (want["sql_pre"] or want["sql_teardown"]) and "db." not in scope:
            problems.append(f"{case_id}: the row seeds/cleans the database (Execute SQL) but the "
                            f"test never uses the `db` fixture — its world is not set up")
        if want["sql_post"] and not re.search(r"db\.(value|rows)\(", body):
            problems.append(f"{case_id}: the row's Post-Assertions query the database but the test "
                            f"never reads it (`db.value(...)` / `db.rows(...)`) — the HTTP answer "
                            f"alone does not prove the row was stored")
        if want["mock"] and "mock.arm(" not in scope:
            problems.append(f"{case_id}: the row arms an external reply (Mock …) but the test never "
                            f"calls `mock.arm(...)` — the app talks to an unstubbed service")
        if want.get("sql_accepted"):
            if "db.exec(" not in body:
                problems.append(f"{case_id}: the CSV's Steps are a direct write the database accepts "
                                f"(SQL accepted) — the test never makes it: `await db.exec(...)`")
            if re.search(r"\.rejects\.", body):
                problems.append(f"{case_id}: the CSV says the database ACCEPTS this write — the test "
                                f"expects it to be refused (`.rejects`). Await the write and assert its "
                                f"Post-Assertions; if the row is wrong, dispute it (dispute_test_row)")
        for name in want.get("constraints", []):
            if name not in body:
                problems.append(f"{case_id}: the CSV expects the constraint '{name}' to refuse the "
                                f"write — the test never names it, so ANY database error (a typo, "
                                f"a missing column) would pass. Assert the rejection carries it: "
                                f"`await expect(db.exec(...)).rejects.toThrow(/{name}/)`")
        # a Layout row: the test sets the row's viewport and measures every check the one way
        # core/layout_checks.MEASURE names (scrollWidth, boundingBox, backgroundColor, toBeVisible)
        if want.get("layout"):
            from core.layout_checks import spec_gaps
            missing = spec_gaps(scope, *want["layout"])
            if missing:
                problems.append(f"{case_id}: the CSV's Layout row is not measured by the test — it never "
                                + "; never ".join(missing)
                                + ". A layout check the test does not measure cannot go red.")
        # a UI row (6 Nov 2026): every shown text is in the test, and every hidden text has a
        # visibility assertion of its own (toBeHidden / not.toBeVisible) — one per hidden text
        for text in want.get("screen", []):
            from core.live_page import has_placeholder, placeholder_regex
            if has_placeholder(text):
                # a value that changes by itself (DECO-86 TC-008 "เจอ {n} ชิ้น"): the words around it are in
                # the test, asserted as a pattern — never the literal placeholder, never one example value
                fixed = [f for f in re.split(r"\{[^{}\s]{1,12}\}", text) if f.strip()]
                if any(f.strip() not in body for f in fixed) or not re.search(r"RegExp\(|toHaveText\(\s*/|getByText\(\s*/|toContainText\(\s*/", body) \
                        or any(q + text + q in body for q in ("'", '"', "`")):
                    problems.append(f"{case_id}: the CSV says the screen shows '{text}' — a value that changes by "
                                    f"itself: assert it as a pattern, e.g. getByText(/{placeholder_regex(text)}/)")
            elif text not in body:
                problems.append(f"{case_id}: the CSV says the screen shows '{text}' — the test never "
                                f"mentions it (assert it with getByText / toHaveText)")
        hides = want.get("screen_hides", [])
        if hides:
            n = len(re.findall(r"\.toBeHidden\(|\.not\.toBeVisible\(", body))
            if n < len(hides):
                problems.append(f"{case_id}: the CSV says the screen hides {hides} — the test has {n} "
                                f"visibility-absence assertion(s) for {len(hides)} hidden text(s). Assert each "
                                f"with `toBeHidden()` or `not.toBeVisible()` (never the `hidden` attribute).")
    # VISIBILITY IS WHAT THE USER SEES, NOT AN ATTRIBUTE. ONODE-24 (6 Nov 2026): the page set
    # `buyEl.hidden = true` and its CSS `.buy { display:inline-block }` overrode the attribute, so
    # the buy button sat on every error screen. Artemis's first spec said `toBeHidden()` — red,
    # correctly — and her next version said `toHaveAttribute("hidden", "")`: green, and the
    # proposed baselines carried the defect for a person to find. An attribute check proves
    # nothing about the screen; the row's "shows / does not show" is answered only by
    # `toBeVisible()` / `toBeHidden()` / `not.toBeVisible()`.
    try:
        from core.live_page import spec_mask_gaps
        from core.tools.apollo_client import get_design_contract
        _ui = (get_design_contract(ticket) or {}).get("ui") or {}
        problems += [f"screenshots: {g}" for g in spec_mask_gaps(spec_text, _ui)]
    except Exception:  # noqa: BLE001 — no contract readable = no ui to judge the pictures by
        pass
    for m in re.finditer(r"toHaveAttribute\(\s*['\"]hidden['\"]", spec_text):
        line = spec_text.count("\n", 0, m.start()) + 1
        owner = next((cid for cid, b in cases.items() if m.group(0) in b), "a helper")
        problems.append(f"{owner}: line {line} asserts the `hidden` ATTRIBUTE — CSS can show an "
                        f"element that carries it (ONODE-24's buy button did exactly that). "
                        f"Assert what the user sees: `toBeHidden()` or `not.toBeVisible()`.")
    return problems


def _iter_repo_artifacts(workspace: str, ticket: str, include_csv: bool):
    """(relative_path, text) for every OTHER ticket's suite — and CSV when asked."""
    roots = [(os.path.join(workspace, "tests"), ".robot")]
    if include_csv:
        roots.append((os.path.join(workspace, "test_designs"), ".csv"))
    for root_dir, suffix in roots:
        for root, _, files in os.walk(root_dir):
            for name in files:
                if not name.endswith(suffix) or os.path.splitext(name)[0] == ticket:
                    continue
                path = os.path.join(root, name)
                try:
                    with open(path, encoding="utf-8-sig" if suffix == ".csv" else "utf-8") as f:
                        yield os.path.relpath(path, workspace).replace("\\", "/"), f.read()
                except Exception:
                    continue


def _load_contract(ticket: str):
    """The card's design contract as the KB serves it (None when unpublished or unreachable).
    Artemis works in the QA repo; the contract lives in the DEV repo (.olympus/contracts/) and
    reaches her through the KB (core/contract_store.py)."""
    from core.tools.apollo_client import get_design_contract
    return get_design_contract(ticket)


def _check_retired_fields(robot_path: str, workspace: str) -> list:
    """A card that RETIRES something leaves every older artifact still using it red.

    Two shapes, one lesson learned twice:

    `retired_request_fields` — PLRS-81 replaced start_time/end_time/overnight with
    start_at/end_at. Its own suite went 19/19 green and was delivered, and the next Jenkins run
    came back UNSTABLE with 61 cases failing across PLRS-5/12/47/55/73, all still posting the
    retired names.

    `retired_ui_text` — PLRS-103 renamed the heading 'สมัคร Owner' and deleted the
    'คัดพิกัดจาก Google Maps' link. Hephaestus dutifully updated the app's own unit tests, the PR
    was reviewed and merged, and Jenkins #66 came back UNSTABLE at 446/448: PLRS-49 and PLRS-98
    still asserted the old copy. Nobody asked which OTHER suite reads that text, because the
    suites live in a different repo and nothing in the PR showed them.

    Both are invisible to every other gate for the same reason — each one only ever looks at the
    ticket in hand. So this check runs repo-wide. UI text is matched in the CSVs too: the CSV is
    the specification the suite is checked against, so migrating only the .robot would leave the
    suite contradicting its own design and the fidelity gate would refuse the next delivery.
    """
    ticket = os.path.splitext(os.path.basename(robot_path))[0]
    try:
        contract = _load_contract(ticket)
        if not isinstance(contract, dict):
            return []
        retired_fields = contract.get("retired_request_fields") or []
        retired_text = contract.get("retired_ui_text") or []
    except Exception as e:
        logger.warning(f"retired-declaration check skipped: {e}")
        return []
    if not retired_fields and not retired_text:
        return []

    problems = []

    if retired_fields:
        for rel, text in _iter_repo_artifacts(workspace, ticket, include_csv=False):
            hits = sorted({f for f in retired_fields if re.search(rf"\b{re.escape(f)}\s*=", text)})
            if hits:
                problems.append(f"{rel} still sends {', '.join(hits)}")

    if retired_text:
        # Substring, not word-boundary: this is page copy, often Thai, and often a phrase.
        for rel, text in _iter_repo_artifacts(workspace, ticket, include_csv=True):
            hits = sorted({s for s in retired_text if s and s in text})
            if hits:
                quoted = ", ".join(f"'{h}'" for h in hits)
                problems.append(f"{rel} still asserts {quoted}")

    return problems


def run_project_checks() -> str:
    """รันด่านที่ repo ปลายทางประกาศไว้เองใน .olympus/gates.json

    ทำไมต้องมี (21 ต.ค. 2026): `run_robot_test` เป็นตัวรันเทสต์ตัวเดียวที่ Artemis มี
    มันจึงทำงานได้เฉพาะโปรเจกต์ที่เทสต์เป็น Robot Framework — โปรเจกต์อย่าง
    secret_of_babylon_II ที่เทสต์เป็น `node --test` กับ Godot headless นั้น Artemis
    แตะไม่ได้เลย ต่อให้ deploy ให้มันก็ยังรันอะไรไม่ได้ ผลคือครึ่งขวาของท่อ
    (Hermes -> Artemis) มืดสนิทสำหรับโปรเจกต์ที่ไม่ใช่ Python/Robot

    ทำไมไม่เปิด run_command ดิบให้ LLM: shell ที่ไม่มีขอบเขตในมือ agent คือสิ่งที่
    ด่านทั้งหมดในระบบนี้พยายามกันอยู่ `.olympus/gates.json` (afa88c5) แก้ปัญหานี้ไปแล้ว
    ด้วยหลักที่ถูก — **repo เป็นคนบอกว่าจะรันอะไร ไม่ใช่ agent เป็นคนเลือก** ตัวนี้จึงเป็น
    แค่ปากทางให้ Artemis เรียกกลไกเดิม ไม่ได้สร้างช่องทางใหม่ และใช้ด่านชุดเดียวกับที่
    บล็อก create_pr ของ Hephaestus และที่ Claude รันก่อน merge — ผลจึงเทียบกันได้ตรงๆ

    คืนรายงานเดียวกับ `python -m core.tools.repo_gates` · repo ที่ไม่ประกาศด่าน
    จะได้คำตอบว่า "ไม่ประกาศ" ตรงๆ ไม่ใช่คำว่าผ่าน
    """
    from core.tools.repo_gates import run_repo_gates, format_gate_report
    global _LAST_GATES_STARTED
    workspace = settings.AGENT_WORKSPACE
    started = time.time()
    _LAST_GATES_STARTED = started          # propose_baselines proposes only THIS run's pictures
    try:
        # the card's own suite folder always runs, whatever the diff says (a when_changed gate
        # skipped ONODE-14's revision round because its flows were already on the branch)
        res = run_repo_gates(workspace, always_under=_own_suite_dirs(workspace))
    except ValueError as e:                      # gates.json อ่านไม่ออก = ดังไว้ก่อน
        return f"❌ {e}"
    if not res.get("declared"):
        return (f"⚠️ repo นี้ไม่ได้ประกาศด่านไว้ใน .olympus/gates.json — "
                f"ไม่มีอะไรให้รัน (นี่ไม่ใช่ 'ผ่าน') ใช้ run_robot_test ถ้าเป็นโปรเจกต์ Robot")
    # the report names a passing gate and nothing else; WHICH test files it ran is the evidence
    # that this round's spec was collected at all (ONODE-2: 'PASSED' while the new spec sat outside
    # testDir). The tests-must-pass hook looks for the written spec in this list.
    files = {}
    for r in res.get("results", []):
        if r.get("status") != "passed":
            continue
        for m in re.finditer(r"([\w./\-]+\.(?:spec|test)\.[cm]?[jt]sx?)(?::\d+)?",
                             str(r.get("ran") or r.get("output") or "")):
            f = m.group(1).replace("\\", "/").rsplit("/", 1)[-1]
            files[f] = files.get(f, 0) + 1
    ran = ", ".join(f"{f} ({n} line{'s' if n > 1 else ''})" for f, n in sorted(files.items()))
    report = format_gate_report(res) + (f"\nTest files the passing gates ran: {ran}" if ran else "")
    if not res.get("ok"):
        report += _failures_section(workspace, started)
    if res.get("ok"):
        report += _sync_changed_specs(workspace)
    # every run's verdicts — red ones too — are the latest word on those cases
    report += _sync_run_results(workspace, since=started)
    return report


def _own_suite_dirs(workspace: str) -> list:
    """The folder of the card THIS round works on (tests/<service>/), from the branch name
    (feature/<KEY>-Artemis-…); [] when it cannot be told — then when_changed decides as before."""
    try:
        from core.tools.git_ops import run_git_cmd
        branch = str(run_git_cmd("git rev-parse --abbrev-ref HEAD", cwd=workspace, check=False) or "")
        m = re.search(r"feature/([A-Z][A-Z0-9]+-\d+)-", branch)
        if not m:
            return []
        return [f"tests/{_service_for(m.group(1))}/"]
    except Exception:  # noqa: BLE001 — no folder = no forcing, never a crash
        return []


def _failures_section(workspace: str, since: float) -> str:
    """Every failing test from the JSON reports THIS run wrote — the gate's text is truncated,
    and the red-elsewhere / environment-red judgement needs the whole list (7 Nov 2026)."""
    from core.amend_scope import failures_section
    try:
        from core.agent_context import get_issue_key
        from core.tools.apollo_client import get_design_contract
        key = get_issue_key() or ""
        contract = get_design_contract(key) if key else None
    except Exception:  # noqa: BLE001 — no contract = no SAME CHANGE line, the list as before
        key, contract = "", None
    added = None
    if contract:
        from core.amend_scope import card_added_source
        added = card_added_source(key)
    return failures_section(workspace, since, contract, added)


def _sync_run_results(workspace: str, since: float) -> str:
    """The JSON reports this run wrote (results/playwright/*.json) → TestRun + TestCase.last_status.

    Robot results reach the graph because Jenkins pushes output.xml; a Playwright suite's run of
    record is this gate, and its verdicts went nowhere — every ONODE case read last_status = null
    while green (3 Nov 2026). Only reports written by THIS run count (mtime ≥ its start), so a
    stale file from an earlier run is never re-reported as today's verdict. Best-effort and loud."""
    import glob
    lines = []
    # Playwright's JSON report, and the JUnit XML a Maestro gate writes (results/maestro/<svc>.xml)
    reports = (sorted(glob.glob(os.path.join(workspace, "results", "playwright", "*.json")))
               + sorted(glob.glob(os.path.join(workspace, "results", "maestro", "*.xml"))))
    for path in reports:
        try:
            if os.path.getmtime(path) < since:
                continue
            from tools.sync_test_results import sync_any_results, sync_playwright_results
            r = (sync_playwright_results(path, source="artemis") if path.endswith(".json")
                 else sync_any_results(path, source="artemis"))
            lines.append(f"🕸️ results {os.path.basename(path)}: " + (
                str(r.get("status")) if r.get("success") else f"⚠️ DEGRADED — {str(r.get('error'))[:160]}"))
        except Exception as e:  # noqa: BLE001
            lines.append(f"🕸️ results {os.path.basename(path)}: ⚠️ DEGRADED — {str(e).splitlines()[0][:160]}")
    return ("\n" + "\n".join(lines)) if lines else ""


def _sync_changed_specs(workspace: str) -> str:
    """Green specs this branch changed → TestScript nodes in the KB (tools/sync_test_pipeline).

    run_robot_test has always synced its suite on a green run; a Playwright suite is run through
    the repo's gates instead, and nothing synced it — every ONODE case read as NOT automated in
    the KB while its spec was green on main (3 Nov 2026). Best-effort and loud, like the Robot
    path: a failed sync never turns a green run red, and never reads as a success."""
    from core.tools.git_ops import run_git_cmd
    try:
        changed = run_git_cmd("git diff --name-only origin/main", cwd=workspace).splitlines()
        changed += run_git_cmd("git ls-files --others --exclude-standard", cwd=workspace).splitlines()
    except Exception as e:  # noqa: BLE001
        return f"\n🕸️ KB sync: ⚠️ skipped — cannot list this branch's changes ({str(e)[:120]})"
    lines = []
    for rel in sorted({c.strip().replace("\\", "/") for c in changed if c.strip()}):
        from core.suite_files import flow_case
        m = re.match(rf"({TICKET_KEY})\.(?:spec|test)\.[cm]?[jt]sx?$", rel.rsplit("/", 1)[-1])
        flow = flow_case(rel)          # a Maestro flow: one file per case (11 Nov 2026)
        if not (m or flow) or not os.path.isfile(os.path.join(workspace, rel)):
            continue
        try:
            from tools.sync_test_pipeline import sync_flow_pipeline, sync_spec_pipeline
            res = (sync_flow_pipeline(os.path.join(workspace, rel)) if flow
                   else sync_spec_pipeline(m.group(1), os.path.join(workspace, rel)))
            ok = res.get("success") if isinstance(res, dict) else bool(res)
            lines.append(f"🕸️ KB sync {rel}: {'OK' if ok else '⚠️ DEGRADED — ' + str(res)[:160]}")
        except Exception as se:  # noqa: BLE001
            lines.append(f"🕸️ KB sync {rel}: ⚠️ DEGRADED — {str(se).splitlines()[0][:160]}")
    return ("\n" + "\n".join(lines)) if lines else ""




def _is_test_file(path) -> bool:
    """A suite file of any supported stack — writing one invalidates the last green run."""
    # one definition for every stack, Maestro flows included (core/suite_files, 11 Nov 2026)
    from core.suite_files import is_suite_file
    return is_suite_file(path)


def run_k6(script_path: str) -> str:
    """Run this card's k6 script against the project's deployed QA stack (deploy.url).

    k6's own threshold verdict decides: thresholds are the contract's performance budgets
    (core/perf_budget). The script must carry every budget verbatim before it may run — a script
    that checks something weaker cannot produce a pass."""
    from core import perf_budget as pb
    from core.agent_context import get_issue_key
    from core.roles import declared_project
    workspace = settings.AGENT_WORKSPACE
    full = script_path if os.path.isabs(script_path) else os.path.join(workspace, script_path)
    if not os.path.isfile(full):
        return f"❌ k6 script not found: {script_path}"
    key = (get_issue_key() or "").upper()
    contract = _load_contract_for(key) if key else None
    problems = pb.script_problems(open(full, encoding="utf-8").read(), contract)
    if problems:
        return ("❌ k6 NOT RUN — the script does not carry the contract's budgets:\n- "
                + "\n- ".join(problems))
    # the project's own PERF stack when it declares one (core/environments) — a load test on the
    # functional stack measures the other tests as much as the code, and disturbs them
    from core import environments as envs
    perf = envs.env_for(key, "perf") if key else None
    deploy = (declared_project(key) or {}).get("deploy") or {}
    base = (perf or {}).get("url") or (deploy.get("url") if isinstance(deploy, dict) else None)
    if not base:
        return (f"❌ k6 NOT RUN — {key or 'this card'}'s project declares no deploy.url in "
                f".olympus/project.json; there is no QA stack to measure.")
    with envs.exclusive("perf") as held:
        if not held:
            return f"❌ k6 NOT RUN — {held.why}"
        mock = (perf or {}).get("mock_url") or (deploy.get("mock_url") if isinstance(deploy, dict) else None)
        res = pb.run(full, base, mock_url=mock)
    # EVERY run is kept — the measured numbers, not only the verdict (core/perf_results): before,
    # the summary lived in a temp folder and a trend could never be read (19 Nov 2026)
    from core import perf_results as pr
    rec = pr.record(key, full, base, pb.budgets(contract), res)
    lines = [f"  {'✅' if ok else '❌'} {metric}: {expr}"
             for metric, t in res["thresholds"].items() for expr, ok in t.items()]
    lines += [f"  📈 {b['endpoint']}: p95 {b.get('p95_ms')} ms (budget {b.get('p95_budget_ms')}), "
              f"error rate {b.get('error_rate')}, {b.get('requests')} requests" for b in rec["budgets"]]
    lines.append(f"  🗂️ kept as {rec['id']} (logs/perf/runs.jsonl · Postgres perf_runs · KB PerfRun)")
    empty = pr.unmeasured(rec)
    if empty:
        # k6 passes a threshold that saw no request (ONODE-76, 21 Nov 2026): green, measuring nothing
        res = dict(res, ok=False)
        lines.append(f"  ❌ measured NOTHING for {', '.join(empty)}: 0 requests carried its tag — its scenario "
                     f"never sent one (a setup() that seeded nothing, a scenario that returns early). k6 calls "
                     f"that held; it is not. Make the seed unique per run and fail() when there is nothing "
                     f"to measure.")
    head = "⚡ k6 PASSED — every budget held" if res["ok"] else "⚡ k6 FAILED"
    return f"{head} (exit {res.get('rc')}, target {base})\n" + "\n".join(lines) + \
        ("" if res["ok"] else f"\n--- k6 output (tail) ---\n{res['output'][-1500:]}")


def _orphan_tests(workspace: str, key: str) -> list:
    """CaseIDs tested in the card's own spec(s) that its CSV no longer has. [] when unknown."""
    import glob
    csv_path = os.path.join(workspace, "test_designs", f"{key}.csv")
    if not key or not os.path.exists(csv_path):
        return []
    try:
        rows = set(_csv_expectations(csv_path))
    except Exception:  # noqa: BLE001
        return []
    out = set()
    for spec in glob.glob(os.path.join(workspace, "tests", "*", f"{key}.spec.*")):
        try:
            with open(spec, encoding="utf-8") as f:
                out |= set(_spec_cases(f.read())) - rows
        except OSError:
            continue
    return sorted(out)


NOTHING_TO_PUBLISH = "✅ NOTHING TO PUBLISH"


def _nothing_to_publish(workspace: str) -> bool:
    """The branch is identical to origin/main — nothing committed, nothing changed. Verified by
    git, never taken from the summary's words."""
    try:
        from core.tools.git_ops import run_git_cmd
        run_git_cmd("git fetch --quiet origin", cwd=workspace, check=False)
        ahead = str(run_git_cmd("git rev-list --count origin/main..HEAD", cwd=workspace, check=False)).strip()
        dirty = str(run_git_cmd("git status --porcelain", cwd=workspace, check=False)).strip()
        return ahead == "0" and not dirty
    except Exception:  # noqa: BLE001
        return False


def _round_verdict(summary, status, ran_green: bool) -> str:
    """The round's result as the chain must read it: a pass only when the latest suite run passed
    and the agent did not itself report blocked/failed. Anything else is prefixed ⛔ — the chain's
    _ok() reads a leading ⛔ as a failure (ONODE-14: status "blocked", 11/12 flows red, recorded
    as tests.passed because the summary never used the word BLOCKED)."""
    summary = str(summary or "")
    said = str(status or "").strip().lower()
    if summary.lstrip().startswith("⛔"):
        return summary
    if not ran_green or said in ("blocked", "failed", "fail", "red", "stopped"):
        why = "its latest suite run did not pass" if not ran_green else f"it reported status '{said}'"
        return f"⛔ NOT A PASS — {why}: {summary}"
    return summary


def _load_contract_for(key: str):
    try:
        from core.tools.apollo_client import get_design_contract
        return get_design_contract(key)
    except Exception:  # noqa: BLE001
        return None


def run_robot_test(file_path: str) -> str:
    """Executes Robot Framework tests."""
    workspace = settings.AGENT_WORKSPACE

    if not os.path.isabs(file_path):
        file_path = os.path.join(workspace, file_path)

    if not os.path.exists(file_path):
        return f"❌ Error: Test file '{file_path}' not found."

    # 💡 1. เติม --console dotted เพื่อให้ Log สั้น กระชับ และไม่รก
    # ⚠️ ใช้ python ของ workspace .venv (git_setup ติดตั้ง robot ครบจาก requirements ของ QA repo) —
    # ห้ามใช้ bare `python` เพราะมันไป resolve เป็น system python ที่ไม่มี robot → รันวนไม่จบ.
    # fallback = sys.executable (Olympus .venv ก็มี robot) เผื่อ workspace .venv ยังไม่ถูกสร้าง.
    _venv_py = os.path.join(workspace, ".venv", "Scripts", "python.exe") if os.name == "nt" \
        else os.path.join(workspace, ".venv", "bin", "python")
    _py = _venv_py if os.path.exists(_venv_py) else sys.executable
    cmd = f'"{_py}" -m robot -d results --console dotted "{file_path}"'
    logger.info(f"⚡ Executing Robot: {cmd}")

    output = run_command(cmd, cwd=workspace, timeout=600)

    # 💡 2. เปลี่ยนมาใช้ Negative Index [-1000:] เพื่อดึง "ส่วนท้ายสุด" ของ Log มาให้ AI อ่าน
    if " 0 failed" in output and " 0 passed" not in output:
        clean_output = output.replace("✅ Command Success:\n", "")

        # ── AUTO-DELIVERY (deterministic): all tests green → commit+push+PR happens HERE,
        # zero LLM steps — same rationale as Athena's save_test_design (mechanical git
        # choreography wastes model steps and invites ordering mistakes). ────────────────
        ticket = os.path.splitext(os.path.basename(file_path))[0]

        # Green is necessary, not sufficient — a suite can be green because it agrees
        # with the CSV, or because it was rewritten to agree with the app.
        fidelity = _check_csv_fidelity(file_path, workspace)
        if fidelity:
            return ("🛑 Tests are green but they do NOT assert what the CSV says. NOT delivered.\n\n"
                    + "\n".join(f"  ❌ {p}" for p in fidelity)
                    + "\n\nThe CSV is the specification and it does not move. If the app answers "
                      "something else, that is the FINDING — write the assertion the CSV asks for, "
                      "let the test go red, and report which case failed and what the app returned "
                      "instead. A green test that asserts the bug hides it from everyone downstream.\n"
                      "If you believe the CSV itself is wrong, say so in task_complete and stop — "
                      "do not edit the expectation to make the run pass.")

        # Green for THIS ticket is still not enough: whatever the card retires — a request field
        # or a piece of page copy — takes older artifacts down with it, and only a repo-wide look
        # can see that.
        stranded = _check_retired_fields(file_path, workspace)
        if stranded:
            return ("🛑 This suite is green, but the card retires things that other suites (or "
                    "their CSVs) still use. Delivering now hands Jenkins a red regression run. "
                    "NOT delivered.\n\n"
                    + "\n".join(f"  ❌ {p}" for p in stranded)
                    + "\n\nEvery artifact listed must be migrated to the new field name or new "
                      "wording, or retired if the card retires the rule it tests. Migrate the "
                      "CSV and the .robot TOGETHER — fixing only the suite leaves it "
                      "contradicting its own design, and the fidelity gate will refuse the next "
                      "delivery. Report this in task_complete with the list — do not delete a "
                      "suite whose behaviour is still in the contract just to make the count "
                      "green.")

        delivery = []
        try:
            from core.tools.git_ops import run_git_cmd
            branch = run_git_cmd("git rev-parse --abbrev-ref HEAD", cwd=workspace).strip()
            if branch in ("main", "master", "production", "HEAD"):
                import uuid as _uuid
                branch = f"feature/{ticket}-Artemis-auto_{_uuid.uuid4().hex[:8]}"
                run_git_cmd(f"git checkout -b {branch}", cwd=workspace)
                delivery.append(f"🌿 was on a protected branch → created {branch}")
            delivery.append(str(git_commit(f"Add {ticket} robot test suite (all tests green)")))
            delivery.append(str(git_push()))
            delivery.append(str(create_pr(
                f"Add robot tests for {ticket}",
                f"Robot suite for {ticket} — auto-delivered after a fully green run.")))
        except Exception as ge:
            delivery.append(f"⚠️ Auto-delivery failed: {ge} — deliver manually: "
                            f"git_commit → git_push → create_pr.")

        # The suite goes into the graph as part of delivery, for the same reason the CSV does:
        # sync_robot_pipeline had no trigger, so which cases are AUTOMATED was whatever someone
        # last remembered to sync. Best-effort and loud — a failed sync must not lose a green
        # suite that is already pushed, but it must never be mistaken for a successful one.
        try:
            from tools.sync_test_pipeline import sync_robot_pipeline
            res = sync_robot_pipeline(ticket, file_path)  # already absolute by here
            ok = res.get("success") if isinstance(res, dict) else bool(res)
            delivery.append(f"🕸️ KB sync: {'OK' if ok else '⚠️ DEGRADED — ' + str(res)[:200]}")
        except Exception as se:
            delivery.append(f"🕸️ KB sync: ⚠️ DEGRADED — {str(se).splitlines()[0][:200]}. The suite "
                            f"is green and pushed; run tools/sync_test_pipeline for {ticket} "
                            f"before trusting the dashboard's automation coverage.")

        return (f"✅ Tests Passed:\n...{clean_output[-1000:]}\n"
                + "\n".join(delivery)
                + "\n👉 Delivery (commit+push+PR) was AUTOMATIC. If a PR URL appears above, the "
                  "job is DONE — call task_complete now.")
    else:
        return f"❌ Tests Failed:\n...{output[-1500:]}"


def install_package_wrapper(package_name: str) -> str:
    return run_command(f"{sys.executable} -m pip install {package_name}")


# ✅ Wrapper สำหรับค้นหา RAG
def search_robot_syntax_wrapper(query: str, k: int = 5) -> str:
    """Searches the Vector DB for Robot Framework keywords and syntax."""
    return search_robot_keywords(query, k=k)


_LAST_GATES_STARTED = 0.0


def _git_ignored(workspace: str, rels: list) -> list:
    """[(rel, 'file:line:pattern'), …] for the paths git would ignore (`git check-ignore -v`)."""
    import subprocess
    if not rels:
        return []
    try:
        r = subprocess.run(["git", "check-ignore", "-v", "--", *rels], cwd=workspace,
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return []
    out = []
    for line in (r.stdout or "").splitlines():
        rule, _, path = line.partition("\t")              # "<file>:<line>:<pattern>\t<path>"
        pattern = rule.rsplit(":", 1)[-1]
        if path and not pattern.startswith("!"):          # -v reports a negation match too — not ignored
            out.append((path.replace("\\", "/"), rule))
    return out


def propose_baselines(issue_key: str = "") -> str:
    """Visual regression (5 Nov 2026): copy the screenshots THIS round wrote that have no baseline
    yet into the repo's baselines folder, so they ride the PR for a person to approve. New pictures
    only — an existing baseline is never replaced here (that is `python -m tools.visual_approve`,
    a human's act), and git_commit refuses a modified one (tool.visual_baseline_immutable)."""
    from core import visual
    workspace = settings.AGENT_WORKSPACE
    try:
        gates = visual.load_visual(workspace)
    except ValueError as e:
        return f"❌ {e}"
    if not gates:
        return "⚠️ this repo declares no visual gate (.olympus/gates.json \"visual\") — nothing to propose"
    key = (issue_key or "").strip().upper()
    since = _LAST_GATES_STARTED
    names = None
    if key:
        names = {n for g in gates for n in visual.shots_of(workspace, g, since) if n.upper().startswith(key + "-")}
        if not names:
            return f"⚠️ no screenshot named {key}-<CaseID>.png written by this round's run_project_checks — run the suite first"
    res = visual.approve(workspace, names=names, overwrite=False, since=since)
    # A proposal git cannot see is not a proposal (5 Nov 2026, ONODE-14 #235: this said ✅ 11 times
    # while the QA repo's `.gitignore` `*.png` kept every picture out of the commit, and the PR
    # carried none). Ask git, name the rule, and withdraw the copies — un-ignoring the baselines
    # folder is the repo's (a person's) change, not the test's.
    ignored = _git_ignored(workspace, res["added"])
    if ignored:
        for rel in res["added"]:
            try:
                os.remove(os.path.join(workspace, rel))
            except OSError:
                pass
        folders = sorted({os.path.dirname(r) for r in res["added"]})
        return (f"❌ proposed nothing: the repo's .gitignore ignores the baselines — "
                + "; ".join(f"{rel} ← {rule}" for rel, rule in ignored[:3])
                + f" — a commit would not carry them. The repo must un-ignore its baselines folder "
                  f"(`!{folders[0]}/**` after the `*.png` line in .gitignore) — a repo change for a "
                  "person, not this card; report it in task_complete and do not edit .gitignore.")
    # THE PICTURE IS CHECKED AGAINST ITS ROW before it is proposed (6 Nov 2026, tool.visual_review):
    # ONODE-24's first 13 baselines carried the buy button on every error screen — a person found
    # it in the PR after every gate was green. The VLM is asked which of the row's `Screen shows`
    # / `Screen hides` texts it can see; a picture that contradicts its row is withdrawn and named
    # (the app or the test is wrong — never propose evidence of a defect as the reference), an
    # unreviewed one (VLM silent, no screen row) is proposed and flagged for the person.
    review_lines, contradicted = [], []
    if res["added"] and os.getenv("ARTEMIS_VISUAL_REVIEW", "1") != "0":
        from core import visual_review
        csv_path = os.path.join(workspace, "test_designs", f"{key}.csv") if key else ""
        expectations = _csv_expectations(csv_path) if key and os.path.isfile(csv_path) else {}
        verdicts = visual_review.review_baselines(workspace, res["added"], expectations)
        review_lines = visual_review.report(verdicts)
        for v in verdicts:
            if v.get("ok") is False:
                contradicted.append(v["rel"])
                try:
                    os.remove(os.path.join(workspace, v["rel"]))
                except OSError:
                    pass
        res["added"] = [r for r in res["added"] if r not in contradicted]
    # …AND AGAINST ITS DESIGN (tool.visual_design_fidelity, 9 Nov 2026): ONODE-50's pictures carried
    # every word of their rows as plain text where the mockup has an error box and a result card;
    # they became the reference. The mockup's same state is rendered beside the real picture.
    design_lines, mismatch = [], ""
    if res["added"] and key and os.getenv("ARTEMIS_DESIGN_REVIEW", "1") != "0":
        try:
            from core import visual_review
            from core.contract_store import ui_mockup_from_git
            from core.tools.apollo_client import get_design_contract
            contract = get_design_contract(key) or {}
            mockup = ui_mockup_from_git(key)
            ui = contract.get("ui") if isinstance(contract, dict) else None
            if ui and mockup:
                import csv as _csv
                csv_path = os.path.join(workspace, "test_designs", f"{key}.csv")
                covers_of, viewport_of = {}, {}
                if os.path.isfile(csv_path):
                    with open(csv_path, encoding="utf-8-sig") as f:
                        for row in _csv.DictReader(f):
                            cid = str(row.get("CaseID") or "").strip().upper()
                            covers_of[cid] = re.split(r"[,\s]+", str(row.get("Covers") or ""))
                            vp = re.search(r"Viewport\s+(\d+)\s*x\s*(\d+)", str(row.get("Steps") or ""), re.I)
                            if vp:
                                viewport_of[cid] = (int(vp.group(1)), int(vp.group(2)))
                shows_of = {c: (e.get("screen") or []) for c, e in (_csv_expectations(csv_path) or {}).items()} \
                    if os.path.isfile(csv_path) else {}
                arrangement = bool(ui.get("existing_page")) and not ui.get("restyle")
                dv = visual_review.review_design(workspace, res["added"], ui, mockup, covers_of, shows_of,
                                                 arrangement=arrangement, viewport_of=viewport_of)
                for v in dv:
                    name = v.get("case") or os.path.basename(v.get("rel") or "?")
                    if v.get("ok") is True:
                        design_lines.append(f"✅ {name}: follows the mockup's {v['state']!r} state")
                    elif v.get("ok") is False:
                        design_lines.append(f"⛔ {name}: does NOT follow the mockup's {v['state']!r} state — "
                                            + " | ".join(v["differences"][:3]))
                        try:
                            os.remove(os.path.join(workspace, v["rel"]))
                        except OSError:
                            pass
                    else:
                        design_lines.append(f"⚠️ {name}: design not compared — {v.get('error')}")
                mismatch = visual_review.design_mismatch_line(key, dv)
                gone = {v["rel"] for v in dv if v.get("ok") is False}
                res["added"] = [r for r in res["added"] if r not in gone]
        except Exception as e:  # noqa: BLE001 — a review that cannot run approves nothing and blocks nothing
            design_lines.append(f"⚠️ design comparison unavailable: {str(e)[:120]}")
    lines = [f"✅ proposed {len(res['added'])} new baseline(s) for the PR's reviewer: " + ", ".join(res["added"])
             if res["added"] else "ℹ️ no new picture to propose"]
    if review_lines:
        lines.append("Screenshot review (VLM, against each row's Screen shows / hides):")
        lines += [f"  {ln}" for ln in review_lines]
    if design_lines:
        lines.append("Design review (VLM, the picture beside the mockup's same state):")
        lines += [f"  {ln}" for ln in design_lines]
    if mismatch:
        lines.append("⛔ The APP does not follow its design — those pictures were NOT proposed (a reference must "
                     "show the designed screen). This is the developer's to fix, not the test's: do NOT change a "
                     "test or a row. Finish with task_complete, status 'blocked', and put this line in the summary "
                     "VERBATIM (the chain sends it to the developer):\n" + mismatch)
    if contradicted:
        lines.append(f"⛔ {len(contradicted)} picture(s) NOT proposed — they contradict their row: "
                     f"{', '.join(contradicted)}. The app or the test is wrong; find which (read the page, "
                     f"re-check the assertion) and fix it — a reference picture must show what the row says. "
                     f"If the APP is wrong, report it in task_complete as a finding; do not propose that picture.")
    if res["refused"]:
        lines.append(f"⛔ {len(res['refused'])} baseline(s) already exist and were NOT replaced "
                     f"({', '.join(res['refused'][:4])}) — if the screen changed on purpose, say so in "
                     "task_complete; a person accepts the new picture.")
    lines.append("Next: git_commit (the baselines are new files) → push → PR; the reviewer sees the pictures.")
    return "\n".join(lines)


def dispute_test_row(card: str, case_id: str, row_expects: str, run_shows: str, rule: str = "") -> str:
    """The run shows a CSV row's OWN expectation is wrong — say so, never bend the test to the app.

    ONODE-32 r6 (7 Nov 2026): Athena's amended ONODE-8 TC-014 expected '****n6' for the stored
    'txn_6' — her own rule ("****" + the last 2 characters) gives '****_6'. Artemis wrote the test
    as the row said, saw it red, refused to change the expectation (right) and explained it in his
    summary (a sentence the chain cannot read). The chain acted only on RED ELSEWHERE, so the finding
    reached nobody and the next round ran the same wrong row. A dispute is recorded here, ends the
    round as a line the chain routes to Athena's next round, and never counts as a pass."""
    from core.guard_runtime import guard_state as _gs, run_state as _rs
    card = str(card or "").strip().upper()
    case_id = str(case_id or "").strip().upper()
    if not card or not case_id or not str(row_expects or "").strip() or not str(run_shows or "").strip():
        return "❌ dispute_test_row: card, case_id, row_expects and run_shows are all required"
    if "passed" not in _gs("completion.tests_must_pass"):
        return ("❌ dispute_test_row refused: no suite run in this round yet — a dispute rests on what a "
                "RUN showed. Write the test exactly as the row says, run it, then dispute if it is red.")
    workspace = settings.AGENT_WORKSPACE
    csv_path = os.path.join(workspace, "test_designs", f"{card}.csv")
    try:
        import csv as _csv
        with open(csv_path, encoding="utf-8") as f:
            ids = {str(r.get("CaseID") or "").strip().upper() for r in _csv.DictReader(f)}
    except OSError:
        return f"❌ dispute_test_row: no test design CSV for {card} at test_designs/{card}.csv"
    if case_id not in ids:
        return f"❌ dispute_test_row: {card}.csv has no row {case_id} (rows: {', '.join(sorted(ids)[:30])})"
    same = _row_is_the_design(card, case_id, csv_path)
    if same:
        return (f"❌ dispute_test_row refused: {card} {case_id} says exactly what the design says — the ui state "
                f"{same!r} of {card}'s contract shows and hides these same texts. A row that follows its design "
                f"is not wrong because the app differs: if the deployed app shows what the design hides (or "
                f"hides what it shows), that is report_app_defect(case_id, row_expects, app_does). Another "
                f"card's delivered test asserting the old screen does not outrank this card's design. If the design "
                f"itself contradicts the contract's own rules, that is not yours to settle: end the round "
                f"`BLOCKED: contract gap — <the state> vs <the rule>` for a person.")
    disputes = _rs("artemis.csv_disputes").setdefault("rows", [])
    entry = {"card": card, "case_id": case_id, "row_expects": str(row_expects).strip()[:800],
             "run_shows": str(run_shows).strip()[:800], "rule": str(rule or "").strip()[:600]}
    disputes[:] = [d for d in disputes if (d["card"], d["case_id"]) != (card, case_id)] + [entry]
    return (f"✅ Dispute recorded: {card} {case_id}. Keep the test exactly as the row says — the round "
            f"is NOT a pass while it is red. Finish with task_complete: the chain hands every dispute "
            f"to Athena's next round, and the test is rewritten from her corrected row.")


def _row_is_the_design(card: str, case_id: str, csv_path: str) -> str:
    """The ui state whose declared `shows` ⊇ the row's Screen shows and `hides` ⊇ its Screen hides
    (with at least one hidden text) — "" when the row says something the design does not.
    ONODE-53 (9 Nov 2026): the success state HIDES the buy button, the app kept it, and Artemis
    disputed three rows that copied the design verbatim (citing ONODE-50's older test)."""
    try:
        want = (_csv_expectations(csv_path) or {}).get(case_id) or {}
        shows, hides = set(want.get("screen") or []), set(want.get("screen_hides") or [])
        if not hides:
            return ""
        ui = (_load_contract_for(card) or {}).get("ui") or {}
        for screen in ui.get("screens") or []:
            for st in screen.get("states") or []:
                if isinstance(st, dict) and hides <= set(st.get("hides") or []) \
                        and shows <= set(st.get("shows") or []):
                    return str(st.get("name") or "?")
    except Exception:  # noqa: BLE001 — unreadable design = the dispute is judged as before
        return ""
    return ""


def report_app_defect(case_id: str, row_expects: str, app_does: str, card: str = "") -> str:
    """The run shows THIS card's deployed app gets a correct row wrong — the developer's to fix.

    ONODE-53 (9 Nov 2026): TC-012 drove the browser exactly as its row said; the page's showResult()
    set textContent right after innerHTML and wiped the six labelled fields the mockup draws. The row
    was right, the app was wrong, and Artemis's only verb was dispute_test_row — which sent a correct
    row to Athena while the bug reached nobody. Only after a run, only a real row of the CURRENT card
    (another card's red is RED ELSEWHERE), never a pass; the chain hands it to the developer.

    `card`: a row of ANOTHER card that THIS card's contract declares in `modifies.cards` (24 Dec 2026,
    ONODE-94): the row was amended to this card's new behaviour, so when the app fails it the bug is
    this card's code. ONODE-60 TC-022 said "one payment_attempts row, updated to MISMATCH"; the app
    inserted a second row; Artemis could only dispute the (correct) row, the test designer had nothing
    to change, and the chain stopped for a person."""
    from core.guard_runtime import guard_state as _gs, run_state as _rs
    from core.agent_context import get_issue_key
    own = str(get_issue_key() or "").strip().upper()
    other = str(card or "").strip().upper()
    case_id = str(case_id or "").strip().upper()
    if other and other != own:
        try:
            from core.amend_scope import cross_cards
            from core.tools.apollo_client import get_design_contract
            declared = cross_cards(get_design_contract(own) or {})
        except Exception:  # noqa: BLE001
            declared = {}
        if case_id not in {str(x).strip().upper() for x in declared.get(other, [])}:
            return (f"❌ report_app_defect refused: {other} {case_id} is not a row {own}'s contract declares in "
                    f"modifies.cards ({'; '.join(f'{k}: {chr(44).join(v)}' for k, v in sorted(declared.items())) or 'none'}). "
                    f"Another card's red that this card did not amend is RED ELSEWHERE, not a defect of this card.")
    card = other or own
    if not card or not case_id or not str(row_expects or "").strip() or not str(app_does or "").strip():
        return "❌ report_app_defect: case_id, row_expects and app_does are all required (and a card in context)"
    if "passed" not in _gs("completion.tests_must_pass"):
        return ("❌ report_app_defect refused: no suite run in this round yet — a defect rests on what a RUN "
                "showed. Write the test exactly as the row says, run it, then report if it is red.")
    try:
        import csv as _csv
        with open(os.path.join(settings.AGENT_WORKSPACE, "test_designs", f"{card}.csv"), encoding="utf-8") as f:
            ids = {str(r.get("CaseID") or "").strip().upper() for r in _csv.DictReader(f)}
    except OSError:
        return f"❌ report_app_defect: no test design CSV for {card}"
    if case_id not in ids:
        return f"❌ report_app_defect: {card}.csv has no row {case_id}"
    # The defect must be a row of THIS card that the last run shows red. ONODE-60 (16 Nov 2026): the
    # only red was ONODE-12's TC-004 — a row the card's contract declares in modifies.cards and
    # nobody had amended. He reported it as "ONODE-60 TC-004" (the card has a TC-004 of its own, so
    # the id existed), the chain sent the developer a "defect" that was the contract's own new
    # behaviour, and the developer's round ended refusing it.
    red = _gs("completion.tests_must_pass").get("red_by_card") or {}
    mine = {str(x).upper() for x in red.get(card, [])}
    others = {k: v for k, v in red.items() if k != card and v}
    if red and case_id not in mine:
        where = "; ".join(f"{k}: {', '.join(v)}" for k, v in sorted(others.items())) or "none this run names"
        return (f"❌ report_app_defect refused: the last run does not show {card} {case_id} red (red by card — "
                f"{card}: {', '.join(sorted(mine)) or 'none'}; other cards: {where}). An app defect is a row of "
                f"THIS card the run shows red. A red test of ANOTHER card is that card's row: if this card's "
                f"contract changed the behaviour on purpose, the ROW is out of date — "
                f"dispute_test_row(card=<that card>, case_id=<its row>, …) sends it to the test designer.")
    defects = _rs("artemis.app_defects").setdefault("rows", [])
    entry = {"card": card, "case_id": case_id, "row_expects": str(row_expects).strip()[:800],
             "app_does": str(app_does).strip()[:800]}
    defects[:] = [d for d in defects if d["case_id"] != case_id] + [entry]
    return (f"✅ App defect recorded: {card} {case_id}. Keep the test exactly as the row says — the round is "
            f"NOT a pass while it is red. Finish with task_complete: the chain hands it to the developer.")


TOOLS = {
    "get_jira_issue": get_jira_issue,
    "list_files": list_files,
    "read_file": read_file,
    "write_file": write_file,
    "append_file": append_file,
    "git_setup_workspace": git_setup_workspace,
    "git_commit": git_commit,
    "git_pull": git_pull,
    "git_push": git_push,
    "git_refresh_auth": git_refresh_auth,
    "create_pr": create_pr,
    "run_robot_test": run_robot_test,
    "run_project_checks": run_project_checks,
    "run_k6": run_k6,
    "propose_baselines": propose_baselines,
    "dispute_test_row": dispute_test_row,
    "report_app_defect": report_app_defect,
    "install_package": install_package_wrapper,
    "search_robot_syntax": search_robot_syntax_wrapper
}


from core.guard_runtime import run_tool  # noqa: E402  (guardrails run from the role file)


def execute_tool_dynamic(tool_name: str, args: Dict[str, Any]) -> Dict[str, Any]:
    if tool_name not in TOOLS:
        return {"success": False, "output": f"Error: Unknown tool '{tool_name}'"}
    try:
        func = TOOLS[tool_name]
        raw_result = str(func(**args))
        is_success = is_success_output(raw_result)
        return {"success": is_success, "output": raw_result}
    except Exception as e:
        return {"success": False, "output": f"Error executing {tool_name}: {e}"}


# ==============================================================================
# 🧠 SYSTEM PROMPT (ALL RULES INCLUDED + HOLISTIC TESTING UPGRADE)
# ==============================================================================
ROBOT_BLOCK_START = "```" + "robot"
ROBOT_BLOCK_END = "```"


# skills = neutral files + the active stack's slots (agents/artemis/role.md,
# skills/stacks/<stack>/) — see core/roles.py. _SKILLS is the default stack's set.
from core.roles import (load_role as _load_role, prompt_head as _prompt_head,  # noqa: E402
                        skill_texts as _skill_texts, stack_for_task as _stack_for_task)
_SKILLS = _skill_texts("Artemis", _load_role("Artemis").stack.get("default"))


# In native tool-calling mode the file travels inside the call's own `content` argument — the
# provider encodes it, so the reference pattern (a fenced block + "LAST_CODE_BLOCK") that exists
# only because a model cannot hand-write a 250-line file inside JSON text has nothing to fix.
# The output limit is still real, so the batching rule stays.
NATIVE_CONTENT_DELIVERY = """*** ⚡ CONTENT DELIVERY (native tool calls) ***
You call tools directly. Pass the COMPLETE file as the `content` argument of `write_file` /
`append_file` — no Markdown block, no "LAST_CODE_BLOCK" placeholder. A long suite still meets the
output limit: write the first 6-8 cases with `write_file`, then `append_file` the rest in batches of
6-8, then run it. One tool call per turn."""


def build_system_prompt(stack: str = None, native: bool = None) -> str:
    """The system prompt for one stack — role head, neutral protocol, and the stack's
    slots (core/roles.py). Default stack = the prompt this agent always had.
    `native` (default: ARTEMIS_TOOL_MODE) swaps ONLY the content-delivery section."""
    if stack is None:
        stack = _load_role("Artemis").stack.get("default")
    if native is None:
        from core.tool_schema import tool_mode
        native = tool_mode("Artemis") == "native"
    _SKILLS = dict(_skill_texts("Artemis", stack))
    if native:
        _SKILLS["stack-content-delivery.md"] = NATIVE_CONTENT_DELIVERY
    _ROLE_HEAD = _prompt_head("Artemis", stack)
    return f"""
{_ROLE_HEAD}

{_SKILLS["stack-start-protocol.md"]}

*** 🛑 EXECUTION BOUNDARIES (CRITICAL TO PREVENT HALLUCINATION) ***
{_SKILLS["stack-boundary-role.md"]}
2. **THE BOUNDARY**: 
   - You MUST ONLY automate the `CaseID`s present in the CSV. Do NOT invent, assume, or create new test cases based on the Jira Ticket.
   - The CSV is your COMMAND. The Jira Ticket is only your REFERENCE (Dictionary).
3. **HOW TO USE JIRA**: Use `get_jira_issue` ONLY to understand the exact JSON schema shapes, API paths, or SQL table names mentioned abstractly in the CSV. 
{_SKILLS["stack-boundary-resources.md"]}

*** 🛑 CRITICAL RULES ***
{_SKILLS["stack-critical-rules.md"]}
3. **⛔ FIX ON FAIL**: If "❌ Tests Failed", DO NOT COMMIT. Read the error, fix the code, and run again.

{_SKILLS["10-holistic-4-phases.md"]}

{_SKILLS["20-anti-patterns.md"]}

{_SKILLS["stack-file-locations.md"]}

{_SKILLS["stack-workflow.md"]}

*** 🛠️ TOOL SIGNATURES (STRICT) ***
You MUST use these exact argument names — any other argument name FAILS:
1. `get_jira_issue(issue_key)`
2. `git_setup_workspace(issue_key)`
3. `list_files(directory)` / `read_file(file_path)` / `write_file(file_path)` / `append_file(file_path)`
{_SKILLS["stack-tool-signatures.md"]}
6. `git_commit(message)` — fallback only (auto-delivery failed)
7. `git_push()` — fallback only; call with NO arguments (auto-detects the CURRENT branch). NEVER pass a branch name.
8. `create_pr(title, body)` — fallback only; auto-detects the current branch as the PR head. Do NOT pass a branch, `branch_name`, or `source_branch`.
9. `git_pull()` — call with NO arguments (auto-detects current branch). Use if push fails.
10. `dispute_test_row(card, case_id, row_expects, run_shows, rule="")` — when a run shows a CSV row's OWN expectation is wrong (it contradicts the contract's rule or worked example it cites), NEVER change the expectation to match the app: record the dispute (what the row expects, what the run shows, the rule) and finish. Athena's next round corrects the row. Only after a run, only for a row that exists.
11. `report_app_defect(case_id, row_expects, app_does)` — the opposite case: the row is RIGHT (it says what the contract and the mockup say) and THIS card's deployed app does something else. Keep the test as the row says, record what the app does, and finish; the chain hands it to the developer. Never dispute a correct row because the app fails it. For a row of ANOTHER card that this card's contract amends (`modifies.cards`), pass `card="<THAT-KEY>"`: the row says this card's new behaviour, so the app failing it is this card's bug.

{_SKILLS["30-coding-standards.md"]}

{_SKILLS["stack-content-delivery.md"]}

*** 🛡️ ERROR HANDLING STRATEGIES (GIT) ***
- **IF `git_push` or `git_pull` FAILS with "invalid credentials" / "Authentication failed"**:
  Call `git_refresh_auth()` -> retry push/pull immediately.
- **IF `git_push` FAILS with "non-fast-forward" / "rejected"**:
  Call `git_pull()` -> `git_push()` -> `create_pr`.
- **NEVER** pass a branch name to `git_push`/`git_pull`/`create_pr` — the branch was created and checked out by `git_setup_workspace`; these tools auto-detect it.

{_SKILLS["40-debugging-rules.md"]}

{_SKILLS["50-example.md"]}

RESPONSE FORMAT (JSON ONLY + CODE BLOCK):
{{ "action": "tool_name", "args": {{ ... }} }}
"""


SYSTEM_PROMPT = build_system_prompt()



# ==============================================================================
# 🧩 HELPER: PARSERS
# ==============================================================================
def extract_code_block(text: str) -> str:
    matches = re.findall(r"```robot\n(.*?)```", text, re.DOTALL)
    if matches: return matches[-1].strip()
    matches = re.findall(r"```(?:\w+)?\n(.*?)```", text, re.DOTALL)
    for content in reversed(matches):
        cleaned = content.strip()
        if not (cleaned.startswith("{") and "action" in cleaned):
            return cleaned
    return ""


# issue-key prefix -> the shared QA repo's project folder (multi-project layout:
# resources/projects/<svc>/config.robot + tests/<svc>/). The two pilots that predate the manifest
# stay here; any other project declares it in its own repo: .olympus/project.json
# {"qa": {"service": "<folder>"}} (or ARTEMIS_SERVICE_<PREFIX> to override on this machine).
_PROJECT_SERVICE = {"PLRS": "parking_service", "SCRUM": "payment_service"}


def _resumed_suite_note(workspace: str, issue_key) -> str:
    """When the resumed QA branch already carries this card's suite, the round VERIFIES before it
    writes. ONODE-29 r24 (7 Nov 2026): the branch held a green 878-line spec and its open PR; the
    fresh round rewrote the spec whole, every write was cut at the output limit, `--list` refused
    eight syntax errors and the round ended BLOCKED — with a passing suite already on the branch."""
    import glob as _glob
    key = str(issue_key or "").strip().upper()
    if not key:
        return ""
    try:
        from core.tools.git_ops import run_git_cmd
        ahead = str(run_git_cmd("git diff --name-only origin/main...HEAD", cwd=workspace, check=False) or "")
    except Exception:  # noqa: BLE001
        return ""
    mine = [n.strip() for n in ahead.splitlines()
            if n.strip().replace("\\", "/").rsplit("/", 1)[-1].upper().startswith(f"{key}.")
            and re.search(r"\.(spec|test)\.[cm]?[jt]sx?$|\.robot$|\.ya?ml$", n.strip(), re.I)]
    if not mine:
        return ""
    return (f"\n\n♻️ THIS BRANCH ALREADY CARRIES {key}'s SUITE ({', '.join(mine)}). VERIFY BEFORE YOU WRITE: "
            f"your FIRST action is run_project_checks. If it PASSES and every CSV row has its test, the work is "
            f"done — git_push / create_pr only if something is unpushed, then task_complete. Rewrite NOTHING "
            f"that passes; a whole-file rewrite of a long spec is cut at the output limit. If it fails, fix only "
            f"the failing tests (edit in place, or write_file + append_file in batches).")


def _service_for(issue_key: str) -> str:
    """env → the project's own declaration → the legacy table → REFUSED (ValueError).
    The last step used to be "payment_service" for ANY unknown project, then `<prefix>_service`:
    both a guess. ONODE-2 (2 Nov 2026) got `onode_service` while the repo had declared
    `node_demo` — the suite went where no gate ran it and the round reported green."""
    prefix = (issue_key or "").split("-")[0].upper()
    env = (os.getenv(f"ARTEMIS_SERVICE_{prefix}") or "").strip()
    if env:
        return env
    try:
        from core.roles import declared_project
        qa = declared_project(issue_key).get("qa") or {}
        if isinstance(qa, dict) and str(qa.get("service") or "").strip():
            return str(qa["service"]).strip()
    except Exception:  # noqa: BLE001 — a read problem falls back to the table, never to a crash
        pass
    if prefix in _PROJECT_SERVICE:
        return _PROJECT_SERVICE[prefix]
    raise ValueError(
        f"project '{prefix}' declares no QA folder — add \"qa\": {{\"service\": \"<folder>\"}} "
        f"to its .olympus/project.json (or set ARTEMIS_SERVICE_{prefix}). Refusing to guess one: "
        f"a guessed folder is one the repo's gates do not run.")


# ==============================================================================
# 🚀 MAIN LOOP (อัปเกรดให้รองรับ job_id แบบ Athena)
# ==============================================================================
# =============================================================================
# 🧭 THE LOOP AS A GRAPH — shared runtime in core/loop_graph.py (every agent, 1 Nov 2026)
# =============================================================================
# The `for step in range(max_steps):` body below was lifted VERBATIM into _turn(); its exits
# became exceptions (Done / Halt / Next) and the state is packed back from locals in one place.
# A round halted by an external cause (LLM outage, token cap, crash, kill) resumes at the same
# turn: run_artemis_task(task, job_id=<old>, resume=True). See core/loop_graph.py.
from core.loop_graph import Done, Halt, Next, pack_locals  # noqa: E402
from core.loop_graph import run_loop as _run_loop, checkpoint_state as _checkpoint_state  # noqa: E402

_STATE_KEYS = ('history', 'final_result', 'consecutive_write_rejects', 'max_interventions', 'no_action_turns', 'max_no_action')
_EXTRA_KEYS = ('progress',)


def checkpoint_state(job_id: str) -> dict:
    """The saved state of a job (empty dict if none) — for tooling and evals."""
    return _checkpoint_state("artemis", _turn, _STATE_KEYS, job_id, _EXTRA_KEYS)


def _initial_state(task: str, job_id: str, max_steps: int) -> dict:
    _m = re.search(TICKET_KEY, task or "")
    _ik = _m.group(0) if _m else ""
    _svc = _service_for(_ik)
    # the routing note is the stack's (skills/stacks/<stack>/stack.yaml `routing`): where the suite
    # goes and what it imports differ per framework — Robot imports a config.robot, Playwright
    # does not
    _stack = _stack_for_task("Artemis", task)
    from core.roles import load_stack as _load_stack
    _st = _load_stack("Artemis", _stack) if _stack else None
    _routing = (_st.routing.format(svc=_svc, ik=_ik) if _st and _st.routing else "")
    # performance budgets ride in the FIRST message, only for a card whose contract declares them
    # (core/perf_budget) — the system prompts stay byte-identical for every other card
    _perf = ""
    if _ik:
        from core import perf_budget as _pb
        _perf = _pb.brief(_load_contract_for(_ik), _ik, _svc)
        # ...and the other cards' tests this card rewrites (core/amend_scope, 6 Nov 2026)
        from core.amend_scope import brief as _amend_brief
        _perf += _amend_brief(_load_contract_for(_ik), _ik, "spec", _svc)
    history = [
        {"role": "system", "content": build_system_prompt(_stack)},
        {"role": "user", "content": task + _routing + _perf}
    ]

    final_result = None
    # Enforce "FIX ON FAIL: DO NOT COMMIT" in CODE (the prompt rule alone was violated — the LLM
    # opened a PR after unfixable failures). Flips True only when run_robot_test reports a pass,
    # and back to False whenever the .robot suite is rewritten. Gates git_commit/push/create_pr.
    # tests-must-pass state lives in the guard hook (core/guard_hooks.py)
    # ⛔ WRITE-GUARD THRASH = the round is determined (mirrors Hephaestus's same cap). PLRS-26:
    # chasing a MockServer schema error across many steps, Artemis kept narrowing the suite to
    # isolate it — by the time anyone looked, 8 of 9 approved cases were gone and the survivor's
    # data had drifted from the CSV. The scope-drop write-guard (core.tools.file_ops) now
    # rejects that narrowing outright; count consecutive rejections and end the round at the
    # same budget so a round that can't get a clean write doesn't burn 20+ steps regardless.
    consecutive_write_rejects = 0
    max_interventions = int(os.getenv("ARTEMIS_MAX_INTERVENTIONS", "8"))
    no_action_turns = 0
    max_no_action = int(os.getenv("MAX_NO_ACTION_TURNS", "3"))
    # Same shape as Hephaestus: the robot suite is run again and again, and a case that
    # cannot pass keeps coming back while the neighbours around it get fixed. Counted by
    # identity rather than by streak, so a green run in between does not hide it.
    from core.progress import ProgressTracker
    progress = ProgressTracker()

    st = {k: v for k, v in locals().items() if k in _STATE_KEYS}
    st["progress"] = progress.to_state()
    st.update(step=0, max_steps=max_steps, job_id=job_id, done=False, result=None, halted=None)
    return st


def _turn(st: dict) -> dict:
    """One turn of the loop — the body of the old `for step in range(max_steps):`."""
    st = dict(st)
    st["halted"] = None
    history = st["history"]
    final_result = st["final_result"]
    consecutive_write_rejects = st["consecutive_write_rejects"]
    max_interventions = st["max_interventions"]
    no_action_turns = st["no_action_turns"]
    max_no_action = st["max_no_action"]
    step = st["step"]
    max_steps = st["max_steps"]
    job_id = st["job_id"]
    from core.progress import ProgressTracker
    progress = ProgressTracker.from_state(st.get("progress") or {})
    _advance = True   # a halted turn did not happen: it is replayed on resume, not counted
    try:
        print(f"\n🔄 Thinking (Step {step + 1})...")
        try:
            # C: compact old steps — keep task + recent exchanges + a per-step digest so the
            # model never silently loses early errors to the context window (core.history_trim)
            from core.history_trim import compact_history
            history = compact_history(history, agent="Artemis")
            # native tool-calling when ARTEMIS_TOOL_MODE=native (core/tool_schema.py): the provider
            # returns a structured call and core/llm_langchain speaks it back as ONE {"action": …}
            # text, so everything below is unchanged. Why: on DeepSeek v4-flash Artemis answers in
            # DSML on ~95% of turns anyway (5-6 Nov 2026: 47/50, 48/50) and core/parser.py guesses
            # the shape from text — six shapes so far, each new one cost a round before it was
            # known. Native receives the same call through the channel the model means to use.
            from core.tool_schema import native_tools
            content = query_qwen_with_retry(history, agent="Artemis", think=False,
                                            tools=native_tools("Artemis", TOOLS))
        except LLMQueryError as e:
            logger.error(f"❌ LLM query failed after retries: {e}")
            raise Halt(f"LLM query failed after retries: {e}")

        print(f"🤖 Artemis: {content[:100].replace(os.linesep, ' ')}...")

        content_cleaned = sanitize_json_input(content)
        tool_calls = _extract_all_jsons(content_cleaned)

        if not tool_calls:
            if "complete" in content.lower():
                print("ℹ️ Artemis finished thinking.")
            # NO-PROGRESS CAP — the same guard Prometheus and Athena already had, and the one
            # whose absence cost PLRS-55 its entire run: with nothing parsed, no tool executes,
            # so no result is appended, so the next turn's input is identical and the model
            # replies identically. It emitted the same markdown "**Action:** git_setup_workspace"
            # fifty times and produced nothing. Re-asking twice is worth it; fifty times is not.
            no_action_turns += 1
            history.append({"role": "assistant", "content": content})
            if no_action_turns >= max_no_action:
                print(f"❌ FAILED: {no_action_turns} turns with no action JSON — ending the "
                      f"round rather than re-asking until max_steps.")
                raise Done(f"❌ Stalled: {no_action_turns} consecutive turns produced no action JSON.")
            # The re-ask must name the ACTUAL mistake or the model repeats it. Two distinct
            # failure shapes reach this branch, and the generic "emit JSON" hint fixes only one:
            # a reply containing a write_file whose inline "content" swallowed the whole file is
            # a reply that got TRUNCATED at the output cap — the JSON never closes, nothing
            # parses, and telling the model "respond with one JSON object" makes it re-send the
            # same too-long reply. PLRS-12's Artemis burned all 3 strikes exactly that way.
            # PLRS-98: the detachment protocol was followed correctly and the reply STILL died —
            # the ```robot block itself outran the output budget, so the fence never closed and
            # the JSON that was supposed to follow it was never reached. Three identical
            # attempts at a 24-test suite, three truncations, round over. The verb to fix this
            # (append_file) has always existed; nothing ever told Artemis when to reach for it.
            if content.count("```") % 2 == 1:
                reask = ("Your reply was CUT OFF mid-file: the ``` block you opened never "
                         "closed, so the action JSON after it was never written and nothing "
                         "ran. The file is too long for ONE reply — sending it again will "
                         "truncate at the same place. Split the write:\n"
                         "1) FIRST reply: the *** Settings ***, *** Variables *** and "
                         "*** Keywords *** sections plus the first 6-8 test cases in a "
                         "```robot block, then "
                         '{ "action": "write_file", "args": { "file_path": "<path>" } }\n'
                         "2) EACH following reply: the NEXT 6-8 test cases only — no Settings, "
                         "no Keywords, no repetition of tests already written — in a ```robot "
                         'block, then { "action": "append_file", "args": { "file_path": '
                         '"<same path>" } }\n'
                         "3) Repeat until every CSV row has a test, then run the suite.\n"
                         "Keep each reply well under the limit: 8 tests is the ceiling, not "
                         "the target.")
            elif re.search(r'"action"\s*:\s*"(?:write_file|append_file)"', content) \
                    and '"content"' in content:
                reask = ("Your reply was CUT OFF: you inlined the whole file into the JSON "
                         '"content" field, which exceeds the output limit, so the JSON never '
                         "closed and nothing was executed. Do NOT put file content inside the "
                         "JSON. Use the detachment protocol:\n"
                         "1) write the COMPLETE file in a ```robot fenced block,\n"
                         '2) then a SHORT JSON action with NO content field: '
                         '{ "action": "write_file", "args": { "file_path": '
                         '"tests/parking_service/<TICKET>.robot" } }\n'
                         "The system substitutes the code block as the file content.")
            # The third shape: a red test whose cause is not in the suite. PLRS-82 TC-002
            # expected '0/1' from a lot the CSV seeds with one free spot and no reservation,
            # so the page truthfully said 1/1. Artemis had found a real defect in the CSV and
            # had nowhere to put it, so it re-theorised the same paragraph until its output
            # budget was gone. Reporting a wrong CSV is a DELIVERABLE here, not a dead end.
            elif _is_degenerate_repetition(content):
                reask = ("You repeated the same paragraph until your output budget ran out. "
                         "That means you are stuck on a test you cannot make pass honestly. "
                         "You have two legitimate moves and neither is to keep theorising:\n"
                         "  • If you have not SEEN the response, log it — assign the body to a "
                         "variable and `Log    ${resp.text}`, run, and read the report. Do not "
                         "guess at markup.\n"
                         "  • If the CSV asks for something the app truthfully does not do, "
                         "that is the FINDING. Call task_complete and state which case, what "
                         "the CSV expects, and what the app returned instead. Do NOT edit the "
                         "expectation to make the run pass.\n"
                         "Emit an action now.")
            else:
                reask = ("No action JSON found. Do NOT describe the call in prose or markdown "
                         "(`**Action:** ...`). Respond with exactly one JSON object, e.g. "
                         '{ "action": "git_setup_workspace", "args": { "issue_key": "PLRS-55" } }')
            history.append({"role": "user", "content": reask})
            raise Next()

        no_action_turns = 0

        step_outputs = []
        task_finished = False

        for tool_call in tool_calls:
            action = tool_call.get("action")
            args = tool_call.get("args", {})

            # ✅ ดักจับ task_complete ไม่ให้ Result เป็น None
            if action == "task_complete":
                # a "green" round whose own spec still tests a row the CSV no longer has is not
                # finished: the delivered suite would keep a test the design retired
                from core.agent_context import get_issue_key as _gik_tc
                from core.guard_runtime import guard_state as _gs_tc, run_state as _rs_tc
                # the card's own spec AND every spec its contract amends (modifies.cards) — ONODE-40
                # (8 Nov 2026) retired three ONODE-29 rows, published ONODE-15/16 only, and the three
                # tests stayed on QA main with no rows
                _orph_by = {}
                if _gs_tc("completion.tests_must_pass").get("passed"):
                    _own = (_gik_tc() or "").upper()
                    _keys = [_own]
                    try:
                        from core.amend_scope import cross_cards as _cc
                        from core.tools.apollo_client import get_design_contract as _gdc
                        _keys += sorted(_cc(_gdc(_own) or {}))
                    except Exception:  # noqa: BLE001
                        pass
                    for _k in _keys:
                        _o = _orphan_tests(settings.AGENT_WORKSPACE, _k)
                        if _o:
                            _orph_by[_k] = _o
                _seen = _rs_tc("artemis.orphan_refusals")
                if _orph_by and _seen.get("n", 0) < 2:
                    _seen["n"] = _seen.get("n", 0) + 1
                    _listed = "; ".join(f"tests/<service>/{k}.spec.ts: {v}" for k, v in _orph_by.items())
                    step_outputs.append(
                        f"❌ task_complete refused: these specs still test rows their CSVs no longer have "
                        f"(retired): {_listed}. Delete those tests — every other test stays "
                        f"byte-identical — run_project_checks, then commit, push and create_pr.")
                    continue
                task_finished = True
                result_summary = args.get("summary") or args.get("result")
                if not result_summary:
                    result_summary = "Task completed successfully."
                # A round that STOPPED instead of testing is not a pass. Artemis obeys the
                # NO-CSV guard and reports "BLOCKED: no test design CSV …" — a sentence with
                # no failure marker, so every reader of this return value (_ok in the chain,
                # the MCP job, the monitor) reads it as a success and the chain recorded
                # tests.passed for a suite that never ran (SCRUM-37, 25 Aug). Mark it here,
                # at the only place that knows the round ended without running anything.
                if re.match(r"\s*(⛔\s*)?BLOCKED\b", str(result_summary), re.IGNORECASE) \
                        and not str(result_summary).lstrip().startswith("⛔"):
                    result_summary = f"⛔ {result_summary}"
                # ...and wording is not evidence. ONODE-14: Artemis ended with status "blocked" and
                # a summary that never said BLOCKED (11 of 12 flows red, nothing published) — the
                # chain read tests.passed and ran the red team on it. The round passed only if its
                # LATEST suite run passed (the tests-must-pass gate's own state) and it did not
                # itself say otherwise.
                from core.guard_runtime import guard_state as _guard_state
                result_summary = _round_verdict(
                    result_summary, args.get("status"),
                    bool(_guard_state("completion.tests_must_pass").get("passed")))
                # A green round with NOTHING to publish is a pass: the delivered suite already does
                # what the CSV says (ONODE-32 r10, 8 Nov 2026: a contract revision of a unit-layer
                # rule changed no test; the suite was green, create_pr had nothing to open, and the
                # chain recorded tests.failed). Verified by git and by the run, never by wording.
                if (not str(result_summary).lstrip().startswith("⛔")
                        and _guard_state("completion.tests_must_pass").get("passed")
                        and _nothing_to_publish(settings.AGENT_WORKSPACE)):
                    result_summary = (f"{NOTHING_TO_PUBLISH} — the latest suite run passed and the branch "
                                      f"is identical to origin/main: the delivered suite already matches "
                                      f"the design.\n{result_summary}")
                # a red that sits entirely in another card's untouched spec ends the round with
                # ONE machine line the chain reads back into a design revision of THIS card
                # (core/amend_scope.red_in_other_cards, 6 Nov 2026) — wording is not evidence
                _tm = _guard_state("completion.tests_must_pass")
                if _tm.get("red_elsewhere") and not _tm.get("passed"):
                    from core.amend_scope import format_red
                    result_summary = f"{result_summary}\n⛔ {format_red(_tm['red_elsewhere'])}"
                elif _tm.get("env_red") and not _tm.get("passed"):
                    result_summary = f"{result_summary}\n⛔ {_tm['env_red']}"
                # every row the run disputed ends the round as a line the chain routes to Athena
                from core.guard_runtime import run_state as _run_state
                _disputes = (_run_state("artemis.csv_disputes").get("rows") or []) if not _tm.get("passed") else []
                if _disputes:
                    from core.amend_scope import format_disputes
                    result_summary = f"{result_summary}\n" + format_disputes(_disputes)
                _defects = (_run_state("artemis.app_defects").get("rows") or []) if not _tm.get("passed") else []
                if _defects:
                    from core.amend_scope import format_app_defects
                    result_summary = f"{result_summary}\n" + format_app_defects(_defects)
                final_result = result_summary
                step_outputs.append(f"Task Completed: {result_summary}")
                break

            # 💉 System Injected ตัวช่วยเรื่อง Git เหมือน Athena
            if action == "git_setup_workspace":
                args["job_id"] = job_id
                args["agent_name"] = "Artemis"
                print(f"💉 System Injected: agent_name='Artemis', job_id='{job_id}'")

            if action not in TOOLS:
                step_outputs.append(f"❌ Error: Tool '{action}' not found.")
                continue

            # ⚡ Content Detachment (ดึงโค้ดแยกจาก Markdown)
            if action in ["write_file", "append_file"]:
                if "content" not in args or len(args.get("content", "")) < 10:
                    code_content = extract_code_block(content)
                    if code_content:
                        args["content"] = code_content
                        print("📝 Extracted Code from Markdown block.")
                    else:
                        print("⚠️ Warning: No code content found.")
                        step_outputs.append("Error: content missing.")
                        continue

            logger.info(f"🔧 Executing: {action}")
            # guardrails the role declares run around the call (core/guard_runtime): the lookup cap,
            # tests-must-pass and the no-CSV guard live in core/guard_hooks.py now
            res_data = run_tool("Artemis", action, args, execute_tool_dynamic, step=step, max_steps=max_steps)
            result = res_data["output"]
            if res_data.get("blocked"):
                step_outputs.append(f"Tool Output ({action}): {result}")
                break
            if action == "git_setup_workspace" and res_data.get("success"):
                _note = _resumed_suite_note(settings.AGENT_WORKSPACE, args.get("issue_key"))
                if _note:
                    result = f"{result}{_note}"
                    print("♻️ resumed branch already carries this card's suite — verify first")

            if action in ("write_file", "append_file") and _is_test_file(args.get("file_path", "")):
                if "REJECTED" in str(result):
                    consecutive_write_rejects += 1
                    if consecutive_write_rejects >= max_interventions:
                        print(f"❌ FAILED: {consecutive_write_rejects} write-guard rejections in "
                              f"a row without a green test run — round is determined; ending "
                              f"early for finalize. Last guard: "
                              f"{str(result).splitlines()[0][:160]}")
                        raise Done(f"❌ BLOCKED after {consecutive_write_rejects} consecutive "
                                f"write-guard rejections — round ended for finalize.")
                else:
                    consecutive_write_rejects = 0

            display_result = result
            if action == "write_file" and res_data["success"]:
                display_result = f"✅ File Written: {args.get('file_path')}"

            print(
                f"📄 Result: {display_result[:300]}..." if len(display_result) > 300 else f"📄 Result: {display_result}")
            step_outputs.append(f"Tool Output ({action}): {result}")

            if action in ("run_robot_test", "run_command"):
                _p = progress.record(str(result))
                if _p and _p[0] == "stop":
                    logger.warning(_p[1])
                    print(_p[1])
                    raise Done(_p[1])
                if _p and _p[0] == "warn":
                    print(_p[1])
                    step_outputs.append(_p[1])

            # Artemis โฟกัสทีละงาน (ป้องการยิงหลายคำสั่งพร้อมกันแล้วพัง)
            break

        if task_finished:
            print(f"\n✅ TASK COMPLETE.")
            raise Done(final_result)

        history.append({"role": "assistant", "content": content})
        history.append({"role": "user", "content": "\n".join(step_outputs)})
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
        st["progress"] = progress.to_state()
    return st


def run_artemis_task(task: str, job_id: str = None, max_steps: int = 50,
                     resume: bool = False, follow_up: str = ""):
    if settings.CURRENT_AGENT_NAME != "Artemis":
        logger.warning(f"⚠️ Switching Identity to 'Artemis'...")
        settings.CURRENT_AGENT_NAME = "Artemis"

    if not job_id:
        job_id = f"rf_{uuid.uuid4().hex[:8]}"

    # --- 📝 Path Setup for Logs ---
    log_filename = agent_log_path("artemis", job_id=job_id, task=task)

    # --- 📝 Setup Dual Logger ---
    dual_logger = DualLogger(log_filename)
    sys.stdout = dual_logger

    final_result = None

    try:
        logger.info(f"\n==================================================")
        logger.info(f"🏹 Launching Artemis (The Automation Hunter)...")
        logger.info(f"▶️ [Worker] Starting Job {job_id}")
        logger.info(f"📂 Workspace: {settings.AGENT_WORKSPACE}")
        logger.info(f"📋 Task: {task}")
        logger.info(f"==================================================\n")

        # 🚪 DEPLOY GATE — test the deployed QA env, so require Hermes's deploy signal first.
        if os.getenv("ARTEMIS_SKIP_DEPLOY_GATE", "false").lower() != "true":
            m = re.search(TICKET_KEY, task or "")
            if m:
                from core.tools.apollo_client import deploy_gate_status
                ok, detail = deploy_gate_status(m.group(0))
                if not ok:
                    logger.warning(f"⛔ Deploy gate not met: {detail}")
                    return (f"⛔ Deploy gate not met for {m.group(0)}: {detail}. Run Hermes deploy "
                            f"first, or set ARTEMIS_SKIP_DEPLOY_GATE=true.")
                logger.info(f"✅ Deploy gate OK: {detail}")

        _m = re.search(TICKET_KEY, task or "")
        if _m:
            try:
                _service_for(_m.group(0))
            except ValueError as e:
                logger.warning(f"⛔ {e}")
                return f"⛔ Artemis refused: {e}"

        # 📁 PROJECT ROUTING — the QA repo is multi-project. Tell Artemis the EXACT output folder +
        # config import for THIS ticket's project (from the issue-key prefix), overriding the old
        # single-project paths (tests/<key>.robot + ../resources/config.robot).
        # --- the loop, as a graph (core/loop_graph.py) ---------------------------------
        final = _run_loop(agent="artemis", job_id=job_id, max_steps=max_steps, task=task,
                          state_keys=_STATE_KEYS, extra_keys=_EXTRA_KEYS,
                          initial_state=_initial_state, turn=_turn, resume=resume, follow_up=follow_up,
                          resume_hint=f"run_artemis_task(task, job_id={job_id!r}, resume=True)")
        if "refused" in final:
            return final["refused"]
        if final.get("done"):
            return final.get("result")
        if final.get("halted"):
            return None
        print("❌ FAILED: Max steps reached.")
        return "Failed: Maximum steps reached."
        # --- 📝 Cleanup Dual Logger ตอนจบเสมอ ไม่ว่าจะสำเร็จหรือพัง ---

    finally:
        if 'dual_logger' in locals():
            dual_logger.close()