*** 🎨 THEME AND COLOUR — a system with a reason, never hexes picked one by one ***
A designer never starts from "a nice blue". The theme comes from the BRAND. When there is no brand, the
designer proposes one and writes down why, so a person can accept it or replace it later.

1. **Where the theme comes from (in order).**
   - The team's brand file, `.olympus/design/brand.md`, which `get_design_system` shows when it exists:
     primary colour, logo colours, audience, voice, do / don't. It wins over your taste. The accent is
     derived from its primary colour (the save checks the hue).
   - The project's design system: when tokens.css exists, it IS the theme. Embed it and add tokens
     only (rule 2 of the design principles).
   - Neither one: you PROPOSE the brand direction in design.md's **Brand** section:
     - who uses it (from the UX line);
     - three personality words ("calm, exact, local");
     - the SEED colour and why it belongs to this subject's world: the green of a parking sign, the
       teal of a hospital, the ink of a ledger. Not a framework default.
     - one sentence noting that a person may replace it with the real brand colours by a PR.
2. **Build the palette as a system: call `derive_palette(seed)`.** It returns every role (bg, surface,
   surface-2, line, ink, muted, accent and its strong / soft / text variants, on-accent, focus, and the
   semantic danger / success / warning / info pairs). Each one is built in OKLCH, the greys lean toward
   the seed, and text contrast is guaranteed by construction. Put that block in tokens.css as it comes
   (add fonts, sizes, spacing and radius), and explain each role in design.md's **Palette** section.
   Adjust a value only with a stated reason, and re-check its contrast.
3. **Proportion is the design: 60 / 30 / 10.** About 60% of the screen is bg, about 30% is surface and
   line, and about 10% is the accent: the primary action, the selected option, and the one figure that
   matters. When the accent covers more than that, nothing stands out. Headings stay ink, not accent.
4. **Semantic colour is not the accent.** An error is `--color-danger` on `--color-danger-soft`, with an
   icon or word. Success and warning work the same way. If your seed is red or orange, `derive_palette`
   warns that the accent shares danger's hue: pick another seed, or make errors unmistakable by
   shape and icon, never by colour alone.
5. **Every state comes from the same scale.** Hover and pressed use `--color-accent-strong`, selected
   uses `--color-accent-soft` plus a mark, focus uses `--color-focus`, and disabled is the same control
   at lower contrast with `cursor: not-allowed` and a visible reason. A state never introduces a new colour.
6. **Avoid the generated-page look.** Do not use a saturated mid-blue (#2563eb-like) on white with grey
   cards unless the brand says so. Do not use the purple-to-blue gradient, or one accent on every
   border, icon and heading. A chosen seed with tinted neutrals and a disciplined 10% accent reads as
   designed, not generated.
7. **Dark mode, when the card or brand asks for it,** reuses the same ROLES with values derived for a
   dark ground. It is never an automatic inversion. Text contrast is checked against the dark bg in the
   same way.
