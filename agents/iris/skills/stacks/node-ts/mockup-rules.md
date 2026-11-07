*** 🖥️ THIS CARD IS A WEB PAGE (Node/TS app) ***
- The mockup is desktop-width (`max-width: 960px`), one `<article data-screen>` per page or
  view the card delivers; QA drives it with Playwright by `data-testid` and asserts the texts in
  `shows` verbatim — so every text is a string the real page will render, not a description.
- `data-testid` on every control and on every text QA asserts (a price, an error, a heading);
  the coder puts the same `data-testid` in the component.
- Forms: each input with its `label` and `placeholder`; the error state shows the API's `detail`
  verbatim where the page renders it — say where (banner, inline under the field).
- States a browser page has: `loading` while a request is in flight, `empty` for a list with no
  rows (exact text), and one populated row with values from the contract's worked_examples.
- Navigation: a view reached from another gets its own `<article data-screen>`, and the element
  that opens it is a `link` or `button` with a testID.
- The mockup's `<style>` IS the page's stylesheet: the coder serves `.olympus/design/tokens.css`
  verbatim plus your rules (same class names, same tokens), so write CSS you would ship — tokens on
  `:root`, `var(--…)` everywhere, `:focus-visible`, no colour literal outside `:root`.
