import sys
import os
import core.network_fix

try:
    sys.stdout.reconfigure(encoding='utf-8')
except Exception:
    pass

sys.path.append(os.getcwd())

if __name__ == "__main__":
    import uvicorn
    print("🕸️  Olympus A2A Gateway on http://localhost:8100")
    print("    agent cards: /agents/<name>/.well-known/agent.json")
    print("    emit event:  POST /events  {type, payload}")
    print("    dead-letter: /events/deadletter")
    uvicorn.run("a2a.gateway:app", host="0.0.0.0", port=8100, log_level="info")
