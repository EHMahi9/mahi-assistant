import hashlib
import json
import secrets
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import update
from sqlmodel import Session, col, select

from backend.app.connectors.application_runner import (
    ApplicationRunResult,
    EmailDispatcher,
    PlaywrightRunner,
    run_assisted_application,
    validate_application_target,
)
from backend.app.connectors.telegram_bot import telegram_bot
from backend.app.core.config import get_settings
from backend.app.core.firewall import (
    ActionTier,
    FirewallPolicyError,
    TrustLevel,
    classify_content_trust,
    enforce_action_policy,
)
from backend.app.domains.inbox.models import UnifiedEvent
from backend.app.domains.jobs.generator import (
    ApplicationPacketGenerator,
    GeminiPacketGenerator,
)
from backend.app.domains.jobs.matcher import score_job_against_skills
from backend.app.domains.jobs.models import (
    ApplicationPacket,
    JobActionApproval,
    JobListing,
    JobPipelineStatus,
    UserProfile,
    utcnow,
)
from backend.app.domains.jobs.pdf_exporter import PdfExportResult, export_resume_markdown_to_pdf
from backend.app.domains.jobs.schemas import JobIngestRequest, UserProfileUpsert
from backend.app.domains.skills.models import SkillNode

JobNotifyFn = Callable[[int, str], Awaitable[None]]


def upsert_profile(session: Session, payload: UserProfileUpsert) -> UserProfile:
    """Create or update the single verified UserProfile."""
    profile = session.exec(select(UserProfile)).first()
    now = utcnow()
    if profile is None:
        profile = UserProfile(
            full_name=payload.full_name.strip(),
            headline=payload.headline.strip(),
            education_json=json.dumps(payload.education),
            projects_json=json.dumps(payload.projects),
            skills_summary_json=json.dumps(payload.skills_summary),
            links_json=json.dumps(payload.links),
            voice_style_guide=payload.voice_style_guide,
            updated_at=now,
        )
    else:
        profile.full_name = payload.full_name.strip()
        profile.headline = payload.headline.strip()
        profile.education_json = json.dumps(payload.education)
        profile.projects_json = json.dumps(payload.projects)
        profile.skills_summary_json = json.dumps(payload.skills_summary)
        profile.links_json = json.dumps(payload.links)
        profile.voice_style_guide = payload.voice_style_guide
        profile.updated_at = now

    session.add(profile)
    session.commit()
    session.refresh(profile)
    return profile


def get_profile(session: Session) -> UserProfile:
    """Return the verified UserProfile or raise LookupError if not yet configured."""
    profile = session.exec(select(UserProfile)).first()
    if profile is None:
        raise LookupError("UserProfile has not been configured yet.")
    return profile


def _format_remote_job_alert(job: JobListing, missing_skills: list[str]) -> str:
    missing_str = ", ".join(missing_skills) if missing_skills else "None"
    return (
        f"[REMOTE MATCH {job.match_score}/100] {job.title} @ {job.company}\n"
        f"Mode: {job.location_or_mode}\n"
        f"Missing skills: {missing_str}\n"
        f"Link: {job.url}"
    )


async def ingest_job_listing(
    session: Session,
    payload: JobIngestRequest,
    *,
    notify_fn: JobNotifyFn | None = None,
) -> JobListing:
    """Score a job listing against tracked skills, save it, and alert if remote + >= 70."""
    if payload.source_event_id is not None:
        source_event = session.get(UnifiedEvent, payload.source_event_id)
        if source_event is None:
            raise LookupError(f"UnifiedEvent {payload.source_event_id} not found")

    skill_nodes = list(session.exec(select(SkillNode)).all())
    match_result = score_job_against_skills(
        explicit_skills=payload.required_skills,
        description_text=payload.description_text,
        is_remote=payload.is_remote,
        skill_nodes=skill_nodes,
    )

    job = JobListing(
        source_event_id=payload.source_event_id,
        source_platform=payload.source_platform.value,
        title=payload.title.strip(),
        company=payload.company.strip(),
        location_or_mode=payload.location_or_mode.strip(),
        is_remote=payload.is_remote,
        url=payload.url.strip(),
        description_text=payload.description_text,
        required_skills_json=json.dumps(match_result.required_skills),
        match_score=match_result.match_score,
        missing_skills_json=json.dumps(match_result.missing_skills),
        pipeline_status=JobPipelineStatus.NEW.value,
        discovered_at=utcnow(),
    )
    session.add(job)
    session.commit()
    session.refresh(job)

    if match_result.should_notify_remote and job.id is not None:
        alert_text = _format_remote_job_alert(job, match_result.missing_skills)
        sender = notify_fn if notify_fn is not None else telegram_bot.send_job_alert
        await sender(job.id, alert_text)
        job.pipeline_status = JobPipelineStatus.NOTIFIED.value
        session.add(job)
        session.commit()
        session.refresh(job)

    return job


def list_jobs(
    session: Session,
    *,
    remote_only: bool = False,
    min_score: int | None = None,
    status: JobPipelineStatus | None = None,
    limit: int = 50,
) -> list[JobListing]:
    """List job listings filtered by remote flag, min_score, and pipeline_status."""
    stmt = select(JobListing)
    if remote_only:
        stmt = stmt.where(JobListing.is_remote.is_(True))  # type: ignore[attr-defined]
    if min_score is not None:
        stmt = stmt.where(JobListing.match_score >= min_score)
    if status is not None:
        stmt = stmt.where(JobListing.pipeline_status == status.value)

    stmt = stmt.order_by(
        col(JobListing.is_remote).desc(),
        col(JobListing.match_score).desc(),
        col(JobListing.discovered_at).desc(),
    ).limit(limit)
    return list(session.exec(stmt).all())


def approve_job_and_generate_packet(
    session: Session,
    job_id: int,
    *,
    generator: ApplicationPacketGenerator | None = None,
) -> ApplicationPacket:
    """Idempotently approve a job and generate its anti-hallucination ApplicationPacket."""
    job = session.get(JobListing, job_id)
    if job is None:
        raise LookupError(f"JobListing {job_id} not found")

    existing_packet = session.exec(
        select(ApplicationPacket).where(ApplicationPacket.job_listing_id == job_id)
    ).first()
    if existing_packet is not None:
        if job.pipeline_status != JobPipelineStatus.PACKET_READY.value:
            job.pipeline_status = JobPipelineStatus.PACKET_READY.value
            session.add(job)
            session.commit()
            session.refresh(existing_packet)
        return existing_packet

    profile = session.exec(select(UserProfile)).first()
    if profile is None:
        raise ValueError("UserProfile must be configured before generating an application packet.")

    job.pipeline_status = JobPipelineStatus.APPROVED.value
    session.add(job)
    session.commit()
    session.refresh(job)

    active_generator = generator if generator is not None else GeminiPacketGenerator()
    generated = active_generator.generate(profile, job)

    packet = ApplicationPacket(
        job_listing_id=job_id,
        tailored_resume_md=generated.tailored_resume_md,
        cover_letter_text=generated.cover_letter_text,
        screening_answers_json=json.dumps(generated.screening_answers),
        missing_info_flags_json=json.dumps(generated.missing_info_flags),
        created_at=utcnow(),
    )
    job.pipeline_status = JobPipelineStatus.PACKET_READY.value
    session.add(packet)
    session.add(job)
    session.commit()
    session.refresh(packet)
    return packet


def get_job_packet(session: Session, job_id: int) -> ApplicationPacket:
    """Return the generated ApplicationPacket for a job listing."""
    job = session.get(JobListing, job_id)
    if job is None:
        raise LookupError(f"JobListing {job_id} not found")

    packet = session.exec(
        select(ApplicationPacket).where(ApplicationPacket.job_listing_id == job_id)
    ).first()
    if packet is None:
        raise LookupError(f"ApplicationPacket for JobListing {job_id} not found")
    return packet


def update_pipeline_status(
    session: Session,
    job_id: int,
    new_status: JobPipelineStatus,
) -> JobListing:
    """Update a job listing's pipeline status."""
    job = session.get(JobListing, job_id)
    if job is None:
        raise LookupError(f"JobListing {job_id} not found")

    job.pipeline_status = new_status.value
    session.add(job)
    session.commit()
    session.refresh(job)
    return job


_APPLICABLE_STATUSES = {
    JobPipelineStatus.PACKET_READY.value,
    JobPipelineStatus.APPROVED.value,
}


class JobApprovalConflictError(Exception):
    """Raised when a single-use job approval token has already been consumed or revoked."""


def _hash_approval_token(raw_token: str) -> str:
    """Return SHA-256 hex digest of a raw single-use approval token."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def _as_utc(dt: datetime) -> datetime:
    """Normalize a datetime (naive or aware) to UTC."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def issue_job_action_approval(
    session: Session,
    job_id: int,
    *,
    action: str = "apply",
) -> tuple[JobActionApproval, str]:
    """Mint a single-use server-side approval record bound to (job_id, packet, action)."""
    job = session.get(JobListing, job_id)
    if job is None:
        raise LookupError(f"JobListing {job_id} not found")

    packet = session.exec(
        select(ApplicationPacket).where(ApplicationPacket.job_listing_id == job_id)
    ).first()
    if packet is None or packet.id is None:
        raise LookupError(f"ApplicationPacket for JobListing {job_id} not found")

    if job.pipeline_status not in _APPLICABLE_STATUSES:
        raise ValueError(
            f"JobListing {job_id} has status '{job.pipeline_status}' and cannot be approved for "
            "application; status must be 'packet_ready' or 'approved'."
        )

    profile = session.exec(select(UserProfile)).first()
    if profile is None:
        raise ValueError("UserProfile must be configured before issuing an application approval.")

    settings = get_settings()
    raw_token = secrets.token_urlsafe(32)
    now = utcnow()
    expires_at = now + timedelta(minutes=max(1, settings.JOB_APPROVAL_TTL_MINUTES))

    approval = JobActionApproval(
        job_listing_id=job_id,
        application_packet_id=packet.id,
        action=action,
        token_hash=_hash_approval_token(raw_token),
        issued_at=now,
        expires_at=expires_at,
    )
    session.add(approval)
    session.commit()
    session.refresh(approval)
    return approval, raw_token


def _verify_job_action_approval(
    session: Session,
    *,
    job_id: int,
    packet_id: int,
    action: str,
    approval_token: str | None,
    trust_level: TrustLevel,
) -> JobActionApproval:
    """Validate a server-issued approval token against (job_id, packet_id, action)."""
    cleaned_token = (approval_token or "").strip()
    if not cleaned_token:
        raise FirewallPolicyError(
            "Zero-Trust Action Firewall blocked external side effect: "
            "a server-issued single-use approval token is required.",
            action_tier=ActionTier.EXTERNAL_SIDE_EFFECT,
            trust_level=trust_level,
            reason="Missing server-issued approval token.",
        )

    record = session.exec(
        select(JobActionApproval).where(
            JobActionApproval.token_hash == _hash_approval_token(cleaned_token)
        )
    ).first()
    if record is None:
        raise FirewallPolicyError(
            "Zero-Trust Action Firewall blocked external side effect: "
            "invalid or unrecognized approval token.",
            action_tier=ActionTier.EXTERNAL_SIDE_EFFECT,
            trust_level=trust_level,
            reason="Invalid approval token.",
        )

    if (
        record.job_listing_id != job_id
        or record.application_packet_id != packet_id
        or record.action != action
    ):
        raise FirewallPolicyError(
            "Zero-Trust Action Firewall blocked external side effect: "
            "approval token is bound to a different job, packet, or action.",
            action_tier=ActionTier.EXTERNAL_SIDE_EFFECT,
            trust_level=trust_level,
            reason="Approval token mismatch.",
        )

    if record.revoked or record.used_at is not None:
        raise JobApprovalConflictError(
            "Approval token has already been used or revoked; request a fresh approval."
        )

    if _as_utc(record.expires_at) <= utcnow():
        raise FirewallPolicyError(
            "Zero-Trust Action Firewall blocked external side effect: "
            "approval token has expired.",
            action_tier=ActionTier.EXTERNAL_SIDE_EFFECT,
            trust_level=trust_level,
            reason="Expired approval token.",
        )

    return record


def _consume_job_action_approval(session: Session, approval_id: int) -> None:
    """Atomically consume a single-use JobActionApproval record before dispatch."""
    stmt = (
        update(JobActionApproval)
        .where(
            JobActionApproval.id == approval_id,  # type: ignore[arg-type]
            JobActionApproval.used_at.is_(None),  # type: ignore[union-attr]
            JobActionApproval.revoked.is_(False),  # type: ignore[attr-defined]
        )
        .values(used_at=utcnow())
    )
    result = session.execute(stmt)
    session.commit()
    if getattr(result, "rowcount", 0) != 1:
        raise JobApprovalConflictError(
            "Approval token has already been used or revoked; request a fresh approval."
        )


def export_packet_pdf(
    session: Session,
    job_id: int,
    *,
    exports_dir: Path | None = None,
) -> PdfExportResult:
    """Export an existing ApplicationPacket's tailored_resume_md to an ATS-friendly PDF."""
    packet = get_job_packet(session, job_id)
    return export_resume_markdown_to_pdf(
        job_id=job_id,
        resume_md=packet.tailored_resume_md,
        exports_dir=exports_dir,
    )


async def apply_to_job(
    session: Session,
    job_id: int,
    *,
    recipient_email: str | None = None,
    email_subject: str | None = None,
    approval_token: str | None = None,
    exports_dir: Path | None = None,
    playwright_runner: PlaywrightRunner | None = None,
    email_dispatcher: EmailDispatcher | None = None,
) -> tuple[ApplicationRunResult, JobListing]:
    """Run assisted web-form fill or email draft/send for a packet-ready job."""
    job = session.get(JobListing, job_id)
    if job is None:
        raise LookupError(f"JobListing {job_id} not found")

    packet = session.exec(
        select(ApplicationPacket).where(ApplicationPacket.job_listing_id == job_id)
    ).first()
    if packet is None or packet.id is None:
        raise LookupError(f"ApplicationPacket for JobListing {job_id} not found")

    if job.pipeline_status not in _APPLICABLE_STATUSES:
        raise ValueError(
            f"JobListing {job_id} has status '{job.pipeline_status}' and cannot run assisted "
            "application; status must be 'packet_ready' or 'approved'."
        )

    profile = session.exec(select(UserProfile)).first()
    if profile is None:
        raise ValueError("UserProfile must be configured before running assisted application.")

    source_event = (
        session.get(UnifiedEvent, job.source_event_id)
        if job.source_event_id is not None
        else None
    )
    source_type = (
        source_event.source_type if source_event is not None else "scraped_job_description"
    )
    trust_level = classify_content_trust(
        source_type=source_type,
        platform=job.source_platform,
    )

    settings = get_settings()
    approval_record: JobActionApproval | None = None
    requires_token = (
        settings.FIREWALL_STRICT_MODE and trust_level == TrustLevel.UNTRUSTED_EXTERNAL
    )
    if requires_token or (approval_token is not None and approval_token.strip()):
        approval_record = _verify_job_action_approval(
            session,
            job_id=job_id,
            packet_id=packet.id,
            action="apply",
            approval_token=approval_token,
            trust_level=trust_level,
        )

    enforce_action_policy(
        ActionTier.EXTERNAL_SIDE_EFFECT,
        trust_level,
        has_explicit_approval=approval_record is not None,
        reason=(
            f"Assisted application dispatch for job {job_id} ({job.title} @ {job.company}) "
            f"with source '{job.source_platform}'."
        ),
    )

    validate_application_target(job_url=job.url, recipient_email=recipient_email)

    if approval_record is not None:
        assert approval_record.id is not None
        _consume_job_action_approval(session, approval_record.id)

    pdf_result = export_resume_markdown_to_pdf(
        job_id=job_id,
        resume_md=packet.tailored_resume_md,
        exports_dir=exports_dir,
    )

    run_result = await run_assisted_application(
        job=job,
        profile=profile,
        packet=packet,
        resume_pdf_path=pdf_result.file_path,
        recipient_email=recipient_email,
        email_subject=email_subject,
        playwright_runner=playwright_runner,
        email_dispatcher=email_dispatcher,
    )

    if run_result.submitted:
        job.pipeline_status = JobPipelineStatus.APPLIED.value
        session.add(job)
        session.commit()
        session.refresh(job)

    return run_result, job
