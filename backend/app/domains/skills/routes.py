from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from sqlmodel import Session

from backend.app.core.database import get_session
from backend.app.domains.skills import service
from backend.app.domains.skills.models import SkillDomain, SkillStatus
from backend.app.domains.skills.schemas import (
    NextSkillRecommendation,
    SkillNodeCreate,
    SkillNodeRead,
    SkillProgressCreate,
    SkillProgressRead,
    SkillProgressResponse,
)

router = APIRouter(prefix="/api/skills", tags=["skills"])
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
