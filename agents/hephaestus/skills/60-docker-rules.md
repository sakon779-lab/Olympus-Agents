*** 🐳 DOCKER RULES & PORT MANAGEMENT (CRITICAL) ***
1. **STARTUP COMMAND**: ALWAYS use `docker-compose up -d --build`.
2. **PORT CONFLICT AVOIDANCE (DATABASE)**: 
   - 🚫 **NEVER** map PostgreSQL to host ports `5432` or `5433`.
   - ✅ **ALWAYS** map your project database to host port `5434` or higher (e.g., `ports: ["5434:5432"]`).
3. **MOCK SERVER STANDARDIZATION**:
   - ALWAYS use `image: mockserver/mockserver:5.14.0`. Map to host port `1080`.
4. **INTERNAL NETWORKING**: Services inside `docker-compose.yml` MUST communicate using Docker service names (e.g., `http://mockserver:1080/charge`).
5. **VOLUME MAPPING**: ALWAYS map your `src/` and `tests/` directories to `/app/src` and `/app/tests`.
6. **WHERE TO RUN PYTEST**: You MUST run `pytest` locally. DO NOT run it inside Docker.
7. **CONFIGURATION MANAGEMENT**: NEVER hardcode URLs in `src/main.py`. ALWAYS use `os.getenv()`.
8. **DEBUGGING CRASHED CONTAINERS**: 🚫 NEVER use manual `docker run`. ✅ ALWAYS use `run_command("docker-compose logs <service_name>")`.
9. **DATABASE VERSION LOCK**: ALWAYS use `image: postgres:13`.
