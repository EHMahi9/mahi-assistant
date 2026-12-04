from datetime import UTC, date, datetime
from enum import StrEnum
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from backend.app.core.config import get_settings


def to_local_tz(dt: datetime) -> datetime:
    """Convert a naive-UTC or aware datetime to the configured local timezone (Asia/Dhaka)."""
    settings = get_settings()
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(settings.tz)


class RoutineTemplateCreate(BaseModel):
    """Payload to create a recurring routine template."""

    title: str = Field(min_length=1, max_length=200)
    course_or_tag: str | None = Field(default=None, max_length=100)
    day_of_week: int = Field(ge=0, le=6)
    start_time: str = Field(pattern=r"^\d{2}:\d{2}$")
    end_time: str = Field(pattern=r"^\d{2}:\d{2}$")
    location: str | None = Field(default=None, max_length=200)
    category: str = Field(default="academic", max_length=50)
    flexible: bool = False
    priority: int = Field(default=3, ge=1, le=5)
    is_active: bool = True

    @model_validator(mode="after")
    def validate_times(self) -> "RoutineTemplateCreate":
        """Ensure HH:MM values are valid 24-hour times and end_time > start_time."""
        sh, sm = map(int, self.start_time.split(":"))
        eh, em = map(int, self.end_time.split(":"))
        if not (0 <= sh <= 23 and 0 <= sm <= 59 and 0 <= eh <= 23 and 0 <= em <= 59):
            raise ValueError("start_time and end_time must be valid HH:MM 24-hour times")
        if (eh, em) <= (sh, sm):
            raise ValueError("end_time must be after start_time")
        return self


class RoutineTemplateRead(BaseModel):
    """Response model for a routine template."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    title: str
    course_or_tag: str | None
    day_of_week: int
    start_time: str
    end_time: str
    location: str | None
    category: str
    flexible: bool
    priority: int
    is_active: bool


class ScheduleBlockRead(BaseModel):
    """Response model for a schedule block with timestamps converted to Asia/Dhaka."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    routine_template_id: int | None
    title: str
    category: str
    scheduled_start: datetime
    scheduled_end: datetime
    status: str
    priority: int
    flexible: bool
    completion_note: str | None
    verified_at: datetime | None

    @field_validator("scheduled_start", "scheduled_end", "verified_at", mode="after")
    @classmethod
    def convert_to_local(cls, value: datetime | None) -> datetime | None:
        """Convert stored UTC timestamps to Asia/Dhaka at the API boundary."""
        if value is None:
            return None
        return to_local_tz(value)


class ScheduleAdjustmentRead(BaseModel):
    """Response model for a schedule adjustment audit entry."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    schedule_block_id: int
    old_start: datetime
    old_end: datetime
    new_start: datetime
    new_end: datetime
    reason: str | None
    created_at: datetime

    @field_validator("old_start", "old_end", "new_start", "new_end", "created_at", mode="after")
    @classmethod
    def convert_to_local(cls, value: datetime) -> datetime:
        """Convert stored UTC timestamps to Asia/Dhaka at the API boundary."""
        return to_local_tz(value)


class MaterializeRequest(BaseModel):
    """Optional request body for materializing a specific local date."""

    target_date: date | None = None


class BlockStatusUpdate(BaseModel):
    """Optional note when completing, missing, or skipping a block."""

    completion_note: str | None = Field(default=None, max_length=500)


class BlockShiftRequest(BaseModel):
    """Request payload to shift a schedule block by offset_minutes or to new_start."""

    offset_minutes: Annotated[int | None, Field(ge=-720, le=720)] = None
    new_start: datetime | None = None
    reason: str | None = Field(default=None, max_length=300)

    @model_validator(mode="after")
    def validate_shift_target(self) -> "BlockShiftRequest":
        """Require exactly one of offset_minutes or new_start."""
        has_offset = self.offset_minutes is not None
        has_new_start = self.new_start is not None
        if has_offset == has_new_start:
            raise ValueError("Provide exactly one of 'offset_minutes' or 'new_start'")
        return self


class BlockShiftResponse(BaseModel):
    """Response returned after shifting a block and cascading any flexible overlaps."""

    shifted_block: ScheduleBlockRead
    adjustments: list[ScheduleAdjustmentRead]


class ShiftUndoRequest(BaseModel):
    """Request payload to undo one or more schedule adjustments from a shift batch."""

    adjustment_ids: list[int] = Field(min_length=1, max_length=100)


class ShiftUndoResponse(BaseModel):
    """Response returned after safely undoing a shift batch."""

    restored_blocks: list[ScheduleBlockRead]
    undo_adjustments: list[ScheduleAdjustmentRead]


class DiuRoutineSyncSummary(BaseModel):
    """Summary returned after syncing DIU routine slots into RoutineTemplate."""

    added: int = 0
    updated: int = 0
    deactivated: int = 0
    unchanged: int = 0
    notified: bool = False
    skipped_empty_fetch: bool = False


class PostMortemScheduleStats(BaseModel):
    """Schedule adherence and drift stats over the post-mortem window."""

    planned_blocks: int
    completed_blocks: int
    missed_blocks: int
    rescheduled_blocks: int
    pending_or_skipped_blocks: int
    completion_rate_pct: float
    total_adjustments: int
    total_shift_minutes: int
    most_shifted_hour_window: str | None = None


class PostMortemHabitsStats(BaseModel):
    """Food, activity, and check-in stats over the post-mortem window."""

    food_logs_count: int
    meals_by_type: dict[str, int]
    activity_logs_count: int
    total_activity_minutes: int
    activity_minutes_by_type: dict[str, int]
    checkins_sent: int
    checkins_responded: int
    checkin_response_rate_pct: float
    heaviest_activity_day: str | None = None


class PostMortemSkillsStats(BaseModel):
    """Skill progression and Git proof-of-work stats over the post-mortem window."""

    progress_logs_count: int
    total_progress_delta: int
    git_proof_commits: int
    active_skills_count: int
    top_progressed_skills: list[str]


class WeeklyPostMortemRead(BaseModel):
    """Cross-domain weekly engineering post-mortem report in Asia/Dhaka."""

    lookback_days: int
    window_start_local: date
    window_end_local: date
    schedule: PostMortemScheduleStats
    habits: PostMortemHabitsStats
    skills: PostMortemSkillsStats
    recommendations: list[str]


class WindowGuardMode(StrEnum):
    """Operational focus/drift classification for the active desktop window."""

    FLOW = "flow"
    DRIFTING = "drifting"
    IDLE = "idle"
    NORMAL = "normal"


class WindowSnapshot(BaseModel):
    """Privacy-safe metadata snapshot of the active desktop window (no screenshots/keystrokes)."""

    app_name: str = Field(default="", max_length=200)
    window_title: str = Field(default="", max_length=500)
    idle_seconds: int = Field(default=0, ge=0)
    observed_at: datetime | None = None
    sustained_minutes: int | None = Field(default=None, ge=0)


class WindowGuardStatus(BaseModel):
    """Evaluated Flow-State & Drift Guardian status in Asia/Dhaka."""

    mode: WindowGuardMode
    observer_available: bool
    suppress_low_urgency_alerts: bool
    effective_urgency_floor: int
    drift_detected: bool
    off_task_minutes: int = 0
    proposed_shift_minutes: int | None = None
    active_block_id: int | None = None
    active_block_title: str | None = None
    active_block_flexible: bool | None = None
    app_name: str = ""
    window_title: str = ""
    idle_seconds: int = 0
    message: str
    suggested_action: str | None = None
    checked_at: datetime

    @field_validator("checked_at", mode="after")
    @classmethod
    def convert_checked_at_to_local(cls, value: datetime) -> datetime:
        """Convert checked_at timestamp to Asia/Dhaka at the API boundary."""
        return to_local_tz(value)
