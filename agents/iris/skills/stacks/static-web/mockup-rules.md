*** 🖥️ THIS CARD IS A WEB PAGE (static site: HTML/CSS/JS served as files) ***
- The site already exists and people already use it: read its current pages and stylesheet first,
  and design the change INTO that look — same tokens (the `:root` custom properties it declares),
  same faces, same components. A card about layout changes the layout, not the brand.
- Draw every width the card names. A responsive card gets one `<article data-screen>` per layout
  (e.g. `phone-360`, `tablet-768`, `desktop-1366`), each sized to that width, so a reviewer sees
  what changes between them; QA screenshots the real page at the same widths.
- `data-testid` on every control and on every text QA asserts; the coder puts the same ids in the
  page. Kebab-case, stable, named for what the element is (`home-upload-button`), never for where
  it sits.
- States a static page has: what it shows before its script runs (the markup alone), the normal
  state, and any state its script adds (a result list, an empty result with its exact text).
- Nothing may be wider than the viewport at 320 px, and every tap target is at least 44×44 px —
  draw the narrowest layout at 320 to show it.
- The mockup's `<style>` IS the page's stylesheet: tokens on `:root`, `var(--…)` everywhere,
  `:focus-visible`, no colour literal outside `:root`.
