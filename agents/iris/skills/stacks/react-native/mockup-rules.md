*** 📱 THIS CARD IS A PHONE SCREEN (React Native / Expo) ***
- The mockup is phone-width: `body { max-width: 390px; margin: 0 auto }`, one screen per
  `<article data-screen>`, portrait, touch-sized controls (≥ 44px tall), no hover states.
- Every element QA will tap or read carries `data-testid="<testID>"` — on the device the coder
  gives the same id as `testID="…"`; Maestro drives the app by that id and reads the texts in
  `shows`. There is no HTTP response on a phone: an API error is a TEXT on the screen, verbatim.
- States the device has that a web page does not: `loading` while the API call is in flight,
  `offline` / network error if the card says what it shows then, keyboard-open layouts if a field
  is near the bottom. List the ones the card needs; do not invent the rest.
- Navigation is a state too: a screen reached from another gets its own `<article data-screen>`
  and the element that opens it is a `button` with a testID.
- Keep the ids the app already has (`read_source` the screen first when it exists): renaming a
  testID breaks every QA flow that drives it.
- The tokens become the app's theme module: the coder declares every token of
  `.olympus/design/tokens.css` under its camelCase name (`--color-accent` → `colorAccent`) and every
  screen reads from it. So the mockup's colours, faces, spacing and radius are tokens on `:root`
  (`var(--…)` everywhere, no literal outside `:root`), with a face that has Thai glyphs when the
  screen is Thai.
