"""A2A event bus — the trigger substrate that lets agents fire each other without a
central orchestrator (Mode 3).

An event is a small dict: {type, payload, id, ts}. Handlers subscribe to an event type;
when an event is emitted each handler runs in its own daemon thread with bounded retry.
A handler may RETURN follow-up events, which are emitted back onto the bus — that chaining
is what makes the pipeline self-driving. Handlers that fail every retry are moved to a
dead-letter log (never silently dropped).

Deliberately dependency-light (stdlib only): in-process pub/sub + capped in-memory logs.
A production build swaps this for Redis Streams / NATS behind the same emit()/subscribe()
surface — the choreography and agents don't change.
"""
import time
import uuid
import threading
import logging
import traceback

from a2a.store import make_store

# the event the CURRENT handler thread is handling — a round that must be resumed later records it
# (core/chain_pause.py, OLY-59). One handler per thread, so a thread-local is exact.
CURRENT = threading.local()

logger = logging.getLogger("A2A.bus")


def make_event(event_type: str, payload: dict = None) -> dict:
    return {"type": event_type, "payload": payload or {},
            "id": uuid.uuid4().hex[:8], "ts": time.strftime("%Y-%m-%d %H:%M:%S")}


class EventBus:
    def __init__(self, max_attempts: int = 3, backoff_s: float = 3.0, log_cap: int = 500,
                 store=None):
        self._handlers = {}          # event_type -> [callable]
        self._lock = threading.Lock()
        self.max_attempts = max_attempts
        self.backoff_s = backoff_s
        # durable substrate: Redis if REDIS_URL is set+reachable, else in-memory
        self.store = store or make_store(log_cap)

    # log / dead_letter read through the store so callers (gateway, monitor) see
    # durable state without knowing which backend is active.
    @property
    def log(self) -> list:
        return self.store.get_log()

    @property
    def dead_letter(self) -> list:
        return self.store.get_dead()

    def clear(self):
        """Wipe the event log + dead-letter. Used to reset a stale monitor after a killed run
        left an agent stuck 'working' (its completion event never fired)."""
        self.store.clear()
        logger.info("event log + dead-letter cleared")

    def subscribe(self, event_type: str, handler):
        """Register handler(event) -> optional list[event] for an event type."""
        with self._lock:
            self._handlers.setdefault(event_type, []).append(handler)
        logger.info(f"subscribed {getattr(handler, '__name__', handler)} -> '{event_type}'")

    def _record(self, event: dict, status: str, extra: dict = None):
        entry = {**event, "status": status}
        if extra:
            entry.update(extra)
        self.store.append_log(entry)

    def emit(self, event: dict) -> dict:
        """Fan the event out to its handlers (each in a daemon thread). Returns the event."""
        with self._lock:
            handlers = list(self._handlers.get(event["type"], []))
        self._record(event, "emitted", {"handlers": len(handlers)})
        logger.info(f"emit {event['type']} ({event['id']}) -> {len(handlers)} handler(s)")
        if not handlers:
            self._record(event, "no-handler")
        for h in handlers:
            threading.Thread(target=self._run_handler, args=(h, event), daemon=True).start()
        return event

    def _run_handler(self, handler, event: dict):
        name = getattr(handler, "__name__", str(handler))
        last_err = None
        CURRENT.event = event
        for attempt in range(self.max_attempts):
            try:
                follow_ups = handler(event) or []
                self._record(event, "handled", {"handler": name, "attempt": attempt + 1})
                for fu in follow_ups:
                    self.emit(fu)
                return
            except Exception as e:
                last_err = f"{type(e).__name__}: {e}"
                logger.warning(f"handler {name} failed on {event['type']} "
                               f"(attempt {attempt + 1}/{self.max_attempts}): {last_err}")
                if attempt < self.max_attempts - 1:
                    time.sleep(self.backoff_s * (attempt + 1))
        # exhausted → dead-letter (never silently dropped)
        dl = {**event, "handler": name, "error": last_err,
              "trace": traceback.format_exc()[-600:], "dead_at": time.strftime("%H:%M:%S")}
        self.store.append_dead(dl)
        self._record(event, "dead-letter", {"handler": name, "error": last_err})
        logger.error(f"DEAD-LETTER {event['type']} via {name}: {last_err}")


# process-wide singleton
BUS = EventBus()
