# -*- coding: utf-8 -*-
"""What each model can hold — the context window an agent's history is trimmed against (7 Nov 2026).

The user: "ควรปรับตาม model นะ อย่างถ้ารองรับ 1 M ก็จัด 1 M". The trim budget used to be one global
NUM_CTX (128k) plus hand-set per-agent overrides (200k for Artemis/Hephaestus) — 13-20% of the 1M
window DeepSeek serves, and wrong the day a model changes. Now the budget follows the MODEL the
agent runs on: `context_window(model)` from this table; an explicit `<AGENT>_NUM_CTX` still wins (a
deliberate cap), and an unknown model falls back to the global NUM_CTX.

Sources (checked 7 Nov 2026): DeepSeek "Models & Pricing" — deepseek-flash and deepseek-v4-pro,
context 1M, max output 384K; the legacy names deepseek-v4-flash / deepseek-chat / deepseek-reasoner
are still accepted and served by the Flash model. A model the table does not know is not guessed.
"""
from typing import Optional

# prefix (lower-case) → (context window tokens, max output tokens)
_LIMITS = (
    ("deepseek-v4-pro", 1_000_000, 384_000),
    ("deepseek-v4-flash", 1_000_000, 384_000),
    ("deepseek-flash", 1_000_000, 384_000),
    ("deepseek-chat", 1_000_000, 384_000),
    ("deepseek-reasoner", 1_000_000, 384_000),
)


def _env_limits():
    """`MODEL_LIMITS` in .env — a team's own models, no code change:
    MODEL_LIMITS={"my-model": [200000, 8192], "gpt-x": [128000, 16384]}  (context, max output).
    Entries here win over the built-in table (prefix match, longest first)."""
    import json
    try:
        from core.config import env_value
        raw = env_value("MODEL_LIMITS") or ""
    except Exception:  # noqa: BLE001
        import os
        raw = os.getenv("MODEL_LIMITS", "")
    try:
        data = json.loads(raw) if raw.strip() else {}
    except ValueError:
        return ()
    out = []
    for k, v in (data.items() if isinstance(data, dict) else []):
        if isinstance(v, (list, tuple)) and len(v) == 2 and all(isinstance(x, int) for x in v):
            out.append((str(k).lower(), v[0], v[1]))
    return tuple(sorted(out, key=lambda t: len(t[0]), reverse=True))


def _lookup(model: Optional[str]):
    m = str(model or "").strip().lower()
    if not m:
        return None
    m = m.rsplit("/", 1)[-1]           # "deepseek/deepseek-v4-pro" (OpenRouter-style) reads the same
    for prefix, ctx, out in _env_limits() + _LIMITS:
        if m.startswith(prefix):
            return ctx, out
    return None


def context_window(model: Optional[str]) -> Optional[int]:
    """The model's context window in tokens, or None when the model is not known."""
    hit = _lookup(model)
    return hit[0] if hit else None


def max_output(model: Optional[str]) -> Optional[int]:
    """The model's maximum output tokens, or None when the model is not known."""
    hit = _lookup(model)
    return hit[1] if hit else None
