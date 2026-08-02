import os
import re
import sys
import threading
from datetime import datetime

_TICKET_RE = re.compile(r"\b([A-Z][A-Z0-9]+-\d+)\b")

# The repo root — core/utils.py -> core -> <root>. Agents resolved this ad hoc, three different ways.
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def agent_log_path(agent: str, issue_key: str = None, job_id: str = None,
                   task: str = None) -> str:
    """`logs/<agent>/<agent>_<TICKET>_<YYYYMMDD-HHMMSS>_<job>.log` — one shape for every agent.

    Each agent had invented its own: `job_<hash>`, `job_qa_<hash>`, `job_rf_<hash>`,
    `job_manual_<hash>`, `job_<TICKET>`, `recentcode-<hash>`. Five of the six carried no ticket
    and no timestamp, so finding the run behind a question meant opening files one by one; and
    Hermes, keyed on the ticket alone, silently OVERWROTE its own log every time a card was
    redeployed — the PLRS-48 first-deploy log is simply gone.

    The ticket comes from `issue_key`, else from the task text ("Implement PLRS-49" -> PLRS-49).
    """
    agent = (agent or "agent").strip().lower()
    ticket = (issue_key or "").strip().upper()
    if not ticket and task:
        m = _TICKET_RE.search(task)
        ticket = m.group(1) if m else ""
    parts = [agent, ticket or "no-ticket", datetime.now().strftime("%Y%m%d-%H%M%S")]
    if job_id:
        parts.append(str(job_id)[:8])
    directory = os.path.join(_ROOT, "logs", agent)
    os.makedirs(directory, exist_ok=True)
    return os.path.join(directory, "_".join(parts) + ".log")


class DualLogger:
    """Thread-aware stdout tee — routes output to per-thread log files + terminal.

    When multiple agents run in parallel threads, each gets its own log file
    while sharing the terminal.  A process-wide singleton replaces sys.stdout
    once; subsequent ``DualLogger(filepath)`` calls just register a new file
    for the calling thread.

    Usage (unchanged call-site)::

        dual_logger = DualLogger(filepath)
        sys.stdout = dual_logger          # safe — always the same singleton
        ...
        dual_logger.close()               # unregister this thread's file
    """

    _instance = None
    _install_lock = threading.Lock()

    def __new__(cls, filepath: str):
        with cls._install_lock:
            if cls._instance is None:
                inst = super().__new__(cls)
                inst.terminal = sys.__stdout__
                inst._lock = threading.Lock()
                inst._logs = {}
                inst.encoding = getattr(sys.__stdout__, "encoding", "utf-8")
                cls._instance = inst
        cls._instance._register(filepath)
        return cls._instance

    def _register(self, filepath: str):
        tid = threading.get_ident()
        fh = open(filepath, "a", encoding="utf-8")
        with self._lock:
            old = self._logs.pop(tid, None)
        if old:
            old.close()
        with self._lock:
            self._logs[tid] = fh

    def write(self, message: str):
        tid = threading.get_ident()
        with self._lock:
            self.terminal.write(message)
            fh = self._logs.get(tid)
            if fh:
                fh.write(message)
                fh.flush()

    def flush(self):
        self.terminal.flush()
        tid = threading.get_ident()
        with self._lock:
            fh = self._logs.get(tid)
            if fh:
                fh.flush()

    def close(self):
        """Unregister the calling thread's log file."""
        tid = threading.get_ident()
        with self._lock:
            fh = self._logs.pop(tid, None)
        if fh:
            fh.close()

    def reconfigure(self, **kwargs):
        if hasattr(self.terminal, "reconfigure"):
            self.terminal.reconfigure(**kwargs)
