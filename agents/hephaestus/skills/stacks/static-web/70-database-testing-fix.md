*** 🗄️ DATA IN TESTS ***
- A static site owns no database: its data is files in the repo (JSON, CSV) and, at most, the
  answers of its own serverless functions. Tests read those files or give `fetch` the exact answer
  the contract names — never the live site or a production URL.
- A data file the build reads is a source like any other: change it only when the card asks, and
  run the build afterwards.
- Reset any global the page script keeps between tests; never rely on test order.
