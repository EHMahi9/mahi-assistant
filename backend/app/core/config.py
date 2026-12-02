from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo

from pydantic import field_validator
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
    DIU_BATCH: str = "43"
    DIU_SECTION: str = "K"
    DIU_NOTICE_URL: str = "https://daffodilvarsity.edu.bd/department/swe/notice"
    DIU_ROUTINE_URL: str = "https://www.diuroutine.com/"
    WHATSAPP_WEBHOOK_SECRET: str | None = None
    OWNER_API_TOKEN: str | None = None
    CONNECTOR_API_TOKEN: str | None = None
    AUTH_ALLOW_LOOPBACK_BYPASS: bool = True
    OUTBOUND_MAX_REDIRECTS: int = 3
    DIU_MAX_PDF_BYTES: int = 10 * 1024 * 1024
    DIU_MAX_PDF_PAGES: int = 50
    DIU_MAX_PDF_TEXT_CHARS: int = 500_000
    DIU_PDF_PARSE_TIMEOUT_SECONDS: float = 10.0
    JOB_APPROVAL_TTL_MINUTES: int = 30
    APPLICATION_EXPORTS_DIR: str = "data/applications"
    PLAYWRIGHT_HEADLESS: bool = False
    ALLOW_GMAIL_AUTO_SEND: bool = False
    FIREWALL_STRICT_MODE: bool = True
    MCP_SERVER_NAME: str = "mahi-assistant"
    GIT_SCAN_ROOTS: str = ""
    GIT_SCAN_MAX_COMMITS: int = 100
    POSTMORTEM_LOOKBACK_DAYS: int = 7
    WINDOW_GUARD_ENABLED: bool = False
    WINDOW_GUARD_DRIFT_MINUTES: int = 15
    WINDOW_GUARD_FOCUS_URGENCY_FLOOR: int = 90

    @field_validator(
        "TELEGRAM_OWNER_CHAT_ID",
        "TELEGRAM_API_ID",
        "WHATSAPP_WEBHOOK_SECRET",
        "OWNER_API_TOKEN",
        "CONNECTOR_API_TOKEN",
        mode="before",
    )
    @classmethod
    def _empty_str_to_none(cls, value: object) -> object:
        """Treat blank env vars from .env (e.g. TELEGRAM_API_ID=) as None."""
        if isinstance(value, str) and value.strip() == "":
            return None
        return value

    @property
    def resolved_database_url(self) -> str:
        """Return DATABASE_URL with relative SQLite paths anchored at REPO_ROOT."""
        return _resolve_sqlite_url(self.DATABASE_URL)

    @property
    def tz(self) -> ZoneInfo:
        """Return the configured ZoneInfo timezone object."""
        return ZoneInfo(self.TIMEZONE)

    @property
    def resolved_application_exports_dir(self) -> Path:
        """Return APPLICATION_EXPORTS_DIR anchored at REPO_ROOT when relative."""
        path = Path(self.APPLICATION_EXPORTS_DIR)
        if not path.is_absolute():
            return (REPO_ROOT / path).resolve()
        return path

    @property
    def resolved_git_scan_roots(self) -> list[Path]:
        """Parse comma-separated GIT_SCAN_ROOTS into resolved local Paths."""
        if not self.GIT_SCAN_ROOTS.strip():
            return []
        roots: list[Path] = []
        for raw_entry in self.GIT_SCAN_ROOTS.split(","):
            cleaned = raw_entry.strip()
            if not cleaned:
                continue
            candidate = Path(cleaned).expanduser()
            if not candidate.is_absolute():
                candidate = (REPO_ROOT / candidate).resolve()
            else:
                candidate = candidate.resolve()
            roots.append(candidate)
        return roots


@lru_cache
def get_settings() -> Settings:
    """Return cached application settings."""
    return Settings()
