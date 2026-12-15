from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings loaded from environment variables or .env."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_env: str = "development"
    log_level: str = "INFO"

    whatsapp_verify_token: str = ""
    whatsapp_app_secret: str = ""
    whatsapp_access_token: str = ""
    whatsapp_phone_number_id: str = ""
    graph_api_version: str = "v21.0"

    llm_provider: str = "gemini"
    gemini_api_key: str = ""
    openai_api_key: str = ""
    llm_model: str = "gemini-2.5-flash"
    llm_temperature: float = 0.4
    llm_max_output_tokens: int = 1024
    llm_timeout_seconds: float = 15.0
    business_name: str = "The Eyes Clinic"

    database_url: str = (
        "postgresql+asyncpg://whatsapp_user:whatsapp_pass@localhost:5432/whatsapp_bot"
    )
    memory_max_messages: int = 20

    qdrant_url: str = "http://localhost:6333"
    qdrant_api_key: str = ""
    qdrant_collection_name: str = "business_knowledge"
    embedding_model: str = "gemini-embedding-001"
    embedding_dimensions: int = 768
    rag_top_k: int = 4
    rag_score_threshold: float = 0.62
    rag_chunk_size: int = 700
    rag_chunk_overlap: int = 120

    clinic_timezone: str = "Asia/Karachi"
    clinic_open_hour: int = 9
    clinic_close_hour: int = 20
    appointment_slot_minutes: int = 30
    agent_max_tool_iterations: int = 6

    dashboard_jwt_secret: str = "dev_change_me_dashboard_jwt_secret"
    dashboard_jwt_expire_minutes: int = 720
    dashboard_admin_email: str = "admin@theeyesclinic.pk"
    dashboard_admin_password: str = "EyesClinic2026!"
    dashboard_cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"

    log_json: bool = False
    sentry_dsn: str = ""
    sentry_traces_sample_rate: float = 0.1
    rate_limit_enabled: bool = True
    rate_limit_login: str = "10/minute"
    rate_limit_webhook: str = "120/minute"
    whatsapp_send_max_retries: int = 3
    domain: str = "localhost"


@lru_cache
def get_settings() -> Settings:
    """Return a cached Settings instance."""
    return Settings()
