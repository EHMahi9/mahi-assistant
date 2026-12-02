from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator

from backend.app.domains.habits.models import (
    ActivityType,
    CheckInChannel,
    MealType,
    TriggerType,
)
from backend.app.domains.schedule.schemas import to_local_tz


class ParsedMealItem(BaseModel):
    """Structured meal extracted from a natural-language check-in reply."""

    meal_type: MealType
    items_summary: str = Field(min_length=1, max_length=500)
    eaten_at_local: datetime | None = None
    notes: str | None = Field(default=None, max_length=500)


class ParsedActivityItem(BaseModel):
    """Structured activity extracted from a natural-language check-in reply."""

    activity_type: ActivityType
    details: str = Field(min_length=1, max_length=500)
    started_at_local: datetime | None = None
    ended_at_local: datetime | None = None
    duration_minutes: int | None = Field(default=None, ge=0)


class ParsedCheckIn(BaseModel):
    """Strict structured output schema for natural-language check-in parsing."""

    meals: list[ParsedMealItem] = Field(default_factory=list)
    activities: list[ParsedActivityItem] = Field(default_factory=list)
    recommended_next_action: str = Field(min_length=1, max_length=500)


class CheckInCreate(BaseModel):
    """Payload to create a proactive check-in prompt."""

    trigger_type: TriggerType = TriggerType.SCHEDULED
    related_block_id: int | None = None
    prompt_text: str = Field(min_length=1, max_length=1000)
    channel: CheckInChannel = CheckInChannel.DESKTOP_UI


class CheckInRead(BaseModel):
    """Response model for a check-in prompt with Asia/Dhaka timestamps."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    trigger_type: str
    related_block_id: int | None
    prompt_text: str
    channel: str
    asked_at: datetime
    raw_response: str | None
    responded_at: datetime | None
    parsed_payload_json: str | None

    @field_validator("asked_at", "responded_at", mode="after")
    @classmethod
    def convert_to_local(cls, value: datetime | None) -> datetime | None:
        """Convert stored UTC timestamps to Asia/Dhaka at the API boundary."""
        if value is None:
            return None
        return to_local_tz(value)


class FoodLogRead(BaseModel):
    """Response model for a food log entry with Asia/Dhaka timestamps."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    checkin_id: int | None
    meal_type: str
    items_summary: str
    eaten_at: datetime
    notes: str | None

    @field_validator("eaten_at", mode="after")
    @classmethod
    def convert_to_local(cls, value: datetime) -> datetime:
        """Convert stored UTC timestamps to Asia/Dhaka at the API boundary."""
        return to_local_tz(value)


class ActivityLogRead(BaseModel):
    """Response model for an activity log entry with Asia/Dhaka timestamps."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    checkin_id: int | None
    schedule_block_id: int | None
    activity_type: str
    details: str
    started_at: datetime
    ended_at: datetime | None
    duration_minutes: int | None
    recommended_next_action: str | None

    @field_validator("started_at", "ended_at", mode="after")
    @classmethod
    def convert_to_local(cls, value: datetime | None) -> datetime | None:
        """Convert stored UTC timestamps to Asia/Dhaka at the API boundary."""
        if value is None:
            return None
        return to_local_tz(value)


class CheckInReplyRequest(BaseModel):
    """Payload containing the user's natural-language check-in reply."""

    raw_response: str = Field(min_length=1, max_length=2000)


class CheckInReplyResponse(BaseModel):
    """Response returned after parsing and persisting a check-in reply."""

    checkin: CheckInRead
    food_logs: list[FoodLogRead]
    activity_logs: list[ActivityLogRead]
    recommended_next_action: str


class HabitsTodaySummary(BaseModel):
    """Today's food logs, activity logs, and unanswered check-in prompts."""

    food_logs: list[FoodLogRead]
    activity_logs: list[ActivityLogRead]
    pending_checkins: list[CheckInRead]
