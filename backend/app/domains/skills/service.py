import json
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from sqlalchemy import func
from sqlmodel import Session, col, select

from backend.app.core.config import REPO_ROOT, get_settings
from backend.app.domains.habits.models import ActivityLog
from backend.app.domains.jobs.matcher import normalize_skill_name
from backend.app.domains.jobs.models import JobListing, JobPipelineStatus
from backend.app.domains.schedule import service as schedule_service
from backend.app.domains.schedule.models import ScheduleBlock
from backend.app.domains.skills.git_telemetry import (
    GIT_COMMIT_PROGRESS_DELTA,
    GitScanner,
    LocalGitScanner,
    extract_logged_git_hashes,
    format_git_evidence_summary,
    match_commit_to_skills,
)
from backend.app.domains.skills.models import (
    SkillDomain,
    SkillNode,
    SkillProgressLog,
    SkillStatus,
    utcnow,
)
from backend.app.domains.skills.schemas import (
    GitSyncSummary,
    GitUpdatedSkill,
    NextSkillRecommendation,
    SkillLeverageRecommendation,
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


def _resolve_repo_paths(raw_paths: list[str] | None) -> list[Path]:
    """Resolve explicit repo_paths or fall back to configured GIT_SCAN_ROOTS."""
    settings = get_settings()
    if raw_paths is None:
        return settings.resolved_git_scan_roots

    resolved: list[Path] = []
    for raw in raw_paths:
        cleaned = raw.strip()
        if not cleaned:
            continue
        candidate = Path(cleaned).expanduser()
        if not candidate.is_absolute():
            candidate = (REPO_ROOT / candidate).resolve()
        else:
            candidate = candidate.resolve()
        resolved.append(candidate)
    return resolved


def sync_git_telemetry(
    session: Session,
    *,
    repo_paths: list[str] | None = None,
    max_commits: int | None = None,
    scanner: GitScanner | None = None,
) -> GitSyncSummary:
    """Scan local Git repos, match commits to SkillNodes, and log idempotent progress."""
    settings = get_settings()
    roots = _resolve_repo_paths(repo_paths)
    commit_limit = max_commits if max_commits is not None else settings.GIT_SCAN_MAX_COMMITS
    if not roots:
        return GitSyncSummary(
            errors=["No Git scan roots configured (set GIT_SCAN_ROOTS or pass repo_paths)."]
        )

    active_scanner: GitScanner = scanner or LocalGitScanner()
    outcome = active_scanner.scan(roots, max_commits=commit_limit)

    all_nodes = list(session.exec(select(SkillNode)).all())
    if not all_nodes:
        return GitSyncSummary(
            scanned_repos=outcome.scanned_repos,
            commits_inspected=len(outcome.commits),
            errors=outcome.errors,
        )

    existing_git_logs = list(
        session.exec(
            select(SkillProgressLog).where(col(SkillProgressLog.summary).contains("[git:"))
        ).all()
    )
    summaries_by_node: dict[int, list[str]] = defaultdict(list)
    for entry in existing_git_logs:
        summaries_by_node[entry.skill_node_id].append(entry.summary)

    logged_hashes_by_node: dict[int, set[str]] = {
        node_id: extract_logged_git_hashes(summaries)
        for node_id, summaries in summaries_by_node.items()
    }

    matched_commits = 0
    logs_created = 0
    skipped_duplicates = 0
    per_skill_commits: Counter[int] = Counter()
    per_skill_delta: Counter[int] = Counter()
    touched_nodes: dict[int, SkillNode] = {}

    # Process chronological oldest -> newest so last_practiced_at lands on newest commit
    ordered_commits = sorted(outcome.commits, key=lambda c: c.committed_at)
    for commit in ordered_commits:
        matched_nodes = match_commit_to_skills(commit, all_nodes)
        if not matched_nodes:
            continue
        matched_commits += 1
        commit_key = commit.commit_hash.strip().lower()

        for node in matched_nodes:
            if node.id is None:
                continue
            known_hashes = logged_hashes_by_node.setdefault(node.id, set())
            if commit_key in known_hashes:
                skipped_duplicates += 1
                continue

            known_hashes.add(commit_key)
            new_prof = _clamp_proficiency(node.proficiency_level + GIT_COMMIT_PROGRESS_DELTA)
            actual_delta = new_prof - node.proficiency_level
            node.proficiency_level = new_prof
            node.status = _derive_status(new_prof, node.status)
            if node.last_practiced_at is None:
                node.last_practiced_at = commit.committed_at
            else:
                existing_practiced = schedule_service._as_utc(node.last_practiced_at)
                if commit.committed_at > existing_practiced:
                    node.last_practiced_at = commit.committed_at

            log_entry = SkillProgressLog(
                skill_node_id=node.id,
                activity_log_id=None,
                summary=format_git_evidence_summary(commit),
                progress_delta=GIT_COMMIT_PROGRESS_DELTA,
                logged_at=commit.committed_at,
            )
            session.add(node)
            session.add(log_entry)
            touched_nodes[node.id] = node
            per_skill_commits[node.id] += 1
            per_skill_delta[node.id] += actual_delta
            logs_created += 1

    if logs_created > 0:
        session.commit()
        for node in touched_nodes.values():
            session.refresh(node)

    updated_skills = [
        GitUpdatedSkill(
            skill_id=node_id,
            skill_name=node.name,
            commits_matched=per_skill_commits[node_id],
            total_delta=per_skill_delta[node_id],
            new_proficiency=node.proficiency_level,
        )
        for node_id, node in sorted(
            touched_nodes.items(),
            key=lambda item: (-per_skill_commits[item[0]], item[1].name),
        )
    ]

    return GitSyncSummary(
        scanned_repos=outcome.scanned_repos,
        commits_inspected=len(outcome.commits),
        matched_commits=matched_commits,
        logs_created=logs_created,
        skipped_duplicates=skipped_duplicates,
        updated_skills=updated_skills,
        errors=outcome.errors,
    )


def get_skill_leverage(
    session: Session,
    *,
    limit: int = 10,
) -> list[SkillLeverageRecommendation]:
    """Rank missing skills by job-unlock leverage and pair with open schedule windows."""
    bounded_limit = max(1, min(50, limit))
    excluded_statuses = {
        JobPipelineStatus.REJECTED.value,
        JobPipelineStatus.IGNORED.value,
    }
    open_jobs = list(
        session.exec(
            select(JobListing).where(col(JobListing.pipeline_status).notin_(excluded_statuses))
        ).all()
    )

    all_nodes = list(session.exec(select(SkillNode)).all())
    nodes_by_key: dict[str, SkillNode] = {
        normalize_skill_name(n.name).lower(): n for n in all_nodes
    }

    job_unlock_counts: Counter[str] = Counter()
    remote_unlock_counts: Counter[str] = Counter()
    display_names: dict[str, str] = {}

    for job in open_jobs:
        try:
            missing_list = json.loads(job.missing_skills_json or "[]")
        except json.JSONDecodeError:
            missing_list = []
        seen_in_job: set[str] = set()
        for raw_skill in missing_list:
            normalized = normalize_skill_name(str(raw_skill))
            if not normalized:
                continue
            key = normalized.lower()
            if key in seen_in_job:
                continue
            seen_in_job.add(key)
            job_unlock_counts[key] += 1
            if job.is_remote:
                remote_unlock_counts[key] += 1
            display_names.setdefault(key, normalized)

    open_windows = schedule_service.find_open_study_windows(
        session, days_ahead=3, min_duration_minutes=45
    )

    recommendations: list[SkillLeverageRecommendation] = []
    seen_keys: set[str] = set()

    for key, unlocks in job_unlock_counts.items():
        seen_keys.add(key)
        node = nodes_by_key.get(key)
        if node is not None and (
            node.status == SkillStatus.COMPLETED.value or node.proficiency_level >= 100
        ):
            continue

        progress = node.proficiency_level if node is not None else 0
        priority = node.target_priority if node is not None else 3
        skill_name = node.name if node is not None else display_names[key]
        remote_count = remote_unlock_counts[key]
        estimated_hours = round(max(1.0, (100 - progress) * 0.15), 1)
        leverage_score = round(
            (unlocks * 12.0 + remote_count * 4.0 + priority * 1.5) / estimated_hours,
            2,
        )

        recommendations.append(
            SkillLeverageRecommendation(
                skill_id=node.id if node is not None else None,
                skill_name=skill_name,
                jobs_unlocked_count=unlocks,
                current_progress=progress,
                estimated_hours=estimated_hours,
                suggested_window=None,
                leverage_score=leverage_score,
                suggested_start=None,
                suggested_end=None,
                rationale=(
                    f"Unlocks {unlocks} open job(s) ({remote_count} remote); "
                    f"{progress}% proficiency, ~{estimated_hours}h to readiness."
                ),
            )
        )

    for node in all_nodes:
        if node.status == SkillStatus.COMPLETED.value or node.proficiency_level >= 100:
            continue
        key = normalize_skill_name(node.name).lower()
        if key in seen_keys:
            continue
        estimated_hours = round(max(1.0, (100 - node.proficiency_level) * 0.15), 1)
        leverage_score = round((node.target_priority * 1.5) / estimated_hours, 2)
        recommendations.append(
            SkillLeverageRecommendation(
                skill_id=node.id,
                skill_name=node.name,
                jobs_unlocked_count=0,
                current_progress=node.proficiency_level,
                estimated_hours=estimated_hours,
                suggested_window=None,
                leverage_score=leverage_score,
                suggested_start=None,
                suggested_end=None,
                rationale=(
                    f"Tracked skill (priority {node.target_priority}/5, "
                    f"{node.proficiency_level}% proficiency); ~{estimated_hours}h remaining."
                ),
            )
        )

    recommendations.sort(
        key=lambda r: (
            r.jobs_unlocked_count > 0,
            r.leverage_score,
            r.jobs_unlocked_count,
            -r.current_progress,
        ),
        reverse=True,
    )

    top_items = recommendations[:bounded_limit]
    if open_windows:
        for idx, item in enumerate(top_items):
            win_start, win_end, win_label = open_windows[idx % len(open_windows)]
            item.suggested_window = win_label
            item.suggested_start = win_start
            item.suggested_end = win_end
            # Re-validate to run field_validator conversion to Asia/Dhaka
            top_items[idx] = SkillLeverageRecommendation.model_validate(item.model_dump())

    return top_items


def schedule_skill_study_block(
    session: Session,
    *,
    skill_name: str,
    duration_minutes: int = 45,
    start_at: datetime | None = None,
) -> ScheduleBlock:
    """Schedule a flexible study ScheduleBlock for a leveraged skill via schedule service."""
    return schedule_service.schedule_flexible_study_block(
        session,
        skill_name=skill_name,
        duration_minutes=duration_minutes,
        start_at=start_at,
    )


@dataclass(frozen=True)
class SkillWindowSummary:
    """Cross-domain read summary of skill velocity within a UTC window."""

    progress_logs_count: int
    total_progress_delta: int
    git_proof_commits: int
    active_skills_count: int
    top_progressed_skills: list[str]


def get_skill_window_summary(
    session: Session,
    start_utc: datetime,
    end_utc: datetime,
) -> SkillWindowSummary:
    """Summarize SkillProgressLog velocity and Git proof-of-work commits in a UTC window."""
    logs = list(
        session.exec(
            select(SkillProgressLog).where(
                SkillProgressLog.logged_at >= start_utc,
                SkillProgressLog.logged_at < end_utc,
            )
        ).all()
    )
    if not logs:
        return SkillWindowSummary(
            progress_logs_count=0,
            total_progress_delta=0,
            git_proof_commits=0,
            active_skills_count=0,
            top_progressed_skills=[],
        )

    node_ids = {log.skill_node_id for log in logs}
    nodes = list(
        session.exec(select(SkillNode).where(col(SkillNode.id).in_(node_ids))).all()
    )
    names_by_id = {n.id: n.name for n in nodes if n.id is not None}

    delta_by_skill: Counter[str] = Counter()
    git_commits = 0
    for log in logs:
        if "[git:" in log.summary.lower():
            git_commits += 1
        skill_name = names_by_id.get(log.skill_node_id, f"Skill #{log.skill_node_id}")
        delta_by_skill[skill_name] += log.progress_delta

    top_skills = [
        name for name, _delta in sorted(delta_by_skill.items(), key=lambda kv: (-kv[1], kv[0]))[:3]
    ]
    return SkillWindowSummary(
        progress_logs_count=len(logs),
        total_progress_delta=sum(log.progress_delta for log in logs),
        git_proof_commits=git_commits,
        active_skills_count=len(node_ids),
        top_progressed_skills=top_skills,
    )
