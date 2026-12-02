import json
from collections import Counter

from sqlalchemy import func
from sqlmodel import Session, col, select

from backend.app.domains.habits.models import ActivityLog
from backend.app.domains.jobs.models import JobListing, JobPipelineStatus
from backend.app.domains.skills.models import (
    SkillDomain,
    SkillNode,
    SkillProgressLog,
    SkillStatus,
    utcnow,
)
from backend.app.domains.skills.schemas import (
    NextSkillRecommendation,
    SkillNodeCreate,
    SkillProgressCreate,
)


def _clamp_proficiency(value: int) -> int:
    return max(0, min(100, value))


def _derive_status(proficiency: int, current_status: str) -> str:
    if proficiency >= 100:
        return SkillStatus.COMPLETED.value
    if proficiency > 0 and current_status == SkillStatus.NOT_STARTED.value:
        return SkillStatus.LEARNING.value
    return current_status


def create_skill_node(session: Session, payload: SkillNodeCreate) -> SkillNode:
    """Create a new skill node, enforcing case-insensitive uniqueness on name."""
    normalized_name = payload.name.strip()
    existing = session.exec(
        select(SkillNode).where(func.lower(SkillNode.name) == normalized_name.lower())
    ).first()
    if existing is not None:
        raise ValueError(f"Skill '{normalized_name}' already exists.")

    proficiency = _clamp_proficiency(payload.proficiency_level)
    node = SkillNode(
        name=normalized_name,
        domain=payload.domain.value,
        proficiency_level=proficiency,
        status=_derive_status(proficiency, payload.status.value),
        target_priority=payload.target_priority,
    )
    session.add(node)
    session.commit()
    session.refresh(node)
    return node


def list_skill_nodes(
    session: Session,
    *,
    domain: SkillDomain | None = None,
    status: SkillStatus | None = None,
) -> list[SkillNode]:
    """List tracked skill nodes ordered by target_priority DESC, proficiency_level DESC."""
    stmt = select(SkillNode)
    if domain is not None:
        stmt = stmt.where(SkillNode.domain == domain.value)
    if status is not None:
        stmt = stmt.where(SkillNode.status == status.value)

    stmt = stmt.order_by(
        col(SkillNode.target_priority).desc(),
        col(SkillNode.proficiency_level).desc(),
        col(SkillNode.name).asc(),
    )
    return list(session.exec(stmt).all())


def log_skill_progress(
    session: Session,
    node_id: int,
    payload: SkillProgressCreate,
) -> tuple[SkillNode, SkillProgressLog]:
    """Log progress against a skill node, clamping proficiency to 0..100."""
    node = session.get(SkillNode, node_id)
    if node is None:
        raise LookupError(f"SkillNode {node_id} not found")

    if payload.activity_log_id is not None:
        activity = session.get(ActivityLog, payload.activity_log_id)
        if activity is None:
            raise LookupError(f"ActivityLog {payload.activity_log_id} not found")

    now = utcnow()
    new_proficiency = _clamp_proficiency(node.proficiency_level + payload.progress_delta)
    node.proficiency_level = new_proficiency
    node.status = _derive_status(new_proficiency, node.status)
    node.last_practiced_at = now

    log_entry = SkillProgressLog(
        skill_node_id=node_id,
        activity_log_id=payload.activity_log_id,
        summary=payload.summary.strip(),
        progress_delta=payload.progress_delta,
        logged_at=now,
    )
    session.add(node)
    session.add(log_entry)
    session.commit()
    session.refresh(node)
    session.refresh(log_entry)
    return node, log_entry


def _build_study_topic(skill_name: str, proficiency: int) -> str:
    if proficiency < 30:
        return f"45-min core fundamentals & hands-on setup for {skill_name}"
    if proficiency < 70:
        return f"45-min practical mini-project & common patterns in {skill_name}"
    return f"45-min production hardening, testing & interview drills for {skill_name}"


def recommend_next_skill(session: Session) -> NextSkillRecommendation | None:
    """Rank missing skills from high-match remote jobs + high-priority uncompleted skill nodes."""
    excluded_statuses = {
        JobPipelineStatus.REJECTED.value,
        JobPipelineStatus.IGNORED.value,
    }
    high_match_jobs = list(
        session.exec(
            select(JobListing)
            .where(JobListing.is_remote.is_(True))  # type: ignore[attr-defined]
            .where(JobListing.match_score >= 70)
            .where(col(JobListing.pipeline_status).notin_(excluded_statuses))
        ).all()
    )

    missing_counts: Counter[str] = Counter()
    display_names: dict[str, str] = {}
    for job in high_match_jobs:
        try:
            missing_list = json.loads(job.missing_skills_json or "[]")
        except json.JSONDecodeError:
            missing_list = []
        for raw_skill in missing_list:
            cleaned = str(raw_skill).strip()
            if not cleaned:
                continue
            key = cleaned.lower()
            missing_counts[key] += 1
            display_names.setdefault(key, cleaned)

    all_nodes = list(session.exec(select(SkillNode)).all())
    nodes_by_key: dict[str, SkillNode] = {n.name.strip().lower(): n for n in all_nodes}

    candidates: list[NextSkillRecommendation] = []
    seen_keys: set[str] = set()

    # Evaluate skills appearing in high-match remote job gaps
    for key, demand_count in missing_counts.items():
        seen_keys.add(key)
        node = nodes_by_key.get(key)
        if node is not None and node.status == SkillStatus.COMPLETED.value:
            continue
        priority = node.target_priority if node is not None else 3
        proficiency = node.proficiency_level if node is not None else 0
        domain = SkillDomain(node.domain) if node is not None else None
        skill_name = node.name if node is not None else display_names[key]

        score = demand_count * 10.0 + priority * 2.0 + (100 - proficiency) * 0.02
        candidates.append(
            NextSkillRecommendation(
                skill_name=skill_name,
                domain=domain,
                existing_node_id=node.id if node is not None else None,
                proficiency_level=proficiency,
                target_priority=priority,
                remote_job_demand_count=demand_count,
                score=round(score, 2),
                suggested_topic=_build_study_topic(skill_name, proficiency),
                rationale=(
                    f"Missing in {demand_count} high-match remote job(s); "
                    f"priority {priority}/5, current proficiency {proficiency}%."
                ),
            )
        )

    # Also evaluate uncompleted tracked skill nodes not in job gaps
    for node in all_nodes:
        if node.status == SkillStatus.COMPLETED.value:
            continue
        key = node.name.strip().lower()
        if key in seen_keys:
            continue
        score = node.target_priority * 2.0 + (100 - node.proficiency_level) * 0.02
        candidates.append(
            NextSkillRecommendation(
                skill_name=node.name,
                domain=SkillDomain(node.domain),
                existing_node_id=node.id,
                proficiency_level=node.proficiency_level,
                target_priority=node.target_priority,
                remote_job_demand_count=0,
                score=round(score, 2),
                suggested_topic=_build_study_topic(node.name, node.proficiency_level),
                rationale=(
                    f"Uncompleted tracked skill (priority {node.target_priority}/5, "
                    f"proficiency {node.proficiency_level}%)."
                ),
            )
        )

    if not candidates:
        return None

    candidates.sort(
        key=lambda c: (c.score, c.remote_job_demand_count, c.target_priority),
        reverse=True,
    )
    return candidates[0]
