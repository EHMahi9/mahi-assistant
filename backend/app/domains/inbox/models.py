from datetime import datetime
from enum import StrEnum

from sqlalchemy import Index, UniqueConstraint
from sqlmodel import Field, SQLModel

from backend.app.domains.schedule.models import utcnow


class Platform(StrEnum):
    """Supported external messaging and email platforms."""

    GMAIL_DIU = "gmail_diu"
    GMAIL_PERSONAL = "gmail_personal"
    TELEGRAM = "telegram"
    WHATSAPP = "whatsapp"
    LINKEDIN = "linkedin"
    DIU_NOTICE = "diu_notice"


class AccountStatus(StrEnum):
    """Sync health status for a connected account."""

    ACTIVE = "active"
    PAUSED = "paused"
    NEEDS_REAUTH = "needs_reauth"


class SourceType(StrEnum):
    """Normalized source type of an ingested event."""

    EMAIL = "email"
    CHAT_DM = "chat_dm"
    CHAT_GROUP = "chat_group"
    CHANNEL_POST = "channel_post"
    SOCIAL_NOTIF = "social_notif"


class EventCategory(StrEnum):
    """Triage classification categories."""

    ACADEMIC = "academic"
    JOB_OPPORTUNITY = "job_opportunity"
    URGENT_PERSONAL = "urgent_personal"
    SOCIAL = "social"
    LOW_PRIORITY = "low_priority"


class NotificationStatus(StrEnum):
    """Delivery state for urgent inbox event notifications."""

    NOT_REQUIRED = "not_required"
    PENDING = "pending"
    DELIVERED = "delivered"
    FAILED = "failed"


class ConnectedAccount(SQLModel, table=True):
    """External platform account connected to the unified inbox."""

    __tablename__ = "connected_accounts"
    __table_args__ = (
        UniqueConstraint(
            "platform",
            "external_account_id",
            name="uq_connected_accounts_platform_external",
        ),
    )

    id: int | None = Field(default=None, primary_key=True)
    platform: str = Field(max_length=30, index=True)
    account_label: str = Field(max_length=120)
    external_account_id: str = Field(max_length=200, index=True)
    status: str = Field(default=AccountStatus.ACTIVE.value, max_length=30)
    sync_cursor: str | None = Field(default=None, max_length=500)
    last_synced_at: datetime | None = Field(default=None)


class UnifiedEvent(SQLModel, table=True):
    """Normalized, triaged message or notification stored in UTC."""

    __tablename__ = "unified_events"
    __table_args__ = (
        UniqueConstraint("account_id", "external_id", name="uq_unified_events_account_external"),
        Index("ix_unified_events_received_urgency", "received_at", "urgency_score"),
    )

    id: int | None = Field(default=None, primary_key=True)
    account_id: int = Field(foreign_key="connected_accounts.id", index=True)
    external_id: str = Field(max_length=255)
    source_type: str = Field(max_length=30)
    sender_name: str = Field(max_length=200)
    sender_handle: str | None = Field(default=None, max_length=200)
    subject_or_chat: str | None = Field(default=None, max_length=500)
    body_preview: str = Field(max_length=2000)
    received_at: datetime = Field(default_factory=utcnow)
    urgency_score: int = Field(ge=1, le=100)
    category: str = Field(max_length=30, index=True)
    notified_user: bool = Field(default=False)
    notification_status: str = Field(
        default=NotificationStatus.NOT_REQUIRED.value,
        max_length=30,
        index=True,
    )
    notification_attempts: int = Field(default=0, ge=0)
    notification_error: str | None = Field(default=None, max_length=500)
    last_notification_attempt_at: datetime | None = Field(default=None)
    is_read: bool = Field(default=False, index=True)
    action_required: bool = Field(default=False)
