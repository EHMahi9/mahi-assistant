from datetime import UTC, datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from backend.app.domains.inbox.models import EventCategory, Platform, SourceType
from backend.app.domains.schedule.schemas import to_local_tz


class TriageResult(BaseModel):
    """Structured priority triage classification result."""

    category: EventCategory
    urgency_score: int = Field(ge=1, le=100)
    action_required: bool = False
    reason: str | None = Field(default=None, max_length=300)


class ConnectedAccountRead(BaseModel):
    """Response schema for a connected inbox account with Asia/Dhaka timestamps."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    platform: str
    account_label: str
    external_account_id: str
    status: str
    sync_cursor: str | None = None
    last_synced_at: datetime | None

    @field_validator("last_synced_at", mode="after")
    @classmethod
    def convert_to_local(cls, value: datetime | None) -> datetime | None:
        """Convert stored UTC timestamp to Asia/Dhaka at the API boundary."""
        if value is None:
            return None
        return to_local_tz(value)


class UnifiedEventIngest(BaseModel):
    """Normalized payload for ingesting an event from connectors or webhooks."""

    account_id: int | None = None
    platform: Platform | None = None
    account_label: str | None = Field(default=None, max_length=120)
    external_account_id: str | None = Field(default=None, max_length=200)

    external_id: str = Field(min_length=1, max_length=255)
    source_type: SourceType
    sender_name: str = Field(min_length=1, max_length=200)
    sender_handle: str | None = Field(default=None, max_length=200)
    subject_or_chat: str | None = Field(default=None, max_length=500)
    body_preview: str = Field(default="", max_length=2000)
    received_at: datetime | None = None

    @model_validator(mode="after")
    def validate_account_ref(self) -> "UnifiedEventIngest":
        """Require either account_id or platform + external_account_id."""
        if self.account_id is None and (self.platform is None or not self.external_account_id):
            raise ValueError(
                "Either account_id or both platform and external_account_id must be provided"
            )
        return self


class UnifiedEventRead(BaseModel):
    """Response schema for a triaged inbox event with Asia/Dhaka timestamps."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    account_id: int
    external_id: str
    source_type: str
    sender_name: str
    sender_handle: str | None
    subject_or_chat: str | None
    body_preview: str
    received_at: datetime
    urgency_score: int
    category: str
    notified_user: bool
    notification_status: str = "not_required"
    notification_attempts: int = 0
    notification_error: str | None = None
    is_read: bool
    action_required: bool

    @field_validator("received_at", mode="after")
    @classmethod
    def convert_to_local(cls, value: datetime) -> datetime:
        """Convert stored UTC timestamp to Asia/Dhaka at the API boundary."""
        return to_local_tz(value)


class SyncSummary(BaseModel):
    """Response schema summarizing a manual or scheduled connector sync."""

    gmail_ingested: int = 0
    telegram_ingested: int = 0
    diu_notices_ingested: int = 0
    total_ingested: int = 0


class WhatsAppWebhookPayload(BaseModel):
    """Incoming read-only webhook payload from whatsapp-baileys-bridge."""

    messageId: str = Field(min_length=1, max_length=255)
    chatId: str = Field(min_length=1, max_length=200)
    chatName: str | None = Field(default=None, max_length=500)
    fromName: str = Field(default="Unknown", max_length=200)
    fromNumber: str | None = Field(default=None, max_length=200)
    isGroup: bool = False
    text: str | None = Field(default=None, max_length=4000)
    timestamp: int | float | datetime | None = None

    def received_at_utc(self) -> datetime | None:
        """Normalize Unix seconds/milliseconds or datetime timestamp into UTC."""
        if self.timestamp is None:
            return None
        if isinstance(self.timestamp, datetime):
            if self.timestamp.tzinfo is None:
                return self.timestamp.replace(tzinfo=UTC)
            return self.timestamp.astimezone(UTC)
        ts_seconds = float(self.timestamp)
        if abs(ts_seconds) > 1e12:
            ts_seconds /= 1000.0
        return datetime.fromtimestamp(ts_seconds, tz=UTC)


class WhatsAppWebhookResponse(BaseModel):
    """Response returned by POST /api/inbox/webhooks/whatsapp."""

    ignored: bool = False
    reason: str | None = None
    event: UnifiedEventRead | None = None
