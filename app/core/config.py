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
    llm_max_output_tokens: int = 500
    llm_timeout_seconds: float = 15.0
    business_name: str = "Our Business"

    database_url: str = (
        "postgresql+asyncpg://whatsapp_user:whatsapp_pass@localhost:5432/whatsapp_bot"
    )
    memory_max_messages: int = 20


@lru_cache
def get_settings() -> Settings:
    """Return a cached Settings instance."""
    return Settings()
