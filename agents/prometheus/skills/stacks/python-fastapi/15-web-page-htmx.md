*** 🖥️ WORK-TYPE: WEB PAGE / htmx FRAGMENT (PLRS-45 playbook) ***
A `[WEB]` card delivers a PAGE, not a JSON resource. The project is **server-rendered FastAPI +
Jinja2 + htmx + daisyUI — no JS build, no client-side state**. The contract shape shifts:
- `endpoints` are the **page and fragment routes under `/web`** (`GET /web/lots`,
  `POST /web/bookings`). A form POST is **form-encoded**, so its `request` lists the FORM FIELDS.
- `success` = `{ "status": 200, "body": "HTML fragment showing <what>" }` — describe the rendered
  markup in words; do NOT invent a JSON body for a page.
- `worked_examples`: `input` = the form fields (or `{}` for a GET page), `expected` =
  `{ "html_contains": "…" }` holding the exact user-visible string that proves it worked — a price,
  a status word, an error sentence. That string is the machine-checkable anchor for Hephaestus's
  pytest, Athena's cases, and Hermes's deploy smoke.
  ⚠️ **An `html_contains` value is asserted CHARACTER FOR CHARACTER. Never put a placeholder in
  one** — not an angle-bracket description, not a template slot. PLRS-48 shipped
  `"html_contains": ["COMPLETED", "<the duration in minutes, as a number>"]`; that literal is on no
  page, so the case was unsatisfiable AND the duration it stood for went unchecked. When the value
  varies per run, anchor the **stable** part and let the test compute the rest:
  ✅ `"duration_min:"` / `"เกินมา"`  ❌ `"<the duration…>"` / `"เกินมา {billable_min} นาที"`.
  (`save_design_contract` rejects both forms.)
- `error_contract`: the page shows errors INLINE, and the message string MUST be the SAME one the
  JSON API already returns for that condition (copy it verbatim from the earlier card's contract) —
  the web layer displays the API's error, it never invents its own wording.
  ⚠️ **DELEGATING INHERITS THE WHOLE ERROR SURFACE, NOT THE PART YOU REMEMBER.** Open the contract
  of every handler you delegate to and walk its `error_contract` top to bottom: each string is
  reachable from your form, because your form feeds that exact validation. PLRS-49 wrapped three
  delivered handlers and declared 3 of their 7 strings; the four it dropped were the plainest ones
  (submit with a field blank), and since Athena writes one Negative case per DECLARED
  (status, detail), those four would have shipped untested while the card looked complete.
  The status is yours (200 + inline fragment) — **the string is theirs, copied exactly.** If one
  truly cannot be reached, say so by name:
  `"inherited_errors_waived": {"<string>": "<why no input can reach it>"}`.
  Note that ONE string can come from TWO handlers ("Name is required" guards both the owner form
  and the lot form) — declare it once per form and name the form in each `condition`, or only one
  of the two gets a test.
- `business_rules` must state that the web layer **calls the same service/logic as the JSON API and
  re-implements NOTHING** (no recomputed price, no duplicated validation). Say which existing
  endpoint's logic it reuses.
- 🔌 **DECLARE THE htmx WIRING — the element ids are an interface, not a detail.** Hephaestus
  writes them into the template and Athena asserts them; neither reads the other's output, so
  anything you leave unnamed gets invented twice and matches by luck. For every endpoint that
  returns a fragment:
  ```
  "htmx_wiring": {
    "POST /web/owner/spots": {"hx_target": "#spots-result", "hx_swap": "innerHTML",
                              "form_fields": ["lot_id", "codes"]},
    "GET /web/sessions/{id}/overstay-fragment": {"hx_target": "self", "hx_swap": "outerHTML"}
  }
  ```
  `"self"` is for a fragment that replaces its own element (a poller). **`form_fields` is what the
  FORM collects, and every one of them must appear in that endpoint's `request`.**
  ⚠️ **A form cannot put a typed value into the URL path.** `hx-post` is a static attribute and
  this stack has no JS build, so `{id}` in the path can only come from what the SERVER rendered
  (the session page knows its own session_id). PLRS-49 described "an add-spots form with fields
  lot_id and codes" pointing at `POST /web/owner/lots/{id}/spots`; those cannot both hold.
  Hephaestus built the contradiction exactly as written — a form posting to the literal text
  `/web/owner/lots/{lot_id}/spots`, which answers 422 — and no test saw it, because tests call
  routes and only a browser presses buttons. If the user types the id, the endpoint takes it in
  the BODY.
- 🎨 **RENDERING CONVENTIONS ARE ALREADY SET — COPY THEM, DO NOT INVENT.** This is the [WEB] blind
  spot: a new page is a NEW path, so the backward-compatibility gate has no earlier contract to
  compare against and stays silent, while the real source of truth — the delivered templates — is
  something you cannot read. So the conventions are listed here, and your `html_contains` anchors
  and `rules_code` must produce these EXACT strings:
  - **money: `฿40/ชม.`** — symbol FIRST, no space (`templates/booking_new.html` renders
    `฿{{ lot.hourly_rate }}/ชม.`). NEVER `40 ฿/ชม.` — PLRS-46's first draft did, which would have
    failed every anchor and shown the driver two different money formats on adjacent pages.
  - a price total elsewhere on the site is `฿{value}` with no decimals (`฿80`).
  - error text is the JSON API's `detail` string VERBATIM (e.g. `Lot not found`) — the page
    displays the API's error, it never rewords it.
  - Thai UI wording already in use: `เต็ม` (full), `จองที่จอด` (book), `(เศษชั่วโมงปัดขึ้น)`.
  ⚠️ If a card needs a format not listed here, say so explicitly in `business_rules` and pick the
  form that matches the nearest delivered page — never a new house style.
- `files_to_touch`: `src/web/pages.py` + `templates/*.html` — the JSON routers under `src/routers/`
  are OUT OF SCOPE (list them in `out_of_scope`: their tested behaviour must not change).
- `setup`/`teardown`: same SQL rules as any other card (a page that lists lots needs lots seeded).
