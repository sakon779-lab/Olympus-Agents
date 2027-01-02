import logging
import os
from typing import List
from pydantic_settings import BaseSettings
from dotenv import dotenv_values

# หา Path ของ Project Root ให้ชัวร์
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

def _resolve_env_file(base: str) -> str:
    """หา .env ที่ "ของจริง" — ใน git worktree ให้ชี้กลับไปที่ checkout หลัก

    worktree แต่ละอันเป็นสำเนาของรีโป แต่ `.env` เป็น gitignore จึงไม่ถูก track ไปด้วย
    ผลที่เจอจริง (29 ต.ค. 2026): worktree นี้ถือ `.env` ของ **21 ก.ค.** (1.8KB — ชี้ RunPod pod
    ที่ตายแล้ว, MODEL_NAME=qwen2.5:72b, ไม่มี DeepSeek key เลย) ขณะที่ checkout หลักเป็นของ
    21 ต.ค. (18KB) อะไรที่รันจาก worktree จึงอ่าน config เก่าสามเดือนโดยไม่มีใครรู้
    ความจริงชนิดเดียวกันอยู่สองที่ แล้วที่สองไม่ตาม — ดู [[feedback-second-list-drift]]

    ใน checkout ปกติ `.git` เป็นโฟลเดอร์ ฟังก์ชันนี้จึงคืนค่าเดิมเป๊ะ ไม่เปลี่ยนพฤติกรรมอะไร
    ใน worktree `.git` เป็น **ไฟล์** ที่เขียนว่า `gitdir: <main>/.git/worktrees/<name>`
    ถอยสามชั้นจากตรงนั้นได้รากของ checkout หลัก (ไม่ต้องเรียก git — import time ห้ามช้า)

    ตั้ง `OLYMPUS_ENV_FILE` ทับได้ เผื่อกรณีที่ **ตั้งใจ** ให้ worktree ใช้ config ของตัวเอง
    """
    override = os.getenv("OLYMPUS_ENV_FILE")
    if override:
        return override
    local = os.path.join(base, ".env")
    dotgit = os.path.join(base, ".git")
    if not os.path.isfile(dotgit):
        return local
    try:
        head = open(dotgit, encoding="utf-8").read().strip()
    except OSError:
        return local
    if not head.startswith("gitdir:"):
        return local
    gitdir = head.split(":", 1)[1].strip()
    if not os.path.isabs(gitdir):
        gitdir = os.path.join(base, gitdir)
    # <main>/.git/worktrees/<name>  ->  <main>
    main_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(gitdir))))
    shared = os.path.join(main_root, ".env")
    return shared if os.path.isfile(shared) else local


# ที่เดียวที่รู้ว่า .env อยู่ไหน — ที่อื่นต้อง import ตัวนี้ ห้ามคำนวณเอง
# (`evals/test_env_file_single_source.py` แดงถ้ามีใครคำนวณเอง — เคยมี 10 ที่ต่างคนต่างคิด)
ENV_FILE = _resolve_env_file(BASE_DIR)

# โหลดค่าใน .env ไว้เผื่ออ่าน per-agent override แบบ dynamic (<AGENT>_<PARAM>) ที่ไม่ได้ประกาศเป็น field
# pydantic โหลด .env เฉพาะ field ที่ประกาศไว้ — key อย่าง HEPHAESTUS_BASE_URL จึงต้องอ่านเองจากตรงนี้
_ENV_FILE = ENV_FILE
_ENV_VALUES = dotenv_values(_ENV_FILE) if os.path.exists(_ENV_FILE) else {}


def env_value(key: str, default=None):
    """Read a dynamic (undeclared) key: process env first, then .env.
    pydantic loads .env only for declared fields — ad-hoc keys (SCHEMA_DB_<PREFIX>,
    <AGENT>_<PARAM>) live in _ENV_VALUES, which os.getenv can't see."""
    v = os.getenv(key)
    return v if v is not None else _ENV_VALUES.get(key, default)


_WARNED_PROVIDER_URL = set()

# เจ้าของ base_url ที่รู้จัก — ใช้ตัดสินว่า provider กับปลายทางเข้ากันมั้ย
_HOSTED_HOSTS = ("api.deepseek.com", "api.openai.com", "openrouter.ai",
                 "api.anthropic.com", "generativelanguage.googleapis.com")


def _warn_provider_url_mismatch(agent, provider, base_url):
    """เตือนเมื่อ provider กับ base_url เป็นคนละโลกกัน — เตือนครั้งเดียวต่อคู่

    ทำไม (22 ต.ค. 2026): `provider` กับ `base_url` ถูกตัดสินแยกกันคนละบรรทัด และ base_url
    ตกไปที่ `LLM_BASE_URL or OLLAMA_BASE_URL` ⇒ ตั้ง `LLM_PROVIDER=ollama` เฉยๆ โดยไม่แก้
    `LLM_BASE_URL` จะได้ **provider=ollama ยิงไปที่ api.deepseek.com** คือส่ง request รูปแบบ
    Ollama ไปที่ endpoint แบบ OpenAI แล้วได้ error ที่อ่านไม่ออกกลางทาง
    เจอตอนซ่อม evals/test_llm_provider.py ซึ่ง "ผ่าน" ทั้งที่ config ที่มันพิมพ์ออกมาเป็นแบบนี้

    เตือนอย่างเดียว ไม่บล็อก — มีคนตั้ง proxy ที่พูดภาษา Ollama บนโดเมนอื่นได้จริง
    """
    if not provider or not base_url:
        return
    key = (provider, base_url)
    if key in _WARNED_PROVIDER_URL:
        return
    low = base_url.lower()
    hosted = any(h in low for h in _HOSTED_HOSTS)
    if provider == "ollama" and hosted:
        _WARNED_PROVIDER_URL.add(key)
        logging.getLogger("Config").warning(
            f"⚠️ {agent or 'global'}: provider='ollama' แต่ base_url ชี้ไป {base_url} ซึ่งเป็น API "
            f"แบบ OpenAI — request จะถูกส่งในรูปแบบ Ollama ไปที่ปลายทางที่ไม่เข้าใจมัน "
            f"ตั้ง LLM_BASE_URL/<AGENT>_BASE_URL ให้ตรงกับ provider (หรือเปลี่ยน provider)")
    elif provider in ("openai", "deepseek") and ":11434" in low:
        _WARNED_PROVIDER_URL.add(key)
        logging.getLogger("Config").warning(
            f"⚠️ {agent or 'global'}: provider='{provider}' แต่ base_url ชี้ไปพอร์ตของ Ollama "
            f"({base_url}) — ปลายทางน่าจะไม่รองรับรูปแบบ OpenAI")


class Settings(BaseSettings):
    # --- 🗄️ Database ---
    DB_USER: str = "postgres"
    DB_PASSWORD: str = "secret"
    # Olympus's own store (11 Nov 2026): it lived in a database called payment_poc, after the POC
    # app it started with, though every table in it was Olympus's. The old one stays a week as a fallback.
    DB_NAME: str = "olympus"
    DB_HOST: str = "localhost"
    DB_PORT: int = 5432

    # --- 🎫 NEO4J ---
    NEO4J_URI: str = os.getenv("NEO4J_URI", "bolt://localhost:7687")
    NEO4J_USER: str = os.getenv("NEO4J_USER", "neo4j")
    NEO4J_PASSWORD: str = os.getenv("NEO4J_PASSWORD", "password")

    # --- 🎫 JIRA ---
    JIRA_URL: str = os.getenv("JIRA_URL", "")
    JIRA_EMAIL: str = os.getenv("JIRA_EMAIL", "")
    JIRA_API_TOKEN: str = os.getenv("JIRA_API_TOKEN", "")

    # --- 📊 GRAFANA ---
    # Jenkins. The crumb + job-token ritual in tools/trigger_jenkins.py can START a build
    # anonymously, but READING or WRITING a job's config needs a real user — /job/X/config.xml
    # answers 403 otherwise. Fill these in .env to let the tooling manage the job definition
    # (e.g. switching it to Pipeline-from-SCM); leave them empty and everything else still works.
    # The token is a Jenkins API token, NOT the account password: Jenkins → your user → Configure
    # → API Token → Add new token.
    JENKINS_URL: str = os.getenv("JENKINS_URL", "http://localhost:8080")
    JENKINS_USER: str = os.getenv("JENKINS_USER", "")
    JENKINS_API_TOKEN: str = os.getenv("JENKINS_API_TOKEN", "")
    # Who runs the KB sync rounds (11 Nov 2026): "daemon" = run_kb_sync.py loops on its own and the
    # watchdog restarts it; "jenkins" = the Jenkins job Olympus-KB-Sync runs one round every 30 min
    # on the host agent (tools/jenkins_agent.py), the watchdog keeps that AGENT alive and only
    # alarms when rounds stop arriving.
    KB_SYNC_SCHEDULER: str = "daemon"
    JENKINS_AGENT_NAME: str = "windows-host"      # the permanent node that IS this machine
    JENKINS_AGENT_DIR: str = ""                   # its work dir; "" = ~/jenkins-agent

    GRAFANA_URL: str = os.getenv("GRAFANA_URL", "http://localhost:3000")
    GRAFANA_API_KEY: str = os.getenv("GRAFANA_API_KEY", "")
    GRAFANA_POSTGRES_UID: str = os.getenv("GRAFANA_POSTGRES_UID", "")

    # --- 🔑 Secrets ---
    GITHUB_TOKEN: str = ""

    # --- 📂 Paths ---
    BASE_WORKSPACE_DIR: str = os.path.join(os.path.expanduser("~"), "WorkSpace")

    # --- 🔗 Repositories (URLs) ---
    # Repo หลักสำหรับ Dev (Hephaestus)
    DEV_REPO_URL: str = "https://github.com/sakon779-lab/payment.git"

    # Repo สำหรับ QA/Test (Athena, Arthemis)
    QA_REPO_URL: str = "https://github.com/sakon779-lab/qa-automation-repo.git"

    # --- 🆔 Identity ---
    # รายชื่อ Agent ที่สังกัดทีม QA (จะถูกบังคับให้ใช้ QA Repo)
    QA_AGENT_NAMES: List[str] = ["Athena", "Artemis"]

    @property
    def CURRENT_AGENT_NAME(self) -> str:
        """ชื่อ Agent ปัจจุบัน — thread-safe ผ่าน threading.local (set ได้ด้วย settings.CURRENT_AGENT_NAME = 'X')"""
        from core.agent_context import get_agent_name
        return get_agent_name()

    def __setattr__(self, name: str, value) -> None:
        if name == "CURRENT_AGENT_NAME":
            from core.agent_context import set_agent_name
            set_agent_name(str(value))
        else:
            super().__setattr__(name, value)

    # =========================================================
    # ☁️ REMOTE CONFIG (สำหรับ Chat / Inference - ตัวเก่งแต่หนัก)
    # =========================================================
    # URL ของ RunPod (หรือ Cloud อื่นๆ) — ตั้งผ่าน .env เท่านั้น
    # default = localhost เพราะ RunPod URL เปลี่ยนทุกครั้งที่สร้าง pod ใหม่ — เคย hardcode ไว้
    # แล้วตอนรันจาก dir ที่ไม่มี .env มันเงียบๆ ยิง URL ตายแล้ว (404/timeout ทุก call)
    OLLAMA_BASE_URL: str = os.getenv("OLLAMA_BASE_URL", "http://localhost:11434")

    # keep the model resident in VRAM this long after each call, so back-to-back agent steps
    # don't cold-reload the 18GB 72b (reload → first token >100s → Cloudflare 524). "30m" spans
    # any step gap; set "-1" to pin forever, "0" to unload immediately.
    OLLAMA_KEEP_ALIVE: str = os.getenv("OLLAMA_KEEP_ALIVE", "30m")

    # Which backend serves the chat calls: "ollama" (self-hosted, default) or "openai" for any
    # OpenAI-compatible HTTP API (DeepSeek, OpenRouter, together.ai, …).
    # Per-agent override <AGENT>_PROVIDER lets ONE agent move at a time — the safe way to A/B a
    # hosted model against the pod without betting the whole pipeline on it.
    #   .env:  PROMETHEUS_PROVIDER=openai
    #          PROMETHEUS_BASE_URL=https://api.deepseek.com/v1
    #          PROMETHEUS_MODEL=deepseek-reasoner
    #          PROMETHEUS_API_KEY=sk-…        (or the global LLM_API_KEY)
    LLM_PROVIDER: str = os.getenv("LLM_PROVIDER", "ollama")
    LLM_API_KEY: str = os.getenv("LLM_API_KEY", "")
    # Global endpoint for a hosted provider. Without this the base_url fallback was
    # OLLAMA_BASE_URL — fine while only named agents moved, but it left every caller that does
    # NOT set an agent name (agent="Common", 366 calls in six days) pointing at the pod. Moving
    # the whole pipeline off Ollama would have silently stranded those the moment the pod went
    # down. Empty = keep using OLLAMA_BASE_URL, so nothing changes until it is set.
    LLM_BASE_URL: str = os.getenv("LLM_BASE_URL", "")

    # Default model (fallback สำหรับทุก agent ที่ไม่ได้ set override)
    MODEL_NAME: str = os.getenv("MODEL_NAME", "qwen3-coder:30b")

    # Per-agent model overrides (ถ้าไม่ set ใน .env จะใช้ MODEL_NAME)
    HEPHAESTUS_MODEL: str = os.getenv("HEPHAESTUS_MODEL", "")
    ARTEMIS_MODEL: str = os.getenv("ARTEMIS_MODEL", "")
    ATHENA_MODEL: str = os.getenv("ATHENA_MODEL", "")
    APOLLO_MODEL: str = os.getenv("APOLLO_MODEL", "")
    PROMETHEUS_MODEL: str = os.getenv("PROMETHEUS_MODEL", "")
    HERMES_MODEL: str = os.getenv("HERMES_MODEL", "")
    THEMIS_MODEL: str = os.getenv("THEMIS_MODEL", "")

    # --- 🛡️ Themis gate 3 (auto code review after Hephaestus opens the PR) ---
    #   off      = no auto review — the PR-merge human circuit breaker only (default, = today)
    #   advisory = auto-review the diff; the verdict is a NON-blocking note (chain still pauses
    #              for the human to merge). Safe default when enabling: an LLM code-judge has no
    #              deterministic oracle (unlike gate 1/2), so it must not hard-block on its own.
    #   blocking = a REJECT dead-ends the chain (emit code.rejected); APPROVE emits code.approved.
    # Neither mode can press GitHub's merge button — gate 3 informs the human, it doesn't replace
    # the circuit breaker. Set THEMIS_GATE3_MODE in .env.
    THEMIS_GATE3_MODE: str = os.getenv("THEMIS_GATE3_MODE", "off").strip().lower()

    # Hephaestus Definition-of-Done: require the DEV agent to locally `docker-compose up` and prove a
    # running container before it may `task_complete`? Default OFF — a code task's DoD is "tests pass
    # + PR pushed"; the actual deploy is a separate stage (Hermes). Forcing a local deploy here just
    # deadlocks the unit-test→PR pilot flow (esp. against a scaffold with no runnable stack yet).
    # Set HEPHAESTUS_REQUIRE_LOCAL_DEPLOY=on in .env to restore the deploy-to-verify gate.
    HEPHAESTUS_REQUIRE_LOCAL_DEPLOY: bool = os.getenv(
        "HEPHAESTUS_REQUIRE_LOCAL_DEPLOY", "off").strip().lower() in ("1", "true", "on", "yes")

    # --- 🎛️ Global LLM tuning defaults (per-agent override ผ่าน <AGENT>_<PARAM> ใน .env) ---
    # AI Temperature (0.0 = แม่นยำ/coding, 0.7 = ความคิดสร้างสรรค์)
    TEMPERATURE: float = float(os.getenv("TEMPERATURE", "0.2"))
    # History budget for core.history_trim (NOT sent to a hosted provider — the server owns its
    # real window). Was 32k, sized for the self-hosted 32B on RunPod where a bigger window blew up
    # the KV cache. DeepSeek v4-flash serves 1M tokens, so 32k spent 3% of what was there and paid
    # for it in re-reads — PLRS-48's Hephaestus read one file eight times and used 65 of 75 steps
    # reading. 128k leaves a wide margin under the real window while staying bounded, and a longer
    # prefix is mostly a cache hit (85-91% today) rather than new billable input.
    NUM_CTX: int = int(os.getenv("NUM_CTX", "128000"))
    # cap output กัน degeneration loop
    NUM_PREDICT: int = int(os.getenv("NUM_PREDICT", "8000"))
    # timeout วินาที (Hephaestus งานหนักควร 300 — ตั้ง HEPHAESTUS_TIMEOUT=300 ใน .env)
    LLM_TIMEOUT: int = int(os.getenv("LLM_TIMEOUT", "120"))

    # =========================================================
    # 🏠 LOCAL CONFIG (สำหรับ Embedding / Vector DB - ตัวเล็กเร็วๆ)
    # =========================================================
    # URL ของเครื่องตัวเอง (Localhost)
    OLLAMA_LOCAL_URL: str = os.getenv("OLLAMA_LOCAL_URL", "http://localhost:11434")

    # Model สำหรับแปลงข้อความ — bge-m3 (1024 มิติ, multilingual ไทย/อังกฤษในสเกลเดียวกัน)
    # ดีฟอลต์นี้ต้องตรงกับมิติของเวกเตอร์ที่อยู่ในกราฟจริง: SCRUM-44 ย้ายทั้งกราฟจาก
    # nomic-embed-text (768) → bge-m3 (1024) ไปแล้ว การปล่อยดีฟอลต์เป็น nomic ไว้จึงเป็น
    # กับดักเงียบ — เครื่องที่ไม่มี EMBEDDING_MODEL ใน .env จะสร้างเวกเตอร์ 768 มิติยิงใส่
    # index 1024 มิติโดยไม่มีด่านไหนทัก ดีฟอลต์ต้องเป็นของที่ระบบใช้จริง ไม่ใช่ของที่เบาที่สุด
    EMBEDDING_MODEL: str = "bge-m3"
    # The size every vector in the graph has. get_text_embedding refuses (returns []) a vector of any
    # other size on the default path, and the KB drift check counts stored vectors that differ.
    # 10 Nov 2026: Jenkins' Olympus-QA-Sync job set EMBEDDING_MODEL='nomic-embed-text' in its own
    # environment and had re-written 832 TestCases and 500 TestScripts with 768-dim vectors every night
    # since the SCRUM-44 move — the comment above warned of exactly this, and nothing checked it.
    EMBEDDING_DIMS: int = 1024
    # GPU layers for the embedding model (99 = whole model on the card, 0 = CPU, -1 = ollama decides).
    # Lives HERE, not in os.getenv: a plain process (chain, run_*.py, kb_sync) never sees .env through
    # os.environ — only pydantic does — so the old os.getenv read fell back to 0 and every embedding
    # outside an MCP server ran on the CPU (found 5 Nov 2026, same class as VLM_API_KEY that morning)
    EMBEDDING_NUM_GPU: int = int(os.getenv("EMBEDDING_NUM_GPU", "99"))
    # a program reading the gateway (Apollo's get_olympus_status → /home/data) once sign-in is on (OLY-71)
    GATEWAY_SERVICE_TOKEN: str = ""

    # Days of test results Postgres keeps (test_runs / test_case_results), every project. Was the newest
    # ~1000 case rows across all projects (user, Jul 2026) = about three ONODE regressions: Grafana's
    # pass-rate trend had three points and Apollo's SQL could not see last week. The user chose 180 days
    # (1 Jan 2027). The KB keeps every run regardless; tools/backfill_test_history refills from it.
    TEST_RESULTS_RETENTION_DAYS: int = 180

    # =========================================================
    # 👁️ VLM CONFIG (SCRUM-54: อ่านรูปแนบใน Jira เป็น UI contract)
    # =========================================================
    # provider สลับได้ด้วย .env ไม่แตะโค้ด:
    #   openai-compatible → API ข้างนอกที่พูดภาษา OpenAI — DEFAULT ตั้งแต่ 5 พ.ย. 2026 = DeepSeek
    #                       `deepseek-flash` (vision อยู่ในตัว flash, คิดราคาเท่า text, รูปละ ≤384
    #                       token; A/B กับ mockup PLRS-97/98/99 จริง: label/ตาราง/ตัวเลขถูกหมด
    #                       จุดอ่อน ช↔ซ) · VLM_API_KEY ว่าง = ใช้ LLM_API_KEY ตัวเดียวกับ agent
    #   ollama            → เครื่องตัวเอง (qwen3-vl:8b ~6GB) — เลนสำรอง/งาน bulk ที่ไม่รีบ
    #                       (qwen2.5vl ตัวเดิมไม่เคยถูก pull บนเครื่องนี้ VLM local จึงตายเงียบ)
    VLM_PROVIDER: str = os.getenv("VLM_PROVIDER", "openai-compatible")
    VLM_MODEL: str = os.getenv("VLM_MODEL", "deepseek-flash")
    VLM_BASE_URL: str = os.getenv("VLM_BASE_URL", "https://api.deepseek.com/v1")
    # ว่าง = vlm_client ใช้ settings.LLM_API_KEY (อ่านจาก .env โดย pydantic — os.getenv ตอนนิยาม
    # class ยังไม่เห็นค่านั้น: ลองแล้ว 5 พ.ย. ได้ key ว่าง → 401)
    VLM_API_KEY: str = os.getenv("VLM_API_KEY", "")
    # 300 ไม่ใช่ 180: รูปที่ upscale เพื่อ OCR (SCRUM-54) ใหญ่ขึ้น ~8 เท่า และ GPU 8GB ต้องสลับ
    # โมเดล VL ↔ bge-m3 ระหว่าง sync — 180 ทำรูปอ่านไม่สำเร็จทั้งที่โมเดลกำลังจะตอบ (เจอจริง 23 ส.ค.)
    VLM_TIMEOUT: int = int(os.getenv("VLM_TIMEOUT", "300"))
    # เพดานรูปแนบ (user ขอเป็น config + มีแจ้งเตือนตอนชน เผื่อต้องปรับ):
    # รูป mockup จริงไม่ถึง 10MB / การ์ด [WEB] มี mockup 1-2 รูป — เกินนี้มักเป็นไฟล์ผิดประเภท
    # หรือตั๋วที่คนแปะ screenshot ประกอบดีเบตยาวๆ ซึ่งไม่ควรลาก VLM จ่ายทั้งหมด
    VLM_MAX_IMAGE_MB: int = int(os.getenv("VLM_MAX_IMAGE_MB", "10"))
    VLM_MAX_IMAGES_PER_TICKET: int = int(os.getenv("VLM_MAX_IMAGES_PER_TICKET", "10"))
    # 🎬 MEDIA (5 พ.ย. 2026): เสียง/วิดีโอแนบ → transcript + keyframe → chunk ของตั๋ว + (:Asset)
    # (core/media_ingest.py) — ไฟล์ใหญ่ถึงแค่ขอบ: whisper รันบนเครื่อง, VLM เห็นแค่ keyframe
    MEDIA_MAX_MB: int = int(os.getenv("MEDIA_MAX_MB", "200"))            # ต่อไฟล์เสียง/วิดีโอ
    MEDIA_MAX_PER_TICKET: int = int(os.getenv("MEDIA_MAX_PER_TICKET", "3"))
    MEDIA_KEYFRAME_S: int = int(os.getenv("MEDIA_KEYFRAME_S", "10"))      # 1 เฟรมทุก n วินาที
    MEDIA_MAX_KEYFRAMES: int = int(os.getenv("MEDIA_MAX_KEYFRAMES", "24"))  # เพดาน VLM call/วิดีโอ
    MEDIA_CHUNK_S: int = int(os.getenv("MEDIA_CHUNK_S", "60"))            # 1 chunk ต่อ n วินาที
    WHISPER_MODEL: str = os.getenv("WHISPER_MODEL", "medium")             # ไทยต้อง medium+; small เพี้ยน

    # =========================================================
    # 🔃 RERANKER DEVICE (SCRUM-53 hotfix)
    # =========================================================
    # auto = GPU เฉพาะ process ที่เป็นเจ้าของ reranker (Apollo MCP server, OLYMPUS_RERANKER_OWNER=1)
    #        และ VRAM ว่างพอ · process อื่นที่บังเอิญเรียก search_knowledge_graph (ask_apollo ของ
    #        agent, probe ของ kb_sync, Ares) → CPU เสมอ · cuda/cpu = บังคับ
    # ทำไมต้องมี: warmup ทำต่อ process ⇒ สำเนา 1.1GB คูณจำนวน process (เจอจริง 23 ส.ค.: apollo 2 ตัว
    # กับ VLM local; 5 พ.ย.: apollo 2 + kb_sync + Ares + chain = การ์ดเต็ม bge-m3 ตกไป CPU)
    # user เคาะ 5 พ.ย. 2026: reranker + embeddings เป็นเจ้าของการ์ด VLM ไป DeepSeek แล้ว
    RERANKER_DEVICE: str = os.getenv("RERANKER_DEVICE", "auto")
    # ต้องมีที่ว่างอย่างน้อยเท่านี้ (MB) reranker ถึงจะขึ้น GPU — fp16 ใช้ ~1.1GB + หัวคิว
    RERANKER_MIN_FREE_VRAM_MB: int = int(os.getenv("RERANKER_MIN_FREE_VRAM_MB", "2000"))

    # =========================================================
    # 🧑‍⚖️ THEMIS GATE 3 (SCRUM-56)
    # =========================================================
    # จำนวนอักษร diff สูงสุดที่ส่งเข้า review_code (ทั้ง event code.ready และตัว review เอง).
    # ค่าเดิม 12000/6000 จูนไว้สำหรับ ctx 64k ของ pod — diff จริงของ [WEB] card ยาวกว่านั้น
    # (PLRS-103 = 12k+) ทำให้ reviewer เห็นครึ่งเดียวแล้ว REJECT ว่า "verify ไม่ได้" ซึ่งถูกหลัก
    # แต่เป็น false reject เชิงปฏิบัติ. 48000 chars ≈ 16k tokens — ยังพอดีทั้ง pod และ hosted.
    THEMIS_GATE3_DIFF_CAP: int = int(os.getenv("THEMIS_GATE3_DIFF_CAP", "48000"))
    # how much of the Design Contract a Themis LLM reviewer reads (OLY-60, 30 Dec 2026): gate 1 cut it
    # at 6,000 and gate 3 at 4,000 characters while every delivered ONODE contract is longer (median
    # 12,462, max 27,102) — gate 3's deciding reviewer had never read a whole contract, and gate 1's
    # advisor kept reporting the contract "truncated"
    THEMIS_CONTRACT_CAP: int = int(os.getenv("THEMIS_CONTRACT_CAP", "40000"))

    # =========================================================
    # 💸 RUN TOKEN CAP (SCRUM-61)
    # =========================================================
    # เพดาน token รวมต่อ run_id — agent ที่วนจะโดนปฏิเสธ LLM call ทันทีที่ยอดสะสมเกิน
    # (เช็คใน query_qwen ก่อนยิงทุกครั้ง). 0 = ปิด. run ปกติของ PLRS อยู่หลักแสน–ล้านต้นๆ
    # 4M จึงกันเฉพาะการวนจริง ไม่เตะงานปกติ
    RUN_TOKEN_CAP: int = int(os.getenv("RUN_TOKEN_CAP", "4000000"))

    # =========================================================
    # 🔗 LLM CLIENT (1 พ.ย. 2026) — ชั้นที่ยิง provider หลัง query_qwen
    # =========================================================
    # native    = requests ตรงๆ แบบเดิม (core/llm_client.py)
    # langchain = ผ่าน LangChain ChatOpenAI/ChatOllama (core/llm_langchain.py) — ขั้น 1 ของ
    #             "ไป LangChain": protocol ข้อความ, parser, cap, recorder ไม่เปลี่ยน
    # ทับต่อ agent ได้ด้วย <AGENT>_LLM_CLIENT · ค่าเริ่มต้น = langchain ตั้งแต่ 1 พ.ย. 2026 หลัง A/B สด
    # (tools/ab_llm_client.py: Apollo/DeepSeek 2 รอบ คำตอบและ token 40/19 เท่ากันทุกรอบ)
    # LLM_CLIENT=native คือทางถอยถ้าทางใหม่มีปัญหา (เช่น httpx ไม่ได้ IPv4 จาก network_fix)
    LLM_CLIENT: str = os.getenv("LLM_CLIENT", "langchain")
    # A call whose connection failed BEFORE the request went out (TCP connect, TLS handshake reset)
    # is asked again this many times, waiting LLM_CONNECT_RETRY_DELAY_S, then twice that, …
    # (core/llm_client.never_sent). A failure after the request was sent is never re-sent here —
    # the provider may have billed it. 12 Dec 2026: api.deepseek.com reset 3 of 5 handshakes and
    # every live agent run halted on OpenAIConnectionError.
    LLM_CONNECT_RETRIES: int = int(os.getenv("LLM_CONNECT_RETRIES", "3"))
    LLM_CONNECT_RETRY_DELAY_S: float = float(os.getenv("LLM_CONNECT_RETRY_DELAY_S", "2"))
    # The LangChain path's httpx connects over IPv4 only, as core.network_fix makes `requests` do.
    # Same day: api.deepseek.com's TLS handshake answered 15/15 over IPv4, 4/15 over IPv6
    # (core/llm_langchain._ipv4_client). 0 = let httpx pick (an IPv6-only network).
    LLM_IPV4: bool = os.getenv("LLM_IPV4", "1").strip().lower() not in ("0", "false", "no", "")

    # =========================================================
    # ⚙️ LOGIC PROPERTIES (The Magic Happens Here)
    # =========================================================

    def get_model_for(self, agent_name: str) -> str:
        """คืน model สำหรับ agent นั้นๆ — ถ้าไม่มี override ใช้ MODEL_NAME"""
        override = {
            "Hephaestus": self.HEPHAESTUS_MODEL,
            "Artemis": self.ARTEMIS_MODEL,
            "Athena": self.ATHENA_MODEL,
            "Apollo": self.APOLLO_MODEL,
            "Prometheus": self.PROMETHEUS_MODEL,
            "Hermes": self.HERMES_MODEL,
            "Themis": self.THEMIS_MODEL,
        }.get(agent_name, "")
        # every other agent (Iris, Ares, Aegis, Hermes's peers…) the same way every OTHER parameter
        # is read: <AGENT>_MODEL from the process env, then .env. 8 Nov 2026: this list knew seven
        # agents, so IRIS_MODEL — the lever CLAUDE.md named for a stronger designer — was ignored in
        # silence, and every agent added after the list ran on MODEL_NAME whatever .env said.
        return override or self._agent_env(agent_name, "MODEL") or self.MODEL_NAME

    @staticmethod
    def _agent_env(agent_name: str, param: str):
        """อ่าน per-agent override <AGENT>_<PARAM> — env จริงก่อน แล้วค่อย .env file (คืน None ถ้าไม่ตั้ง)"""
        if not agent_name:
            return None
        key = f"{agent_name.upper()}_{param}"
        val = os.environ.get(key)
        if val is None:
            val = _ENV_VALUES.get(key)
        return val if val not in (None, "") else None

    def get_llm_config(self, agent_name: str = None) -> dict:
        """คืน config LLM ครบชุดของ agent — เลือกได้อิสระต่อ agent ตามความเหมาะสม/ข้อจำกัด

        ลำดับ resolve: per-agent override (<AGENT>_<PARAM> ใน .env) → global default
        params: model, base_url, temperature, num_ctx, num_predict, timeout
        เช่น .env: HEPHAESTUS_BASE_URL=https://bigpod... / ATHENA_TEMPERATURE=0.0 / HERMES_TIMEOUT=600
        """
        agent = agent_name or self.CURRENT_AGENT_NAME or ""

        def pick(param, default, cast):
            raw = self._agent_env(agent, param)
            if raw is None:
                return default
            try:
                return cast(raw)
            except (ValueError, TypeError):
                return default

        cfg_provider = pick("PROVIDER", self.LLM_PROVIDER, str).strip().lower()
        cfg_base_url = pick("BASE_URL", self.LLM_BASE_URL or self.OLLAMA_BASE_URL, str)
        _warn_provider_url_mismatch(agent, cfg_provider, cfg_base_url)
        model = self.get_model_for(agent)
        # the trim budget follows the MODEL (7 Nov 2026, core/model_limits): an explicit
        # <AGENT>_NUM_CTX is a deliberate cap and wins; else the model's own window; else NUM_CTX
        from core.model_limits import context_window
        num_ctx = pick("NUM_CTX", None, int) or context_window(model) or self.NUM_CTX

        return {
            "agent": agent,
            "model": model,
            "provider": cfg_provider,
            "api_key": pick("API_KEY", self.LLM_API_KEY, str),
            "base_url": cfg_base_url,
            "temperature": pick("TEMPERATURE", self.TEMPERATURE, float),
            # For a hosted provider num_ctx is NOT sent (the server owns its context window) —
            # it stays the budget core.history_trim trims against, so the same knob keeps working.
            "num_ctx": num_ctx,
            "num_predict": pick("NUM_PREDICT", self.NUM_PREDICT, int),
            "timeout": pick("TIMEOUT", self.LLM_TIMEOUT, int),
        }

    @property
    def is_qa_agent(self) -> bool:
        """เช็คว่า Agent ปัจจุบันเป็นทีม QA หรือไม่"""
        return self.CURRENT_AGENT_NAME in self.QA_AGENT_NAMES

    @property
    def TARGET_REPO_URL(self) -> str:
        """เลือก URL ตาม Role (Dev vs QA) — ไม่ embed token ใน URL (ส่งผ่าน http.extraheader แทน)

        โปรเจกต์เลือกตาม PREFIX ของการ์ดที่กำลังทำ (DEV_REPO_URL_<PREFIX> ใน .env) — กับดักที่
        เจอจริง 2026-08-24: DEV_REPO_URL เป็นค่าเดียวทั้งระบบและชี้ PLRS ค้างจาก pilot ทำให้
        full-chain ของ SCRUM-37 (payment) เขียน loyalty ลง repo ที่จอดรถ — gate 3 REJECT ทัน
        ก่อน merge. ไม่รู้ prefix (ไม่มี issue key ใน context) = ค่า default เดิม พฤติกรรมไม่เปลี่ยน."""
        key = ""
        try:
            from core.agent_context import get_issue_key
            key = str(get_issue_key() or "")
        except Exception:
            pass
        return self.repo_url_for(key)

    def repo_url_for(self, issue_key=None, agent_name: str = None) -> str:
        """The git URL an agent works in for a card — ONE rule for every caller.

        `TARGET_REPO_URL` asks it for the current agent and the card in context; anything that
        must name ANOTHER agent's clone asks it explicitly (`core/contract_store.py` reads design
        contracts out of Prometheus's clone of the card's project). Two copies of this rule would
        be the second-list bug all over again."""
        agent = agent_name or self.CURRENT_AGENT_NAME
        if agent in self.QA_AGENT_NAMES:
            return self.QA_REPO_URL
        key = str(issue_key or "")
        prefix = key.split("-")[0].upper() if "-" in key else ""
        if prefix:
            override = env_value(f"DEV_REPO_URL_{prefix}")
            if override:
                return override
        return self.DEV_REPO_URL

    @staticmethod
    def _repo_name(url: str) -> str:
        clean_url = str(url or "").split("@")[-1]
        return clean_url.split("/")[-1].replace(".git", "")

    def workspace_for(self, agent_name: str, issue_key=None) -> str:
        """`<BASE_WORKSPACE_DIR>/<RepoName>_<Agent>` for ANY agent and card, same layout as
        AGENT_WORKSPACE (which is this for the current agent)."""
        repo = self._repo_name(self.repo_url_for(issue_key, agent_name))
        return os.path.join(self.BASE_WORKSPACE_DIR, f"{repo}_{agent_name}")

    def gate3_mode_for(self, issue_key: str = None) -> str:
        """โหมดของ gate 3 สำหรับการ์ดใบนั้น — `THEMIS_<PREFIX>_GATE3_MODE` ทับค่ารวมได้

        ทำไมต้องแยกต่อโปรเจกต์ (21 ต.ค. 2026): `THEMIS_GATE3_MODE` เป็นค่าเดียวทั้งระบบ
        แต่กติกาการ merge ของแต่ละโปรเจกต์ไม่เหมือนกัน — SOB2 เจ้าของสงวนปุ่ม merge ไว้กับ
        เซสชันของตัวเอง (`auto` จึงใช้ไม่ได้เลย เพราะมันสั่งให้ Themis กด merge เอง) ส่วน PLRS
        ไม่ได้ผูกเงื่อนไขนั้น การบังคับให้ทุกโปรเจกต์ใช้โหมดเดียวกันแปลว่าต้องเลือกระหว่าง
        "ปล่อยให้ SOB2 หลวม" กับ "ไปเปลี่ยนพฤติกรรมของ PLRS ทั้งที่ไม่มีใครขอ"

        รูปแบบเดียวกับ `DEV_REPO_URL_<PREFIX>` และ `HERMES_<PREFIX>_QA_*` ที่มีอยู่แล้ว
        ไม่รู้ prefix = คืนค่ารวมเดิม พฤติกรรมของทุกโปรเจกต์ที่ไม่ได้ตั้งค่าเฉพาะจึงไม่เปลี่ยน
        ค่าที่ไม่รู้จักถือว่าไม่ได้ตั้ง (ตกไปใช้ค่ารวม) ดีกว่าปิดด่านเงียบๆ เพราะพิมพ์ผิด
        """
        key = str(issue_key or "")
        if not key:
            try:
                from core.agent_context import get_issue_key
                key = str(get_issue_key() or "")
            except Exception:
                key = ""
        prefix = key.split("-")[0].upper() if "-" in key else ""
        if prefix:
            override = (env_value(f"THEMIS_{prefix}_GATE3_MODE") or "").strip().lower()
            if override in ("off", "advisory", "blocking", "auto"):
                return override
        return self.THEMIS_GATE3_MODE

    @property
    def DATABASE_URI(self) -> str:
        """ประกอบร่าง Connection String สำหรับ SQLAlchemy"""
        return f"postgresql+psycopg2://{self.DB_USER}:{self.DB_PASSWORD}@{self.DB_HOST}:{self.DB_PORT}/{self.DB_NAME}"

    @property
    def PROJECT_NAME(self) -> str:
        """ดึงชื่อ Project จาก URL (เช่น payment หรือ qa-automation-repo)"""
        # เอา Token ออกก่อนหาชื่อ (เผื่อ URL มี Token แปะมา)
        return self._repo_name(self.TARGET_REPO_URL)

    @property
    def AGENT_WORKSPACE(self) -> str:
        r"""
        สร้าง Path Workspace: D:\WorkSpace\{RepoName}_{AgentName}
        เช่น: D:\WorkSpace\payment_Hephaestus
             D:\WorkSpace\qa-automation-repo_Athena
        """
        folder_name = f"{self.PROJECT_NAME}_{self.CURRENT_AGENT_NAME}"
        return os.path.join(self.BASE_WORKSPACE_DIR, folder_name)

    @property
    def TEST_DESIGN_DIR(self) -> str:
        """กำหนดที่เก็บไฟล์ Test Design (CSV)"""
        return os.path.join(self.AGENT_WORKSPACE, "test_designs")

    # --- ⚙️ Pydantic Config ---
    class Config:
        env_file = ENV_FILE
        env_file_encoding = 'utf-8'
        extra = "ignore"


settings = Settings()