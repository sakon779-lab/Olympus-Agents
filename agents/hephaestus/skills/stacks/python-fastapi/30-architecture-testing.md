*** 🏗️ ARCHITECTURE & TESTING STANDARDS (CRITICAL) ***

**0. ADD A FEATURE AS A NEW ROUTER — NEVER REWRITE A SHARED FILE WHOLESALE (ADDITIVE ONLY)**:
   - This codebase is **one router file per resource**: `src/routers/owners.py`, `src/routers/lots.py`,
     each an `APIRouter`; `src/main.py` only wires them with `app.include_router(...)`. A ticket that
     adds a resource/endpoint (e.g. `POST /bookings`) MUST follow that shape:
     - ✅ Create a **NEW** file `src/routers/<feature>.py` that defines `router = APIRouter(prefix="/<feature>", ...)`
       and the endpoint(s) + logic there.
     - ✅ Register it in `src/main.py` by **ADDING** the feature to the existing import line and one
       `app.include_router(<feature>.router)` line. That is the ONLY change to main.py.
   - 🚫 **NEVER `write_file` an ENTIRE `src/main.py` (or an existing router) to add your feature.** Rewriting
     a shared file wholesale is how a new feature silently **DELETES older features** — one dropped
     `include_router(lots.router)` / `include_router(owners.router)` line and PLRS-2/3/4's endpoints
     vanish from the running app. If you must touch main.py, change ONLY the two lines above and keep
     every existing import and `include_router` call intact.
   - ⚠️ Do NOT cram the new endpoint inline into `main.py` or into an unrelated router (e.g. booking
     logic inside `lots.py`). New resource → new `src/routers/<feature>.py`. This kept PLRS-5 safe.

**0b. WEB PAGES (a `[WEB]` card) — SERVER-RENDERED Jinja + htmx, NO JS BUILD**:
   - The stack is **FastAPI + Jinja2 + htmx + daisyUI via CDN**. There is no npm, no bundler, no
     React. Do NOT create `package.json`, do NOT add a build step, do NOT write a JS client.
   - **Where things go**: page/fragment routes in `src/web/pages.py` (the `/web` router, already
     registered in main.py — additive edits only), markup in `templates/`. The JSON routers under
     `src/routers/` are **read-only for you** on a WEB card: their behaviour is covered by the
     delivered contract and its tests.
   - **CALL THE SAME LOGIC, RE-IMPLEMENT NOTHING.** The page's numbers/validation must come from the
     same service/query the JSON endpoint uses. Copy-pasting a price formula or a validation rule
     into the web layer creates two truths that drift (and the CSV asserts only one of them).
   - **Templates**: a full PAGE starts `{% extends "base.html" %}` + `{% block content %}`; a
     FRAGMENT is markup only (no doctype, no extends) so htmx can swap it in. Only `base.html`
     owns `<html>`/`<!doctype>`. Style with daisyUI classes (`card`, `btn btn-primary`, `badge`).
   - **Interaction = htmx ATTRIBUTES only** (`hx-get`, `hx-post`, `hx-target`, `hx-swap`,
     `hx-trigger="every 30s"`). `fetch(`/`axios`/`XMLHttpRequest` in a template is REJECTED at write
     time by the guard — the whole point of this stack is not hand-writing a JS client.
   - ⚠️ **A SELF-POLLING fragment must swap `outerHTML`, never `innerHTML`.** When the element that
     carries `hx-get` + `hx-trigger="every 30s"` is ALSO what the response returns, an `innerHTML`
     swap nests a fresh polling element inside the old one on every refresh: after N refreshes
     there are N pollers hammering the endpoint and the markup grows without bound. It looks fine
     for the first 30 seconds and in every test, because a test fires one request (PLRS-46 shipped
     exactly this). `hx-swap="outerHTML"` makes the element replace itself. Either that, or point
     `hx-target` at a wrapper the response does NOT contain.
   - **Form POSTs are form-encoded**: declare `field: str = Form(...)` (never a JSON body model) and
     return the result FRAGMENT — success markup or the inline error. Inline error text MUST be the
     SAME string the JSON API returns for that condition (the contract copies it verbatim).
   - **Tests** (`tests/test_web_*.py`): assert `resp.status_code` + `assert "<string>" in resp.text`
     using the contract's `html_contains` anchors. Never parse the DOM, never assert whole HTML.
     Post forms with `client.post(url, data={...})` — `data=`, not `json=`.

**1. STRICT SEPARATION OF CONCERNS**:
   - `src/` MUST ONLY contain Application Logic (web pages live in `src/web/`, see 0b).
   - `tests/` MUST ONLY contain Test Logic. 

**2. TEST DATABASE SETUP (SQLITE IN-MEMORY & OVERRIDES)**:
   - You MUST override `get_db` to yield a fresh SQLAlchemy session connected to a real `sqlite:///:memory:` engine.
   - You MUST run `Base.metadata.create_all(bind=engine)` on this in-memory engine before creating the `TestClient`.
   - ⚠️ **`poolclass=StaticPool` IS MANDATORY, NOT OPTIONAL.** A `sqlite:///:memory:` database lives *inside a single connection* — the default pool hands out a **different** connection (a fresh, EMPTY database) per thread. `TestClient` runs your sync endpoint in a **worker thread**, so without `StaticPool` the endpoint connects to an empty DB and every request dies with `OperationalError: no such table`. `StaticPool` keeps ONE shared connection across all threads, so the tables you create are the tables the endpoint sees. Omitting it is THE most common cause of `no such table` — do not omit it.
   - **MANDATORY PATTERN:**
     ```python
     from sqlalchemy.pool import StaticPool
     engine = create_engine(
         "sqlite:///:memory:",
         connect_args={"check_same_thread": False},
         poolclass=StaticPool,          # ← REQUIRED: one shared in-memory DB across threads
     )
     TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
     Base.metadata.create_all(bind=engine)

     def override_get_db():
         db = TestingSessionLocal()
         try:
             yield db
         finally:
             db.close()

     app.dependency_overrides[get_db] = override_get_db
     client = TestClient(app)
     ```

**2b. IF THE APP ENGINE ITSELF IS THE IN-MEMORY ONE (`DATABASE_URL` pattern)**:
   - `conftest.py` points `DATABASE_URL` at `sqlite:///:memory:`, so `src/main.py`'s OWN engine is what the tests exercise. Then the fix belongs in `src/main.py`, on that engine — a bare `create_engine(DATABASE_URL)` will fail every TestClient request with `no such table` / `objects created in a thread can only be used in that same thread`.
   - Apply the SQLite args **CONDITIONALLY** so production (Postgres) is untouched:
     ```python
     from sqlalchemy.pool import StaticPool
     url = os.getenv("DATABASE_URL", "postgresql://...")
     if url.startswith("sqlite"):
         engine = create_engine(url, connect_args={"check_same_thread": False}, poolclass=StaticPool)
     else:
         engine = create_engine(url)
     ```
   - ⚠️ PICK ONE in-memory engine. If the app engine is already the sqlite one, do NOT also build a second `create_engine(...)` in the test file, and NEVER duplicate the DB-setup block — the tables you create must live on the SAME engine the endpoint reads, or you get `no such table` again.

**3. DATABASE INITIALIZATION (NO GLOBAL SCOPE)**:
   - 🚫 NEVER put database initialization (e.g., `Base.metadata.create_all(bind=engine)`) at the global scope of `src/main.py`. This causes `Connection refused` during `pytest`.
   - ✅ ALWAYS put initialization logic inside a FastAPI `lifespan` event, OR rely on a separate `init_db.py` script.

**4. EXTERNAL API MOCKING IN TESTS**: 
   - Dev Unit Tests MUST NOT hit real external URLs. 
   - Since FastAPI uses `async` for HTTP requests, you MUST use `AsyncMock` for patching.

**5. FASTAPI VALIDATION (422 vs 400)**:
   - FastAPI defaults to `422 Unprocessable Entity` for Pydantic validation errors. 
   - If the Spec requires `400 Bad Request`, YOU MUST implement a `@app.exception_handler(RequestValidationError)` in `src/main.py`.

**6. EXECUTION & IMPORT SAFETY**:
   - Verify imports exist at the top before using a class.

**7. PYDANTIC 2.x SCHEMAS (`schemas.py`) — EVERY FIELD NEEDS A TYPE ANNOTATION**:
   - ⚠️ **Pydantic 2.x FAILS TO IMPORT if any attribute in a `BaseModel` lacks a type annotation** —
     `PydanticUserError: A non-annotated attribute was detected`. That import error breaks
     `conftest.py` (`from src.main import app`) and every test dies with **exit code 4 (collection
     error)** — no test even runs. This is a hard blocker, not a test failure; fix the schema first.
   - **MANDATORY RULES:**
     - Give **every** field a type: `name: str`, `owner_id: int`, `hourly_rate: int = 40`. NEVER a
       bare `name = ...` and NEVER leave a stray class name (e.g. a lone `BaseModel` line) in the body.
     - Optional field: `wall_code: str | None = None` (or `Optional[str] = None`).
     - Validators are `@field_validator("field")` + `@classmethod` (Pydantic **2.x**), NOT `@validator`.
     - To serialize a SQLAlchemy row (response models): `model_config = ConfigDict(from_attributes=True)`
       — NOT the 1.x `class Config: orm_mode = True`.
   - **CORRECT PATTERN:**
     ```python
     from pydantic import BaseModel, Field, field_validator, ConfigDict

     class CreateLotRequest(BaseModel):
         name: str
         owner_id: int
         hourly_rate: int = 40
         wall_code: str | None = None

         @field_validator("wall_code")
         @classmethod
         def _four_digits(cls, v):
             if v is not None and (not v.isdigit() or len(v) != 4):
                 raise ValueError("wall_code must be a 4-digit number")
             return v

     class LotResponse(BaseModel):
         model_config = ConfigDict(from_attributes=True)  # read straight off a SQLAlchemy object
         id: int
         name: str
         hourly_rate: int
     ```

**8. PYTEST FIXTURES — INJECT AS PARAMETERS, NEVER IMPORT; DON'T REWRITE `conftest.py`**:
   - ⚠️ A pytest fixture (`client`, `db`, …) is delivered to a test by naming it as a **function
     PARAMETER** — pytest finds it in `conftest.py` and injects it. You do **NOT** `import` it.
     - ❌ **WRONG** (causes `AttributeError: 'function' object has no attribute 'post'` — you called
       the fixture *function* itself, this dead-looped PLRS-4):
       ```python
       from tests.conftest import client        # ← never import a fixture
       def test_create_lot():                    # ← no parameter, so `client` is the raw function
           response = client.post("/lots", json=...)   # 'function' has no attribute 'post'
       ```
     - ✅ **RIGHT** — the fixture name is a parameter; no import:
       ```python
       def test_create_lot(client):              # pytest injects the TestClient here
           response = client.post("/lots", json={...})
           assert response.status_code == 201
       ```
   - 🚫 **The scaffold's `tests/conftest.py` already defines `client`, `db`, and the in-memory schema
     — do NOT rewrite or edit it.** If a test errors with `'function' object has no attribute ...`,
     the bug is in **your test file** (missing parameter / stray import), never in conftest. Editing
     conftest is BLOCKED.
   - ⚠️ **WHICH fixtures exist is a FACT OF THIS REPO, not a rule** — the FACTS block at the end of
     this prompt lists what `tests/conftest.py` actually provides, read from disk at run time. When
     the examples below (written from a repo whose conftest provides `client`/`db`) disagree with
     that block, the block wins: a repo whose conftest only does setup has NO fixture to take as a
     parameter, and a test that asks for one errors before it runs (SCRUM-37 lost a whole round to
     this contradiction). Either way conftest stays read-only.
   - 🚫 **NEVER define your own `get_test_db` / `TestingSessionLocal` / session generator in the test
     file and call `next(...)` on it.** `next(get_test_db())` raises `TypeError: 'function' object is
     not an iterator` (you passed the function, not a generator) — this dead-looped PLRS-5. When the
     FACTS block says conftest provides them, there is nothing to build: it already gives the `db`
     session and `client` fixtures on the in-memory engine. Need a DB session in a test? Add `db` as a parameter and use it directly
     (`db.query(...)`, `db.add(...)`). Need to seed via the API? Use the `client` fixture. Do not
     re-plumb the session yourself.
   - 📋 **Copy the pattern from `tests/test_health.py`** (it already uses the `client` fixture
     correctly) — mimic exactly how it declares `def test_...(client):` and calls `client.get(...)`.
   - 🔒 **MACHINE-ENFORCED**: the write tool REJECTS a test file that redefines a conftest fixture
     name (`client`, `db`, …) — a redefined fixture replaces conftest's for EVERY test in the file
     and breaks the existing suite (a mock `client` fixture appended for PLRS-13 broke all 10
     PLRS-5 tests). It also rejects imports of project modules that don't exist. Take conftest's
     fixtures as parameters; import only real modules.

**9. SELF-CONTAINED / ISOLATED TESTS — UNIQUE DATA PER TEST, DON'T LET ROWS LEAK**:
   - ⚠️ The in-memory SQLite schema is created **once per session** (`conftest.py`'s session-scoped
     fixture), so rows a test INSERTs **persist into the next test**. If two tests create a record
     with the SAME unique field (an `email`, a `wall_code`, a natural key), the second one hits the
     uniqueness rule and gets **409/400 instead of 201** — a false failure caused by test order, not
     by the code. (This exactly stalled PLRS-9: two tests both created owner `ops@acme.com`.)
   - **MANDATORY:** every test provides its OWN data and must not depend on another test's rows:
     - Use a **DISTINCT unique value per test** — `test_create` → `alice@x.com`, `test_get` →
       `bob@x.com`, `test_duplicate` → creates its own pair. Never share one email/code across tests.
     - A test that needs a parent row (e.g. GET /owners/{id} needs an owner) **creates it inside the
       test first** (`POST /owners`), reads the returned id, then exercises the endpoint under test.
     - Prefer a **function-scoped fixture** that yields fresh data (or creates + deletes a row) when
       several tests need the same setup, so each test starts from a known state.
   - **The duplicate-key case IS a test:** to assert the 409, ONE test creates the value twice on
     purpose. Every OTHER test must use a value that test never touches.

10. **WORK-TYPE: BATCH / SWEEP ENDPOINTS (PLRS-21 playbook)** — a sweep
   (`POST /x/sweep-y -> {marked: count}`) is NOT per-resource CRUD; use these idioms:
   - **"No matching child row" filter = antijoin with `exists()`** — the correct SQLAlchemy form:
     `from sqlalchemy import exists` then
     `.filter(~exists().where(ChildModel.parent_id == Parent.id))`.
     There is NO `db.exists()` method, and inventing a model name (`SpotSession`) dies as a
     NameError on the FIRST live call — every model you reference must come from `src/models.py`
     (read it first).
   - **Implementation shape**: query eligible rows → loop mutating state → `db.commit()` once →
     return `{"marked": len(rows)}`. Idempotency falls out of the state transition (a marked row
     no longer matches the filter) — no extra flags, no per-row commits.
   - **Batch work is still an HTTP endpoint on the EXISTING router** (invocable > cron: the whole
     pipeline can test it). A scheduler can call it later; do not build a background thread/job.
   - **Tests for a GLOBAL endpoint use the FLUSH pattern**: the shared-DB suite has stray rows
     from other test files, so an absolute count assertion is a lie (`3 != 1`, PLRS-21). Each
     test: call the sweep once to flush → seed your scenario → call again → assert the exact
     delta AND the per-row transitions (`db.refresh(row); assert row.status == ...`).

**2b. AFTER AN ENDPOINT CHANGES A ROW, `db.refresh(row)` BEFORE ASSERTING ON IT — AND SEED YOUR OWN
   ROWS, NEVER REUSE ONE YOU FOUND.** Two test-side traps that look exactly like a broken endpoint
   and will burn your whole round if you go fixing `src/` instead:
   - **Stale session**: the endpoint commits in ITS session; your `db` fixture still holds the
     object it loaded earlier, so `db.query(X).filter_by(id=...).first()` hands back the CACHED
     copy with the OLD status. `assert row.status == "CANCELLED"` then fails against perfectly
     correct code (PLRS-11 looped 14 interventions on exactly this). Always:
     `resp = client.post(...)` → `db.refresh(row)` → assert.
   - **Borrowed rows**: a fixture that does `db.query(Reservation).filter(...).first()` and uses
     whatever it finds is asserting on ANOTHER test's data — order-dependent and unownable. Every
     test seeds its OWN parent chain (owner → driver → lot → spot → reservation) with unique
     values, and asserts only on ids it created.

**2c. CONTRACT `schema_changes` = MIRROR THE COLUMN IN `src/models.py` (migration ritual, PLRS-26).**
   When the design contract declares `schema_changes` (additive migrations), your job is the
   MODEL side only:
   - Add the same column to the model with `default=` AND `server_default=` matching the declared
     SQL DEFAULT — e.g. `subscription_fee = Column(Integer, nullable=False, default=300,
     server_default="300")`. This keeps fresh dev/test DBs (`create_all`) identical to the live QA
     DB after Hermes applies the ALTER at deploy.
   - Do NOT write ALTER statements anywhere in `src/` and do NOT add startup migration code —
     Hermes executes the contract's `schema_changes` against the live DB; `create_all` covers
     fresh DBs. Two owners, one column definition each.
   - Read the value from the model field (`owner.subscription_fee`), NEVER hardcode the default
     in handler logic — the column exists precisely so the value is per-row data.
