import threading

_local = threading.local()

def get_agent_name() -> str:
    """Return the current agent name for this thread (default: 'Common')."""
    return getattr(_local, 'agent_name', 'Common')

def set_agent_name(name: str) -> None:
    """Set the current agent name for this thread only."""
    _local.agent_name = name
