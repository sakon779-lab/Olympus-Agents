# -*- coding: utf-8 -*-
"""The trim budget follows the model (core/model_limits, 7 Nov 2026).

  1. known DeepSeek names → 1M context, 384K output; an unknown model → None (never guessed)
  2. get_llm_config: explicit <AGENT>_NUM_CTX wins; else the model's window; else NUM_CTX
  3. ctx_budget_chars scales with it

No network. Run: python evals/test_model_limits.py
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
os.environ["RECORD_HISTORY"] = "0"

from core.config import settings  # noqa: E402
from core.model_limits import context_window, max_output  # noqa: E402

FAILURES = []


def check(name, condition, detail=""):
    print(("  PASS " if condition else "  FAIL ") + name)
    if not condition:
        FAILURES.append(name)
        if detail:
            print("        " + str(detail)[:400])


print("== 1. the table ==")
for m in ("deepseek-flash", "deepseek-v4-flash", "deepseek-v4-pro", "deepseek-chat", "deepseek-reasoner", "deepseek/deepseek-v4-pro"):
    check(f"{m}: 1M context, 384K output", context_window(m) == 1_000_000 and max_output(m) == 384_000)
check("an unknown model is not guessed", context_window("qwen2.5:14b") is None and max_output("") is None)

print("\n== 2. get_llm_config ==")
_orig = settings._agent_env
_orig_gmf = type(settings).get_model_for
try:
    settings._agent_env = lambda agent, param: {("Zeta", "MODEL"): "deepseek-v4-pro"}.get((agent, param))
    type(settings).get_model_for = lambda self, a: "deepseek-v4-pro" if a == "Zeta" else "qwen2.5:14b"
    check("no override: the model's window", settings.get_llm_config("Zeta")["num_ctx"] == 1_000_000)
    settings._agent_env = lambda agent, param: "200000" if param == "NUM_CTX" else None
    check("an explicit <AGENT>_NUM_CTX is a cap and wins", settings.get_llm_config("Zeta")["num_ctx"] == 200_000)
    settings._agent_env = lambda agent, param: None
    check("an unknown model: the global NUM_CTX", settings.get_llm_config("Other")["num_ctx"] == settings.NUM_CTX)
    from core.history_trim import ctx_budget_chars
    check("the trim budget scales with the window", ctx_budget_chars("Zeta") > ctx_budget_chars("Other") * 5)
finally:
    settings._agent_env = _orig
    type(settings).get_model_for = _orig_gmf   # restore — `del` removed the real method too

print("\n== any agent's <AGENT>_MODEL is honoured (8 Nov 2026: IRIS_MODEL was ignored) ==")
os.environ["IRIS_MODEL"] = "deepseek-v4-pro"
os.environ["ZETA_MODEL"] = "some-model"
try:
    check("Iris (not in the fixed list) gets IRIS_MODEL", settings.get_model_for("Iris") == "deepseek-v4-pro",
          settings.get_model_for("Iris"))
    check("…and so does an agent added tomorrow", settings.get_llm_config("Zeta")["model"] == "some-model")
    check("an agent with nothing set falls back to MODEL_NAME", settings.get_model_for("Nobody") == settings.MODEL_NAME)
finally:
    os.environ.pop("IRIS_MODEL", None)
    os.environ.pop("ZETA_MODEL", None)

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all checks passed")
