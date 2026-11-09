# -*- coding: utf-8 -*-
"""The project's design system and the design checks on a mockup (7 Nov 2026).

Until now Iris's rules were about what a mockup PROVES (testIDs, states, texts) and said nothing
about how it LOOKS: every mockup came out as a white card on grey with one blue, each card's
page a little different from the last — the user's words, "ห่างชั้นกับ web ต่างๆ มาก". Three things
fix that and all three are code, not taste:

  1. **Tokens.** A mockup's colours, faces, spacing and radius are custom properties on `:root`,
     named by ROLE (`--color-accent`, never `--blue`). `REQUIRED_TOKENS` is the floor every mockup
     declares; `validate_tokens_css` checks the floor and the CONTRAST of the pairs people read
     (ink on bg, on-accent on accent, …) — WCAG 4.5:1, computed, never eyeballed.
  2. **One system per project.** `.olympus/design/tokens.css` + `design.md` live in the project
     repo next to the contracts. The first UI card creates them (they ride that card's branch);
     every later card EMBEDS them verbatim — `validate_design` refuses a mockup that drops or
     changes a project token, and Iris may add tokens but never alter one (a change to the design
     system is a person's PR). `design_system_from_git` reads them the way contracts are read:
     the card's branch, else main, fetch + show, no working tree.
  3. **The stylesheet flows into the code.** `coder_brief` tells Hephaestus the mockup's
     stylesheet is the page's stylesheet; `missing_tokens_in_source` is his DoD (every token the
     project declares is defined in the app source) — a beautiful mockup and an ugly app is the
     failure this prevents.

`validate_design` also refuses colour literals outside `:root` (a page whose every colour is a
token can be re-themed in one place), an external stylesheet that is not Google Fonts (the mockup
is self-contained), and a face that nothing loads (a font that is not loaded falls back silently).

`impression` (advisory, fail-open) renders the mockup with the QA repo's Playwright and asks the
VLM for a one-line design verdict — a Note in the save output, never a gate: a machine can check
contrast, not taste, and the user asked for the principles to be enforced where they can be.
"""
import os
import re
import time
from typing import Dict, List, Optional

DESIGN_DIR_REL = ".olympus/design"
TOKENS_REL = f"{DESIGN_DIR_REL}/tokens.css"
GUIDE_REL = f"{DESIGN_DIR_REL}/design.md"

# the floor: name → what it is for (the brief prints this; the check names what is missing)
REQUIRED_TOKENS = {
    "--color-bg": "the page background",
    "--color-surface": "cards, panels, inputs",
    "--color-ink": "running text",
    "--color-muted": "secondary text (still readable: 4.5:1)",
    "--color-line": "borders and dividers",
    "--color-accent": "the ONE accent — the primary action, the thing to look at",
    "--color-on-accent": "text on the accent",
    "--color-danger": "error text",
    "--font-display": "headings (a face with character, loaded from Google Fonts or a system face)",
    "--font-body": "running text (ends in a generic family)",
    "--text-base": "the body size (px or rem)",
    "--space-1": "the spacing unit (4-8px)",
    "--space-2": "2 units",
    "--space-3": "3-4 units",
    "--space-4": "section gaps",
    "--radius": "the corner radius (one, used with intent)",
}
# (foreground, background, minimum ratio) — what people read, WCAG AA for normal text
CONTRAST_PAIRS = (
    ("--color-ink", "--color-bg", 4.5),
    ("--color-ink", "--color-surface", 4.5),
    ("--color-muted", "--color-bg", 4.5),
    ("--color-muted", "--color-surface", 4.5),
    ("--color-on-accent", "--color-accent", 4.5),
    ("--color-danger", "--color-bg", 4.5),
    ("--color-danger", "--color-surface", 4.5),
)
GENERIC_FAMILIES = ("serif", "sans-serif", "monospace", "system-ui", "ui-sans-serif", "ui-serif",
                    "ui-monospace", "cursive", "fantasy", "emoji")
SYSTEM_FACES = ("-apple-system", "blinkmacsystemfont", "segoe ui", "roboto", "helvetica neue",
                "helvetica", "arial", "noto sans thai", "noto sans", "georgia", "times new roman",
                "sarabun", "tahoma", "leelawadee ui", "leelawadee", "menlo", "consolas", "courier new")
FONT_HOSTS = ("fonts.googleapis.com", "fonts.gstatic.com")

_ROOT_BLOCK_RE = re.compile(r":root[^{]*\{([^}]*)\}", re.S)
_TOKEN_RE = re.compile(r"(--[a-zA-Z0-9_-]+)\s*:\s*([^;]+?)\s*(?:;|$)", re.M)
_STYLE_RE = re.compile(r"<style[^>]*>(.*?)</style>", re.S | re.I)
_COLOR_LITERAL_RE = re.compile(r"#[0-9a-fA-F]{3,8}\b|\b(?:rgba?|hsla?)\(")
_LINK_RE = re.compile(r"<link\b[^>]*>", re.I)
_HREF_RE = re.compile(r'href\s*=\s*["\']([^"\']+)["\']', re.I)
_INLINE_STYLE_RE = re.compile(r'style\s*=\s*"([^"]*)"', re.I)


# ─────────────────────────────────────────────────────────────── tokens and colour
def parse_tokens(css: str) -> Dict[str, str]:
    """Custom properties declared in every `:root` block, first declaration wins."""
    out: Dict[str, str] = {}
    for block in _ROOT_BLOCK_RE.findall(css or ""):
        for name, value in _TOKEN_RE.findall(block):
            out.setdefault(name, value.strip())
    return out


def resolve(tokens: Dict[str, str], value: str, depth: int = 4) -> str:
    """Follow `var(--x)` references (a few levels) so a token defined through another resolves."""
    v = (value or "").strip()
    for _ in range(depth):
        m = re.fullmatch(r"var\((--[a-zA-Z0-9_-]+)\)", v)
        if not m or m.group(1) not in tokens:
            break
        v = tokens[m.group(1)].strip()
    return v


_NAMED = {"white": (255, 255, 255), "black": (0, 0, 0)}


def parse_color(value: str):
    """(r, g, b) for #rgb / #rrggbb / #rrggbbaa / rgb(a)() / white / black — None otherwise."""
    v = (value or "").strip().lower()
    if v in _NAMED:
        return _NAMED[v]
    m = re.fullmatch(r"#([0-9a-f]{3,8})", v)
    if m:
        h = m.group(1)
        if len(h) in (3, 4):
            h = "".join(c * 2 for c in h[:3])
        if len(h) in (6, 8):
            return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))
        return None
    m = re.fullmatch(r"rgba?\(\s*(\d{1,3})\s*[, ]\s*(\d{1,3})\s*[, ]\s*(\d{1,3})(?:\s*[,/]\s*[\d.%]+)?\s*\)", v)
    if m:
        return tuple(min(255, int(x)) for x in m.groups())
    return None


def _lum(rgb) -> float:
    def ch(c):
        c = c / 255.0
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    r, g, b = rgb
    return 0.2126 * ch(r) + 0.7152 * ch(g) + 0.0722 * ch(b)


def contrast_ratio(fg: str, bg: str) -> Optional[float]:
    """WCAG contrast of two colour values; None when either does not parse."""
    a, b = parse_color(fg), parse_color(bg)
    if a is None or b is None:
        return None
    la, lb = _lum(a), _lum(b)
    hi, lo = max(la, lb), min(la, lb)
    return round((hi + 0.05) / (lo + 0.05), 2)


def _families(value: str) -> List[str]:
    return [f.strip().strip("'\"").strip() for f in (value or "").split(",") if f.strip()]


def validate_tokens_css(css: str) -> List[str]:
    """Gaps in a tokens stylesheet: the required roles, parseable colours, readable contrast,
    body font ending in a generic family. [] = sound."""
    if not css or not css.strip():
        return ["tokens.css is empty"]
    tokens = parse_tokens(css)
    if not tokens:
        return ["tokens.css declares no custom properties on :root"]
    gaps = []
    missing = [n for n in REQUIRED_TOKENS if n not in tokens]
    if missing:
        gaps.append("required tokens missing: " + ", ".join(f"{n} ({REQUIRED_TOKENS[n]})" for n in missing))
    for name in REQUIRED_TOKENS:
        if name.startswith("--color-") and name in tokens and parse_color(resolve(tokens, tokens[name])) is None:
            gaps.append(f"{name} = {tokens[name]!r} is not a colour (#rrggbb / rgb())")
    for fg, bg, need in CONTRAST_PAIRS:
        if fg in tokens and bg in tokens:
            r = contrast_ratio(resolve(tokens, tokens[fg]), resolve(tokens, tokens[bg]))
            if r is not None and r < need:
                gaps.append(f"{fg} on {bg} is {r}:1 — people read that; it needs {need}:1 (WCAG AA)")
    body = tokens.get("--font-body")
    if body and (_families(body)[-1].lower() if _families(body) else "") not in GENERIC_FAMILIES:
        gaps.append(f"--font-body must end in a generic family (serif / sans-serif / system-ui): {body!r}")
    return gaps


# ─────────────────────────────────────────────────────────────── the mockup's design
def _style_text(html: str) -> str:
    return "\n".join(_STYLE_RE.findall(html or ""))


def _strip_root_blocks(css: str) -> str:
    return _ROOT_BLOCK_RE.sub("", css or "")


def _rule_for(css: str, pos: int) -> str:
    """The selector of the rule a position in the stylesheet belongs to — for the message."""
    head = css[:pos]
    start = head.rfind("{")
    if start < 0:
        return "?"
    sel_start = max(head.rfind("}", 0, start), head.rfind(";", 0, start))
    return re.sub(r"\s+", " ", head[sel_start + 1:start]).strip()[:40] or "?"


def _loaded_families(html: str) -> List[str]:
    fams = []
    for link in _LINK_RE.findall(html or ""):
        m = _HREF_RE.search(link)
        if not m:
            continue
        for part in re.findall(r"family=([^&\"']+)", m.group(1)):
            for fam in part.split("|"):
                fams.append(re.sub(r"[+]", " ", fam.split(":")[0]).strip().lower())
    return fams


def validate_design(html: str, project_tokens_css: Optional[str] = None) -> List[str]:
    """The design checks on a mockup: tokens on :root (the floor + contrast), the project's
    tokens embedded unchanged, no colour literal outside :root, the faces loaded, no foreign
    resource but Google Fonts. [] = sound. Every gap names the item."""
    if not html or not str(html).strip():
        return []
    html = str(html)
    css = _style_text(html)
    if not css.strip():
        return ["the mockup has no <style> — its tokens (:root) and rules live there"]
    gaps = list(validate_tokens_css(css))
    tokens = parse_tokens(css)
    # the project's system, verbatim
    if project_tokens_css:
        for name, value in parse_tokens(project_tokens_css).items():
            if name not in tokens:
                gaps.append(f"project token {name} is missing from the mockup's :root — embed {TOKENS_REL} verbatim")
            elif re.sub(r"\s+", " ", tokens[name]).strip().lower() != re.sub(r"\s+", " ", value).strip().lower():
                gaps.append(f"project token {name} changed ({value!r} → {tokens[name]!r}) — the design system is the "
                            f"project's; a change to it is a person's PR, not this card's")
    # every colour is a token
    rest = _strip_root_blocks(css)
    literals = []
    for m in _COLOR_LITERAL_RE.finditer(rest):
        literals.append(f"{m.group(0).rstrip('(')} in `{_rule_for(rest, m.start())}`")
    for m in _INLINE_STYLE_RE.finditer(html):
        if _COLOR_LITERAL_RE.search(m.group(1)):
            literals.append(f"inline style=\"{m.group(1)[:40]}\"")
    if literals:
        shown = "; ".join(literals[:6]) + (f"; +{len(literals) - 6} more" if len(literals) > 6 else "")
        gaps.append(f"{len(literals)} colour literal(s) outside :root — every colour is a token "
                    f"(var(--color-…)), so the page re-themes in one place: {shown}")
    # the tokens are used, not just declared
    for name in ("--font-body", "--font-display", "--color-accent"):
        if name in tokens and f"var({name})" not in rest:
            gaps.append(f"{name} is declared but never used (var({name})) — a token nobody uses is decoration")
    # the faces are real: loaded from Google Fonts or a system face
    loaded = _loaded_families(html)
    for name in ("--font-display", "--font-body"):
        if name not in tokens:
            continue
        fams = _families(resolve(tokens, tokens[name]))
        if not fams:
            continue
        first = fams[0].lower()
        if first in GENERIC_FAMILIES or first in SYSTEM_FACES:
            continue
        if first not in loaded:
            gaps.append(f"{name} names {fams[0]!r} but nothing loads it — add the Google Fonts <link> "
                        f"(family={fams[0].replace(' ', '+')}) or use a system face; an unloaded face falls back silently")
    # self-contained but for fonts
    for link in _LINK_RE.findall(html):
        m = _HREF_RE.search(link)
        href = (m.group(1) if m else "").strip()
        if href.startswith(("http://", "https://", "//")) and not any(h in href for h in FONT_HOSTS):
            gaps.append(f"external resource {href[:60]!r} — the mockup is self-contained (Google Fonts is the one exception)")
    return gaps


# ─────────────────────────────────────────────────────────────── the project's system (git)
_CACHE: Dict[tuple, tuple] = {}
_TTL = 60


def forget(issue_key: str) -> None:
    key = str(issue_key or "").strip().upper()
    for k in [k for k in _CACHE if k[1] == key]:
        _CACHE.pop(k, None)


BRAND_REL = ".olympus/design/brand.md"
_BRAND_PRIMARY = re.compile(r"(?im)^[\s>*-]*(?:\*\*)?(?:primary|brand colou?r|main colou?r|สีหลัก)\b[^#\n]*?(#[0-9a-f]{6}|#[0-9a-f]{3})\b")


def brand_primary(brand_md: Optional[str]) -> Optional[str]:
    """The team's primary colour from brand.md (`Primary: #0f766e`, `สีหลัก #…`), or None."""
    m = _BRAND_PRIMARY.search(brand_md or "")
    return m.group(1) if m else None


def design_rationale_gaps(design_md: str, tokens_css: str, brand_md: Optional[str] = None) -> List[str]:
    """`artifact.design_rationale` — the FIRST UI card's design.md says where the identity comes
    from, the way a designer's handoff does: the brand (the team's brand.md, or the direction this
    card proposes — audience, personality, the seed colour and why), and what every colour token
    is FOR. And the accent honours the team's primary colour when brand.md names one.
    9 Nov 2026 (the user): the palette came from nowhere — no theme, no colour set to use."""
    md = design_md or ""
    gaps = []
    if not re.search(r"(?im)^#+.*\bbrand|^\W*brand\b|แบรนด์", md):
        gaps.append("design.md has no Brand section — say where the identity comes from: the team's "
                    f"{BRAND_REL} when there is one, else the direction you propose (who uses it, three "
                    "personality words, the SEED colour and why it belongs to this subject). A person may "
                    "later replace it with the real brand colours by a PR")
    if not re.search(r"(?im)^#+.*(?:palette|colou?r|สี)", md):
        gaps.append("design.md has no Palette section — a heading naming the colours and what each is for")
    roles = [n for n in parse_tokens(tokens_css or "") if n.startswith("--color-")]
    unexplained = [n for n in roles if n not in md]
    if roles and len(unexplained) > len(roles) // 3:
        gaps.append(f"design.md explains too few colour tokens: {unexplained[:8]} are never named — each "
                    f"colour role says what it is for (derive_palette's report lists the uses)")
    primary = brand_primary(brand_md)
    accent = parse_tokens(tokens_css or "").get("--color-accent")
    if primary and accent:
        try:
            from core.palette import hue_distance, chroma_of
            if chroma_of(primary) > 0.04 and hue_distance(primary, accent.strip()) > 20:
                gaps.append(f"the team's {BRAND_REL} names the primary colour {primary}; --color-accent "
                            f"{accent.strip()} is another hue — derive the palette from the brand: "
                            f"derive_palette(\"{primary}\")")
        except ValueError:
            pass
    return gaps


def design_system_from_git(issue_key: str, base_branch: str = "main") -> Optional[dict]:
    """{"tokens_css", "guide", "ref"} from the card's branch (newest), else main; None when the
    project has no design system yet. fetch + show on the design writer's clone, no working tree."""
    from core.contract_store import writer_workspace, _has_clone, _fetch_base, _git, DESIGN_BRANCH_AGENT
    key = str(issue_key or "").strip().upper()
    if not key:
        return None
    ws = writer_workspace(key)
    hit = _CACHE.get((ws, key))
    if hit and time.time() - hit[0] < _TTL:
        return hit[1]
    if not _has_clone(ws, f"design_system_from_git({key})"):
        return None
    from core.tools.git_ops import _resumable_branch
    _fetch_base(ws, base_branch)
    branch = _resumable_branch(ws, key, DESIGN_BRANCH_AGENT, base_branch)
    found = None
    brand = None
    for ref in ([f"origin/{branch}"] if branch else []) + [f"origin/{base_branch}"]:
        b = _git(ws, f'git show "{ref}:{BRAND_REL}"')
        if b and not b.startswith("fatal:") and b.strip():
            brand = b
            break
    for ref in ([f"origin/{branch}"] if branch else []) + [f"origin/{base_branch}"]:
        css = _git(ws, f'git show "{ref}:{TOKENS_REL}"')
        if css and not css.startswith("fatal:") and "--" in css:
            guide = _git(ws, f'git show "{ref}:{GUIDE_REL}"')
            found = {"tokens_css": css, "guide": None if (not guide or guide.startswith("fatal:")) else guide, "ref": ref}
            break
    if found is not None:
        found["brand"] = brand
    elif brand:
        found = {"tokens_css": None, "guide": None, "ref": None, "brand": brand}
    _CACHE[(ws, key)] = (time.time(), found)
    return found


# ─────────────────────────────────────────────────────────────── the coder's side
_SOURCE_EXTS = (".css", ".scss", ".ts", ".tsx", ".js", ".jsx", ".html", ".jinja", ".jinja2", ".j2",
                ".py", ".vue", ".svelte", ".mjs")
_SKIP_DIRS = ("node_modules", ".git", ".olympus", "dist", "build", "android", "ios", ".expo", ".venv",
              "__pycache__", "coverage", "results")


def _camel(name: str) -> str:
    parts = name.lstrip("-").split("-")
    return parts[0] + "".join(p[:1].upper() + p[1:] for p in parts[1:])


def missing_tokens_in_source(names, workspace: str) -> List[str]:
    """The tokens (`--color-accent`) that no source file under the workspace carries — as the
    custom property itself, or (a React Native theme object) its camelCase name `colorAccent`.
    The coder's DoD: the design system is in the app, not only in the mockup."""
    wanted = {str(n) for n in (names or []) if str(n).startswith("--")}
    if not wanted:
        return []
    found = set()
    for root, dirs, files in os.walk(workspace):
        dirs[:] = [d for d in dirs if d not in _SKIP_DIRS]
        for fn in files:
            if not fn.endswith(_SOURCE_EXTS):
                continue
            try:
                with open(os.path.join(root, fn), encoding="utf-8", errors="ignore") as fh:
                    text = fh.read()
            except OSError:
                continue
            for n in wanted - found:
                if n in text or _camel(n) in text:
                    found.add(n)
        if found == wanted:
            break
    return sorted(wanted - found)


def tokens_in_workspace(workspace: str) -> Dict[str, str]:
    """The project's tokens as checked out on the coder's branch ({} when there is no system)."""
    p = os.path.join(workspace, *TOKENS_REL.split("/"))
    try:
        with open(p, encoding="utf-8") as fh:
            return parse_tokens(fh.read())
    except OSError:
        return {}


def coder_brief(issue_key: str, stack: str, mockup_rel: str) -> str:
    """What Hephaestus is told on a UI card: the mockup's stylesheet is the page's stylesheet."""
    if stack == "react-native":
        how = (f"Create (or extend) ONE theme module (e.g. src/theme.ts) that declares every token of "
               f"{TOKENS_REL} under its camelCase name (--color-accent → colorAccent) with the same value, "
               f"and every screen reads colours, fonts, spacing and radius from it — never a literal in a "
               f"StyleSheet. Layout, hierarchy and the states follow the mockup screen for screen.")
    else:
        how = (f"Serve the page with the SAME stylesheet as the mockup: {TOKENS_REL} verbatim (copy it into "
               f"the app's static CSS, or inline its :root block unchanged) plus the mockup's rules — same "
               f"class names, same tokens, no colour literal in the app's CSS. The rendered page and the "
               f"mockup must look like one design.")
    return (f"DESIGN (the mockup is the spec for how it LOOKS, not only what it shows):\n"
            f"- The mockup {mockup_rel} and the project's design system {TOKENS_REL} (+ {GUIDE_REL}) are on "
            f"your branch. Read both before writing the page.\n- {how}\n"
            f"- Definition of Done: every token {TOKENS_REL} declares is defined in the app source "
            f"(the DoD lists what is missing), and every element the ui declares carries its testID.")


# ─────────────────────────────────────────────────────────────── advisory: a VLM impression
IMPRESSION_PROMPT = (
    "You are a senior product designer reviewing a static UI mockup. In at most 60 words: score it 1-5 "
    "(5 = a finished product page a person would ship; 1 = a wireframe), name the ONE thing that most "
    "makes it look generic or unfinished, and the one change with the biggest effect. Judge hierarchy, "
    "typography, spacing, colour use and whether the states (errors, empty, loading) look designed. "
    "Answer as: 'score N/5 — <weakest point> — <change>'."
)


def _playwright_cli() -> Optional[tuple]:
    """(cwd, command) of a Playwright CLI able to render: DESIGN_RENDER_DIR, else the QA repo's
    Artemis clone next to the agent workspaces. None = no renderer, the impression is skipped."""
    from core.config import settings
    candidates = [os.getenv("DESIGN_RENDER_DIR", "")]
    try:
        ws_root = os.path.dirname(str(settings.AGENT_WORKSPACE).rstrip("\\/"))
        repo = str(settings.QA_REPO_URL).rstrip("/").rsplit("/", 1)[-1].removesuffix(".git")
        candidates += [os.path.join(ws_root, f"{repo}_Artemis"), os.path.join(ws_root, f"{repo}_Regression")]
    except Exception:  # noqa: BLE001
        pass
    for d in candidates:
        if not d or not os.path.isdir(d):
            continue
        for name in ("playwright.cmd", "playwright"):
            p = os.path.join(d, "node_modules", ".bin", name)
            if os.path.isfile(p):
                return d, p
    return None


def render(html_path: str, png_path: str, width: int = 1000, height: int = 1400) -> bool:
    """Render a mockup file to PNG with Playwright's CLI. False when no renderer or it failed."""
    import subprocess
    cli = _playwright_cli()
    if not cli:
        return False
    cwd, exe = cli
    url = "file:///" + os.path.abspath(html_path).replace("\\", "/")
    png_path = os.path.abspath(png_path)      # the CLI runs in the QA repo: a relative path lands there
    try:
        subprocess.run([exe, "screenshot", f"--viewport-size={width},{height}", "--full-page", url, png_path],
                       cwd=cwd, capture_output=True, timeout=90, check=False, shell=exe.endswith(".cmd"))
    except Exception:  # noqa: BLE001
        return False
    return os.path.isfile(png_path) and os.path.getsize(png_path) > 0


def impression(html_path: str) -> str:
    """One line from the VLM about the rendered mockup — "" when disabled, unrenderable or silent.
    Advisory: appended to the save output, never a gate."""
    if os.getenv("DESIGN_IMPRESSION", "1") in ("0", "false", "no"):
        return ""
    png = html_path + ".png"
    try:
        if not render(html_path, png):
            return ""
        from core.vlm_client import describe_image
        with open(png, "rb") as fh:
            out = describe_image(fh.read(), IMPRESSION_PROMPT)
        return re.sub(r"\s+", " ", out or "").strip()[:400]
    except Exception:  # noqa: BLE001
        return ""
    finally:
        try:
            os.remove(png)
        except OSError:
            pass
