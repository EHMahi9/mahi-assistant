from datetime import UTC, datetime
from enum import StrEnum

from sqlalchemy import Index, Text
from sqlmodel import Column, Field, SQLModel


def utcnow() -> datetime:
    """Return current UTC timestamp."""
    return datetime.now(UTC)


class JobSourcePlatform(StrEnum):
    """Origin platform of a discovered job listing."""

    LINKEDIN = "linkedin"
    JOB_BOARD = "job_board"
    EMAIL = "email"
    REFERRAL = "referral"


class JobPipelineStatus(StrEnum):
    """Lifecycle status of a job listing in the application pipeline."""

    NEW = "new"
    NOTIFIED = "notified"
    APPROVED = "approved"
    PACKET_READY = "packet_ready"
    APPLIED = "applied"
    INTERVIEW = "interview"
    REJECTED = "rejected"
    IGNORED = "ignored"


class UserProfile(SQLModel, table=True):
    """Single verified source of truth for user facts and voice style."""

    __tablename__ = "user_profiles"

    id: int | None = Field(default=None, primary_key=True)
    full_name: str = Field(max_length=120)
    headline: str = Field(max_length=250)
    education_json: str = Field(default="[]", sa_column=Column(Text, nullable=False))
    projects_json: str = Field(default="[]", sa_column=Column(Text, nullable=False))
    skills_summary_json: str = Field(default="[]", sa_column=Column(Text, nullable=False))
    links_json: str = Field(default="{}", sa_column=Column(Text, nullable=False))
    voice_style_guide: str = Field(default="", sa_column=Column(Text, nullable=False))
    updated_at: datetime = Field(default_factory=utcnow)


class JobListing(SQLModel, table=True):
    """Discovered job listing scored against tracked skills."""

    __tablename__ = "job_listings"
    __table_args__ = (
        Index("ix_job_listings_score_status", "match_score", "pipeline_status"),
    )

    id: int | None = Field(default=None, primary_key=True)
    source_event_id: int | None = Field(default=None, foreign_key="unified_events.id")
    source_platform: str = Field(max_length=30)
    title: str = Field(max_length=200)
    company: str = Field(max_length=150)
    location_or_mode: str = Field(max_length=150)
    is_remote: bool = Field(default=False, index=True)
    url: str = Field(max_length=500)
    description_text: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    required_skills_json: str = Field(default="[]", sa_column=Column(Text, nullable=False))
    match_score: int = Field(default=0, ge=0, le=100)
    missing_skills_json: str = Field(default="[]", sa_column=Column(Text, nullable=False))
    pipeline_status: str = Field(default=JobPipelineStatus.NEW.value, max_length=30)
    discovered_at: datetime = Field(default_factory=utcnow)
    dispatched_at: datetime | None = Field(default=None)
    dispatch_message_id: str | None = Field(default=None, max_length=200)


class ApplicationPacket(SQLModel, table=True):
    """Approval-gated, anti-hallucination tailored application materials for a job."""

    __tablename__ = "application_packets"

    id: int | None = Field(default=None, primary_key=True)
    job_listing_id: int = Field(foreign_key="job_listings.id", unique=True, index=True)
    tailored_resume_md: str = Field(sa_column=Column(Text, nullable=False))
    cover_letter_text: str = Field(sa_column=Column(Text, nullable=False))
    screening_answers_json: str = Field(default="{}", sa_column=Column(Text, nullable=False))
    missing_info_flags_json: str = Field(default="[]", sa_column=Column(Text, nullable=False))
    created_at: datetime = Field(default_factory=utcnow)


class JobActionApproval(SQLModel, table=True):
    """Single-use server-issued approval bound to a specific job, packet, and action."""

    __tablename__ = "job_action_approvals"
    __table_args__ = (
        Index("ix_job_action_approvals_job_action", "job_listing_id", "action"),
    )

    id: int | None = Field(default=None, primary_key=True)
    job_listing_id: int = Field(foreign_key="job_listings.id", index=True)
    application_packet_id: int = Field(foreign_key="application_packets.id", index=True)
    action: str = Field(default="apply", max_length=50)
    token_hash: str = Field(max_length=128, unique=True, index=True)
    context_hash: str | None = Field(default=None, max_length=128)
    bound_recipient_email: str | None = Field(default=None, max_length=320)
    bound_subject: str | None = Field(default=None, max_length=300)
    issued_at: datetime = Field(default_factory=utcnow)
    expires_at: datetime
    used_at: datetime | None = Field(default=None)
    revoked: bool = Field(default=False)
