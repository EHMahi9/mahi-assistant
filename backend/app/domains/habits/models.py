from datetime import datetime
from enum import StrEnum

from sqlalchemy import Index
from sqlmodel import Field, SQLModel

from backend.app.domains.schedule.models import utcnow


class TriggerType(StrEnum):
    """Trigger sources for proactive check-in prompts."""

    SCHEDULED = "scheduled"
    POST_TASK = "post_task"
    OVERDUE_TASK = "overdue_task"
    MEAL_CHECK = "meal_check"


class CheckInChannel(StrEnum):
    """Delivery channels for check-in prompts."""

    DESKTOP_UI = "desktop_ui"
    TELEGRAM_BOT = "telegram_bot"


class MealType(StrEnum):
    """Supported meal/drink categories."""

    BREAKFAST = "breakfast"
    LUNCH = "lunch"
    DINNER = "dinner"
    SNACK = "snack"
    DRINK = "drink"


class ActivityType(StrEnum):
    """Supported activity categories."""

    STUDY = "study"
    CODING = "coding"
    GAMING = "gaming"
    CLASS = "class"
    REST = "rest"
    ERRAND = "errand"
    OTHER = "other"


class CheckInPrompt(SQLModel, table=True):
    """Proactive check-in prompt sent to the user and its captured reply."""

    __tablename__ = "checkin_prompts"

    id: int | None = Field(default=None, primary_key=True)
    trigger_type: str = Field(max_length=30)
    related_block_id: int | None = Field(
        default=None,
        foreign_key="schedule_blocks.id",
    )
    prompt_text: str = Field(max_length=1000)
    channel: str = Field(default=CheckInChannel.DESKTOP_UI.value, max_length=30)
    asked_at: datetime = Field(default_factory=utcnow)
    raw_response: str | None = Field(default=None, max_length=2000)
    responded_at: datetime | None = Field(default=None)
    parsed_payload_json: str | None = Field(default=None)


class FoodLog(SQLModel, table=True):
    """Logged meal or drink entry stored in UTC."""

    __tablename__ = "food_logs"

    id: int | None = Field(default=None, primary_key=True)
    checkin_id: int | None = Field(
        default=None,
        foreign_key="checkin_prompts.id",
    )
    meal_type: str = Field(max_length=30)
    items_summary: str = Field(max_length=500)
    eaten_at: datetime = Field(default_factory=utcnow, index=True)
    notes: str | None = Field(default=None, max_length=500)


class ActivityLog(SQLModel, table=True):
    """Logged user activity entry stored in UTC."""

    __tablename__ = "activity_logs"
    __table_args__ = (
        Index("ix_activity_logs_started_type", "started_at", "activity_type"),
    )

    id: int | None = Field(default=None, primary_key=True)
    checkin_id: int | None = Field(
        default=None,
        foreign_key="checkin_prompts.id",
    )
    schedule_block_id: int | None = Field(
        default=None,
        foreign_key="schedule_blocks.id",
    )
    activity_type: str = Field(max_length=30)
    details: str = Field(max_length=500)
    started_at: datetime = Field(default_factory=utcnow)
    ended_at: datetime | None = Field(default=None)
    duration_minutes: int | None = Field(default=None, ge=0)
    recommended_next_action: str | None = Field(default=None, max_length=500)
