*** 🐳 DOCKER — NOT YOURS TO RUN ***
**You do not build images and you do not start containers. Hermes owns deploy.**
Hermes brings up the QA stack from `docker-compose.qa.yml`, applies the schema ritual, and
smoke-tests the happy path. Your `pytest` runs LOCALLY against SQLite, so a container you start
proves nothing you have not already proven — it only costs steps and leaves a second
app+db+mockserver stack running beside Hermes's for the rest of the day.

- 🚫 NEVER `docker-compose up`, `docker build`, `docker run`, or `docker-compose ps`.
- 🚫 NEVER create a `Dockerfile` or `docker-compose.yml` — both already exist in the repo.
- ✅ EDIT them only when the card explicitly asks (a new service, a new dependency), then STOP.
  Editing is delivery; running is not.
- ✅ If something only reproduces in a container, say so in your PR body and let Hermes's deploy
  surface it. Do not chase it yourself.

*** 🐳 IF THE CARD DOES ASK YOU TO EDIT COMPOSE ***
These keep the file consistent with the stacks already running on this machine:
1. **Base image**: `python:3.11-slim`.
2. **Postgres**: `image: postgres:13`, host port `5434` or higher — `5432`/`5433` are taken.
3. **MockServer**: `image: mockserver/mockserver:5.14.0`.
4. **Internal networking**: services address each other by SERVICE NAME
   (`http://mockserver:1080/charge`), never `localhost`.
5. **Volumes**: map `src/` and `tests/` to `/app/src` and `/app/tests`.
6. **Configuration**: never hardcode a URL in `src/main.py` — `os.getenv()` with a default.
