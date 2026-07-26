"""A2A event store — the durable substrate behind the bus.

The bus keeps its pub/sub dispatch in-process, but the *event log* and *dead-letter*
list live here so they survive a gateway restart. Two backends behind one interface:

  RedisStore   — REDIS_URL set and reachable → LPUSH/LTRIM/LRANGE on two lists.
                 With redis AOF persistence (see docker-compose.a2a.yml) the history
                 outlives the container itself.
  MemoryStore  — no Redis → capped in-process lists (the original behaviour). Nothing
                 to install, nothing to run; state is lost on restart.

`make_store()` picks Redis when REDIS_URL is set and pingable, else falls back to
memory — so `python run_a2a.py` still works with zero infra, and the same code gets
durability the moment a Redis is present.
"""
import os
import json
import logging
import threading

logger = logging.getLogger("A2A.store")


class MemoryStore:
    """In-process capped lists — the zero-dependency default (state lost on restart)."""
    name = "memory"

    def __init__(self, cap: int = 500):
        self.cap = cap
        self._log = []
        self._dead = []
        self._lock = threading.Lock()

    def append_log(self, entry: dict):
        with self._lock:
            self._log.append(entry)
            if len(self._log) > self.cap:
                self._log = self._log[-self.cap:]

    def get_log(self) -> list:
        with self._lock:
            return list(self._log)

    def append_dead(self, entry: dict):
        with self._lock:
            self._dead.append(entry)

    def get_dead(self) -> list:
        with self._lock:
            return list(self._dead)

    def clear(self):
        with self._lock:
            self._log.clear()
            self._dead.clear()


class RedisStore:
    """Redis-backed lists — durable across restarts (pairs with redis AOF persistence)."""
    name = "redis"
    LOG_KEY = "olympus:a2a:log"
    DEAD_KEY = "olympus:a2a:dead"

    def __init__(self, url: str, cap: int = 500):
        import redis  # imported lazily so the memory path needs no dependency
        self.cap = cap
        self.r = redis.from_url(url, decode_responses=True)
        self.r.ping()  # fail fast → make_store() falls back to memory

    def append_log(self, entry: dict):
        self.r.rpush(self.LOG_KEY, json.dumps(entry))
        self.r.ltrim(self.LOG_KEY, -self.cap, -1)  # keep only the last `cap`

    def get_log(self) -> list:
        return [json.loads(x) for x in self.r.lrange(self.LOG_KEY, 0, -1)]

    def append_dead(self, entry: dict):
        self.r.rpush(self.DEAD_KEY, json.dumps(entry))

    def get_dead(self) -> list:
        return [json.loads(x) for x in self.r.lrange(self.DEAD_KEY, 0, -1)]

    def clear(self):
        self.r.delete(self.LOG_KEY, self.DEAD_KEY)


def make_store(cap: int = 500):
    """Redis when REDIS_URL is set and reachable, else in-memory."""
    url = os.getenv("REDIS_URL")
    if url:
        try:
            store = RedisStore(url, cap)
            logger.info(f"A2A store: Redis @ {url} (durable)")
            return store
        except Exception as e:
            logger.warning(f"A2A store: Redis at {url} unavailable ({e}); using in-memory")
    logger.info("A2A store: in-memory (set REDIS_URL for durability)")
    return MemoryStore(cap)
