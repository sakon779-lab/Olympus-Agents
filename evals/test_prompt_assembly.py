"""Prompt-assembly checks for ALL agents (skill files standard — Athena V3 pattern).

รันแบบ script: python evals/test_prompt_assembly.py
ตรวจว่า skill files โหลดครบ, ประกอบเข้า SYSTEM_PROMPT ถูกตำแหน่ง, ไม่มี artifact หลุด
(ไม่ใช้ LLM — เร็วพอรันทุกครั้งหลังแก้ skill file หรือ prompt logic)
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import core.network_fix  # noqa: F401,E402
from core.config import settings  # noqa: E402

FAILURES = []


def check(name, cond, detail=""):
    status = "PASS" if cond else "FAIL"
    print(f"  {status} {name}" + (f" — {detail}" if detail and not cond else ""))
    if not cond:
        FAILURES.append(name)


AGENTS = {
    # agent: (module, expected skill files, section headers ที่ต้องอยู่ใน prompt)
    "Apollo": ("agents.apollo.agent",
               ["10-routing-rules.md"],
               ["DECISION TREE", "TOOLS AVAILABLE", "RESPONSE FORMAT"]),
    "Artemis": ("agents.artemis.agent",
                ["10-holistic-4-phases.md", "20-anti-patterns.md", "30-coding-standards.md",
                 "40-debugging-rules.md", "50-robot-example.md"],
                ["IMMEDIATE ACTION PROTOCOL", "HOLISTIC TEST IMPLEMENTATION", "ANTI-PATTERNS",
                 "PROJECT CODING STANDARDS", "WORKFLOW", "RESPONSE FORMAT"]),
    "Hephaestus": ("agents.hephaestus.agent",
                   ["10-coding-rules.md", "20-core-philosophy.md", "30-architecture-testing.md",
                    "40-troubleshooting.md", "50-technical-constraints.md", "60-docker-rules.md",
                    "70-database-testing-fix.md"],
                   ["SAFE CONTENT WRITING PROTOCOL", "SPECIALIZED CODING RULES", "CORE PHILOSOPHY",
                    "ARCHITECTURE & TESTING STANDARDS", "WORKFLOW", "DOCKER — NOT YOURS TO RUN",
                    "FINAL INSTRUCTIONS"]),
}

for agent_name, (mod_path, skill_files, headers) in AGENTS.items():
    print(f"== {agent_name} ==")
    settings.CURRENT_AGENT_NAME = agent_name
    mod = __import__(mod_path, fromlist=["SYSTEM_PROMPT", "_SKILLS"])
    prompt = mod.SYSTEM_PROMPT
    skills = mod._SKILLS

    check("skill files loaded", set(skills.keys()) == set(skill_files),
          f"expected {sorted(skill_files)}, got {sorted(skills.keys())}")

    for fname in skill_files:
        content = skills.get(fname, "")
        check(f"{fname} non-empty", bool(content.strip()))
        first_line = content.strip().splitlines()[0] if content.strip() else ""
        check(f"{fname} inserted into prompt", first_line in prompt, f"missing: {first_line[:60]}")

    for header in headers:
        check(f"prompt has: {header}", header in prompt)

    check("no unresolved placeholder", "_SKILLS[" not in prompt)
    check("no doubled braces leaked", "{{" not in prompt and "}}" not in prompt)


# ---------------------------------------------------------------------------------------------
# Log plumbing. Every agent builds its log path at the top of its run function, which no eval
# reaches without an LLM — so the log-naming refactor left Themis's review header referring to a
# `ts` that no longer existed, and it stayed broken until a live review crashed on it. These calls
# cost nothing and cover the one path that otherwise only executes on a real run.
print("\n=== LOG PLUMBING ===")
from core.utils import agent_log_path  # noqa: E402

for _agent in ("prometheus", "themis", "athena", "hephaestus", "artemis", "hermes", "apollo"):
    _name = os.path.basename(agent_log_path(_agent, issue_key="PLRS-1", job_id="deadbeef"))
    check(f"{_agent} log path", _name.startswith(f"{_agent}_PLRS-1_"), _name)

_name = os.path.basename(agent_log_path("athena", task="Design test cases for PLRS-49"))
check("ticket read out of the task text", "PLRS-49" in _name, _name)

try:
    from agents.themis.agent import _review_log
    with _review_log("design", "PLRS-1") as _p:
        check("themis review-log context opens", bool(_p))
except Exception as _e:
    check("themis review-log context opens", False, f"{type(_e).__name__}: {_e}")

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} FAILURE(S): {FAILURES}")
    sys.exit(1)
print("ALL PROMPT ASSEMBLY CHECKS PASSED")
