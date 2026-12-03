import json
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from backend.app.domains.jobs.models import (
    ApplicationPacket,
    JobListing,
    JobPipelineStatus,
    JobSourcePlatform,
    UserProfile,
)


class UserProfileUpsert(BaseModel):
    """Payload to create or update the verified user profile."""

    full_name: str = Field(min_length=1, max_length=120)
    headline: str = Field(min_length=1, max_length=250)
    education: list[dict[str, Any]] = Field(default_factory=list)
    projects: list[dict[str, Any]] = Field(default_factory=list)
    skills_summary: list[str] = Field(default_factory=list)
    links: dict[str, str] = Field(default_factory=dict)
    voice_style_guide: str = Field(default="")


class UserProfileRead(BaseModel):
    """Serialized verified user profile."""

    id: int
    full_name: str
    headline: str
    education: list[dict[str, Any]]
    projects: list[dict[str, Any]]
    skills_summary: list[str]
    links: dict[str, str]
    voice_style_guide: str
    updated_at: datetime

    @classmethod
    def from_model(cls, profile: UserProfile) -> "UserProfileRead":
        """Build a UserProfileRead from a UserProfile ORM row."""
        return cls(
            id=profile.id,  # type: ignore[arg-type]
            full_name=profile.full_name,
            headline=profile.headline,
            education=json.loads(profile.education_json or "[]"),
            projects=json.loads(profile.projects_json or "[]"),
            skills_summary=json.loads(profile.skills_summary_json or "[]"),
            links=json.loads(profile.links_json or "{}"),
            voice_style_guide=profile.voice_style_guide,
            updated_at=profile.updated_at,
        )


class JobIngestRequest(BaseModel):
    """Payload to ingest and score a job listing."""

    source_event_id: int | None = None
    source_platform: JobSourcePlatform
    title: str = Field(min_length=1, max_length=200)
    company: str = Field(min_length=1, max_length=150)
    location_or_mode: str = Field(min_length=1, max_length=150)
    is_remote: bool = False
    url: str = Field(min_length=1, max_length=500)
    description_text: str | None = None
    required_skills: list[str] = Field(default_factory=list)


class JobListingRead(BaseModel):
    """Serialized job listing with parsed skill lists."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    source_event_id: int | None
    source_platform: JobSourcePlatform
    title: str
    company: str
    location_or_mode: str
    is_remote: bool
    url: str
    description_text: str | None
    required_skills: list[str]
    match_score: int
    missing_skills: list[str]
    pipeline_status: JobPipelineStatus
    discovered_at: datetime

    @classmethod
    def from_model(cls, job: JobListing) -> "JobListingRead":
        """Build a JobListingRead from a JobListing ORM row."""
        return cls(
            id=job.id,  # type: ignore[arg-type]
            source_event_id=job.source_event_id,
            source_platform=JobSourcePlatform(job.source_platform),
            title=job.title,
            company=job.company,
            location_or_mode=job.location_or_mode,
            is_remote=job.is_remote,
            url=job.url,
            description_text=job.description_text,
            required_skills=json.loads(job.required_skills_json or "[]"),
            match_score=job.match_score,
            missing_skills=json.loads(job.missing_skills_json or "[]"),
            pipeline_status=JobPipelineStatus(job.pipeline_status),
            discovered_at=job.discovered_at,
        )


class JobStatusUpdateRequest(BaseModel):
    """Payload to update a job listing's pipeline status."""

    status: JobPipelineStatus


class GeneratedPacketPayload(BaseModel):
    """Structured output returned by ApplicationPacketGenerator."""

    tailored_resume_md: str
    cover_letter_text: str
    screening_answers: dict[str, str] = Field(default_factory=dict)
    missing_info_flags: list[str] = Field(default_factory=list)


class ApplicationPacketRead(BaseModel):
    """Serialized application packet."""

    id: int
    job_listing_id: int
    tailored_resume_md: str
    cover_letter_text: str
    screening_answers: dict[str, str]
    missing_info_flags: list[str]
    created_at: datetime

    @classmethod
    def from_model(cls, packet: ApplicationPacket) -> "ApplicationPacketRead":
        """Build an ApplicationPacketRead from an ApplicationPacket ORM row."""
        return cls(
            id=packet.id,  # type: ignore[arg-type]
            job_listing_id=packet.job_listing_id,
            tailored_resume_md=packet.tailored_resume_md,
            cover_letter_text=packet.cover_letter_text,
            screening_answers=json.loads(packet.screening_answers_json or "{}"),
            missing_info_flags=json.loads(packet.missing_info_flags_json or "[]"),
            created_at=packet.created_at,
        )


class PdfExportResponse(BaseModel):
    """Metadata returned when an ApplicationPacket resume is exported to PDF."""

    job_id: int
    file_path: str
    filename: str
    size_bytes: int
    exported_at: datetime


class JobActionApprovalRequest(BaseModel):
    """Request to mint a server-side single-use approval token for a job action."""

    action: Literal["apply"] = "apply"
    recipient_email: str | None = Field(default=None, max_length=320)
    subject: str | None = Field(default=None, max_length=300)


class JobActionApprovalRead(BaseModel):
    """Server-issued single-use approval token bound to a specific job, packet, and action."""

    approval_id: int
    job_id: int
    application_packet_id: int
    action: str
    approval_token: str
    expires_at: datetime


class JobApplyRequest(BaseModel):
    """Optional parameters for assisted job application execution."""

    recipient_email: str | None = Field(default=None, max_length=320)
    subject: str | None = Field(default=None, max_length=300)
    approval_token: str | None = Field(default=None, max_length=256)
    explicit_approval: bool = False


class JobApplyResponse(BaseModel):
    """Outcome of the assisted job application runner."""

    job_id: int
    mode: Literal["web_form", "email"]
    status: Literal["paused_for_review", "draft_ready", "applied"]
    paused_for_review: bool
    submitted: bool
    pdf_path: str
    filled_fields: dict[str, str]
    attached_resume: bool
    recipient_email: str | None = None
    email_subject: str | None = None
    email_body_preview: str | None = None
    message: str
    pipeline_status: JobPipelineStatus
