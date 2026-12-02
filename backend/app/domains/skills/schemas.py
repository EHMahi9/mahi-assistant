from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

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
