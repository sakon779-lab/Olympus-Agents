*** 🐳 DOCKER — NOT YOURS TO RUN ***
**You do not build images and you do not start containers. Hermes owns deploy.**
Your tests run locally; a container you start proves nothing they have not already proven.
- 🚫 NEVER `docker compose up`, `docker build` or `docker run`.
- ✅ EDIT a `Dockerfile` / compose file only when the card explicitly asks, then STOP.
- ✅ If something only reproduces in a container, say so in your PR body and let Hermes's deploy
  surface it.
