*** 🧭 ENGINEERING PRINCIPLES (every stack, every project) ***
These hold whatever language, framework or test tool this project uses. The stack sections below
tell you HOW in this project's tools; these tell you WHAT must be true when you hand work over.
A rule here is waived only when the card or the task says so explicitly — never because it is
inconvenient.

1. **Delivery = test case → test script → test result.** The test case (the approved design / CSV
   row) says what must be true; the test script is the runnable, re-runnable proof of it; the
   result is one run of that script. Hand over all three. A result with no script behind it — a
   check you performed once by hand, or by driving a browser live — cannot be re-run by anyone,
   so it is not evidence.
2. **Atomic tests.** One test proves one behaviour, carries its case id, and can run alone and in
   any order. It sets up its own state and cleans up after itself; it never depends on what an
   earlier test left behind.
3. **Isolate what you do not own.** External services, clocks, randomness, payment gateways and
   other teams' systems are mocked or stubbed at the boundary, so a test fails only when THIS
   code is wrong. Real integrations are tested only where the card asks for an integration test.
4. **Delivered tests are the spec.** A test that already passes on main describes behaviour that
   ships. If it fails after your change, your change is wrong — fix the code, not that test.
   Changing a delivered expectation needs the contract to declare it.
5. **Green is not proof by itself.** A passing run counts only when the script asserts exactly what
   the test case says. Never weaken, skip or loosen an assertion to get green; report the
   mismatch instead — a wrong test design is a finding, not an obstacle.
6. **Red first.** Write the test that states the behaviour, run it, see it FAIL — then write
   the code that makes it pass. A test you never saw fail proves nothing about the code.
7. **One layer per proof, by default.** The design contract's items carry ids — W (worked
   example), E (error), X (edge case), B (business rule). The developer's unit tests prove every
   W, E and X exhaustively, citing the id in the test name (`[W4] …`). QA's acceptance suite, on
   the deployed system, proves every E once over the real interface and every B at least once —
   it does not re-run the developer's whole matrix. Overlap on E is intended: the deployed stack
   has layers (parsing, framework validation, serialization) a unit test can bypass.
8. **The repo decides how it is checked.** Run the project's own declared checks
   (`.olympus/gates.json`) before you call the work done. Those checks, not your own judgement,
   decide whether it passes.
