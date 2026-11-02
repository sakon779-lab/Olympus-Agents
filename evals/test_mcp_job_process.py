# -*- coding: utf-8 -*-
"""MCP jobs run in a FRESH process — no MCP restart for agent/core changes (2 Nov 2026).

The user asked why every fix needed "quit Claude, reopen": the servers imported the agent once and
Python never re-reads a module. Now each job is `python mcp_servers/job_child.py <spec>`. This eval
proves the properties that make that worth it, on the real job_process and the real servers:

  1. a job sees the code on disk NOW — edit the target between two jobs, the second runs the edit
  2. a crash comes back as FAILED with the child's traceback, not a vanished thread
  3. the child's stdin is empty (the server's stdin is the MCP protocol pipe)
  4. cancel stops the child AND what it started (process tree), promptly
  5. Hephaestus / Athena / Artemis servers: start → status COMPLETED with the result and where the
     logs are; cancel → CANCELLED and the process is gone
  6. Apollo (not imported — it loads a 2.2 GB reranker): every async sync action maps to a real
     function whose signature accepts the kwargs the server sends, and goes through job_process

    python evals/test_mcp_job_process.py
"""
import ast
import importlib
import inspect
import os
import sys
import tempfile
import textwrap
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ["ARTEMIS_SKIP_DEPLOY_GATE"] = "true"

PASS = FAIL = 0


def check(name, cond, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  OK   %s" % name)
    else:
        FAIL += 1
        print("  FAIL %s %s" % (name, str(extra)[:400]))


FIX = tempfile.mkdtemp(prefix="jobfix_")
os.environ["PYTHONPATH"] = FIX + os.pathsep + os.environ.get("PYTHONPATH", "")


def write_fixture(version):
    with open(os.path.join(FIX, "jobfix.py"), "w", encoding="utf-8") as f:
        f.write(textwrap.dedent(f'''
            import os, subprocess, sys, time
            def echo(task="", job_id="", resume=False, **kw):
                from core.config import settings
                return f"{version} task={{task}} resume={{resume}} agent={{settings.CURRENT_AGENT_NAME}}"
            def boom(**kw):
                raise ValueError("kaboom")
            def stdin_probe(**kw):
                return repr(sys.stdin.read())
            def sleepy(**kw):
                child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
                open(os.path.join({FIX!r}, "grandchild.pid"), "w").write(str(child.pid))
                time.sleep(120)
        '''))


def alive(pid):
    import subprocess
    out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}"], capture_output=True, text=True).stdout \
        if os.name == "nt" else ("" if subprocess.run(["kill", "-0", str(pid)]).returncode else str(pid))
    return str(pid) in out


from mcp_servers import job_process as JP  # noqa: E402

# the jobs below write into the real logs/mcp_jobs/ — the monitor's log panel reads it, so every
# file this eval creates is removed at the end (otherwise the panel shows test jobs)
os.makedirs(JP.JOBS_DIR, exist_ok=True)
BEFORE = set(os.listdir(JP.JOBS_DIR))

print("== 1-3. job_process on its own ==")
write_fixture("v1")
p = JP.spawn("Hephaestus", "jp_t1", "jobfix:echo", {"task": "Implement X-1", "resume": False}, task="Implement X-1")
r = JP.wait_result(p, "Hephaestus", "jp_t1")
check("a job runs the target in a fresh process", r.get("ok") and r["result"].startswith("v1 task=Implement X-1"), r)
check("…with the agent identity set before import", "agent=Hephaestus" in str(r.get("result")), r)
write_fixture("v2")
r = JP.wait_result(JP.spawn("Hephaestus", "jp_t2", "jobfix:echo", {"task": "t"}), "Hephaestus", "jp_t2")
check("the NEXT job sees the code edited on disk — no restart", str(r.get("result")).startswith("v2"), r)
r = JP.wait_result(JP.spawn("Hephaestus", "jp_t3", "jobfix:boom", {}), "Hephaestus", "jp_t3")
check("a crash comes back as a failure with the child's traceback",
      not r.get("ok") and "kaboom" in r.get("error", "") and "Traceback" in r.get("error", ""), r)
r = JP.wait_result(JP.spawn("Hephaestus", "jp_t4", "jobfix:stdin_probe", {}), "Hephaestus", "jp_t4")
check("the child's stdin is empty, never the server's pipe", r.get("result") == "''", r)
check("the child's output is a file next to the job", os.path.isfile(JP.paths("Hephaestus", "jp_t4")["out"]))

print("\n== 4. cancel stops the whole process tree ==")
try:
    os.remove(os.path.join(FIX, "grandchild.pid"))
except OSError:
    pass
p = JP.spawn("Hephaestus", "jp_t5", "jobfix:sleepy", {})
for _ in range(60):
    if os.path.exists(os.path.join(FIX, "grandchild.pid")):
        break
    time.sleep(0.5)
gpid = int(open(os.path.join(FIX, "grandchild.pid")).read())
t0 = time.time()
JP.kill_tree(p)
r = JP.wait_result(p, "Hephaestus", "jp_t5")
time.sleep(1)
check("the job process ends promptly", time.time() - t0 < 15 and p.poll() is not None, time.time() - t0)
check("…and so does the process it started", not alive(gpid), gpid)
check("…reported as a failure without a result", not r.get("ok"), r)

print("\n== 5. the three agent servers, for real ==")
SERVERS = [("server_hephaestus", "assign_task_async", "check_task_status", "cancel_task",
            {"task_description": "Implement X-9"}),
           ("server_athena", "start_qa_design_async", "check_qa_status", "cancel_qa_job", {"issue_key": "X-9"}),
           ("server_artemis", "start_test_automation_async", "check_test_status", "cancel_test_job",
            {"issue_key": "X-9"})]
real_stdout = sys.stdout
for mod_name, start, status, cancel, kwargs in SERVERS:
    srv = importlib.import_module(f"mcp_servers.{mod_name}")
    sys.stdout = real_stdout                                   # servers point stdout at stderr
    check(f"{mod_name}: loading the server did not import its agent (jobs import it, fresh)",
          f"agents.{mod_name[7:]}.agent" not in sys.modules, [m for m in sys.modules if m.startswith("agents.")])
    src = open(srv.__file__, encoding="utf-8").read()
    check(f"{mod_name}: no in-process agent call left", f"run_{mod_name[7:]}_task(" not in src
          and "job_process.spawn(" in src)
    srv.JOB_TARGET = "jobfix:echo"
    msg = getattr(srv, start)(**kwargs)
    job_id = msg.split("Job ID: ")[1].split()[0].strip()
    out = ""
    for _ in range(120):
        out = getattr(srv, status)(job_id)
        if "COMPLETED" in out or "FAILED" in out:
            break
        time.sleep(0.5)
    check(f"{mod_name}: start → COMPLETED with the child's result", "COMPLETED" in out and "v2 task=" in out, out)
    check(f"{mod_name}: the status says where the logs are", "process output:" in out, out)
    srv.JOB_TARGET = "jobfix:sleepy"
    job_id = getattr(srv, start)(**kwargs).split("Job ID: ")[1].split()[0].strip()
    for _ in range(60):
        with srv.JOBS_LOCK:
            proc = srv.JOBS[job_id].get("proc")
        if proc is not None:
            break
        time.sleep(0.25)
    time.sleep(2)
    msg = getattr(srv, cancel)(job_id)
    time.sleep(1)
    check(f"{mod_name}: cancel stops the process", proc is not None and proc.poll() is not None
          and "CANCELLED" in getattr(srv, status)(job_id).upper(), msg)

print("\n== 6. Apollo's sync jobs (source-level: importing it loads the reranker) ==")
apollo_src = open(os.path.join(ROOT, "mcp_servers", "server_apollo.py"), encoding="utf-8").read()
tree = ast.parse(apollo_src)
worker = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "background_worker")
wsrc = ast.get_source_segment(apollo_src, worker)
check("Apollo's worker runs sync jobs through job_process.spawn", "job_process.spawn(" in wsrc
      and "sync_ticket_to_knowledge_base(args" not in wsrc)
targets_node = next(n for n in ast.walk(worker) if isinstance(n, ast.Assign)
                    and getattr(n.targets[0], "id", "") == "targets")
targets = {k.value: v.elts[0].value for k, v in zip(targets_node.value.keys, targets_node.value.values)}
kw_keys = {k.value: [kk.value for kk in v.elts[1].keys] for k, v in zip(targets_node.value.keys, targets_node.value.values)}
sent = set()
for n in ast.walk(tree):
    if isinstance(n, ast.Call) and getattr(n.func, "attr", getattr(n.func, "id", "")) == "Thread":
        for kw in n.keywords:
            if kw.arg == "args" and isinstance(kw.value, ast.Tuple) and len(kw.value.elts) >= 2 \
                    and isinstance(kw.value.elts[1], ast.Constant):
                sent.add(kw.value.elts[1].value)
check("every action a tool sends has a target", sent and sent <= set(targets), (sent, set(targets)))
for action, target in targets.items():
    module, _, name = target.partition(":")
    try:
        fn = getattr(importlib.import_module(module), name)
        inspect.signature(fn).bind(**{k: None for k in kw_keys[action]})
        ok = True
    except Exception as e:  # noqa: BLE001
        ok = e
    check(f"Apollo {action} → {target} accepts {kw_keys[action]}", ok is True, ok)

print("\n== 7. the monitor's log panel shows a job's process output ==")
# a job that dies before the agent opens its log leaves its traceback only in the .out file;
# /logs/{agent} must pick that file when it is the newest, or the panel shows the last round
crash_out = JP.paths("Hephaestus", "jp_t3")["out"]
check("a crashed job's traceback is in its .out file", "kaboom" in open(crash_out, encoding="utf-8").read())
future = time.time() + 120
os.utime(crash_out, (future, future))
try:
    from a2a.gateway import agent_log
    panel = agent_log("hephaestus", lines=40)
    check("/logs/hephaestus shows the newest job's .out", panel.get("file", "").endswith("hephaestus_jp_t3.out")
          and "kaboom" in "\n".join(panel.get("lines", [])), panel)
except ImportError as e:  # the gateway's own deps (fastapi) missing in this env
    check("a2a.gateway importable", False, e)

time.sleep(1)                                                  # let cancelled children release files
for name in set(os.listdir(JP.JOBS_DIR)) - BEFORE:
    try:
        os.remove(os.path.join(JP.JOBS_DIR, name))
    except OSError:
        pass
check("the eval leaves no job files behind", not (set(os.listdir(JP.JOBS_DIR)) - BEFORE),
      set(os.listdir(JP.JOBS_DIR)) - BEFORE)

print()
print("%d passed, %d failed" % (PASS, FAIL))
sys.exit(1 if FAIL else 0)
