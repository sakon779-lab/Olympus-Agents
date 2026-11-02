"""The child side of an MCP job — `python mcp_servers/job_child.py <spec.json>` (see job_process).

Runs one target function in this fresh process, with the code that is on disk NOW, and writes
{"ok": true, "result": …} or {"ok": false, "error": <traceback>} to the spec's result_path.
The agent identity is set before the agent module is imported (CLAUDE.md: "Agent identity must
be set first"), and the run is tagged from the task text exactly like the runner scripts do,
so token rows, the issue key and the project's stack resolve the same way as a CLI run.
"""
import json
import os
import sys
import traceback


def main(spec_path: str) -> int:
    with open(spec_path, encoding="utf-8") as f:
        spec = json.load(f)
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if root not in sys.path:
        sys.path.insert(0, root)
    if spec.get("pythonpath"):
        sys.path.insert(0, spec["pythonpath"])
    result_path = spec["result_path"]

    def write(data):
        tmp = result_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, result_path)

    try:
        try:
            import core.network_fix  # noqa: F401  (IPv4 + session policy, before any HTTP)
        except ImportError:
            pass
        from core.config import ENV_FILE, settings
        try:
            from dotenv import load_dotenv
            load_dotenv(ENV_FILE)
        except ImportError:
            pass
        settings.CURRENT_AGENT_NAME = spec["agent"]
        import logging
        logging.basicConfig(stream=sys.stdout, level=logging.INFO, force=True,
                            format="%(asctime)s - %(levelname)s - %(message)s")
        if spec["agent"] == "Apollo":
            # Apollo's sync jobs have no DualLogger of their own; the monitor reads logs/apollo/
            try:
                from core.utils import agent_log_path
                fh = logging.FileHandler(agent_log_path("apollo", job_id=spec["job_id"]), encoding="utf-8")
                fh.setFormatter(logging.Formatter("%(asctime)s - %(levelname)s - %(message)s"))
                logging.getLogger().addHandler(fh)
            except OSError:
                pass
        if spec.get("task"):
            from core.agent_context import tag_run_from_task
            tag_run_from_task(spec["task"])
        import importlib
        module, _, name = spec["target"].partition(":")
        fn = getattr(importlib.import_module(module), name)
        print(f"▶️ [job_child] {spec['agent']} job {spec['job_id']} → {spec['target']}", flush=True)
        result = fn(**(spec.get("kwargs") or {}))
        write({"ok": True, "result": result if isinstance(result, (str, int, float, bool, type(None)))
               else str(result)})
        return 0
    except BaseException as e:  # noqa: BLE001 — SystemExit/KeyboardInterrupt included: report them
        error = f"{type(e).__name__}: {e}\n{traceback.format_exc()[-4000:]}"
        # into the .out file too: the monitor's log panel reads it, and a job that died before the
        # agent opened its own log has nothing else to show there
        print(f"❌ [job_child] job {spec.get('job_id')} failed — {error}", flush=True)
        write({"ok": False, "error": error})
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
