from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import FileResponse
from sqlmodel import Session

from backend.app.connectors.application_runner import (
    DuplicateApplicationError,
    EmailDispatcher,
    GmailApplicationDispatcher,
    PlaywrightApplicationRunner,
    PlaywrightRunner,
)
from backend.app.core.auth import require_owner_auth
from backend.app.core.database import get_session
from backend.app.core.firewall import FirewallPolicyError
from backend.app.domains.jobs import service
from backend.app.domains.jobs.models import JobPipelineStatus
from backend.app.domains.jobs.schemas import (
    ApplicationPacketRead,
    JobActionApprovalRead,
    JobActionApprovalRequest,
    JobApplyRequest,
    JobApplyResponse,
    JobIngestRequest,
    JobListingRead,
    JobStatusUpdateRequest,
    PdfExportResponse,
    UserProfileRead,
    UserProfileUpsert,
)

router = APIRouter(
    prefix="/api/jobs",
    tags=["jobs"],
    dependencies=[Depends(require_owner_auth)],
)
SessionDep = Annotated[Session, Depends(get_session)]


def get_playwright_runner() -> PlaywrightRunner:
    """Provide the default Playwright-assisted form runner."""
    return PlaywrightApplicationRunner()


def get_email_dispatcher() -> EmailDispatcher:
    """Provide the default Gmail application dispatcher."""
    return GmailApplicationDispatcher()


PlaywrightRunnerDep = Annotated[PlaywrightRunner, Depends(get_playwright_runner)]
EmailDispatcherDep = Annotated[EmailDispatcher, Depends(get_email_dispatcher)]


@router.put("/profile", response_model=UserProfileRead)
def upsert_profile(payload: UserProfileUpsert, session: SessionDep) -> UserProfileRead:
    """Create or update the single verified user profile."""
    profile = service.upsert_profile(session, payload)
    return UserProfileRead.from_model(profile)


@router.get("/profile", response_model=UserProfileRead)
def get_profile(session: SessionDep) -> UserProfileRead:
    """Retrieve the verified user profile."""
    try:
        profile = service.get_profile(session)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return UserProfileRead.from_model(profile)


@router.post("/ingest", response_model=JobListingRead, status_code=status.HTTP_201_CREATED)
async def ingest_job(payload: JobIngestRequest, session: SessionDep) -> JobListingRead:
    """Ingest a job listing, score against skills, and alert if remote + high match."""
    try:
        job = await service.ingest_job_listing(session, payload)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return JobListingRead.from_model(job)


@router.get("/", response_model=list[JobListingRead])
def list_jobs(
    session: SessionDep,
    remote_only: bool = False,
    min_score: int | None = Query(default=None, ge=0, le=100),
    job_status: Annotated[JobPipelineStatus | None, Query(alias="status")] = None,
    limit: int = Query(default=50, ge=1, le=200),
) -> list[JobListingRead]:
    """List job listings filtered by remote_only, min_score, and status."""
    jobs = service.list_jobs(
        session,
        remote_only=remote_only,
        min_score=min_score,
        status=job_status,
        limit=limit,
    )
    return [JobListingRead.from_model(job) for job in jobs]


@router.post("/{job_id}/approve", response_model=ApplicationPacketRead)
def approve_job(job_id: int, session: SessionDep) -> ApplicationPacketRead:
    """Approve a job listing and generate (or return existing) tailored ApplicationPacket."""
    try:
        packet = service.approve_job_and_generate_packet(session, job_id)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return ApplicationPacketRead.from_model(packet)


@router.get("/{job_id}/packet", response_model=ApplicationPacketRead)
def get_packet(job_id: int, session: SessionDep) -> ApplicationPacketRead:
    """Retrieve the generated ApplicationPacket for a job listing."""
    try:
        packet = service.get_job_packet(session, job_id)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return ApplicationPacketRead.from_model(packet)


@router.post("/{job_id}/status", response_model=JobListingRead)
def update_status(
    job_id: int,
    payload: JobStatusUpdateRequest,
    session: SessionDep,
) -> JobListingRead:
    """Update a job listing's pipeline status."""
    try:
        job = service.update_pipeline_status(session, job_id, payload.status)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return JobListingRead.from_model(job)


@router.post("/{job_id}/export-pdf", response_model=PdfExportResponse)
def export_pdf(job_id: int, session: SessionDep) -> PdfExportResponse:
    """Export an existing ApplicationPacket's resume Markdown to an ATS-friendly PDF."""
    try:
        result = service.export_packet_pdf(session, job_id)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return PdfExportResponse(
        job_id=result.job_id,
        file_path=str(result.file_path),
        filename=result.filename,
        size_bytes=result.size_bytes,
        exported_at=result.exported_at,
    )


@router.get("/{job_id}/export-pdf")
def download_exported_pdf(job_id: int, session: SessionDep) -> FileResponse:
    """Download the ATS-friendly PDF resume for a job's ApplicationPacket."""
    try:
        result = service.export_packet_pdf(session, job_id)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return FileResponse(
        path=result.file_path,
        media_type="application/pdf",
        filename=result.filename,
    )


@router.post("/{job_id}/apply-approval", response_model=JobActionApprovalRead)
def issue_apply_approval(
    job_id: int,
    session: SessionDep,
    payload: JobActionApprovalRequest | None = None,
) -> JobActionApprovalRead:
    """Issue a single-use server-side approval token bound to (job_id, packet, action, target)."""
    action = payload.action if payload else "apply"
    try:
        approval, raw_token = service.issue_job_action_approval(
            session,
            job_id,
            action=action,
            recipient_email=payload.recipient_email if payload else None,
            email_subject=payload.subject if payload else None,
        )
    except service.JobApprovalConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    assert approval.id is not None
    return JobActionApprovalRead(
        approval_id=approval.id,
        job_id=approval.job_listing_id,
        application_packet_id=approval.application_packet_id,
        action=approval.action,
        approval_token=raw_token,
        expires_at=approval.expires_at,
    )


@router.post("/{job_id}/apply", response_model=JobApplyResponse)
async def apply_to_job(
    job_id: int,
    session: SessionDep,
    playwright_runner: PlaywrightRunnerDep,
    email_dispatcher: EmailDispatcherDep,
    payload: JobApplyRequest | None = None,
) -> JobApplyResponse:
    """Run assisted web-form fill or email draft/send for a packet-ready job."""
    try:
        run_result, job = await service.apply_to_job(
            session,
            job_id,
            recipient_email=payload.recipient_email if payload else None,
            email_subject=payload.subject if payload else None,
            approval_token=payload.approval_token if payload else None,
            playwright_runner=playwright_runner,
            email_dispatcher=email_dispatcher,
        )
    except (service.JobApprovalConflictError, DuplicateApplicationError) as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except FirewallPolicyError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    return JobApplyResponse(
        job_id=run_result.job_id,
        mode=run_result.mode,
        status=run_result.status,
        paused_for_review=run_result.paused_for_review,
        submitted=run_result.submitted,
        pdf_path=run_result.pdf_path,
        filled_fields=run_result.filled_fields,
        attached_resume=run_result.attached_resume,
        recipient_email=run_result.recipient_email,
        email_subject=run_result.email_subject,
        email_body_preview=run_result.email_body_preview,
        message=run_result.message,
        pipeline_status=JobPipelineStatus(job.pipeline_status),
    )
