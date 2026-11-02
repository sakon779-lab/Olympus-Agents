*** 🗄️ DATA IN TESTS ***
- Use the database / store setup the repo's existing tests already use (an in-memory store, a
  test database, a repository fake) — find it before writing your own.
- Each test creates the rows it needs and does not rely on another test having run first; reset
  shared state in `beforeEach`, not by test order.
- Never point a test at a real shared database or a production URL.
