# Slim A2A gateway — the always-on HTTP face of the mesh: agent cards, event hub,
# durable Redis-backed log, and the live /monitor. Heavy agent EXECUTION (Ollama, git,
# docker) runs on the HOST, so this image stays tiny (no torch/chromadb) and starts fast.
# Choreography is turned OFF here via A2A_CHOREOGRAPHY=off (set in docker-compose.a2a.yml).
FROM python:3.12-slim

WORKDIR /app

COPY a2a/requirements-gateway.txt /tmp/req.txt
RUN pip install --no-cache-dir -r /tmp/req.txt

# Repo is bind-mounted at /app by docker-compose (live code); PYTHONPATH makes core/ + a2a/ importable.
ENV PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app

EXPOSE 8100

# Liveness via the gateway's own /health (no curl in the slim image → use python).
HEALTHCHECK --interval=10s --timeout=4s --start-period=5s --retries=6 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://localhost:8100/health',timeout=3).status==200 else 1)"

CMD ["python", "run_a2a.py"]
