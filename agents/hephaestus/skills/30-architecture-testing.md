*** 🏗️ ARCHITECTURE & TESTING STANDARDS (CRITICAL) ***

**1. STRICT SEPARATION OF CONCERNS**:
   - `src/` MUST ONLY contain Application Logic.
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
