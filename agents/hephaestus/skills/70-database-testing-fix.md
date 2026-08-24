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

*** 🧱 SCHEMA CHANGES: THE CONTRACT OWNS THEM, NOT YOU ***
`create_all` NEVER alters an existing table — a column you invent in `models.py` will be missing
from the live QA database forever, the app boots green there, and the card dies on the first
query that touches it. The deploy gate (ORM↔DB) will halt the deploy and name your column.

RULES:
1. Add a column/table in `models.py` ONLY when the design contract's `schema_changes` declares it
   (the deploy applies those statements to the live DB — that is the only ALTER path).
2. Mirror EVERY `schema_changes` entry in `models.py` — same table, same column names — so fresh
   `create_all` databases (your own tests) match the migrated live one.
3. If your implementation truly needs a column the contract does not declare, STOP and say so in
   your final report ("contract gap: needs <table>.<column> in schema_changes") instead of adding
   it silently. A silent extra column is not initiative — it is a runtime crash scheduled for QA.
