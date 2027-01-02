*** 🛡️ SPECIALIZED CODING RULES ***
1. **EDIT THE SOURCE, NEVER THE GENERATED FILES**: when the repo builds its deployed folder from
   sources (its steering and README say so — e.g. `web/` built from `webapp/`), you change the
   sources, run the repo's build, and commit BOTH the sources and what the build wrote. A hand edit
   in generated output is erased by the next build; an unbuilt source change never ships.
2. **USE THE PROJECT'S DESIGN TOKENS**: colours, radii and fonts come from the CSS custom properties
   the site already declares on `:root` (and `.olympus/design/tokens.css` when the card's ui names
   one). No new colour literal outside `:root`; a new token is added on `:root`, never inlined.
3. **RESPONSIVE MEANS EVERY WIDTH**: mobile first; nothing wider than the viewport at 320 px (no
   sideways scroll, no clipped control); tap targets at least 44×44 px; a layout for tablet and
   desktop uses the space (columns, a max-width for reading) instead of a fixed-width box. Use
   `min()`/`clamp()`/flex/grid with `gap`, not fixed pixel widths. Test your media queries at the
   widths the contract names.
4. **`data-testid` ON WHAT QA TOUCHES**: every control and every text the contract's ui names gets
   the `data-testid` it declares, verbatim. QA drives the page with Playwright by these ids.
5. **TEXT IS THE CONTRACT'S, VERBATIM**: labels and messages exactly as the contract and the ui
   state them — never reworded in the markup.
6. **PLAIN JAVASCRIPT, THE REPO'S WAY**: follow how the existing scripts are written (modules or
   classic scripts, how they reach the DOM). No framework, bundler or package the card did not ask
   for — every byte ships to a phone.
7. **NO SERVER, NO DEPLOY**: you never start a dev server, `vercel`, or a container — Hermes serves
   the built site for QA.
