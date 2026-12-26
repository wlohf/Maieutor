"""应用配置管理"""
from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from typing import List, Literal
from pathlib import Path
import os
import warnings

from app.utils.paths import resolve_runtime_path

# 项目根目录（config.py 位于 backend/app/config.py）
_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_DEFAULT_DB_PATH = resolve_runtime_path("study.db")
_DEFAULT_SQLITE_URL = f"sqlite+aiosqlite:///{_DEFAULT_DB_PATH}"
_DEFAULT_PG_URL = "postgresql+asyncpg://postgres:password@localhost:5432/study_assistant"
_DEFAULT_UPDATE_MANIFEST_URL = "https://raw.githubusercontent.com/wlohf/Maieutor/main/release-manifest/latest.json"

# Use PostgreSQL when DB_PASSWORD env is set (production), otherwise SQLite (local dev)
_DEFAULT_DB_URL = _DEFAULT_PG_URL if os.environ.get("DB_PASSWORD") else _DEFAULT_SQLITE_URL


class Settings(BaseSettings):
    """应用配置"""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # 数据库配置（默认使用项目根目录/data/study.db 的绝对路径）
    DATABASE_URL: str = _DEFAULT_DB_URL

    # MCP is an optional adapter in this API, not a separate server.
    COACH_IDLE_DIGEST_ENABLED: bool = True
    COACH_POST_LESSON_ENABLED: bool = True
    COACH_IDLE_DIGEST_MINUTES: int = Field(default=30, ge=1, le=240)
    COACH_IDLE_DIGEST_POLL_SECONDS: int = Field(default=60, ge=30, le=3600)
    COACH_IDLE_DIGEST_MAX_ATTEMPTS: int = 3
    MCP_ENABLED: bool = False
    MCP_DEV_NO_AUTH: bool = False
    MCP_DEV_USER_ID: int | None = Field(default=None, gt=0)
    MCP_ALLOWED_HOSTS: List[str] = ["localhost", "localhost:*", "127.0.0.1", "127.0.0.1:*"]
    MCP_ALLOWED_ORIGINS: List[str] = ["http://localhost:*", "http://127.0.0.1:*"]
    MCP_MAX_REQUEST_BYTES: int = Field(default=2097152, ge=1024, le=4194304)
    # OAuth for MCP clients is on when MCP is enabled and this names the public origin (https).
    PUBLIC_BASE_URL: str = ""
    # Client ID Metadata Document URLs allowed to connect; '*' matches one path segment.
    MCP_OAUTH_ALLOWED_CLIENTS: List[str] = [
        "https://chatgpt.com/oauth/client.json",
        "https://chatgpt.com/oauth/*/client.json",
    ]
    MCP_OAUTH_ACCESS_TOKEN_MINUTES: int = Field(default=60, ge=5, le=1440)

    @model_validator(mode="after")
    def validate_mcp_settings(self):
        if self.MCP_DEV_NO_AUTH:
            if self.ENVIRONMENT.lower() not in {"development", "dev", "test", "testing"} or os.environ.get("DB_PASSWORD"):
                raise ValueError("MCP_DEV_NO_AUTH is forbidden outside development/test")
            if self.MCP_DEV_USER_ID is None:
                raise ValueError("MCP_DEV_NO_AUTH requires an existing MCP_DEV_USER_ID")
        for values in (self.MCP_ALLOWED_HOSTS, self.MCP_ALLOWED_ORIGINS):
            if not values or any(not value.strip() or "*" in value.removesuffix(":*") for value in values):
                raise ValueError("MCP host/origin lists must name explicit hosts; only port wildcards are allowed")
        return self

    # AI 提供商配置
    DEFAULT_AI_PROVIDER: str = "openai"

    # OpenAI
    OPENAI_API_KEY: str = ""
    OPENAI_MODEL: str = "gpt-6.2-sol"
    OPENAI_BASE_URL: str = "https://api.openai.com/v1"
    DEFAULT_VISION_FALLBACK_MODEL: str = "gpt-6.2-sol"

    # OpenAI-compatible custom endpoint (optional; disabled unless explicitly configured)
    OPENCODE_API_KEY_GGBOOM: str = ""
    OPENCODE_MODEL_GGBOOM: str = ""
    OPENCODE_BASE_URL_GGBOOM: str = ""

    # Claude
    CLAUDE_API_KEY: str = ""
    CLAUDE_MODEL: str = "claude-opus-4-5-20251101"
    CLAUDE_BASE_URL: str = "https://api.anthropic.com"

    # Gemini
    GEMINI_API_KEY: str = ""
    GEMINI_MODEL: str = "gemini-3.8-flash"

    # DeepSeek
    DEEPSEEK_API_KEY: str = ""
    DEEPSEEK_MODEL: str = "deepseek-v4.1-flash"
    DEEPSEEK_BASE_URL: str = "https://api.deepseek.com/v1"

    # Qwen
    QWEN_API_KEY: str = ""
    QWEN_MODEL: str = "qwen-turbo"
    QWEN_BASE_URL: str = "https://dashscope.aliyuncs.com/compatible-mode/v1"

    # RAG 知识库配置（LlamaIndex + ChromaDB）
    RAG_ENABLED: bool = True
    # Global API Key never implies every tenant consented to external embeddings.
    # A production operator must list each allowed user id explicitly.
    RAG_EMBEDDING_ALLOWED_USER_IDS: str = ""
    RAG_EMBEDDING_MODEL: str = "text-embedding-3-small"
    # External rerank only after SQL user scoping; NEVER opt in ordinary users by default.
    RETRIEVAL_RERANK_ENABLED: bool = False
    RETRIEVAL_RERANK_ALLOWED_USER_IDS: str = ""
    RETRIEVAL_RERANK_MODEL: str = "Qwen/Qwen3-Reranker-0.6B"
    RETRIEVAL_RERANK_TIMEOUT_SECONDS: float = Field(default=4.0, ge=0.5, le=15)
    RAG_CHUNK_SIZE: int = 512
    RAG_CHUNK_OVERLAP: int = 64
    RAG_TOP_K: int = 5
    RAG_SIMILARITY_THRESHOLD: float = 0.3
    RAG_COLLECTION_NAME: str = "study_materials"
    SMALL_MATERIAL_THRESHOLD: int = 30000
    MATERIAL_UPLOAD_MAX_MB: int = 200
    IMAGE_UPLOAD_MAX_MB: int = 50
    MAX_REQUEST_BODY_MB: int = 20
    RATE_LIMIT_ENABLED: bool = False
    RATE_LIMIT_PER_MINUTE: int = 120
    USER_RATE_LIMIT_PER_MINUTE: int = 600
    AUTH_RATE_LIMIT_PER_MINUTE: int = 10
    RATE_LIMIT_MAX_BUCKETS: int = Field(default=10_000, ge=100, le=1_000_000)
    # Forwarded headers are untrusted by default. Public Docker deployment
    # explicitly enables this only because the backend has no public port.
    TRUST_PROXY_HEADERS: bool = False
    TRUSTED_PROXY_HOPS: int = Field(default=0, ge=0, le=5)
    # Public deployments must not let account-configured AI endpoints reach
    # loopback/private infrastructure. Local/desktop development remains
    # allowed unless this is explicitly disabled there too.
    ALLOW_PRIVATE_AI_ENDPOINTS: bool = False
    # RAG embedding configuration is process-wide. Public deployments must
    # explicitly name the account(s) allowed to alter it; an empty list safely
    # disables browser-side mutation while env-based RAG configuration remains
    # available.
    RAG_SETTINGS_ADMIN_USERNAMES: str = ""
    # Comma-separated usernames of shared demo accounts where credential,
    # AI/RAG/search settings, account security, export/delete, PAT and OAuth
    # mutations are blocked while normal learning features remain usable.
    LOCKED_DEMO_USERNAMES: str = ""
    DEMO_AI_RATE_LIMIT_PER_MINUTE: int = Field(default=8, ge=1, le=120)
    # Optional public showcase login prefill, unlocked ONLY when the caller
    # presents PUBLIC_DEMO_ACCESS_KEY via POST /api/system/demo-prefill.
    # All three default to empty so self-hosted installs never expose prefill.
    PUBLIC_DEMO_LOGIN_USERNAME: str = ""
    PUBLIC_DEMO_LOGIN_PASSWORD: str = ""
    PUBLIC_DEMO_ACCESS_KEY: str = ""
    AGENT_LLM_PLANNER_TIMEOUT_SECONDS: float = 12.0
    # Canonical graph & temporal memory run natively on PostgreSQL / SQLite.
    KNOWLEDGE_V2_ENABLED: bool = False
    KNOWLEDGE_LLM_EXTRACTION_ENABLED: bool = False
    ASSOCIATION_V2_ENABLED: bool = False
    ASSOCIATION_V2_SHADOW: bool = False
    ASSOCIATION_MULTIHOP_EXPLANATION_ENABLED: bool = False
    KNOWLEDGE_PATH_ENABLED: bool = True
    KNOWLEDGE_SEMANTIC_AUTO_RESOLVE_ENABLED: bool = False
    GRAPH_BACKEND: Literal["sql"] = "sql"
    # Separate opt-ins: SQL understanding is available without Neo4j.
    # Memory projections are disposable. Existing SQL records remain authoritative.
    MEMORY_MULTIGRAIN_ENABLED: bool = True
    MEMORY_TIERS_ENABLED: bool = True
    MEMORY_RELATIVE_TIME_ENABLED: bool = True
    MEMORY_CONTEXT_SEGMENTS_ENABLED: bool = True
    MEMORY_RECALL_DECAY_ENABLED: bool = True
    MEMORY_CONTINUATION_ENABLED: bool = True
    MEMORY_HOT_DAYS: int = Field(default=7, ge=1, le=365)
    MEMORY_COLD_DAYS: int = Field(default=90, ge=1, le=3650)
    # Nightly sleep consolidation uses the learner's configured primary model by default,
    # falling back gracefully to template journals when no AI provider is configured.
    SLEEP_MODEL_ENABLED: bool = True
    MEMORY_CONSOLIDATION_ENABLED: bool = True
    MEMORY_CONSOLIDATION_IDLE_SECONDS: int = Field(default=1800, ge=60, le=86400)
    MEMORY_CONSOLIDATION_INTERVAL_SECONDS: int = Field(default=43200, ge=300, le=604800)
    MEMORY_CONTEXT_IO_BUDGET_SECONDS: float = Field(default=2.5, ge=0.05, le=30)
    MEMORY_SEMANTIC_ENABLED: bool = True
    # Public SaaS: no external memory embedding of any user without explicit opt-in.
    # For Beta tests set this to the numeric ID of the dedicated QA account.
    MEMORY_SEMANTIC_ALLOWED_USER_IDS: str = ""
    MEMORY_RETRIEVAL_TIMEOUT_SECONDS: float = Field(default=1.5, ge=0.05, le=15)
    MEMORY_SEMANTIC_MIN_SCORE: float = Field(default=0.55, ge=0, le=1)
    MEMORY_INDEX_POLL_SECONDS: int = Field(default=60, ge=5, le=3600)
    MEMORY_INDEX_TIMEOUT_SECONDS: float = Field(default=20, ge=1, le=120)
    MEMORY_INDEX_MAX_UPSERTS_PER_CYCLE: int = Field(default=32, ge=1, le=500)
    MEMORY_INDEX_MAX_SOURCE_CHARS: int = Field(default=6000, ge=512, le=20000)
    MEMORY_GRAPH_ON_DEMAND: bool = True
    MEMORY_GRAPH_TIMEOUT_SECONDS: float = Field(default=0.8, ge=0.05, le=10)
    MEMORY_DECISION_MODE: Literal["off", "shadow", "active"] = "off"
    MEMORY_DECISION_TIMEOUT_SECONDS: float = Field(default=0.8, ge=0.05, le=10)
    MEMORY_DECISION_MAX_CANDIDATES: int = Field(default=12, ge=1, le=30)
    MEMORY_DECISION_MAX_CANDIDATE_CHARS: int = Field(default=1200, ge=200, le=4000)
    MEMORY_DECISION_EXCLUDE_MAX: float = Field(default=0.1, ge=0, le=0.49)
    MEMORY_DECISION_INCLUDE_MIN: float = Field(default=0.75, ge=0.5, le=1)
    TYPESAFE_API_KEY: str = Field(default="", repr=False)
    TYPESAFE_BASE_URL: str = "https://api.typesafe.ai/v1"
    TYPESAFE_MODEL: str = "jev-latest"

    UNDERSTANDING_ENABLED: bool = True
    UNDERSTANDING_DAILY_MODEL_CALLS: int = Field(default=40, ge=1, le=500)
    UNDERSTANDING_DAILY_TOKENS: int = Field(default=160000, ge=1024, le=2000000)
    UNDERSTANDING_MODEL_TIMEOUT: float = Field(default=35, ge=1, le=120)
    # Initial extraction safety and budget defaults. Stage 0 records and
    # validates them but does not start an extraction worker or model call.
    KNOWLEDGE_EXTRACTION_MAX_UNIT_CHARS: int = Field(default=8_000, ge=512, le=50_000)
    KNOWLEDGE_EXTRACTION_MAX_CLAIMS_PER_UNIT: int = Field(default=12, ge=1, le=100)
    KNOWLEDGE_CLAIM_MAX_CHARS: int = Field(default=500, ge=80, le=2_000)
    KNOWLEDGE_EXTRACTION_MAX_OUTPUT_CHARS: int = Field(default=12_000, ge=1_000, le=100_000)
    KNOWLEDGE_EXTRACTION_TIMEOUT_SECONDS: float = Field(default=30.0, ge=1.0, le=300.0)
    KNOWLEDGE_LLM_MAX_OUTPUT_TOKENS: int = Field(default=2048, ge=128, le=8192)
    KNOWLEDGE_EXTRACTION_SHUTDOWN_GRACE_SECONDS: float = Field(default=5.0, gt=0, le=30.0)
    KNOWLEDGE_LLM_MAX_CALLS_PER_RUN: int = Field(default=64, ge=1, le=1_000)
    KNOWLEDGE_LLM_MAX_ESTIMATED_TOKENS_PER_RUN: int = Field(
        default=64_000,
        ge=1_024,
        le=10_000_000,
    )
    KNOWLEDGE_LLM_DAILY_ESTIMATED_TOKENS_PER_USER: int = Field(
        default=256_000,
        ge=1_024,
        le=50_000_000,
    )
    KNOWLEDGE_EXTRACTION_WORKER_POLL_INTERVAL_SECONDS: float = Field(
        default=2.0,
        gt=0,
        le=60,
    )
    KNOWLEDGE_EXTRACTION_WORKER_BATCH_SIZE: int = Field(default=4, ge=1, le=100)
    KNOWLEDGE_EXTRACTION_MAX_ATTEMPTS: int = Field(default=5, ge=1, le=20)
    KNOWLEDGE_EXTRACTION_LEASE_SECONDS: int = Field(default=120, ge=30, le=3600)
    KNOWLEDGE_EXTRACTION_RETRY_BASE_SECONDS: float = Field(default=5.0, ge=0, le=3600)
    # Stage 3 keeps knowledge vectors disposable and independently switchable.
    # Exact canonical/alias resolution does not depend on these settings.
    KNOWLEDGE_EMBEDDING_ENABLED: bool = False
    KNOWLEDGE_CHROMA_COLLECTION_NAME: str = Field(
        default="mnemox_knowledge",
        min_length=1,
        max_length=120,
    )
    KNOWLEDGE_EMBEDDING_TIMEOUT_SECONDS: float = Field(default=20.0, ge=1.0, le=300.0)
    KNOWLEDGE_RESOLUTION_TOP_K: int = Field(default=5, ge=1, le=50)
    KNOWLEDGE_RESOLUTION_LEXICAL_THRESHOLD: float = Field(default=0.45, ge=0.0, le=1.0)
    KNOWLEDGE_RESOLUTION_MAX_MENTIONS_PER_CLAIM: int = Field(default=8, ge=1, le=50)
    # Stage 5 sparse backend. Auto selects SQLite FTS5 or PostgreSQL native FTS
    # and keeps query-time reference fallback; explicit reference is the rollback.
    KNOWLEDGE_SPARSE_BACKEND: str = Field(
        default="auto",
        pattern="^(auto|reference|sqlite_fts5|postgres_fts)$",
    )
    # Semantic reranking is optional and must never block Association V2.
    KNOWLEDGE_RERANKER_MODE: str = Field(default="feature", pattern="^(feature|llm)$")
    KNOWLEDGE_RERANKER_MODEL: str = Field(default="", max_length=160)
    KNOWLEDGE_RERANKER_TIMEOUT_SECONDS: float = Field(default=3.0, ge=0.1, le=30.0)
    # Expensive canonical signature verification is available for diagnostics;
    # normal lifecycle uses write-time dirty markers plus SQL display revalidation.
    KNOWLEDGE_SPARSE_VERIFY_SIGNATURE: bool = False
    KNOWLEDGE_PROJECTION_WORKER_POLL_INTERVAL_SECONDS: float = Field(
        default=2.0,
        gt=0,
        le=60,
    )
    KNOWLEDGE_PROJECTION_WORKER_BATCH_SIZE: int = Field(default=20, ge=1, le=200)
    KNOWLEDGE_PROJECTION_MAX_ATTEMPTS: int = Field(default=5, ge=1, le=20)
    KNOWLEDGE_PROJECTION_LEASE_SECONDS: int = Field(default=120, ge=30, le=3600)
    KNOWLEDGE_PROJECTION_RETRY_BASE_SECONDS: float = Field(default=5.0, ge=0, le=3600)
    # Observation-only A/A instrumentation. Both variants keep identical
    # policy behavior until coverage and attribution are independently proven.
    COACH_INTERVENTION_EXPERIMENT_ENABLED: bool = False
    COACH_INTERVENTION_EXPERIMENT_ID: str = Field(
        default="coach_intervention_aa_v1",
        min_length=1,
        max_length=80,
    )
    COACH_INTERVENTION_EXPERIMENT_SPLIT_PERCENT: int = Field(default=50, ge=1, le=99)

    # 服务器配置
    HOST: str = "127.0.0.1"
    PORT: int = 8000
    DEBUG: bool = False
    ENVIRONMENT: str = "development"
    # Durable projection outbox consumer. Each application instance runs one
    # worker; PostgreSQL row locking coordinates concurrent instances.
    OUTBOX_WORKER_ENABLED: bool = True
    OUTBOX_WORKER_POLL_INTERVAL_SECONDS: float = Field(default=2.0, gt=0, le=60)
    OUTBOX_WORKER_BATCH_SIZE: int = Field(default=50, ge=1, le=500)
    OUTBOX_WORKER_MAX_ATTEMPTS: int = Field(default=5, ge=1, le=20)
    OUTBOX_WORKER_RETRY_POLICY_VERSION: int = Field(default=1, ge=1, le=1_000_000)
    # Deployment-visible prefix only. The application adds a unique runtime
    # suffix before persisting the heartbeat primary key.
    OUTBOX_WORKER_ID: str = ""
    OUTBOX_WORKER_HEARTBEAT_INTERVAL_SECONDS: float = Field(default=15.0, gt=0, le=300)
    OUTBOX_WORKER_HEARTBEAT_TTL_SECONDS: int = Field(default=45, ge=5, le=3600)
    OUTBOX_ALERT_BACKLOG_COUNT_THRESHOLD: int = Field(default=100, ge=1, le=100000)
    OUTBOX_ALERT_BACKLOG_AGE_SECONDS: int = Field(default=900, ge=1, le=604800)
    OUTBOX_ALERT_TERMINAL_FAILURE_THRESHOLD: int = Field(default=1, ge=1, le=100000)
    OUTBOX_ALERT_STALE_PROCESSING_THRESHOLD: int = Field(default=1, ge=1, le=100000)
    # Kept empty by default: the internal Prometheus endpoint rejects every
    # request until the deployment provides a dedicated operations secret.
    OUTBOX_OPS_TOKEN: str = ""
    # Roll out intake and consumption independently. Disabling both preserves
    # the inbox and lets the application continue serving existing receipts.
    EXTERNAL_CONNECTOR_INGEST_ENABLED: bool = False
    EXTERNAL_CONNECTOR_WORKER_ENABLED: bool = False
    EXTERNAL_CONNECTOR_USER_RATE_PER_MINUTE: int = Field(default=120, ge=1, le=10000)
    EXTERNAL_CONNECTOR_WORKER_POLL_INTERVAL_SECONDS: float = Field(default=2.0, gt=0, le=60)
    EXTERNAL_CONNECTOR_WORKER_BATCH_SIZE: int = Field(default=20, ge=1, le=100)
    EXTERNAL_CONNECTOR_WORKER_LEASE_SECONDS: int = Field(default=30, ge=5, le=600)
    EXTERNAL_CONNECTOR_WORKER_MAX_ATTEMPTS: int = Field(default=5, ge=1, le=20)
    EXTERNAL_CONNECTOR_WORKER_RETRY_BASE_SECONDS: int = Field(default=5, ge=1, le=300)
    # Server-side proactive Coach scan. It is safe to keep enabled because no
    # user is evaluated until that user explicitly turns on proactive Coach.
    AGENT_RUNTIME_SCHEDULER_ENABLED: bool = True
    AGENT_RUNTIME_POLL_INTERVAL_SECONDS: float = Field(default=300.0, ge=30, le=3600)
    AGENT_RUNTIME_BATCH_SIZE: int = Field(default=50, ge=1, le=500)
    AGENT_RUNTIME_USER_INTERVAL_SECONDS: int = Field(default=21600, ge=300, le=86400)
    AGENT_RUNTIME_RETRY_INTERVAL_SECONDS: int = Field(default=900, ge=60, le=21600)
    AGENT_RUNTIME_USER_TIMEOUT_SECONDS: float = Field(default=60.0, ge=1.0, le=600.0)
    AGENT_KERNEL_LEASE_SECONDS: int = Field(default=120, ge=60, le=600)
    AGENT_KERNEL_MAX_MODEL_CALLS: int = Field(default=7, ge=1, le=9)
    AGENT_KERNEL_MAX_ESTIMATED_TOKENS: int = Field(default=32000, ge=512, le=1000000)
    AGENT_KERNEL_DAILY_MODEL_CALLS_PER_USER: int = Field(default=200, ge=1, le=10000)
    AGENT_KERNEL_DAILY_ESTIMATED_TOKENS_PER_USER: int = Field(
        default=1_500_000,
        ge=512,
        le=100_000_000,
    )
    AGENT_KERNEL_LOCAL_DAILY_MODEL_CALLS_PER_USER: int = Field(default=2000, ge=1, le=50000)
    AGENT_KERNEL_LOCAL_DAILY_ESTIMATED_TOKENS_PER_USER: int = Field(
        default=20_000_000,
        ge=4096,
        le=500_000_000,
    )
    SILENT_DISTILLATION_TIMEOUT_SECONDS: float = Field(default=120.0, ge=15.0, le=900.0)
    SILENT_LOCAL_DISTILLATION_TIMEOUT_SECONDS: float = Field(default=420.0, ge=30.0, le=1800.0)
    SILENT_HANDOFF_TIMEOUT_SECONDS: float = Field(default=30.0, ge=5.0, le=300.0)
    SILENT_LOCAL_HANDOFF_TIMEOUT_SECONDS: float = Field(default=90.0, ge=15.0, le=600.0)
    SILENT_DISTILLATION_REASONING_MAX_TOKENS: int = Field(default=16384, ge=1800, le=65536)
    SILENT_AI_REASONING_EFFORT: str = Field(default="")  # "" (auto) | "none" | "low" | "medium"
    # Obsidian vault 同步根目录白名单；生产环境必须配置后才允许 vault 同步（决策 D6）
    OBSIDIAN_VAULT_ROOT: str = ""
    CHAT_QUESTION_SETS_ENABLED: bool = True
    OBSIDIAN_SCHEDULE_ENABLED: bool = False
    OBSIDIAN_SCHEDULE_ROOT: str = ""

    # CORS
    CORS_ORIGINS: List[str] = ["http://localhost:5173", "http://localhost:3000"]

    # Auth
    SECRET_KEY: str = "change-me-in-production"
    AI_KEY_ENCRYPTION_SECRET: str = ""
    ACCESS_TOKEN_EXPIRE_HOURS: int = Field(default=168, ge=1, le=168)
    REGISTRATION_MODE: Literal["open", "invite", "closed"] = "open"
    ADMIN_RESET_LINK_HOURS: int = Field(default=24, ge=1, le=168)
    ADMIN_SETUP_LINK_DAYS: int = Field(default=7, ge=1, le=30)
    SMTP_HOST: str = ""
    SMTP_PORT: int = Field(default=587, ge=1, le=65535)
    SMTP_USERNAME: str = ""
    SMTP_PASSWORD: str = ""
    SMTP_FROM: str = ""
    SMTP_SECURITY: Literal["starttls", "ssl", "none"] = "starttls"
    SMTP_TIMEOUT_SECONDS: float = Field(default=15, gt=0, le=60)
    EMAIL_RESET_TOKEN_MINUTES: int = Field(default=30, ge=5, le=240)
    EMAIL_VERIFY_TOKEN_HOURS: int = Field(default=48, ge=1, le=168)
    ACCOUNT_EXPORT_RETENTION_HOURS: int = Field(default=24, ge=1, le=168)
    ACCOUNT_EXPORT_MAX_BYTES: int = Field(default=524288000, ge=1048576, le=2147483648)
    ACCOUNT_EXPORT_MAX_SECONDS: int = Field(default=300, ge=30, le=1800)
    AUTH_COOKIE_NAME: str = "mnemox_access_token"
    AUTH_PASSWORD_MIN_LENGTH: int = Field(default=12, ge=8, le=128)
    AUTH_ACCOUNT_MAX_FAILURES: int = Field(default=5, ge=3, le=20)
    AUTH_ACCOUNT_WINDOW_SECONDS: int = Field(default=900, ge=60, le=86_400)
    MAX_IMAGE_PIXELS: int = Field(default=40_000_000, ge=1_000_000, le=250_000_000)
    MAX_OBSIDIAN_ATTACHMENTS: int = Field(default=20, ge=1, le=200)
    MATERIAL_EXTRACT_MAX_CHARS: int = Field(default=2_000_000, ge=10_000, le=20_000_000)
    MATERIAL_EXTRACT_TIMEOUT_SECONDS: float = Field(default=20.0, ge=2.0, le=300.0)
    MATERIAL_ARCHIVE_MAX_UNCOMPRESSED_MB: int = Field(default=50, ge=5, le=500)
    PDF_LAZY_PAGE_THRESHOLD: int = Field(default=40, ge=5, le=2000)
    PDF_LAZY_SIZE_MB: int = Field(default=5, ge=1, le=200)
    CHAPTER_PREP_WORKER_ENABLED: bool = True
    CHAPTER_PREP_POLL_SECONDS: float = Field(default=2.0, ge=0.1, le=60.0)
    CHAPTER_PREP_IDLE_SECONDS: float = Field(default=5.0, ge=0.1, le=60.0)
    CHAPTER_SUBSPLIT_CHARS: int = Field(default=25_000, ge=4_000, le=200_000)

    # App Update
    APP_VERSION: str = "2.5.2"
    SOURCE_CODE_URL: str = "https://github.com/wlohf/Maieutor"
    AI_SETUP_GUIDE_URL: str = ""
    AI_SETUP_GUIDE_NAME: str = ""
    AI_SETUP_GUIDE_BASE_URL: str = ""
    COMMUNITY_GROUP_TEXT: str = ""
    MCP_PUBLIC_URL: str = ""
    APP_UPDATE_MANIFEST_URL: str = _DEFAULT_UPDATE_MANIFEST_URL

    # Local packaged app
    SERVE_FRONTEND: bool = False
    FRONTEND_DIST_DIR: str = ""

    @model_validator(mode="after")
    def apply_opencode_defaults(self):
        if not self.OPENAI_API_KEY and self.OPENCODE_API_KEY_GGBOOM:
            self.OPENAI_API_KEY = self.OPENCODE_API_KEY_GGBOOM

        if (
            (not self.OPENAI_BASE_URL or self.OPENAI_BASE_URL == "https://api.openai.com/v1")
            and self.OPENCODE_BASE_URL_GGBOOM
        ):
            self.OPENAI_BASE_URL = self.OPENCODE_BASE_URL_GGBOOM

        if (
            (not self.OPENAI_MODEL or self.OPENAI_MODEL == "gpt-6.2-sol")
            and self.OPENCODE_MODEL_GGBOOM
        ):
            self.OPENAI_MODEL = self.OPENCODE_MODEL_GGBOOM

        if not self.APP_UPDATE_MANIFEST_URL.strip():
            self.APP_UPDATE_MANIFEST_URL = _DEFAULT_UPDATE_MANIFEST_URL

        if self.OUTBOX_WORKER_ENABLED:
            heartbeat_headroom = max(
                5.0,
                self.OUTBOX_WORKER_HEARTBEAT_INTERVAL_SECONDS * 0.25,
            )
            minimum_heartbeat_ttl = (
                self.OUTBOX_WORKER_HEARTBEAT_INTERVAL_SECONDS + heartbeat_headroom
            )
            if self.OUTBOX_WORKER_HEARTBEAT_TTL_SECONDS < minimum_heartbeat_ttl:
                raise ValueError(
                    "OUTBOX_WORKER_HEARTBEAT_TTL_SECONDS must be at least "
                    "the heartbeat interval plus scheduling headroom "
                    f"({minimum_heartbeat_ttl:g}s)"
                )

        return self


# 全局配置实例
settings = Settings()

# 启动时校验 SECRET_KEY：开发环境警告，生产环境拒绝启动。
_INSECURE_SECRET_KEYS = {"change-me-in-production", "replace_with_random_secret_at_least_32_chars"}
_secret_key = settings.SECRET_KEY.strip()
_is_production = settings.ENVIRONMENT.lower() in {"prod", "production"} or bool(os.environ.get("DB_PASSWORD"))
if _is_production and os.getenv('DB_PASSWORD', '').strip() == 'replace_with_strong_database_password':
    raise RuntimeError('DB_PASSWORD must be changed from the example value before starting.')
if _secret_key in _INSECURE_SECRET_KEYS or len(_secret_key) < 32:
    _secret_message = (
        "\n⚠️  CRITICAL: SECRET_KEY 未安全配置！"
        "\n   请在 .env 文件中设置一个至少 32 字符的随机密钥。"
        "\n   例如: SECRET_KEY=$(python -c 'import secrets; print(secrets.token_urlsafe(32))')\n"
    )
    if _is_production:
        raise RuntimeError(_secret_message)
    warnings.warn(_secret_message, stacklevel=1)
