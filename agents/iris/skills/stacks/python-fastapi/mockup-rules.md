*** 🖥️ THIS CARD IS A WEB PAGE (server-rendered HTML, htmx) ***
- The mockup is desktop-width (`max-width: 960px`), one `<article data-screen>` per page or
  fragment the card delivers; a page under `/web/*` returns rendered HTML, so what QA checks is
  `HTML contains [...]` — every text in `shows` must be a string the real template will emit
  verbatim (labels, headings, error banners, table headers and rows).
- `data-testid` on every control; the coder puts the same `data-testid` (or an id/anchor the
  `ui` names) in the template — the test designer finds elements by it, never by CSS classes.
- Forms: each input with its `label` and `placeholder`; the error state shows the API's `detail`
  verbatim where the page renders it (banner, inline under the field) — say which.
- Redirects and auth: a page that sends the person elsewhere (303 → /web/login) is a state
  named for its destination, not an error text.
- A list/table page: the empty state is a state (`empty`, with its exact text), and one row of
  the populated state carries representative values from the contract's worked_examples.
- The mockup's `<style>` IS the page's stylesheet: the coder serves `.olympus/design/tokens.css`
  verbatim (static CSS or the template's :root block) plus your rules, so write CSS you would ship —
  tokens on `:root`, `var(--…)` everywhere, `:focus-visible`, no colour literal outside `:root`.
