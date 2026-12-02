from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlmodel import Session

from backend.app.core.database import get_session
from backend.app.domains.jobs import service
from backend.app.domains.jobs.models import JobPipelineStatus
from backend.app.domains.jobs.schemas import (
    ApplicationPacketRead,
    JobIngestRequest,
    JobListingRead,
    JobStatusUpdateRequest,
    UserProfileRead,
    UserProfileUpsert,
)

router = APIRouter(prefix="/api/jobs", tags=["jobs"])
SessionDep = Annotated[Session, Depends(get_session)]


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
    return JobListingRead.from_model(job)
