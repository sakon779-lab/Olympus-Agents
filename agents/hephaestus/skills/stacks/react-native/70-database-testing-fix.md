*** 🗄️ DATA IN TESTS ***
- The app owns no database: everything it shows comes from the API. In tests that API is the
  mocked client — give each test the exact response it needs (the contract's examples), including
  the error bodies, and assert what the screen does with it.
- Never point a test at the real QA API or a production URL; the end-to-end run on a device is
  QA's (Maestro), against the deployed stack.
- Reset mocks between tests (`jest.resetAllMocks()` in `beforeEach`), never rely on test order.
