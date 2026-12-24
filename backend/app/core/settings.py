import os
from functools import lru_cache
from pathlib import Path
from tempfile import gettempdir
from typing import Literal

from pydantic import AliasChoices, Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import make_url

APP_ROOT = Path(os.environ.get("APP_ROOT", Path(__file__).resolve().parents[3])).resolve()


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=APP_ROOT / ".env", extra="ignore")
    app_profile: str = "local"
    database_url: str = "postgresql+psycopg://localhost/ppt_agent"
    redis_url: str = "redis://localhost:6379/0"
    data_root: Path = APP_ROOT / "var"
    frontend_dist: Path = APP_ROOT / "frontend" / "dist"
    library_root: Path = APP_ROOT / "library"
    textbook_model_dir: Path = APP_ROOT / "models" / "Qwen3-VL-Embedding-2B"
    textbook_embedding_device: str = Field(default="auto", pattern=r"^(auto|cpu|cuda(?::[0-9]+)?)$")
    textbook_embedding_profile: str = Field(default="", pattern=r"^([a-f0-9]{64})?$")
    textbook_image_min_score: float = Field(default=0.5, ge=-1, le=1)
    asset_mcp_url: str = Field(default="", max_length=500)
    asset_mcp_timeout_seconds: int = Field(default=60, ge=5, le=120)
    asset_mcp_trust_env: bool = False
    asset_poll_seconds: int = Field(default=10, ge=10, le=300)
    asset_task_lease_seconds: int = Field(default=240, ge=180, le=600)
    asset_read_retries: int = Field(default=12, ge=1, le=100)
    asset_music_instrumental_lyrics: str = ""
    textbook_worker_health_file: Path = Path(gettempdir()) / "ppt-agent-textbook-worker-ready.json"
    llm_provider: str = "openai_compatible"
    llm_api_key: SecretStr = SecretStr("")
    llm_base_url: str = ""
    llm_model: str = ""
    llm_timeout_seconds: int = Field(default=520, ge=5, le=520)
    llm_max_tokens: int = Field(default=32768, ge=1)
    llm_schema_retries: int = Field(default=3, ge=0, le=5)
    llm_json_mode: bool = False
    llm_strict_schema: bool = False
    llm_filling_reasoning_effort: Literal["", "low", "medium", "high"] = ""
    outline_page_concurrency: int = Field(default=2, ge=1, le=4)
    llm_diagnostic_max_output_bytes: int = Field(default=262144, ge=4096, le=2097152)
    llm_diagnostic_max_issues: int = Field(default=200, ge=1, le=2000)
    generation_lease_seconds: int = Field(default=1500, ge=600, le=3600)
    max_active_generations: int = Field(default=2, ge=1, le=10)
    material_max_bytes: int = Field(default=10 * 1024 * 1024, ge=1024, le=20 * 1024 * 1024)
    material_parse_timeout_seconds: int = Field(default=45, ge=5, le=90)
    native_render_timeout_seconds: int = Field(default=120, ge=10, le=600)
    native_soffice: str = "soffice"
    native_pdftoppm: str = "pdftoppm"
    native_ffmpeg: str = "ffmpeg"
    native_ffprobe: str = "ffprobe"
    native_media_timeout_seconds: int = Field(default=60, ge=5, le=300)
    allowed_origins: list[str] = [
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://127.0.0.1:8000",
        "http://localhost:8000",
    ]
    allowed_hosts: list[str] = ["localhost", "127.0.0.1", "testserver"]
    max_decks: int = Field(
        default=100,
        ge=1,
        le=10000,
        validation_alias=AliasChoices("max_decks", "max_decks_per_user"),
    )

    @model_validator(mode="after")
    def validate_deployment(self):
        if self.asset_mcp_url:
            from urllib.parse import urlsplit
            endpoint = urlsplit(self.asset_mcp_url)
            if endpoint.scheme not in {"http", "https"} or not endpoint.hostname or endpoint.username or endpoint.password or endpoint.fragment or endpoint.query:
                raise ValueError("ASSET_MCP_URL must be an HTTP(S) MCP endpoint without credentials, query or fragment")
            self.asset_mcp_url = self.asset_mcp_url.rstrip("/")
        for name in ("library_root", "textbook_model_dir", "textbook_worker_health_file"):
            value = getattr(self, name)
            setattr(self, name, (value if value.is_absolute() else APP_ROOT / value).resolve())
        if self.database_url.startswith("sqlite"):
            url = make_url(self.database_url)
            if url.database and url.database != ":memory:" and not Path(url.database).is_absolute():
                self.database_url = str(url.set(database=str((APP_ROOT / url.database).resolve())))
        self.data_root = (
            self.data_root.resolve()
            if self.data_root.is_absolute()
            else (APP_ROOT / self.data_root).resolve()
        )
        self.frontend_dist = (
            self.frontend_dist.resolve()
            if self.frontend_dist.is_absolute()
            else (APP_ROOT / self.frontend_dist).resolve()
        )
        if self.app_profile not in {"local", "test", "production"}:
            raise ValueError("APP_PROFILE must be local, test or production")
        if self.app_profile == "production":
            if not self.database_url.startswith("postgresql"):
                raise ValueError("Production requires PostgreSQL")
            if not self.allowed_origins or any(
                not x.startswith("https://") for x in self.allowed_origins
            ):
                raise ValueError("Production requires explicit HTTPS ALLOWED_ORIGINS")
            if "*" in self.allowed_hosts or "testserver" in self.allowed_hosts:
                raise ValueError("Production requires explicit ALLOWED_HOSTS")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
