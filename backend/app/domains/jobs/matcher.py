import re
from dataclasses import dataclass

from backend.app.domains.skills.models import SkillNode, SkillStatus

REMOTE_ALERT_THRESHOLD = 70

COMMON_TECH_SKILLS: tuple[str, ...] = (
    "Python",
    "FastAPI",
    "Django",
    "Flask",
    "SQL",
    "PostgreSQL",
    "SQLite",
    "Docker",
    "Kubernetes",
    "Linux",
    "Git",
    "TypeScript",
    "JavaScript",
    "React",
    "Next.js",
    "Node.js",
    "Redis",
    "GraphQL",
    "REST",
    "AWS",
    "GCP",
    "Terraform",
    "CI/CD",
    "Pytest",
    "Rust",
    "Go",
    "C++",
    "Cybersecurity",
    "Networking",
)

SKILL_ALIASES: dict[str, str] = {
    "postgres": "PostgreSQL",
    "postgresql": "PostgreSQL",
    "nextjs": "Next.js",
    "next.js": "Next.js",
    "nodejs": "Node.js",
    "node.js": "Node.js",
    "ts": "TypeScript",
    "js": "JavaScript",
    "k8s": "Kubernetes",
    "ci/cd": "CI/CD",
    "golang": "Go",
}


@dataclass(frozen=True)
class JobMatchResult:
    """Computed skill match result for a job listing."""

    required_skills: list[str]
    missing_skills: list[str]
    match_score: int
    should_notify_remote: bool


def normalize_skill_name(raw: str) -> str:
    """Normalize a skill name using known canonical aliases."""
    cleaned = raw.strip()
    if not cleaned:
        return ""
    alias = SKILL_ALIASES.get(cleaned.lower())
    return alias if alias is not None else cleaned


def extract_required_skills(
    explicit_skills: list[str],
    description_text: str | None,
    known_skill_names: list[str],
) -> list[str]:
    """Combine explicit required skills with skills extracted from description_text."""
    seen: dict[str, str] = {}

    for raw in explicit_skills:
        norm = normalize_skill_name(raw)
        if norm and norm.lower() not in seen:
            seen[norm.lower()] = norm

    if description_text:
        vocabulary = list(dict.fromkeys([*COMMON_TECH_SKILLS, *known_skill_names]))
        for candidate in vocabulary:
            norm = normalize_skill_name(candidate)
            if not norm or norm.lower() in seen:
                continue
            pattern = rf"(?<![A-Za-z0-9]){re.escape(candidate)}(?![A-Za-z0-9])"
            if re.search(pattern, description_text, flags=re.IGNORECASE):
                seen[norm.lower()] = norm

    return list(seen.values())


def score_job_against_skills(
    *,
    explicit_skills: list[str],
    description_text: str | None,
    is_remote: bool,
    skill_nodes: list[SkillNode],
) -> JobMatchResult:
    """Score a job listing (0-100) against tracked SkillNodes and flag remote high matches."""
    nodes_by_key: dict[str, SkillNode] = {
        normalize_skill_name(node.name).lower(): node for node in skill_nodes
    }
    required_skills = extract_required_skills(
        explicit_skills,
        description_text,
        [node.name for node in skill_nodes],
    )

    if not required_skills:
        match_score = 50
        return JobMatchResult(
            required_skills=[],
            missing_skills=[],
            match_score=match_score,
            should_notify_remote=is_remote and match_score >= REMOTE_ALERT_THRESHOLD,
        )

    matched_proficiencies: list[int] = []
    missing_skills: list[str] = []

    for skill in required_skills:
        node = nodes_by_key.get(skill.lower())
        if (
            node is not None
            and (node.proficiency_level >= 20 or node.status != SkillStatus.NOT_STARTED.value)
        ):
            matched_proficiencies.append(node.proficiency_level)
        else:
            missing_skills.append(skill)

    coverage = len(matched_proficiencies) / len(required_skills)
    if matched_proficiencies:
        avg_proficiency = sum(matched_proficiencies) / len(matched_proficiencies)
        raw_score = coverage * (85.0 + 15.0 * (avg_proficiency / 100.0))
    else:
        raw_score = 0.0

    match_score = max(0, min(100, round(raw_score)))
    return JobMatchResult(
        required_skills=required_skills,
        missing_skills=missing_skills,
        match_score=match_score,
        should_notify_remote=is_remote and match_score >= REMOTE_ALERT_THRESHOLD,
    )
