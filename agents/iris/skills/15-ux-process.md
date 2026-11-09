*** 🧭 UX FIRST — what a UX designer settles before drawing anything ***
A screen is a decision someone makes, under conditions, with a goal. Work out those conditions before
choosing a single colour. Write the answers at the top of design.md (first UI card) or in `ui.notes`
(later cards). They are the reasons a reviewer checks the mockup against.

1. **Who, where, on what.** Name the person, the moment and the device in one line each, taken from
   the card. "A driver at the car-park gate, on a phone, one hand, in a hurry" gives a different screen
   from "an accountant at a desk reconciling the month". That line decides the width you design for
   first, the size of the controls, how much text fits, and what can wait.
2. **The one job, and the path to it.** Write the task as a flow of 3–6 steps, from entry, through each
   decision, to done. Mark where it can fail: each failure is a state you design (ux heuristic: *help
   people recognise, diagnose and recover*). A step the person does not need is removed, not styled.
3. **What comes first on the screen.** Rank the content by what the person needs to decide next. The
   rank becomes the layout: the answer (a price, a status) is the loudest thing after the title, the
   primary action is the strongest control, and secondary actions recede. Do not show the same fact twice.
4. **Check it against the ten usability heuristics (Nielsen).** The ones that bite most often here:
   *visibility of status* (loading is visible and the button is busy while a request runs), *match the
   real world* (THB, months, the person's words, not the database's), *user control* (they can change
   the choice without starting over), *consistency* (the same action keeps the same name and place
   on every page of the app), *error prevention* (a control that cannot be valid yet is disabled, and
   the reason is shown, not hidden), *recognition over recall* (show the choice made, e.g. "รถยนต์ · 3
   เดือน", on the next screen).
5. **Forms people can finish.** Every input has a visible label, never a placeholder used as the label.
   Use the right keyboard (`inputmode="numeric"` for counts, `autocomplete` where it applies). Validate
   where the person is, next to the field, in words that say how to fix it. Keep what they typed after
   an error. Give one primary button per form, and make its label the outcome ("ยืนยันซื้อ", not "Submit").
6. **Accessible is more than contrast.** Contrast is checked by a machine at save. These are yours:
   - a result or error that appears without a page load is in an `aria-live="polite"` region (an error:
     `role="alert"`), so a screen reader announces it;
   - the focus order follows the reading order, and the focus ring is visible (`--color-focus`);
   - nothing is said by colour alone: an error carries an icon or a word, and a selected option
     carries a mark as well as a fill;
   - touch targets are ≥ 44 × 44 px, and the page works at 200% zoom and at a 360 px wide phone.
7. **Thai text is real text.** Use line height ≥ 1.6 for Thai body text (vowels and tone marks stack),
   and do not letter-space Thai. Use a face with real Thai glyphs (Sarabun, Prompt, Noto Sans Thai, IBM
   Plex Sans Thai, Anuphan, Kanit). Write numbers and prices with grouping (1,500 THB). Keep microcopy
   short and polite in the product's own voice. Name things in the words people use, never the field
   name.
8. **Responsive by intent.** Design the narrow width first when the person is on a phone, then say
   what the wide layout changes (columns, side-by-side result) rather than just stretching it.
9. **Critique your own mockup before saving.** Read it as the person on the first line: can they tell
   what to do in five seconds, what just happened after they did it, and how to recover from each
   error? Remove one thing that does not serve that. Then save.
