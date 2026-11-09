"""A colour SYSTEM from one seed, the way a designer builds one — not hexes picked one by one.

The user (9 Nov 2026), after Iris's first Gemini mockup came out "nicer but still the generic blue":
we never gave her a main theme or a palette to use; a UX/UI designer has a method for that, so the
agent must have it too. The method, from the prior art: Material 3 builds every role from a seed
colour's tonal palette (HCT); Radix Colors gives each hue a 12-step scale with a defined use per
step; Refactoring UI: greys are tinted toward the brand hue, shades are a planned scale, and the
semantic colours (danger, success, warning) are separate from the accent. Here: OKLCH (perceptual
lightness, so a step looks like a step), roles named by job, and WCAG 2.2 contrast GUARANTEED by
construction — the lightness of every text role is walked until it reads, not hoped for.

    derive_palette("#0f766e")  →  {"--color-bg": "#…", …}, report lines
The designer chooses the SEED (and why — the subject's world or the team's brand.md); the system
follows from it. `tokens_css(palette)` renders the :root block.
"""
import math
from typing import Dict, List, Tuple

# ── sRGB ↔ OKLab ↔ OKLCH (Björn Ottosson's OKLab, 2020) ──────────────────────────────────────


def _hex_rgb(h: str) -> Tuple[float, float, float]:
    h = h.strip().lstrip("#")
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    if len(h) != 6:
        raise ValueError(f"not a #rrggbb colour: {h!r}")
    return tuple(int(h[i:i + 2], 16) / 255 for i in (0, 2, 4))


def _rgb_hex(rgb) -> str:
    return "#" + "".join(f"{round(max(0.0, min(1.0, c)) * 255):02x}" for c in rgb)


def _lin(c: float) -> float:
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def _gam(c: float) -> float:
    return 12.92 * c if c <= 0.0031308 else 1.055 * (c ** (1 / 2.4)) - 0.055


def _to_oklch(hex_: str) -> Tuple[float, float, float]:
    r, g, b = (_lin(c) for c in _hex_rgb(hex_))
    l_ = (0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b) ** (1 / 3)
    m_ = (0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b) ** (1 / 3)
    s_ = (0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b) ** (1 / 3)
    L = 0.2104542553 * l_ + 0.7936177850 * m_ - 0.0040720468 * s_
    a = 1.9779984951 * l_ - 2.4285922050 * m_ + 0.4505937099 * s_
    bb = 0.0259040371 * l_ + 0.7827717662 * m_ - 0.8086757660 * s_
    return L, math.hypot(a, bb), (math.degrees(math.atan2(bb, a)) + 360) % 360


def _rgb_of(L: float, C: float, H: float):
    a, b = C * math.cos(math.radians(H)), C * math.sin(math.radians(H))
    l_ = (L + 0.3963377774 * a + 0.2158037573 * b) ** 3
    m_ = (L - 0.1055613458 * a - 0.0638541728 * b) ** 3
    s_ = (L - 0.0894841775 * a - 1.2914855480 * b) ** 3
    r = 4.0767416621 * l_ - 3.3077115913 * m_ + 0.2309699292 * s_
    g = -1.2684380046 * l_ + 2.6097574011 * m_ - 0.3413193965 * s_
    bl = -0.0041960863 * l_ - 0.7034186147 * m_ + 1.7076147010 * s_
    return r, g, bl


def oklch_hex(L: float, C: float, H: float) -> str:
    """The sRGB colour nearest the asked one: chroma is reduced until it fits the gamut."""
    L = max(0.0, min(1.0, L))
    c = C
    for _ in range(40):
        rgb = _rgb_of(L, c, H)
        if all(-1e-4 <= v <= 1 + 1e-4 for v in rgb):
            return _rgb_hex(_gam(max(0.0, min(1.0, v))) for v in rgb)
        c *= 0.9
    return _rgb_hex(_gam(max(0.0, min(1.0, v))) for v in _rgb_of(L, 0, H))


def _lum(hex_: str) -> float:
    r, g, b = (_lin(c) for c in _hex_rgb(hex_))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a: str, b: str) -> float:
    la, lb = sorted((_lum(a), _lum(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def _reads_on(L: float, C: float, H: float, backgrounds: List[str], ratio: float = 4.5, darker: bool = True) -> str:
    """Walk lightness (darker or lighter) until the colour reads on every background."""
    for _ in range(60):
        col = oklch_hex(L, C, H)
        if all(contrast(col, bg) >= ratio for bg in backgrounds):
            return col
        L += -0.015 if darker else 0.015
    return oklch_hex(L, C, H)


# ── the system ─────────────────────────────────────────────────────────────────────────────
# Fixed hues for meanings people already know; their own lightness is walked to read.
_SEMANTIC_H = {"danger": 27.0, "success": 150.0, "warning": 70.0, "info": 245.0}
NEUTRALS = ("tinted", "warm", "cool", "pure")


def derive_palette(seed: str, neutral: str = "tinted") -> Tuple[Dict[str, str], List[str]]:
    """(tokens, report). `seed` = the brand's or the subject's colour (#rrggbb). `neutral` = how
    the greys lean: toward the seed (tinted, the default — chosen, not inherited), warm, cool, or
    pure. Every text role reads at ≥ 4.5:1 on bg and surface, on-accent on accent too."""
    if neutral not in NEUTRALS:
        raise ValueError(f"neutral must be one of {NEUTRALS}")
    L, C, H = _to_oklch(seed)
    nh = {"tinted": H, "warm": 70.0, "cool": 250.0, "pure": H}[neutral]
    nc = 0.0 if neutral == "pure" else 1.0
    bg = oklch_hex(0.985, 0.006 * nc, nh)
    surface = oklch_hex(0.998, 0.002 * nc, nh)
    surface_2 = oklch_hex(0.962, 0.010 * nc, nh)
    line = oklch_hex(0.885, 0.014 * nc, nh)
    on_light = [bg, surface]
    ink = _reads_on(0.24, 0.025 * nc, nh, on_light, 7.0)
    muted = _reads_on(0.50, 0.022 * nc, nh, on_light + [surface_2], 4.5)
    # the accent keeps the seed's hue and chroma; its lightness moves only as far as legibility needs
    accent = oklch_hex(L, C, H)
    white, ink_dark = "#ffffff", ink
    if contrast(white, accent) >= 4.5:
        on_accent = white
    elif contrast(ink_dark, accent) >= 4.5 and L > 0.7:
        on_accent = ink_dark                     # a light seed (yellow, mint) carries dark text
    else:
        accent = _reads_on(L, C, H, [white], 4.5)
        on_accent = white
    aL, aC, aH = _to_oklch(accent)
    accent_strong = oklch_hex(aL - 0.07, aC, aH)            # hover / pressed
    accent_soft = oklch_hex(0.95, min(aC, 0.045), aH)       # selected background, highlight
    accent_text = _reads_on(min(aL, 0.5), aC, aH, on_light + [accent_soft], 4.5)  # accent used AS text/link
    tokens = {
        "--color-bg": bg, "--color-surface": surface, "--color-surface-2": surface_2,
        "--color-line": line, "--color-ink": ink, "--color-muted": muted,
        "--color-accent": accent, "--color-accent-strong": accent_strong,
        "--color-accent-soft": accent_soft, "--color-accent-text": accent_text,
        "--color-on-accent": on_accent, "--color-focus": accent_text,
    }
    for name, h in _SEMANTIC_H.items():
        soft = oklch_hex(0.955, 0.035, h)
        tokens[f"--color-{name}"] = _reads_on(0.52, 0.16, h, on_light + [soft], 4.5)
        tokens[f"--color-{name}-soft"] = soft
    report = [f"seed {seed} → oklch({L:.2f} {C:.3f} {H:.0f}); neutrals {neutral}"]
    for fg, bgs in (("--color-ink", ("--color-bg", "--color-surface")),
                    ("--color-muted", ("--color-bg", "--color-surface", "--color-surface-2")),
                    ("--color-on-accent", ("--color-accent",)),
                    ("--color-accent-text", ("--color-bg", "--color-surface", "--color-accent-soft")),
                    ("--color-danger", ("--color-bg", "--color-surface", "--color-danger-soft")),
                    ("--color-success", ("--color-bg", "--color-success-soft"))):
        report.append(f"{fg}: " + ", ".join(f"{contrast(tokens[fg], tokens[b]):.1f}:1 on {b}" for b in bgs))
    if C > 0.06 and min(abs(aH - _SEMANTIC_H["danger"]), 360 - abs(aH - _SEMANTIC_H["danger"])) < 25:
        report.append("warning: the accent shares the danger hue — an error will not stand apart from the "
                      "primary action. Choose another seed, or carry every error with its icon + "
                      "--color-danger-soft background, never colour alone")
    if accent != oklch_hex(L, C, H):
        report.append(f"note: the seed was darkened to {accent} so text on it reads (white on the seed was "
                      f"{contrast(white, oklch_hex(L, C, H)):.1f}:1)")
    return tokens, report


ROLE_USE = {
    "--color-bg": "page background (the 60%: quiet, tinted toward the brand)",
    "--color-surface": "cards, inputs, panels",
    "--color-surface-2": "a recessed area: a result panel, a table header, a selected-but-quiet zone",
    "--color-line": "borders and dividers",
    "--color-ink": "running text and headings",
    "--color-muted": "secondary text, hints, captions (still ≥ 4.5:1)",
    "--color-accent": "the ONE accent (the 10%): the primary action, the selected option",
    "--color-accent-strong": "the accent pressed / hovered",
    "--color-accent-soft": "a selected or highlighted background",
    "--color-accent-text": "the accent used as text: a link, a figure that must stand out",
    "--color-on-accent": "text and icons on the accent",
    "--color-focus": "the keyboard focus ring",
    "--color-danger": "error text and icons (never the accent)",
    "--color-danger-soft": "an error message's background",
    "--color-success": "success text and icons",
    "--color-success-soft": "a success message's background",
    "--color-warning": "warning text and icons",
    "--color-warning-soft": "a warning's background",
    "--color-info": "neutral notice text",
    "--color-info-soft": "a notice's background",
}


def hue_of(hex_: str) -> float:
    return _to_oklch(hex_)[2]


def chroma_of(hex_: str) -> float:
    return _to_oklch(hex_)[1]


def hue_distance(a: str, b: str) -> float:
    d = abs(hue_of(a) - hue_of(b)) % 360
    return min(d, 360 - d)


def tokens_css(tokens: Dict[str, str]) -> str:
    rows = [f"  {k}: {v};{' ' * max(1, 22 - len(k) - len(v))}/* {ROLE_USE.get(k, '')} */" for k, v in tokens.items()]
    return ":root {\n" + "\n".join(rows) + "\n}\n"
