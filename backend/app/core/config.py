from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo

from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parents[3]


def _resolve_sqlite_url(url: str) -> str:
    """Resolve relative sqlite:///./path URLs against REPO_ROOT for CWD-independent consistency."""
    prefix = "sqlite:///./"
    if url.startswith(prefix):
        rel_path = url[len(prefix) :]
        abs_path = (REPO_ROOT / rel_path).resolve()
        return f"sqlite:///{abs_path.as_posix()}"
    return url


class Settings(BaseSettings):
    """Application settings loaded from environment variables or .env."""

    model_config = SettingsConfigDict(
        env_file=str(REPO_ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    DATABASE_URL: str = "sqlite:///./assistant.db"
    TIMEZONE: str = "Asia/Dhaka"
    SCHEDULER_ENABLED: bool = True
    TELEGRAM_BOT_TOKEN: str | None = None
    TELEGRAM_OWNER_CHAT_ID: int | None = None
    GEMINI_API_KEY: str | None = None
    GMAIL_CREDENTIALS_PATH: str | None = None
    GMAIL_DIU_TOKEN_PATH: str | None = None
    GMAIL_PERSONAL_TOKEN_PATH: str | None = None
    TELEGRAM_API_ID: int | None = None
    TELEGRAM_API_HASH: str | None = None
    TELEGRAM_SESSION_PATH: str | None = None
    TELEGRAM_WATCHED_CHATS: str | None = None
    URGENCY_NOTIFY_THRESHOLD: int = 75

    @property
    def resolved_database_url(self) -> str:
        """Return DATABASE_URL with relative SQLite paths anchored at REPO_ROOT."""
        return _resolve_sqlite_url(self.DATABASE_URL)

    @property
    def tz(self) -> ZoneInfo:
        """Return the configured ZoneInfo timezone object."""
        return ZoneInfo(self.TIMEZONE)


@lru_cache
def get_settings() -> Settings:
    """Return cached application settings."""
    return Settings()
