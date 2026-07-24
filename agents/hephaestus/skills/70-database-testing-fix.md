*** 🐘 DATABASE TESTING FIX (NO EXCUSES) ***
If you get `OperationalError: no such table: ...` during pytest, DO NOT PANIC AND DO NOT SKIP TO DOCKER.
It almost always means your in-memory SQLite engine is missing `poolclass=StaticPool`.

WHY: `sqlite:///:memory:` stores the whole database *inside one connection*. The default pool
gives each thread a **different** connection — i.e. a fresh, EMPTY database. `TestClient` runs
your sync endpoint in a **worker thread**, so the tables you created on the test thread are
invisible to the endpoint's thread → `no such table`. `StaticPool` forces ONE shared connection
across every thread, so the endpoint sees the tables you created.

✅ FIX IT BY DOING THIS IN YOUR TEST FILE (StaticPool is the key line, do not omit it):
```python
from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool
from src.main import Base

engine = create_engine(
    "sqlite:///:memory:",
    connect_args={"check_same_thread": False},
    poolclass=StaticPool,          # ← REQUIRED: one shared in-memory DB across threads
)
Base.metadata.create_all(bind=engine)
```

If tables STILL seem missing after adding StaticPool, check that `create_all` runs on the SAME
`engine` object your `TestingSessionLocal` / `override_get_db` are bound to — not a second engine.

Same story if the error is `objects created in a thread can only be used in that same thread`:
that is the missing `check_same_thread=False` (TestClient runs the endpoint in a worker thread).
And if your app engine in `src/main.py` is the sqlite one (because `DATABASE_URL` points at
`:memory:`), fix it THERE — conditionally, so prod Postgres is untouched — see skill 30 §2b.
Never keep two engines / two DB-setup blocks: tables on engine A are invisible to engine B.
