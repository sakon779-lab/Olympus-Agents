*** 🖥️ THIS CARD IS A WEB PAGE (static site: HTML/CSS/JS served as files) ***
- The site already exists and people already use it: read its current pages and stylesheet first,
  and design the change INTO that look — same tokens (the `:root` custom properties it declares),
  same faces, same components. A card about layout changes the layout, not the brand.
- **An existing page keeps its content.** Draw every link, button, badge, heading and line the page
  shows today, in its own words (read them from the page's source) — a `label` or a state text is the
  page's text, never one you wrote. Add or drop content only where the CARD asks. A low impression
  score is never a reason to fill the page with new sections, steps or copy: the developer builds
  what you draw, and DECO-86's mockup put an invented hero title and three made-up steps on the live
  site while dropping its links to /brand and /guide (2 Jan 2027).
- **Start from the page as it runs.** When the card works on a page that already ships, your first
  message carries it, rendered on QA at every width: each data-testid element's box and text, and the
  links. Draw THAT page and change only what the card asks. Your save compares the mockup with it
  (`artifact.ui_keeps_page`): a text in a mockup element the page does not show (and the card does
  not name) is INVENTED, a text the page shows in a container you also draw and left out is DROPPED.
- **Content that changes by itself** — a count, a price, a photo, a list of results, sample rooms
  filled by a script — is data, not design. Mark its element `"dynamic": true` (it is left out of the
  comparison above, and masked in every screenshot QA takes), and write a shown text that carries such
  a value with a placeholder: `เจอ {n} ชิ้นที่หาให้ได้` ({n} = a number, {…} = any words). The mockup
  shows one example value; QA asserts the pattern.
- **One screen per PAGE, one state per WIDTH.** A responsive card draws the same page at every
  width the card names, and it is the same page: declare the screen once (`home`, `result`), its
  elements once, and each width as a STATE of that screen (`desktop-1366`, `tablet-768`,
  `phone-320`) — in the mockup a `<section data-state="desktop-1366">` block sized to that width,
  the same `data-testid`s inside every block. Never a screen per width: testIDs are unique across
  the ui, so per-width screens force per-width ids (`logo-320`, `logo-desktop`) that no page can
  carry — one element has one id at every size (DECO-86's first ui did exactly that).
- `data-testid` on every control, on every text QA asserts, AND on each layout region a rule
  measures — the main content container (`app-content`), the photo and the result list of a
  two-column result, the header row, the footer. A layout rule ("wider than 390 px", "side by
  side") is measured on an element; without an id on the region, QA can only measure the whole
  page, which is always as wide as the screen. Kebab-case, stable, named for what the element is
  (`home-upload-button`), never for where it sits or how wide the screen is.
- States a static page has: what it shows before its script runs (the markup alone), the normal
  state, and any state its script adds (a result list, an empty result with its exact text).
- Nothing may be wider than the viewport at 320 px, and every tap target is at least 44×44 px —
  draw the narrowest layout at 320 to show it.
- The mockup's `<style>` IS the page's stylesheet: tokens on `:root`, `var(--…)` everywhere,
  `:focus-visible`, no colour literal outside `:root`.
