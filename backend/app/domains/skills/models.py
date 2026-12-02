from datetime import UTC, datetime
from enum import StrEnum

from sqlmodel import Field, SQLModel


def utcnow() -> datetime:
    """Return current UTC timestamp."""
    return datetime.now(UTC)


class SkillDomain(StrEnum):
    """Technical domain for a tracked skill."""

    BACKEND = "backend"
    FRONTEND = "frontend"
    CYBERSECURITY = "cybersecurity"
    SYSTEMS = "systems"
    CS_CORE = "cs_core"


class SkillStatus(StrEnum):
    """Progression status of a skill node."""

    NOT_STARTED = "not_started"
    LEARNING = "learning"
    PRACTICING = "practicing"
    COMPLETED = "completed"


class SkillNode(SQLModel, table=True):
    """Tracked technical skill with proficiency and target priority."""

    __tablename__ = "skill_nodes"

    id: int | None = Field(default=None, primary_key=True)
    name: str = Field(max_length=120, unique=True, index=True)
    domain: str = Field(max_length=30, index=True)
    proficiency_level: int = Field(default=0, ge=0, le=100)
    status: str = Field(default=SkillStatus.NOT_STARTED.value, max_length=20)
    target_priority: int = Field(default=3, ge=1, le=5)
    last_practiced_at: datetime | None = Field(default=None)


class SkillProgressLog(SQLModel, table=True):
    """Append-only progress log for a skill node."""

    __tablename__ = "skill_progress_logs"

    id: int | None = Field(default=None, primary_key=True)
    skill_node_id: int = Field(foreign_key="skill_nodes.id", index=True)
    activity_log_id: int | None = Field(default=None, foreign_key="activity_logs.id")
    summary: str = Field(max_length=500)
    progress_delta: int
    logged_at: datetime = Field(default_factory=utcnow)
