import os
from typing import List
from pydantic_settings import BaseSettings

# หา Path ของ Project Root ให้ชัวร์
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class Settings(BaseSettings):
    # --- 🗄️ Database ---
    DB_USER: str = "postgres"
    DB_PASSWORD: str = "secret"
    DB_NAME: str = "payment_poc"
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

    # Default model (fallback สำหรับทุก agent ที่ไม่ได้ set override)
    MODEL_NAME: str = os.getenv("MODEL_NAME", "qwen3-coder:30b")

    # Per-agent model overrides (ถ้าไม่ set ใน .env จะใช้ MODEL_NAME)
    HEPHAESTUS_MODEL: str = os.getenv("HEPHAESTUS_MODEL", "")
    ARTEMIS_MODEL: str = os.getenv("ARTEMIS_MODEL", "")
    ATHENA_MODEL: str = os.getenv("ATHENA_MODEL", "")
    APOLLO_MODEL: str = os.getenv("APOLLO_MODEL", "")
    PROMETHEUS_MODEL: str = os.getenv("PROMETHEUS_MODEL", "")
    HERMES_MODEL: str = os.getenv("HERMES_MODEL", "")

    # AI Temperature (0.0 = แม่นยำ/coding, 0.7 = ความคิดสร้างสรรค์)
    TEMPERATURE: float = 0.2

    # =========================================================
    # 🏠 LOCAL CONFIG (สำหรับ Embedding / Vector DB - ตัวเล็กเร็วๆ)
    # =========================================================
    # URL ของเครื่องตัวเอง (Localhost)
    OLLAMA_LOCAL_URL: str = os.getenv("OLLAMA_LOCAL_URL", "http://localhost:11434")

    # Model สำหรับแปลงข้อความ (Nomic กินทรัพยากรน้อย รัน local ไหว)
    EMBEDDING_MODEL: str = "nomic-embed-text"

    # Path ที่เก็บ Vector DB
    CHROMA_DB_DIR: str = os.path.join(os.getcwd(), "chroma_db")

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
        }.get(agent_name, "")
        return override or self.MODEL_NAME

    @property
    def is_qa_agent(self) -> bool:
        """เช็คว่า Agent ปัจจุบันเป็นทีม QA หรือไม่"""
        return self.CURRENT_AGENT_NAME in self.QA_AGENT_NAMES

    @property
    def TARGET_REPO_URL(self) -> str:
        """เลือก URL ตาม Role (Dev vs QA) — ไม่ embed token ใน URL (ส่งผ่าน http.extraheader แทน)"""
        if self.is_qa_agent:
            return self.QA_REPO_URL
        return self.DEV_REPO_URL

    @property
    def DATABASE_URI(self) -> str:
        """ประกอบร่าง Connection String สำหรับ SQLAlchemy"""
        return f"postgresql+psycopg2://{self.DB_USER}:{self.DB_PASSWORD}@{self.DB_HOST}:{self.DB_PORT}/{self.DB_NAME}"

    @property
    def PROJECT_NAME(self) -> str:
        """ดึงชื่อ Project จาก URL (เช่น payment หรือ qa-automation-repo)"""
        # เอา Token ออกก่อนหาชื่อ (เผื่อ URL มี Token แปะมา)
        clean_url = self.TARGET_REPO_URL.split("@")[-1]
        return clean_url.split("/")[-1].replace(".git", "")

    @property
    def AGENT_WORKSPACE(self) -> str:
        """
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
        env_file = os.path.join(BASE_DIR, ".env")
        env_file_encoding = 'utf-8'
        extra = "ignore"


settings = Settings()