from collections.abc import Generator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlmodel import Session, SQLModel, create_engine

from backend.app.core.config import get_settings
from backend.app.core.database import get_session
from backend.app.domains.jobs import service as jobs_service
from backend.app.domains.jobs.models import (
    JobListing,
    JobPipelineStatus,
    JobSourcePlatform,
    UserProfile,
)
from backend.app.domains.jobs.schemas import (
    GeneratedPacketPayload,
    JobIngestRequest,
    UserProfileUpsert,
)
from backend.app.main import app


class FakePacketGenerator:
    """Deterministic in-memory ApplicationPacketGenerator for tests (zero network calls)."""

    def __init__(self, payload: GeneratedPacketPayload | None = None) -> None:
        self.calls: int = 0
        self._payload = payload or GeneratedPacketPayload(
            tailored_resume_md="# Mahi\n- Built FastAPI & Python backend services.",
            cover_letter_text="Dear Hiring Team, I am excited to apply.",
            screening_answers={"Why remote?": "Strong async communication habits."},
            missing_info_flags=[
                "Expected monthly compensation (not in UserProfile)",
                "Earliest full-time start date (not in UserProfile)",
            ],
        )

    def generate(self, profile: UserProfile, job: JobListing) -> GeneratedPacketPayload:
        self.calls += 1
        assert profile.full_name
        assert job.title
        return self._payload


@pytest.fixture
def db_session(tmp_path: Path) -> Generator[Session, None, None]:
    """Provide an isolated SQLite database session with foreign keys enabled."""
    db_file = tmp_path / "test_skills_jobs.db"
    test_engine = create_engine(
        f"sqlite:///{db_file.as_posix()}",
        connect_args={"check_same_thread": False},
    )

    @event.listens_for(test_engine, "connect")
    def _fk_pragma(dbapi_conn: object, _record: object) -> None:
        cursor = dbapi_conn.cursor()  # type: ignore[attr-defined]
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    SQLModel.metadata.create_all(test_engine)
    with Session(test_engine) as session:
        yield session
    test_engine.dispose()


@pytest.fixture
def client(
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> Generator[TestClient, None, None]:
    """Provide a FastAPI TestClient wired to the isolated test DB with scheduler disabled."""
    monkeypatch.setenv("SCHEDULER_ENABLED", "false")
    monkeypatch.setenv("OWNER_API_TOKEN", "test-owner-token")
    get_settings.cache_clear()

    def _override_session() -> Generator[Session, None, None]:
        yield db_session

    app.dependency_overrides[get_session] = _override_session
    with TestClient(app, headers={"Authorization": "Bearer test-owner-token"}) as test_client:
        yield test_client
    app.dependency_overrides.clear()
    get_settings.cache_clear()


def test_skill_creation_and_clamped_progress_logging(client: TestClient) -> None:
    """Creating a skill node and logging progress clamps proficiency to 0..100."""
    create_resp = client.post(
        "/api/skills/nodes",
        json={
            "name": "FastAPI",
            "domain": "backend",
            "proficiency_level": 75,
            "target_priority": 5,
        },
    )
    assert create_resp.status_code == 201
    node = create_resp.json()
    assert node["name"] == "FastAPI"
    assert node["proficiency_level"] == 75
    assert node["status"] == "learning"

    # Duplicate name (case-insensitive) should return 409
    dup_resp = client.post(
        "/api/skills/nodes",
        json={"name": "fastapi", "domain": "backend"},
    )
    assert dup_resp.status_code == 409

    # Positive delta exceeding 100 clamps to 100 and marks completed
    prog_up = client.post(
        f"/api/skills/nodes/{node['id']}/progress",
        json={"summary": "Built Phase 4 APIs", "progress_delta": 50},
    )
    assert prog_up.status_code == 200
    up_data = prog_up.json()
    assert up_data["node"]["proficiency_level"] == 100
    assert up_data["node"]["status"] == "completed"
    assert up_data["node"]["last_practiced_at"] is not None

    # Negative delta below 0 clamps to 0
    prog_down = client.post(
        f"/api/skills/nodes/{node['id']}/progress",
        json={"summary": "Reset self-assessment", "progress_delta": -100},
    )
    assert prog_down.status_code == 200
    assert prog_down.json()["node"]["proficiency_level"] == 0


@pytest.mark.asyncio
async def test_job_ingestion_remote_priority_and_notification(db_session: Session) -> None:
    """Remote + high-match job scores >= 70 and triggers alert; non-remote does not."""
    # Seed user skills via API or direct service
    from backend.app.domains.skills import service as skills_service
    from backend.app.domains.skills.models import SkillDomain
    from backend.app.domains.skills.schemas import SkillNodeCreate

    skills_service.create_skill_node(
        db_session,
        SkillNodeCreate(
            name="Python",
            domain=SkillDomain.BACKEND,
            proficiency_level=90,
            target_priority=5,
        ),
    )
    skills_service.create_skill_node(
        db_session,
        SkillNodeCreate(
            name="FastAPI",
            domain=SkillDomain.BACKEND,
            proficiency_level=85,
            target_priority=5,
        ),
    )
    skills_service.create_skill_node(
        db_session,
        SkillNodeCreate(
            name="PostgreSQL",
            domain=SkillDomain.BACKEND,
            proficiency_level=80,
            target_priority=4,
        ),
    )

    alerts: list[tuple[int, str]] = []

    async def fake_notify(job_id: int, text: str) -> None:
        alerts.append((job_id, text))

    # 1. Remote job with 3/4 matching skills -> score >= 70, missing Docker, triggers alert
    remote_job = await jobs_service.ingest_job_listing(
        db_session,
        JobIngestRequest(
            source_platform=JobSourcePlatform.LINKEDIN,
            title="Junior Backend Engineer",
            company="RemoteCorp",
            location_or_mode="Remote (Worldwide)",
            is_remote=True,
            url="https://example.com/jobs/remote-1",
            description_text="Looking for Python, FastAPI, PostgreSQL, and Docker experience.",
        ),
        notify_fn=fake_notify,
    )
    assert remote_job.match_score >= 70
    assert "Docker" in remote_job.missing_skills_json
    assert remote_job.pipeline_status == JobPipelineStatus.NOTIFIED.value
    assert len(alerts) == 1
    assert alerts[0][0] == remote_job.id

    # 2. Onsite job with same skills -> score >= 70, but is_remote=False so NO remote alert
    onsite_job = await jobs_service.ingest_job_listing(
        db_session,
        JobIngestRequest(
            source_platform=JobSourcePlatform.JOB_BOARD,
            title="Onsite Backend Engineer",
            company="LocalCorp",
            location_or_mode="Dhaka (Onsite)",
            is_remote=False,
            url="https://example.com/jobs/onsite-1",
            required_skills=["Python", "FastAPI", "PostgreSQL", "Docker"],
        ),
        notify_fn=fake_notify,
    )
    assert onsite_job.match_score >= 70
    assert onsite_job.pipeline_status == JobPipelineStatus.NEW.value
    assert len(alerts) == 1  # Unchanged


@pytest.mark.asyncio
async def test_what_to_learn_next_surfaces_frequent_missing_skill(
    db_session: Session,
    client: TestClient,
) -> None:
    """GET /api/skills/next ranks missing skills from high-match remote jobs highest."""
    from backend.app.domains.skills import service as skills_service
    from backend.app.domains.skills.models import SkillDomain
    from backend.app.domains.skills.schemas import SkillNodeCreate

    skills_service.create_skill_node(
        db_session,
        SkillNodeCreate(
            name="Python",
            domain=SkillDomain.BACKEND,
            proficiency_level=90,
            target_priority=5,
        ),
    )
    skills_service.create_skill_node(
        db_session,
        SkillNodeCreate(
            name="FastAPI",
            domain=SkillDomain.BACKEND,
            proficiency_level=85,
            target_priority=5,
        ),
    )
    skills_service.create_skill_node(
        db_session,
        SkillNodeCreate(
            name="SQL",
            domain=SkillDomain.BACKEND,
            proficiency_level=80,
            target_priority=4,
        ),
    )

    async def noop_notify(_job_id: int, _text: str) -> None:
        return None

    # Two high-match remote jobs both missing Docker (and one also missing Redis)
    await jobs_service.ingest_job_listing(
        db_session,
        JobIngestRequest(
            source_platform=JobSourcePlatform.LINKEDIN,
            title="Backend Dev 1",
            company="Alpha",
            location_or_mode="Remote",
            is_remote=True,
            url="https://example.com/1",
            required_skills=["Python", "FastAPI", "SQL", "Docker"],
        ),
        notify_fn=noop_notify,
    )
    await jobs_service.ingest_job_listing(
        db_session,
        JobIngestRequest(
            source_platform=JobSourcePlatform.JOB_BOARD,
            title="Backend Dev 2",
            company="Beta",
            location_or_mode="Remote",
            is_remote=True,
            url="https://example.com/2",
            required_skills=["Python", "FastAPI", "SQL", "Docker"],
        ),
        notify_fn=noop_notify,
    )

    resp = client.get("/api/skills/next")
    assert resp.status_code == 200
    rec = resp.json()
    assert rec is not None
    assert rec["skill_name"] == "Docker"
    assert rec["remote_job_demand_count"] == 2
    assert "45-min" in rec["suggested_topic"]


def test_approve_job_generates_packet_idempotently(
    db_session: Session,
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Approving a job generates ApplicationPacket, preserves flags, and is idempotent."""
    # Upsert verified UserProfile via API
    profile_resp = client.put(
        "/api/jobs/profile",
        json=UserProfileUpsert(
            full_name="Mahi",
            headline="CS Undergrad & Backend Developer",
            education=[{"institution": "DIU", "degree": "BSc in CSE"}],
            projects=[{"name": "mahi-assistant", "stack": ["Python", "FastAPI"]}],
            skills_summary=["Python", "FastAPI", "SQL"],
            links={"github": "https://github.com/example"},
            voice_style_guide="Concise, direct, factual; never invent metrics.",
        ).model_dump(),
    )
    assert profile_resp.status_code == 200

    # Ingest a job via API
    ingest_resp = client.post(
        "/api/jobs/ingest",
        json={
            "source_platform": "linkedin",
            "title": "Python Backend Intern",
            "company": "Acme Remote",
            "location_or_mode": "Remote",
            "is_remote": True,
            "url": "https://example.com/jobs/intern",
            "required_skills": ["Python", "FastAPI"],
        },
    )
    assert ingest_resp.status_code == 201
    job_id = ingest_resp.json()["id"]

    fake_gen = FakePacketGenerator()
    monkeypatch.setattr(jobs_service, "GeminiPacketGenerator", lambda: fake_gen)

    # First approve -> calls generator once, sets status=packet_ready
    approve_resp_1 = client.post(f"/api/jobs/{job_id}/approve")
    assert approve_resp_1.status_code == 200
    packet_1 = approve_resp_1.json()
    assert packet_1["job_listing_id"] == job_id
    assert "Mahi" in packet_1["tailored_resume_md"]
    assert len(packet_1["missing_info_flags"]) == 2
    assert fake_gen.calls == 1

    # Second approve (idempotent) -> returns same packet without calling generator again
    approve_resp_2 = client.post(f"/api/jobs/{job_id}/approve")
    assert approve_resp_2.status_code == 200
    packet_2 = approve_resp_2.json()
    assert packet_2["id"] == packet_1["id"]
    assert fake_gen.calls == 1

    # Verify job status is packet_ready and GET /packet returns it
    jobs_list = client.get("/api/jobs/", params={"remote_only": True}).json()
    assert len(jobs_list) == 1
    assert jobs_list[0]["pipeline_status"] == "packet_ready"

    get_packet_resp = client.get(f"/api/jobs/{job_id}/packet")
    assert get_packet_resp.status_code == 200
    assert get_packet_resp.json()["id"] == packet_1["id"]
