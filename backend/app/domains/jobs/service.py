import hashlib
import hmac
import json
import logging
import secrets
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, col, select

from backend.app.connectors.application_runner import (
    ApplicationRunResult,
    EmailDispatcher,
    PlaywrightRunner,
    is_email_application_mode,
    resolve_effective_recipient_email,
    run_assisted_application,
    validate_application_target,
    validate_email_dispatcher_ready,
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

logger = logging.getLogger(__name__)

JobNotifyFn = Callable[[int, str], Awaitable[bool | None]]

ALLOWED_JOB_TRANSITIONS: dict[JobPipelineStatus, frozenset[JobPipelineStatus]] = {
    JobPipelineStatus.NEW: frozenset(
        {
            JobPipelineStatus.NEW,
            JobPipelineStatus.NOTIFIED,
            JobPipelineStatus.APPROVED,
            JobPipelineStatus.PACKET_READY,
            JobPipelineStatus.IGNORED,
            JobPipelineStatus.REJECTED,
        }
    ),
    JobPipelineStatus.NOTIFIED: frozenset(
        {
            JobPipelineStatus.NOTIFIED,
            JobPipelineStatus.APPROVED,
            JobPipelineStatus.PACKET_READY,
            JobPipelineStatus.IGNORED,
            JobPipelineStatus.REJECTED,
        }
    ),
    JobPipelineStatus.APPROVED: frozenset(
        {
            JobPipelineStatus.APPROVED,
            JobPipelineStatus.PACKET_READY,
            JobPipelineStatus.APPLIED,
            JobPipelineStatus.IGNORED,
            JobPipelineStatus.REJECTED,
        }
    ),
    JobPipelineStatus.PACKET_READY: frozenset(
        {
            JobPipelineStatus.PACKET_READY,
            JobPipelineStatus.APPLIED,
            JobPipelineStatus.IGNORED,
            JobPipelineStatus.REJECTED,
        }
    ),
    JobPipelineStatus.APPLIED: frozenset(
        {
            JobPipelineStatus.APPLIED,
            JobPipelineStatus.INTERVIEW,
            JobPipelineStatus.REJECTED,
        }
    ),
    JobPipelineStatus.INTERVIEW: frozenset(
        {
            JobPipelineStatus.INTERVIEW,
            JobPipelineStatus.REJECTED,
        }
    ),
    JobPipelineStatus.IGNORED: frozenset(
        {
            JobPipelineStatus.IGNORED,
            JobPipelineStatus.NEW,
            JobPipelineStatus.NOTIFIED,
            JobPipelineStatus.APPROVED,
            JobPipelineStatus.PACKET_READY,
            JobPipelineStatus.REJECTED,
        }
    ),
    JobPipelineStatus.REJECTED: frozenset(
        {
            JobPipelineStatus.REJECTED,
            JobPipelineStatus.NEW,
            JobPipelineStatus.PACKET_READY,
        }
    ),
}

_POST_APPLICATION_STATUSES = frozenset(
    {
        JobPipelineStatus.APPLIED.value,
        JobPipelineStatus.INTERVIEW.value,
    }
)
_DISMISSED_STATUSES = frozenset(
    {
        JobPipelineStatus.IGNORED.value,
        JobPipelineStatus.REJECTED.value,
    }
)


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
        try:
            sent = await sender(job.id, alert_text)
        except Exception as exc:
            logger.warning("Remote job alert failed for job %s: %s", job.id, exc)
            sent = False
        if sent is not False:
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

    if job.pipeline_status in _DISMISSED_STATUSES:
        raise ValueError(
            f"Cannot approve JobListing {job_id} while status is '{job.pipeline_status}'."
        )

    existing_packet = session.exec(
        select(ApplicationPacket).where(ApplicationPacket.job_listing_id == job_id)
    ).first()
    if existing_packet is not None:
        if job.pipeline_status in _POST_APPLICATION_STATUSES:
            return existing_packet
        if job.pipeline_status != JobPipelineStatus.PACKET_READY.value:
            job.pipeline_status = JobPipelineStatus.PACKET_READY.value
            session.add(job)
            session.commit()
            session.refresh(existing_packet)
        return existing_packet

    if job.pipeline_status in _POST_APPLICATION_STATUSES:
        raise ValueError(
            f"JobListing {job_id} is already '{job.pipeline_status}' and cannot be re-approved."
        )

    profile = session.exec(select(UserProfile)).first()
    if profile is None:
        raise ValueError("UserProfile must be configured before generating an application packet.")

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
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        raced_packet = session.exec(
            select(ApplicationPacket).where(ApplicationPacket.job_listing_id == job_id)
        ).first()
        if raced_packet is not None:
            return raced_packet
        raise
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
    """Update a job listing's pipeline status with explicit state transition guards."""
    job = session.get(JobListing, job_id)
    if job is None:
        raise LookupError(f"JobListing {job_id} not found")

    current_status = JobPipelineStatus(job.pipeline_status)
    allowed_targets = ALLOWED_JOB_TRANSITIONS[current_status]
    if new_status not in allowed_targets:
        raise ValueError(
            f"Invalid job pipeline status transition from '{current_status.value}' "
            f"to '{new_status.value}'."
        )

    if new_status == JobPipelineStatus.PACKET_READY:
        packet = session.exec(
            select(ApplicationPacket).where(ApplicationPacket.job_listing_id == job_id)
        ).first()
        if packet is None:
            raise ValueError(
                f"Cannot transition JobListing {job_id} to 'packet_ready' "
                "without an ApplicationPacket."
            )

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


def _normalize_bound_email(recipient_email: str | None) -> str | None:
    """Normalize an optional recipient email for approval binding comparisons."""
    if recipient_email is None:
        return None
    cleaned = recipient_email.strip().lower()
    return cleaned or None


def _normalize_bound_subject(subject: str | None) -> str | None:
    """Normalize an optional email subject for approval binding comparisons."""
    if subject is None:
        return None
    cleaned = subject.strip()
    return cleaned or None


def _compute_approval_context_hash(
    job: JobListing,
    packet: ApplicationPacket,
    action: str,
) -> str:
    """Compute a deterministic digest binding an approval to job URL and packet contents."""
    payload = {
        "job_id": job.id,
        "packet_id": packet.id,
        "action": action,
        "url": job.url.strip(),
        "resume_sha256": hashlib.sha256(
            (packet.tailored_resume_md or "").encode("utf-8")
        ).hexdigest(),
        "cover_sha256": hashlib.sha256(
            (packet.cover_letter_text or "").encode("utf-8")
        ).hexdigest(),
        "answers_sha256": hashlib.sha256(
            (packet.screening_answers_json or "{}").encode("utf-8")
        ).hexdigest(),
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def issue_job_action_approval(
    session: Session,
    job_id: int,
    *,
    action: str = "apply",
    recipient_email: str | None = None,
    email_subject: str | None = None,
) -> tuple[JobActionApproval, str]:
    """Mint a single-use server-side approval record bound to (job_id, packet, action, context)."""
    job = session.get(JobListing, job_id)
    if job is None:
        raise LookupError(f"JobListing {job_id} not found")

    packet = session.exec(
        select(ApplicationPacket).where(ApplicationPacket.job_listing_id == job_id)
    ).first()
    if packet is None or packet.id is None:
        raise LookupError(f"ApplicationPacket for JobListing {job_id} not found")

    if job.pipeline_status in _POST_APPLICATION_STATUSES or job.dispatched_at is not None:
        raise JobApprovalConflictError(
            f"JobListing {job_id} is already '{job.pipeline_status}' or dispatched; "
            "duplicate application approvals are blocked."
        )

    if job.pipeline_status not in _APPLICABLE_STATUSES:
        raise ValueError(
            f"JobListing {job_id} has status '{job.pipeline_status}' and cannot be approved for "
            "application; status must be 'packet_ready' or 'approved'."
        )

    bound_email = _normalize_bound_email(recipient_email)
    bound_subject = _normalize_bound_subject(email_subject)
    if bound_email is not None:
        validate_application_target(job_url=job.url, recipient_email=bound_email)

    profile = session.exec(select(UserProfile)).first()
    if profile is None:
        raise ValueError("UserProfile must be configured before issuing an application approval.")

    # Revoke any previously minted unused approvals for this (job_id, action).
    session.execute(
        update(JobActionApproval)
        .where(
            JobActionApproval.job_listing_id == job_id,  # type: ignore[arg-type]
            JobActionApproval.action == action,  # type: ignore[arg-type]
            JobActionApproval.used_at.is_(None),  # type: ignore[union-attr]
            JobActionApproval.revoked.is_(False),  # type: ignore[attr-defined]
        )
        .values(revoked=True)
    )

    settings = get_settings()
    raw_token = secrets.token_urlsafe(32)
    now = utcnow()
    expires_at = now + timedelta(minutes=max(1, settings.JOB_APPROVAL_TTL_MINUTES))

    approval = JobActionApproval(
        job_listing_id=job_id,
        application_packet_id=packet.id,
        action=action,
        token_hash=_hash_approval_token(raw_token),
        context_hash=_compute_approval_context_hash(job, packet, action),
        bound_recipient_email=bound_email,
        bound_subject=bound_subject,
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
    job: JobListing,
    packet: ApplicationPacket,
    action: str,
    approval_token: str | None,
    recipient_email: str | None,
    email_subject: str | None,
    trust_level: TrustLevel,
) -> JobActionApproval:
    """Validate a server-issued approval token against job, packet, action, and target context."""
    assert job.id is not None and packet.id is not None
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
        record.job_listing_id != job.id
        or record.application_packet_id != packet.id
        or record.action != action
    ):
        raise FirewallPolicyError(
            "Zero-Trust Action Firewall blocked external side effect: "
            "approval token is bound to a different job, packet, or action.",
            action_tier=ActionTier.EXTERNAL_SIDE_EFFECT,
            trust_level=trust_level,
            reason="Approval token mismatch.",
        )

    if record.context_hash is not None:
        expected_context = _compute_approval_context_hash(job, packet, action)
        if not hmac.compare_digest(record.context_hash, expected_context):
            raise FirewallPolicyError(
                "Zero-Trust Action Firewall blocked external side effect: "
                "approval token context mismatch (job target or packet modified).",
                action_tier=ActionTier.EXTERNAL_SIDE_EFFECT,
                trust_level=trust_level,
                reason="Approval context mismatch.",
            )

    if record.bound_recipient_email is not None:
        actual_email = resolve_effective_recipient_email(
            job_url=job.url,
            recipient_email=recipient_email,
        )
        if actual_email != record.bound_recipient_email:
            raise FirewallPolicyError(
                "Zero-Trust Action Firewall blocked external side effect: "
                "approval token is bound to a different recipient_email.",
                action_tier=ActionTier.EXTERNAL_SIDE_EFFECT,
                trust_level=trust_level,
                reason="Approval recipient_email mismatch.",
            )

    if record.bound_subject is not None:
        actual_subject = _normalize_bound_subject(email_subject)
        if actual_subject != record.bound_subject:
            raise FirewallPolicyError(
                "Zero-Trust Action Firewall blocked external side effect: "
                "approval token is bound to a different subject.",
                action_tier=ActionTier.EXTERNAL_SIDE_EFFECT,
                trust_level=trust_level,
                reason="Approval subject mismatch.",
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

    if job.pipeline_status in _POST_APPLICATION_STATUSES or job.dispatched_at is not None:
        raise JobApprovalConflictError(
            f"JobListing {job_id} has already been applied or dispatched; duplicate send blocked."
        )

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
            job=job,
            packet=packet,
            action="apply",
            approval_token=approval_token,
            recipient_email=recipient_email,
            email_subject=email_subject,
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

    will_send_email = (
        is_email_application_mode(job_url=job.url, recipient_email=recipient_email)
        and settings.ALLOW_GMAIL_AUTO_SEND
    )
    if will_send_email:
        validate_email_dispatcher_ready(email_dispatcher)

    pdf_result = export_resume_markdown_to_pdf(
        job_id=job_id,
        resume_md=packet.tailored_resume_md,
        exports_dir=exports_dir,
    )

    if approval_record is not None:
        assert approval_record.id is not None
        _consume_job_action_approval(session, approval_record.id)

    if will_send_email:
        claim_stmt = (
            update(JobListing)
            .where(
                JobListing.id == job_id,  # type: ignore[arg-type]
                JobListing.dispatched_at.is_(None),  # type: ignore[union-attr]
                col(JobListing.pipeline_status).in_(list(_APPLICABLE_STATUSES)),
            )
            .values(dispatched_at=utcnow())
        )
        claim_result = session.execute(claim_stmt)
        session.commit()
        if getattr(claim_result, "rowcount", 0) != 1:
            raise JobApprovalConflictError(
                f"JobListing {job_id} has already been claimed or applied; duplicate send blocked."
            )
        session.refresh(job)

    run_result = await run_assisted_application(
        job=job,
        profile=profile,
        packet=packet,
        resume_pdf_path=pdf_result.file_path,
        recipient_email=recipient_email,
        email_subject=email_subject,
        playwright_runner=playwright_runner,
        email_dispatcher=email_dispatcher,
        allow_preclaimed=will_send_email,
    )

    if run_result.submitted:
        job.pipeline_status = JobPipelineStatus.APPLIED.value
        if run_result.filled_fields.get("gmail_message_id"):
            job.dispatch_message_id = run_result.filled_fields["gmail_message_id"][:200]
        session.add(job)
        session.commit()
        session.refresh(job)

    return run_result, job
