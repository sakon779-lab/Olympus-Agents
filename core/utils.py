import sys
import threading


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
