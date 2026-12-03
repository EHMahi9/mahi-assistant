from datetime import UTC, date, datetime
from enum import StrEnum

from sqlalchemy import Index, UniqueConstraint
from sqlmodel import Field, SQLModel


def utcnow() -> datetime:
    """Return current timezone-aware UTC time."""
    return datetime.now(UTC)


class BlockStatus(StrEnum):
    """Lifecycle states for a materialized schedule block."""

    PENDING = "pending"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    MISSED = "missed"
    RESCHEDULED = "rescheduled"
    SKIPPED = "skipped"


class RoutineTemplate(SQLModel, table=True):
    """Recurring weekly routine template (e.g., DIU classes, labs, study blocks, meals)."""

    __tablename__ = "routine_templates"

    id: int | None = Field(default=None, primary_key=True)
    title: str = Field(max_length=200)
    course_or_tag: str | None = Field(default=None, max_length=100)
    day_of_week: int = Field(ge=0, le=6)  # 0=Monday .. 6=Sunday
    start_time: str = Field(max_length=5)  # HH:MM in local timezone (Asia/Dhaka)
    end_time: str = Field(max_length=5)  # HH:MM in local timezone (Asia/Dhaka)
    location: str | None = Field(default=None, max_length=200)
    category: str = Field(default="academic", max_length=50)
    flexible: bool = Field(default=False)
    priority: int = Field(default=3, ge=1, le=5)
    is_active: bool = Field(default=True)


class ScheduleBlock(SQLModel, table=True):
    """Concrete scheduled block for a specific date, stored in UTC."""

    __tablename__ = "schedule_blocks"
    __table_args__ = (
        Index("ix_schedule_blocks_start_status", "scheduled_start", "status"),
        UniqueConstraint(
            "routine_template_id",
            "occurrence_date",
            name="uq_schedule_blocks_template_occurrence_date",
        ),
    )

    id: int | None = Field(default=None, primary_key=True)
    routine_template_id: int | None = Field(
        default=None,
        foreign_key="routine_templates.id",
    )
    occurrence_date: date | None = Field(default=None, index=True)
    title: str = Field(max_length=200)
    category: str = Field(default="academic", max_length=50)
    scheduled_start: datetime
    scheduled_end: datetime
    status: str = Field(default=BlockStatus.PENDING.value, max_length=30)
    priority: int = Field(default=3, ge=1, le=5)
    flexible: bool = Field(default=False)
    completion_note: str | None = Field(default=None, max_length=500)
    verified_at: datetime | None = Field(default=None)


class ScheduleAdjustment(SQLModel, table=True):
    """Audit log of dynamic plan shifts applied to schedule blocks."""

    __tablename__ = "schedule_adjustments"

    id: int | None = Field(default=None, primary_key=True)
    schedule_block_id: int = Field(foreign_key="schedule_blocks.id")
    old_start: datetime
    old_end: datetime
    new_start: datetime
    new_end: datetime
    reason: str | None = Field(default=None, max_length=300)
    created_at: datetime = Field(default_factory=utcnow)
