*** 🟦 STACK: NODE · TYPESCRIPT (an HTTP server in TS — Fastify, Express or similar) ***
The contract is the same document on every stack. What changes here is what the RUNNING server
does before and around your route, and how values come back from the database. Write those down,
because a test over the real interface meets them first.

- **The framework answers some requests before your route runs. Say what each of those answers.**
  Three inputs never reach the route: a body that is not valid JSON, a `Content-Type` the server
  does not parse, and a body over the size limit. Fastify answers them itself (400 / 415 / 413) with
  its OWN body. If the app installs a catch-all error handler, that body becomes whatever the
  handler sends. On olympus-node-demo the handler sends `500 {"detail": "internal error"}` for
  everything, so a malformed JSON body answers 500 (checked 9 Nov 2026). When your card takes a
  body, give each of these inputs an `error_contract` row with the status and `detail` the card
  wants, for example `400 {"detail": "body must be a JSON object"}`, and tell the developer where
  it is produced (the error handler maps the framework's error code). A body that parses but is
  the wrong shape (`"text"`, `[]`, `null`) does reach the route. Name what it answers too.
- **Values from Postgres keep their database type, not the one your example implies.** node-postgres
  returns `bigint` (`count(*)`, `int8` ids) and `numeric` as STRINGS, and `timestamptz` as `Date`.
  When a field in `success.body` comes from one of those columns, give its JSON type (`"price":
  integer`) and say in a business rule that the boundary converts it. Otherwise a test asserting
  `1500` meets `"1500"`.
- **Numbers in the request are JSON numbers.** `"months": "3"` is a string, and the card decides
  whether it is refused or coerced. Say which in an `error_contract` row or an edge case. "integer"
  means `Number.isInteger`: write down that `1.0` passes as JSON and `1.5` does not.
- **Configuration comes from `process.env`, as strings.** For every variable the card reads, say what
  each case means: unset, empty, not a number, and `0`. In the delivered rate limiters `0` is a real
  value (the kill switch) while unset or garbage means the default (`readEnvInt`). A variable the
  service refuses to run without goes in `qa_env` with the value QA runs with; its not-set behaviour
  is `unit`.
- **Dependencies are injected into `buildApp(deps)`.** The database, the gateway, the clock and the
  limiters are parameters, so a unit test swaps them. "The DB is injected" or "no query is made" is
  a rule about the code, so put it at the `unit` layer.
- **Schema changes are migrations.** One `schema_changes` statement per change, idempotent (`IF NOT
  EXISTS`, a named constraint), mirrored in the repo's `migrations/NNNN_<what>.sql`. Dropping or
  widening a constraint needs its `breaking_changes` entry. Every later environment replays your
  statements together with that reason.
- **A web page is server-rendered HTML from a route (`GET /web/<page>`), with no build step.** The
  page's `ui` section is Iris's. Yours is the route: status 200, `Content-Type: text/html`, the
  `html_contains` anchors, and the API it calls. Something the page must NOT show is part of the
  state (`hides`), and the stylesheet must not undo it: ONODE-26 shipped a button that was
  `hidden` in the markup but visible, because CSS `display` overrode the attribute.
