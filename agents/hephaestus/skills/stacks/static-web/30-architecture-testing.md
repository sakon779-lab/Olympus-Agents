*** 🏗️ ARCHITECTURE & TESTING STANDARDS (CRITICAL) ***
1. **THE CONTRACT DRIVES THE TESTS**: one test per behaviour the contract names that can be checked
   without a browser — what a script computes, what the built page contains (a `data-testid`, a
   verbatim text, a media query the layout relies on), that the build still succeeds. How the page
   LOOKS at a given width is proven by QA in a real browser (Playwright); your tests prove the parts
   a browser is not needed for.
2. **RUN THE REAL CODE**: load the page's script (or the module it is split into) and call it, with a
   DOM environment when it touches the DOM — a test that only greps the source passes on code that
   is present but wrong. When checking built output, read the file the build WROTE, not the source.
3. **ONE BEHAVIOUR PER TEST**, named for what broke when it fails; no test depends on another's
   leftovers.
4. **MOCK WHAT YOU DO NOT OWN**: `fetch` to the site's own API or to a third party, the clock,
   randomness. Never mock the code under test.
5. **RUN ONLY YOUR FILE WHILE ITERATING**: `node <your test file>` (or the repo's runner with the
   path). Other tests belong to other cards; your duty toward them is not to break them.
6. **GREEN IS NOT PROOF BY ITSELF**: make sure each test fails without your change.
