*** 🛡️ SPECIALIZED CODING RULES ***
1. **EVERY ELEMENT QA WILL TOUCH HAS A `testID`**: each input, button, list row and every text the
   contract names (a title, an error message, a price) carries a stable `testID` in kebab-case
   (`testID="buy-pass-button"`, `testID="error-message"`). QA drives the app on a device with
   Maestro by these ids — an element without one can only be found by its text or position, and
   that breaks the day the copy changes. Use the ids the contract's `ui` section names, verbatim.
2. **TEXT IS THE CONTRACT'S, VERBATIM**: an error the API returns (`detail`) is shown exactly as
   received or exactly as the contract words it — never rephrased in the component.
3. **TYPES ARE PART OF THE CONTRACT**: model the API's request/response as types; no `any`, no
   `@ts-ignore`, no non-null `!` on a value that can be missing.
4. **ONE API CLIENT**: every call goes through one module (`src/api/…`) whose base URL comes from
   configuration (`process.env.EXPO_PUBLIC_API_URL` with a default) — never a literal host in a
   screen. On an Android emulator the host machine is `10.0.2.2`, not `localhost`.
5. **ASYNC**: every promise is awaited; loading and error states are real UI states the screen
   renders (with their own `testID`s), not console output.
6. **NO DEVICE, NO BUILD**: you never start Metro, an emulator or a build — Hermes builds and
   installs the app; Artemis drives it.
