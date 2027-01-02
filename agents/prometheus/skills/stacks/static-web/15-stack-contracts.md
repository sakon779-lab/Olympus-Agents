*** 🟩 STACK: STATIC WEB (HTML, CSS and plain JS served as files by a CDN) ***
The contract is the same document on every stack. A static site has no server of its own, so
what the running system does is what a BROWSER does with the files. Write that down.

- **The interface is pages, not routes you write.** Each page is `GET /<path>` answering 200
  `text/html` from the CDN; name the pages the card changes as endpoints with their
  `html_contains` anchors (a `data-testid`, a verbatim heading). A page the card must not change
  is named in `out_of_scope`.
- **A layout rule names its width.** "Responsive" is not testable; "at a viewport of 1366×768 the
  app content is wider than 390 px and nothing scrolls sideways" is. Give every layout rule the
  viewport widths it holds at (QA runs a browser at exactly those), and what is true there: an
  element's width range, a column count, that an element is fully inside the viewport, that the
  page does not scroll horizontally (`scrollWidth <= innerWidth`). A rule QA proves in a browser is
  `acceptance`; a rule about a script's computation is `unit`.
- **Say what must NOT change.** A layout card keeps texts, testids, behaviour and the phone
  layout that already works — write those as rules, or the developer may "improve" them.
- **Generated output is part of the delivery.** When the repo builds its deployed folder from
  sources, `files_to_touch` names the SOURCES and the generated folder (the developer runs the
  build and commits both); never ask for a hand edit of generated files.
- **Serverless functions are the only backend.** If the card touches one (`/api/*`), it is an HTTP
  endpoint like any other: status, body, error_contract. QA serves the built files without the
  functions, so a behaviour that needs one answering is `unit`, not acceptance.
- **No database, no schema.** `schema_changes` stays empty; data is files in the repo.
