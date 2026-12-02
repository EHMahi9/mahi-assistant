from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator

from backend.app.domains.schedule.schemas import to_local_tz
from backend.app.domains.skills.models import SkillDomain, SkillStatus


class SkillNodeCreate(BaseModel):
    """Payload to create a new tracked skill node."""

    name: str = Field(min_length=1, max_length=120)
    domain: SkillDomain
    proficiency_level: int = Field(default=0, ge=0, le=100)
    status: SkillStatus = SkillStatus.NOT_STARTED
    target_priority: int = Field(default=3, ge=1, le=5)


class SkillNodeRead(BaseModel):
    """Serialized skill node."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    domain: SkillDomain
    proficiency_level: int
    status: SkillStatus
    target_priority: int
    last_practiced_at: datetime | None


class SkillProgressCreate(BaseModel):
    """Payload to log progress against a skill node."""

    summary: str = Field(min_length=1, max_length=500)
    progress_delta: int = Field(ge=-100, le=100)
    activity_log_id: int | None = None


class SkillProgressRead(BaseModel):
    """Serialized skill progress log entry."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    skill_node_id: int
    activity_log_id: int | None
    summary: str
    progress_delta: int
    logged_at: datetime


class SkillProgressResponse(BaseModel):
    """Combined response returning the updated skill node and created log."""

    node: SkillNodeRead
    log: SkillProgressRead


class NextSkillRecommendation(BaseModel):
    """Recommended next skill and 45-minute study topic."""

    skill_name: str
    domain: SkillDomain | None = None
    existing_node_id: int | None = None
    proficiency_level: int = 0
    target_priority: int = 3
    remote_job_demand_count: int = 0
    score: float
    suggested_topic: str
    rationale: str


class GitSyncRequest(BaseModel):
    """Optional override payload for local Git telemetry scanning."""

    repo_paths: list[str] | None = None
    max_commits: int | None = Field(default=None, ge=1, le=500)


class GitUpdatedSkill(BaseModel):
    """Per-skill update summary from Git telemetry sync."""

    skill_id: int
    skill_name: str
    commits_matched: int
    total_delta: int
    new_proficiency: int


class GitSyncSummary(BaseModel):
    """Typed summary returned by POST /api/skills/sync-git."""

    scanned_repos: int = 0
    commits_inspected: int = 0
    matched_commits: int = 0
    logs_created: int = 0
    skipped_duplicates: int = 0
    updated_skills: list[GitUpdatedSkill] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)


class SkillLeverageRecommendation(BaseModel):
    """Opportunity-cost ranked skill recommendation with job unlocks and open schedule window."""

    skill_id: int | None = None
    skill_name: str
    jobs_unlocked_count: int
    current_progress: int
    estimated_hours: float
    suggested_window: str | None = None
    leverage_score: float
    suggested_start: datetime | None = None
    suggested_end: datetime | None = None
    rationale: str

    @field_validator("suggested_start", "suggested_end", mode="after")
    @classmethod
    def convert_to_local(cls, value: datetime | None) -> datetime | None:
        """Convert UTC suggested window timestamps to Asia/Dhaka at the API boundary."""
        if value is None:
            return None
        return to_local_tz(value)


class ScheduleSkillBlockRequest(BaseModel):
    """Request payload to schedule a flexible study block for a leveraged skill."""

    skill_name: str = Field(min_length=1, max_length=120)
    duration_minutes: int = Field(default=45, ge=15, le=240)
    start_at: datetime | None = None
