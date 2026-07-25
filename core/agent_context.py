import threading

_local = threading.local()

# A full-chain run spans several handler threads (the A2A bus runs each handler in its own
# daemon thread), so the run id is a PROCESS-wide global — not thread-local — so every agent
# thread in the run sees the same id. Set once at chain kickoff (run_fullchain.py).
_run_lock = threading.Lock()
_run_id = None
_issue_key = None   # the ticket this run is for; project = its key prefix (PARK-3 -> "PARK")

def get_agent_name() -> str:
    """Return the current agent name for this thread (default: 'Common')."""
    return getattr(_local, 'agent_name', 'Common')

def set_agent_name(name: str) -> None:
    """Set the current agent name for this thread only."""
    _local.agent_name = name

def get_run_id():
    """Current chain run id (process-wide). None outside a run_fullchain run."""
    return _run_id

def set_run_id(run_id) -> None:
    """Set the process-wide chain run id — shared across every handler thread of the run."""
    global _run_id
    with _run_lock:
        _run_id = run_id

def get_issue_key():
    """Current chain's ticket key (process-wide). None outside a run."""
    return _issue_key

def set_issue_key(issue_key) -> None:
    """Set the process-wide ticket key — token rows tag it so the dashboard can group by
    project (its key prefix, e.g. PARK-3 -> PARK) or drill to a single ticket."""
    global _issue_key
    with _run_lock:
        _issue_key = issue_key
