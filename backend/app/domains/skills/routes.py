from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlmodel import Session

from backend.app.core.auth import require_owner_auth
from backend.app.core.database import get_session
from backend.app.domains.schedule.schemas import ScheduleBlockRead
from backend.app.domains.schedule.service import NoOpenStudyWindowError
from backend.app.domains.skills import service
from backend.app.domains.skills.models import SkillDomain, SkillStatus
from backend.app.domains.skills.schemas import (
    GitSyncRequest,
    GitSyncSummary,
    NextSkillRecommendation,
    ScheduleSkillBlockRequest,
    SkillLeverageRecommendation,
    SkillNodeCreate,
    SkillNodeRead,
    SkillProgressCreate,
    SkillProgressRead,
    SkillProgressResponse,
)

router = APIRouter(
    prefix="/api/skills",
    tags=["skills"],
    dependencies=[Depends(require_owner_auth)],
)
SessionDep = Annotated[Session, Depends(get_session)]


@router.post("/nodes", response_model=SkillNodeRead, status_code=status.HTTP_201_CREATED)
def create_node(payload: SkillNodeCreate, session: SessionDep) -> SkillNodeRead:
    """Create a new tracked skill node."""
    try:
        node = service.create_skill_node(session, payload)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return SkillNodeRead.model_validate(node)


@router.get("/nodes", response_model=list[SkillNodeRead])
def list_nodes(
    session: SessionDep,
    domain: SkillDomain | None = None,
    skill_status: SkillStatus | None = None,
) -> list[SkillNodeRead]:
    """List tracked skill nodes with optional domain and status filters."""
    nodes = service.list_skill_nodes(session, domain=domain, status=skill_status)
    return [SkillNodeRead.model_validate(node) for node in nodes]


@router.post("/nodes/{node_id}/progress", response_model=SkillProgressResponse)
def log_progress(
    node_id: int,
    payload: SkillProgressCreate,
    session: SessionDep,
) -> SkillProgressResponse:
    """Log progress against a skill node and clamp proficiency to 0..100."""
    try:
        node, log_entry = service.log_skill_progress(session, node_id, payload)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return SkillProgressResponse(
        node=SkillNodeRead.model_validate(node),
        log=SkillProgressRead.model_validate(log_entry),
    )


@router.get("/next", response_model=NextSkillRecommendation | None)
def get_next_skill(session: SessionDep) -> NextSkillRecommendation | None:
    """Recommend the highest-impact next skill and 45-minute study topic."""
    return service.recommend_next_skill(session)


@router.post("/sync-git", response_model=GitSyncSummary)
def sync_git_skills(
    session: SessionDep,
    payload: GitSyncRequest | None = None,
) -> GitSyncSummary:
    """Scan local Git repositories and record idempotent proof-of-work skill logs."""
    return service.sync_git_telemetry(
        session,
        repo_paths=payload.repo_paths if payload else None,
        max_commits=payload.max_commits if payload else None,
    )


@router.get("/leverage", response_model=list[SkillLeverageRecommendation])
def list_skill_leverage(
    session: SessionDep,
    limit: int = Query(default=10, ge=1, le=50),
) -> list[SkillLeverageRecommendation]:
    """Rank skill gaps by job-unlock leverage and pair with open study windows."""
    return service.get_skill_leverage(session, limit=limit)


@router.post(
    "/leverage/schedule",
    response_model=ScheduleBlockRead,
    status_code=status.HTTP_201_CREATED,
)
def schedule_skill_block(
    payload: ScheduleSkillBlockRequest,
    session: SessionDep,
) -> ScheduleBlockRead:
    """Schedule a flexible study block for a leveraged skill in an open window."""
    try:
        block = service.schedule_skill_study_block(
            session,
            skill_name=payload.skill_name,
            duration_minutes=payload.duration_minutes,
            start_at=payload.start_at,
        )
    except NoOpenStudyWindowError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return ScheduleBlockRead.model_validate(block)
