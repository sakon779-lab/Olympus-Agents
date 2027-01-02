# -*- coding: utf-8 -*-
"""The UI contract — the `ui` section of a card's Design Contract, owned by Iris (5 Nov 2026).

Before this, Athena's rule 4a told her to take screens and testIDs "from the contract's `ui`
section" — a section nobody produced (ONODE-14 shipped with none). Now one agent writes it, one
file renders it, and three gates read it:

    "ui": {
      "source": "iris" | "human",                       # who drew the mockup
      "mockup": ".olympus/contracts/<KEY>.ui.html",     # static HTML, next to the contract
      "reference_images": ["<jira attachment url>"],    # a person's mockup, when there is one
      "screens": [{
        "id": "quote", "title": "คำนวณราคาบัตรรายเดือน",
        "elements": [{"testID": "months-input", "role": "input", "label": "จำนวนเดือน",
                      "placeholder": "1-12"}, ...],
        "states": [{"name": "initial", "shows": ["ONODE Parking"]},
                   {"name": "error:months", "when": "E4",
                    "shows": ["months must be an integer from 1 to 12"]}, ...]
      }],
      "hidden_errors": [{"detail": "...", "why": "..."}]  # a declared error the screen never shows
    }

What the code checks (every gap names the item):
  - testIDs: kebab-case, unique across the whole ui; roles from a fixed set; a label on anything
    a person reads to find it (button / input / link / select / checkbox)
  - states: unique names per screen, non-empty `shows`, `when` (if given) is an obligation id the
    contract really has
  - every error_contract `detail` is shown verbatim by some state — or declared in hidden_errors
    with a reason (the screen is how a person meets the error; a message nobody can see is a
    message nobody can test)
  - the mockup: `data-testid="<id>"` for every element, a `data-state="<name>"` block per state,
    every `shows` text present verbatim — so the picture is CHECKED against the contract, not
    admired

Readers: Themis gate 1 (review.ui), Athena (a Steps testID must be one the ui declares),
Hephaestus on react-native (every ui testID must appear in the source), Iris at save.
"""
import os
import re

TESTID_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
ROLES = ("button", "input", "text", "list", "link", "select", "checkbox", "image", "toggle")
NEEDS_LABEL = ("button", "input", "link", "select", "checkbox", "toggle")
UI_TAGS = ("[WEB]", "[MOBILE]", "[UI]")


def mockup_rel(issue_key: str) -> str:
    from core.contract_store import contract_dir_rel
    return f"{contract_dir_rel()}/{str(issue_key).strip().upper()}.ui.html"


_DEP_FILES = re.compile(r"^(package(-lock)?\.json|npm-shrinkwrap\.json|yarn\.lock|pnpm-lock\.yaml|"
                        r"requirements[\w.-]*\.txt|pyproject\.toml|poetry\.lock|Pipfile(\.lock)?|uv\.lock)$")


def touches_dependencies_only(contract: dict) -> bool:
    """Every file the contract touches is a dependency manifest or lockfile (a version bump card)."""
    files = (contract or {}).get("files_to_touch") or []
    paths = []
    for f in files:
        p = str(f.get("path") if isinstance(f, dict) else f).strip().split()[0] if str(f).strip() else ""
        paths.append(p.strip("`'\",;").replace("\\", "/").rsplit("/", 1)[-1])
    return bool(paths) and all(_DEP_FILES.match(p) for p in paths)


def is_ui_card(contract: dict, issue_key: str = "", summary: str = "") -> bool:
    """A card people meet through a screen: a mobile stack, /web endpoints, a [WEB]/[MOBILE]/[UI]
    tag on the card, or a contract that already carries `ui`."""
    contract = contract or {}
    if isinstance(contract.get("ui"), dict) and contract["ui"]:
        return True
    # a card that changes only dependency manifests and lockfiles shows nobody a screen, whatever the
    # app's stack: ONODE-80 (27 Nov 2026), a glob bump in the react-native app, was sent to Iris for a mockup
    if touches_dependencies_only(contract):
        return False
    text = f"{summary} {contract.get('summary', '')}".upper()
    if any(t in text for t in UI_TAGS):
        return True
    for ep in contract.get("endpoints") or []:
        if isinstance(ep, dict) and str(ep.get("path", "")).startswith("/web"):
            return True
    if issue_key:
        try:
            from core.roles import stack_for
            # a phone app, and a site that ships as files (static-web, DECO-86): every card of
            # either is met through a screen — DECO-86's contract summary dropped the card's [WEB]
            # tag, and Iris was never asked
            if stack_for("Hephaestus", issue_key) in ("react-native", "static-web"):
                return True
        except Exception:  # noqa: BLE001
            pass
    return False


def testids(ui: dict) -> set:
    out = set()
    for s in (ui or {}).get("screens") or []:
        for e in (s.get("elements") or []) if isinstance(s, dict) else []:
            if isinstance(e, dict) and e.get("testID"):
                out.add(str(e["testID"]))
    return out


def shown_texts(ui: dict) -> set:
    out = set()
    for s in (ui or {}).get("screens") or []:
        for st in (s.get("states") or []) if isinstance(s, dict) else []:
            for t in (st.get("shows") or []) if isinstance(st, dict) else []:
                out.add(str(t))
    return out


def hidden_texts(ui: dict) -> set:
    """Every text some state declares HIDDEN (`hides`) — what must not be on screen there."""
    out = set()
    for s in (ui or {}).get("screens") or []:
        for st in (s.get("states") or []) if isinstance(s, dict) else []:
            for t in (st.get("hides") or []) if isinstance(st, dict) else []:
                out.add(str(t))
    return out


def hides_for(ui: dict, obligation_ids) -> set:
    """The texts hidden in the states tied (`when`) to any of these obligation ids — what a QA
    row covering those ids must assert is NOT on the screen."""
    ids = {str(i) for i in (obligation_ids or [])}
    out = set()
    for s in (ui or {}).get("screens") or []:
        for st in (s.get("states") or []) if isinstance(s, dict) else []:
            if isinstance(st, dict) and str(st.get("when") or "") in ids:
                out |= {str(t) for t in st.get("hides") or []}
    return out


_SCREEN_LIST_RE = r"Screen\s+{verb}\s*\[(.*?)\]"


def screen_expectations(expected: str):
    """(shows, hides) a row's ExpectedResult names: `Screen shows ['a', 'b']` and the optional
    `Screen hides ['c']` (6 Nov 2026 — a screen is also what it does NOT show)."""
    def texts(verb):
        return [t.strip() for blob in re.findall(_SCREEN_LIST_RE.format(verb=verb), str(expected or ""), re.S | re.I)
                for t in re.findall(r"""['"](.*?)['"]""", blob) if t.strip()]
    return texts("shows"), texts("hides")


def _obligation_ids(contract: dict) -> set:
    try:
        from core.test_obligations import obligations
        return {o.id for o in obligations(contract)}
    except Exception:  # noqa: BLE001
        return set()


VIA = ("load", "action")


def missing_via(ui: dict) -> list:
    """Iris's save (artifact.ui_state_rows, 9 Nov 2026): every state but a screen's first says how the
    person reaches it — `"via": "load"` (opening the URL renders it: an invalid link, a page with an
    id) or `"via": "action"` (they type, they press; the page's script shows it). The test designer
    writes an `action` state in the browser form; ONODE-50's blank-plate error was asserted on the
    HTML the server first sends, and the chain stopped for a person."""
    gaps = []
    for screen in (ui or {}).get("screens") or []:
        states = [s for s in (screen.get("states") or []) if isinstance(s, dict)]
        for st in states[1:]:
            if str(st.get("via") or "").strip().lower() not in VIA:
                gaps.append(f"screen '{screen.get('id')}' state '{st.get('name')}': say how the person reaches it — "
                            f"\"via\": \"load\" (opening the URL renders it) or \"via\": \"action\" (they type or "
                            f"press; the page's script shows it). The test designer writes an action state as a "
                            f"browser row.")
    return gaps

def validate_ui(contract: dict) -> list:
    """Gaps in contract["ui"] against the rest of the contract. [] = sound."""
    ui = (contract or {}).get("ui")
    if not isinstance(ui, dict) or not ui:
        return ["no `ui` section"]
    gaps = []
    if ui.get("source") not in ("iris", "human"):
        gaps.append("ui.source must be 'iris' (Iris drew the mockup) or 'human' (a person's mockup, listed in reference_images)")
    if ui.get("source") == "human" and not ui.get("reference_images"):
        gaps.append("ui.source is 'human' but reference_images is empty — name the attachment the mockup follows")
    if not str(ui.get("mockup", "")).endswith(".ui.html"):
        gaps.append("ui.mockup must point at the rendered mockup `.olympus/contracts/<KEY>.ui.html`")
    notes = ui.get("notes")
    if notes is not None and (not isinstance(notes, list) or not all(isinstance(n, str) and n.strip() for n in notes)):
        gaps.append("ui.notes must be a list of non-empty strings (what you decided beyond the card or the mockup)")
    if ui.get("source") == "human" and not notes:
        gaps.append("ui.source is 'human' but ui.notes is empty — say what the person's mockup left unshown and "
                    "what you added (or that it covered every state and error)")
    screens = ui.get("screens")
    if not isinstance(screens, list) or not screens:
        return gaps + ["ui.screens is empty — a UI card has at least one screen"]
    seen_ids, seen_screens = {}, set()
    for s in screens:
        if not isinstance(s, dict) or not s.get("id"):
            gaps.append("a screen has no id")
            continue
        sid = str(s["id"])
        if sid in seen_screens:
            gaps.append(f"screen id '{sid}' is declared twice")
        seen_screens.add(sid)
        if not s.get("title"):
            gaps.append(f"screen '{sid}' has no title (the heading a person sees)")
        elements = s.get("elements") or []
        if not elements:
            gaps.append(f"screen '{sid}' has no elements — nothing QA could touch")
        for e in elements:
            if not isinstance(e, dict):
                gaps.append(f"screen '{sid}': an element is not an object")
                continue
            tid = str(e.get("testID") or "")
            if not TESTID_RE.match(tid):
                gaps.append(f"screen '{sid}': testID {tid!r} is not kebab-case (a-z, 0-9, '-')")
            elif tid in seen_ids:
                gaps.append(f"testID '{tid}' is declared twice (screens '{seen_ids[tid]}' and '{sid}') — ids are unique across the ui")
            seen_ids[tid] = sid
            if "dynamic" in e and not isinstance(e.get("dynamic"), bool):
                gaps.append(f"element '{tid}': `dynamic` is true or false (true = its content changes by itself: "
                            f"a count, a price, a photo, a list of results)")
            role = e.get("role")
            if role not in ROLES:
                gaps.append(f"element '{tid}': role {role!r} is not one of {ROLES}")
            elif role in NEEDS_LABEL and not str(e.get("label") or "").strip():
                gaps.append(f"element '{tid}' ({role}) has no label — the text a person reads to find it")
        states = s.get("states") or []
        if not states:
            gaps.append(f"screen '{sid}' has no states — at least 'initial'")
        names = set()
        for st in states:
            if not isinstance(st, dict) or not st.get("name"):
                gaps.append(f"screen '{sid}': a state has no name")
                continue
            if st["name"] in names:
                gaps.append(f"screen '{sid}': state '{st['name']}' is declared twice")
            names.add(st["name"])
            shows = st.get("shows")
            if not isinstance(shows, list) or not shows or not all(isinstance(t, str) and t.strip() for t in shows):
                gaps.append(f"screen '{sid}' state '{st['name']}': `shows` must be a non-empty list of the texts visible in that state")
            hides = st.get("hides")
            if hides is not None:
                if not isinstance(hides, list) or not all(isinstance(t, str) and t.strip() for t in hides):
                    gaps.append(f"screen '{sid}' state '{st['name']}': `hides` must be a list of non-empty texts (what is NOT on screen there)")
                elif isinstance(shows, list):
                    both = sorted(set(hides) & set(shows))
                    if both:
                        gaps.append(f"screen '{sid}' state '{st['name']}': {both} in both `shows` and `hides`")
            when = st.get("when")
            if when and _obligation_ids(contract) and str(when) not in _obligation_ids(contract):
                gaps.append(f"screen '{sid}' state '{st['name']}': `when` = {when!r} is not an obligation id of this contract")
    # every declared error is met on a screen — or declared hidden with a reason
    shown = shown_texts(ui)
    hidden = {str(h.get("detail")): str(h.get("why") or "") for h in (ui.get("hidden_errors") or []) if isinstance(h, dict)}
    for h, why in hidden.items():
        if not why.strip():
            gaps.append(f"hidden_errors '{h}': say why the screen never shows it")
    for e in (contract or {}).get("error_contract") or []:
        if not isinstance(e, dict):
            continue
        detail = ((e.get("body") or {}).get("detail") if isinstance(e.get("body"), dict) else None)
        if not detail:
            continue
        if detail not in shown and detail not in hidden:
            gaps.append(f"error_contract detail '{detail}' is shown by no state — add it to a state's `shows` verbatim "
                        f"(the screen is where a person meets it) or to ui.hidden_errors with why")
    gaps += _dynamic_literals(ui)
    return gaps


def dynamic_labels(ui: dict) -> set:
    """Placeholder texts the ui declares on its dynamic elements (`"label": "เจอ {n} ชิ้นที่หาให้ได้"`)."""
    from core.live_page import has_placeholder
    out = set()
    for s in (ui or {}).get("screens") or []:
        for e in (s.get("elements") or []) if isinstance(s, dict) else []:
            if isinstance(e, dict) and e.get("dynamic") is True and has_placeholder(str(e.get("label") or "")):
                out.add(str(e["label"]))
    return out


def _dynamic_literals(ui: dict) -> list:
    """DECO-86 r13: the element said `เจอ {n} ชิ้นที่หาให้ได้`, two states said `เจอ 3 ชิ้นที่หาให้ได้`, the test
    designer copied the state and the picture review looked for a 3. A value that changes is written with its
    placeholder everywhere it is shown."""
    from core.live_page import has_placeholder, placeholder_regex
    pats = {d: re.compile(r"^\s*" + placeholder_regex(d) + r"\s*$") for d in dynamic_labels(ui)}
    gaps = []
    for s in (ui or {}).get("screens") or []:
        for st in (s.get("states") or []) if isinstance(s, dict) else []:
            for t in (st.get("shows") or []) if isinstance(st, dict) else []:
                if not isinstance(t, str) or has_placeholder(t):
                    continue
                for d, rx in pats.items():
                    if rx.match(re.sub(r"\s+", " ", t)):
                        gaps.append(f"state '{st.get('name')}' shows '{t}' — one value of the dynamic text '{d}'. "
                                    f"Write it with its placeholder: '{d}' (the value changes by itself; QA asserts "
                                    f"the pattern)")
    return gaps


_TAG_RE = re.compile(r"<[^>]+>")


def _shown_in(text: str, plain: str) -> bool:
    """A shown text is in the mockup verbatim — or, with a placeholder (`เจอ {n} ชิ้น`), as the pattern."""
    from core.live_page import has_placeholder, placeholder_regex
    if has_placeholder(text):
        return re.search(placeholder_regex(text), re.sub(r"\s+", " ", plain)) is not None
    return text in plain


def validate_mockup(html: str, ui: dict) -> list:
    """The mockup against the ui: every testID as data-testid, every state as a data-state block,
    every shown text present verbatim."""
    if not html or not str(html).strip():
        return ["the mockup is empty"]
    html = str(html)
    gaps = []
    ids_in = set(re.findall(r'data-testid="([^"]+)"', html))
    for tid in sorted(testids(ui)):
        if tid not in ids_in:
            gaps.append(f"mockup has no element with data-testid=\"{tid}\"")
    states_in = set(re.findall(r'data-state="([^"]+)"', html))
    plain = _TAG_RE.sub(" ", html)
    for s in (ui or {}).get("screens") or []:
        for st in (s.get("states") or []) if isinstance(s, dict) else []:
            if not isinstance(st, dict):
                continue
            if str(st.get("name")) not in states_in:
                gaps.append(f"mockup has no block with data-state=\"{st.get('name')}\" (screen '{s.get('id')}')")
            for t in st.get("shows") or []:
                if isinstance(t, str) and not _shown_in(t, plain):
                    gaps.append(f"mockup does not show the text {t!r} (state '{st.get('name')}')")
            # a hidden text must be absent from THAT state's block (the mockup renders every state)
            hides = [t for t in st.get("hides") or [] if isinstance(t, str)]
            if hides:
                m = re.search(r'<section[^>]*data-state="' + re.escape(str(st.get("name"))) + r'"[^>]*>(.*?)</section>',
                              html, re.S | re.I)
                if m:
                    block = _TAG_RE.sub(" ", m.group(1))
                    for t in hides:
                        if t in block:
                            gaps.append(f"mockup shows the text {t!r} in state '{st.get('name')}' — the ui says that state hides it")
    if "<script" in html.lower():
        gaps.append("the mockup is static: no <script>")
    return gaps


def testids_in_steps(steps: str) -> set:
    """The ids a QA row drives: quoted kebab-case tokens with a '-' (Tap 'quote-button')."""
    return {t for t in re.findall(r"'([a-z0-9]+(?:-[a-z0-9]+)+)'", str(steps or ""))}


def missing_testids_in_source(ui: dict, workspace: str,
                              exts=(".tsx", ".ts", ".jsx", ".js", ".html", ".jinja", ".jinja2", ".j2", ".py",
                                    ".vue", ".svelte")) -> list:
    """ui testIDs that appear in no source file under the workspace (the coder's DoD on every UI
    stack since 7 Nov 2026 — a web page's data-testid lives in a template or a TS string)."""
    wanted = testids(ui)
    if not wanted:
        return []
    found = set()
    for root, dirs, files in os.walk(workspace):
        dirs[:] = [d for d in dirs if d not in ("node_modules", ".git", "android", "ios", ".expo", "dist", "build")]
        for fn in files:
            if not fn.endswith(exts):
                continue
            try:
                with open(os.path.join(root, fn), encoding="utf-8", errors="ignore") as fh:
                    text = fh.read()
            except OSError:
                continue
            for tid in wanted - found:
                if tid in text:
                    found.add(tid)
        if found == wanted:
            break
    return sorted(wanted - found)


def brief(ui: dict) -> str:
    """The ui as the test designer and the coder read it: screens, ids, states."""
    if not isinstance(ui, dict) or not ui.get("screens"):
        return ""
    lines = [f"UI CONTRACT (mockup: {ui.get('mockup')}, source: {ui.get('source')}):"]
    for s in ui["screens"]:
        if not isinstance(s, dict):
            continue
        lines.append(f"- screen '{s.get('id')}' — {s.get('title')}")
        for e in s.get("elements") or []:
            if isinstance(e, dict):
                lines.append(f"    {e.get('testID')} ({e.get('role')}): {e.get('label', '')}"
                             + (f" placeholder={e['placeholder']!r}" if e.get("placeholder") else ""))
        for st in s.get("states") or []:
            if isinstance(st, dict):
                lines.append(f"    state {st.get('name')}" + (f" [{st['when']}]" if st.get("when") else "")
                             + ": shows " + ", ".join(repr(t) for t in st.get("shows") or [])
                             + ("; hides " + ", ".join(repr(t) for t in st["hides"]) if st.get("hides") else ""))
    for h in ui.get("hidden_errors") or []:
        if isinstance(h, dict):
            lines.append(f"- never shown: {h.get('detail')!r} — {h.get('why')}")
    if ui.get("existing_page") and not ui.get("restyle"):
        lines.append("- THIS PAGE ALREADY SHIPS: the mockup shows the ARRANGEMENT (what sits beside / above what, "
                     "columns, widths). The page's own look — borders, fills, icons, badges, fonts — stays exactly as "
                     "it runs; do not restyle it to the mockup. The design review after the deploy compares arrangement only.")
    return "\n".join(lines)
