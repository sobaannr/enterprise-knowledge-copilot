from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

DEMO_TOKENS = {"demo-admin-change-me", "demo-reader-change-me"}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="COPILOT_", env_file=".env", extra="ignore", populate_by_name=True
    )
    environment: Literal["development", "production"] = "development"
    database_url: str = "sqlite:///./copilot.db"
    seed_demo: bool = True
    # Shared role tokens are a development convenience. Individual users are managed with `copilot user`.
    admin_token: str = Field(default="demo-admin-change-me", min_length=16)
    reader_token: str = Field(default="demo-reader-change-me", min_length=16)
    shared_tokens: bool = True
    tenant: str = "acme"
    retrieval_backend: Literal["local", "gemini"] = "gemini"
    proposal_ttl_minutes: int = Field(default=60, ge=1, le=1440)
    run_timeout_seconds: int = Field(default=180, ge=10, le=1800)
    generation_backend: Literal["extractive", "gemini"] = "gemini"
    gemini_api_key: SecretStr = Field(default=SecretStr(""), validation_alias="GEMINI_API_KEY")
    gemini_generation_model: str = Field(
        default="gemini-3.8-flash", validation_alias="GEMINI_GENERATION_MODEL", pattern=r"^[a-zA-Z0-9._-]+$"
    )
    # Comma-separated generation models tried in order when the primary is unavailable (404/5xx).
    gemini_fallback_models: str = Field(
        default="gemini-3.5-flash", validation_alias="GEMINI_FALLBACK_MODELS", pattern=r"^[a-zA-Z0-9._,\s-]*$"
    )
    gemini_embedding_model: str = Field(
        default="gemini-embedding-001",
        validation_alias="GEMINI_EMBEDDING_MODEL",
        pattern=r"^[a-zA-Z0-9._-]+$",
    )
    gemini_dimensions: int = Field(default=768, ge=128, le=3072)
    gemini_rewrite: bool = True
    gemini_rerank: bool = True
    input_usd_per_million: float | None = Field(default=None, ge=0)
    output_usd_per_million: float | None = Field(default=None, ge=0)
    embedding_usd_per_million: float | None = Field(default=None, ge=0)

    def fallback_models(self):
        return [m.strip() for m in self.gemini_fallback_models.split(",") if m.strip()]

    @model_validator(mode="after")
    def production_safety(self):
        if self.admin_token == self.reader_token:
            raise ValueError("Operator and analyst tokens must differ")
        if self.environment == "production":
            if self.shared_tokens and {self.admin_token, self.reader_token} & DEMO_TOKENS:
                raise ValueError(
                    "Production refuses the demo tokens. Set COPILOT_ADMIN_TOKEN and COPILOT_READER_TOKEN, "
                    "or set COPILOT_SHARED_TOKENS=false and use individual users."
                )
            if self.seed_demo:
                raise ValueError("Production refuses fictional seed data. Set COPILOT_SEED_DEMO=false.")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
