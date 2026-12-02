import json
import subprocess
from collections.abc import Generator
from datetime import UTC, datetime, time, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlmodel import Session, SQLModel, create_engine, select

from backend.app.core.config import get_settings
from backend.app.core.database import get_session
from backend.app.domains.habits.models import (
    ActivityLog,
    ActivityType,
    CheckInChannel,
    CheckInPrompt,
    FoodLog,
    MealType,
    TriggerType,
)
from backend.app.domains.jobs.models import JobListing, JobPipelineStatus, JobSourcePlatform
from backend.app.domains.schedule.models import (
    BlockStatus,
    RoutineTemplate,
    ScheduleAdjustment,
    ScheduleBlock,
)
from backend.app.domains.skills.models import (
    SkillDomain,
    SkillNode,
    SkillProgressLog,
    SkillStatus,
)
from backend.app.main import app


@pytest.fixture
def db_session(tmp_path: Path) -> Generator[Session, None, None]:
    """Provide an isolated SQLite database session with foreign keys enabled."""
    db_file = tmp_path / "test_phase8.db"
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
    """Provide a FastAPI TestClient wired to the isolated DB with scheduler disabled."""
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


def _init_git_repo(repo_dir: Path) -> None:
    """Create a real local Git repo with a commit containing Python/FastAPI/Pytest and .env."""
    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "-C", str(repo_dir), "init"], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(repo_dir), "config", "user.name", "Test Engineer"],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "-C", str(repo_dir), "config", "user.email", "engineer@example.test"],
        check=True,
        capture_output=True,
    )

    (repo_dir / "main.py").write_text(
        "from fastapi import FastAPI\napp = FastAPI()\n", encoding="utf-8"
    )
    (repo_dir / "test_api.py").write_text("def test_ok(): assert True\n", encoding="utf-8")
    (repo_dir / ".env").write_text(
        "GEMINI_API_KEY=AIzaFakeSecretValue1234567890\n", encoding="utf-8"
    )

    subprocess.run(["git", "-C", str(repo_dir), "add", "."], check=True, capture_output=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(repo_dir),
            "commit",
            "-m",
            "feat: build FastAPI endpoint and tests API_KEY=super_secret_token",
        ],
        check=True,
        capture_output=True,
    )


def test_git_telemetry_sync_idempotency_and_safety(
    client: TestClient,
    db_session: Session,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Syncing local Git repos logs matched skills idempotently and redacts secrets."""
    repo_dir = tmp_path / "sample-api"
    _init_git_repo(repo_dir)

    non_git_dir = tmp_path / "plain-folder"
    non_git_dir.mkdir()
    missing_dir = tmp_path / "does-not-exist"

    db_session.add_all(
        [
            SkillNode(name="Python", domain=SkillDomain.BACKEND.value, proficiency_level=40),
            SkillNode(name="FastAPI", domain=SkillDomain.BACKEND.value, proficiency_level=20),
            SkillNode(name="Pytest", domain=SkillDomain.BACKEND.value, proficiency_level=10),
            SkillNode(name="Rust", domain=SkillDomain.SYSTEMS.value, proficiency_level=5),
        ]
    )
    db_session.commit()

    monkeypatch.setenv("GIT_SCAN_ROOTS", f"{repo_dir},{non_git_dir},{missing_dir}")
    get_settings.cache_clear()

    first_resp = client.post("/api/skills/sync-git")
    assert first_resp.status_code == 200
    first = first_resp.json()

    assert first["scanned_repos"] == 1
    assert first["commits_inspected"] == 1
    assert first["matched_commits"] == 1
    assert first["logs_created"] == 3
    assert first["skipped_duplicates"] == 0
    assert len(first["errors"]) == 2  # skipped non-git & missing cleanly

    updated_names = {item["skill_name"]: item for item in first["updated_skills"]}
    assert set(updated_names.keys()) == {"Python", "FastAPI", "Pytest"}
    assert updated_names["FastAPI"]["new_proficiency"] == 23
    assert updated_names["Python"]["new_proficiency"] == 43
    assert updated_names["Pytest"]["new_proficiency"] == 13

    rust_node = db_session.exec(select(SkillNode).where(SkillNode.name == "Rust")).one()
    assert rust_node.proficiency_level == 5

    logs = list(db_session.exec(select(SkillProgressLog)).all())
    assert len(logs) == 3
    for entry in logs:
        assert "[git:" in entry.summary
        assert "super_secret_token" not in entry.summary
        assert "AIzaFakeSecretValue" not in entry.summary
        assert ".env" not in entry.summary

    # Second sync must be strictly idempotent
    second_resp = client.post("/api/skills/sync-git")
    assert second_resp.status_code == 200
    second = second_resp.json()
    assert second["logs_created"] == 0
    assert second["skipped_duplicates"] == 3
    assert second["updated_skills"] == []


def test_skill_leverage_ranking_and_study_scheduling(
    client: TestClient,
    db_session: Session,
) -> None:
    """Skill-leverage ranks missing job skills by ROI and schedules into an open Dhaka window."""
    docker_node = SkillNode(
        name="Docker",
        domain=SkillDomain.SYSTEMS.value,
        proficiency_level=40,
        status=SkillStatus.LEARNING.value,
        target_priority=4,
    )
    k8s_node = SkillNode(
        name="Kubernetes",
        domain=SkillDomain.SYSTEMS.value,
        proficiency_level=0,
        status=SkillStatus.NOT_STARTED.value,
        target_priority=3,
    )
    done_node = SkillNode(
        name="Git",
        domain=SkillDomain.CS_CORE.value,
        proficiency_level=100,
        status=SkillStatus.COMPLETED.value,
        target_priority=5,
    )
    db_session.add_all([docker_node, k8s_node, done_node])
    db_session.commit()

    db_session.add_all(
        [
            JobListing(
                source_platform=JobSourcePlatform.LINKEDIN.value,
                title="Backend Engineer",
                company="RemoteCo",
                location_or_mode="Remote",
                is_remote=True,
                url="https://example.test/job/1",
                required_skills_json=json.dumps(["Python", "Docker"]),
                match_score=80,
                missing_skills_json=json.dumps(["Docker"]),
                pipeline_status=JobPipelineStatus.NEW.value,
            ),
            JobListing(
                source_platform=JobSourcePlatform.JOB_BOARD.value,
                title="Platform Engineer",
                company="CloudCorp",
                location_or_mode="Dhaka Hybrid",
                is_remote=False,
                url="https://example.test/job/2",
                required_skills_json=json.dumps(["Docker", "Kubernetes"]),
                match_score=60,
                missing_skills_json=json.dumps(["Docker", "Kubernetes"]),
                pipeline_status=JobPipelineStatus.NOTIFIED.value,
            ),
            JobListing(
                source_platform=JobSourcePlatform.EMAIL.value,
                title="Rejected Rust Role",
                company="OldCo",
                location_or_mode="Remote",
                is_remote=True,
                url="https://example.test/job/3",
                required_skills_json=json.dumps(["Rust"]),
                match_score=40,
                missing_skills_json=json.dumps(["Rust"]),
                pipeline_status=JobPipelineStatus.REJECTED.value,
            ),
        ]
    )

    # Occupy early morning 08:00-10:00 BDT via RoutineTemplate for today & tomorrow
    settings = get_settings()
    today_wd = datetime.now(settings.tz).weekday()
    tomorrow_wd = (today_wd + 1) % 7
    db_session.add_all(
        [
            RoutineTemplate(
                title="Morning Class",
                day_of_week=today_wd,
                start_time="08:00",
                end_time="10:00",
                category="academic",
                flexible=False,
                is_active=True,
            ),
            RoutineTemplate(
                title="Tomorrow Class",
                day_of_week=tomorrow_wd,
                start_time="08:00",
                end_time="10:00",
                category="academic",
                flexible=False,
                is_active=True,
            ),
        ]
    )
    db_session.commit()

    resp = client.get("/api/skills/leverage")
    assert resp.status_code == 200
    items = resp.json()

    names = [item["skill_name"] for item in items]
    assert "Git" not in names
    assert "Rust" not in names
    assert names[0] == "Docker"
    assert items[0]["jobs_unlocked_count"] == 2
    assert items[0]["current_progress"] == 40
    assert items[0]["estimated_hours"] == 9.0
    assert items[0]["suggested_window"] is not None
    assert "BDT" in items[0]["suggested_window"]
    assert items[0]["suggested_start"].endswith("+06:00")

    # Schedule optional 45-minute study block for Docker
    sched_resp = client.post(
        "/api/skills/leverage/schedule",
        json={"skill_name": "Docker", "duration_minutes": 45},
    )
    assert sched_resp.status_code == 201
    block = sched_resp.json()
    assert block["title"] == "Skill Study: Docker"
    assert block["category"] == "study"
    assert block["flexible"] is True
    assert block["scheduled_start"].endswith("+06:00")


def test_weekly_engineering_postmortem_and_clamping(
    client: TestClient,
    db_session: Session,
) -> None:
    """Post-mortem aggregates cross-domain stats in Asia/Dhaka and clamps days to 1..90."""
    settings = get_settings()
    today_local = datetime.now(settings.tz).date()

    def _utc_at(days_ago: int, hour: int, minute: int = 0) -> datetime:
        local_day = today_local - timedelta(days=days_ago)
        return datetime.combine(local_day, time(hour, minute), tzinfo=settings.tz).astimezone(UTC)

    completed_1 = ScheduleBlock(
        title="Algorithms Study",
        category="study",
        scheduled_start=_utc_at(1, 9, 0),
        scheduled_end=_utc_at(1, 10, 0),
        status=BlockStatus.COMPLETED.value,
        flexible=True,
    )
    completed_2 = ScheduleBlock(
        title="DIU OS Class",
        category="academic",
        scheduled_start=_utc_at(2, 11, 0),
        scheduled_end=_utc_at(2, 12, 30),
        status=BlockStatus.COMPLETED.value,
        flexible=False,
    )
    missed_1 = ScheduleBlock(
        title="System Design",
        category="study",
        scheduled_start=_utc_at(1, 14, 0),
        scheduled_end=_utc_at(1, 15, 0),
        status=BlockStatus.MISSED.value,
        flexible=True,
    )
    rescheduled_1 = ScheduleBlock(
        title="Backend Build",
        category="study",
        scheduled_start=_utc_at(0, 14, 30),
        scheduled_end=_utc_at(0, 15, 30),
        status=BlockStatus.RESCHEDULED.value,
        flexible=True,
    )
    # Outside 7-day window (20 days ago)
    old_block = ScheduleBlock(
        title="Old Lecture",
        category="academic",
        scheduled_start=_utc_at(20, 10, 0),
        scheduled_end=_utc_at(20, 11, 0),
        status=BlockStatus.COMPLETED.value,
        flexible=False,
    )
    db_session.add_all([completed_1, completed_2, missed_1, rescheduled_1, old_block])
    db_session.commit()
    db_session.refresh(rescheduled_1)

    db_session.add(
        ScheduleAdjustment(
            schedule_block_id=rescheduled_1.id,  # type: ignore[arg-type]
            old_start=_utc_at(0, 14, 0),
            old_end=_utc_at(0, 15, 0),
            new_start=_utc_at(0, 14, 30),
            new_end=_utc_at(0, 15, 30),
            reason="Overran lunch",
            created_at=_utc_at(0, 13, 50),
        )
    )

    db_session.add_all(
        [
            FoodLog(
                meal_type=MealType.LUNCH.value,
                items_summary="Rice and chicken",
                eaten_at=_utc_at(1, 13, 30),
            ),
            ActivityLog(
                activity_type=ActivityType.CODING.value,
                details="Implemented Phase 8 endpoints",
                started_at=_utc_at(1, 16, 0),
                duration_minutes=90,
            ),
            ActivityLog(
                activity_type=ActivityType.GAMING.value,
                details="Valorant match",
                started_at=_utc_at(2, 22, 0),
                duration_minutes=120,
            ),
            CheckInPrompt(
                trigger_type=TriggerType.SCHEDULED.value,
                prompt_text="Afternoon check-in",
                channel=CheckInChannel.DESKTOP_UI.value,
                asked_at=_utc_at(1, 14, 30),
                raw_response="Coded 90m",
                responded_at=_utc_at(1, 14, 35),
            ),
            CheckInPrompt(
                trigger_type=TriggerType.MEAL_CHECK.value,
                prompt_text="Evening check-in",
                channel=CheckInChannel.TELEGRAM_BOT.value,
                asked_at=_utc_at(2, 21, 0),
                raw_response=None,
                responded_at=None,
            ),
        ]
    )

    py_node = SkillNode(name="Python", domain=SkillDomain.BACKEND.value, proficiency_level=63)
    db_session.add(py_node)
    db_session.commit()
    db_session.refresh(py_node)

    db_session.add_all(
        [
            SkillProgressLog(
                skill_node_id=py_node.id,  # type: ignore[arg-type]
                summary="Manual study session",
                progress_delta=10,
                logged_at=_utc_at(2, 18, 0),
            ),
            SkillProgressLog(
                skill_node_id=py_node.id,  # type: ignore[arg-type]
                summary="[git:deadbeef1234] mahi-assistant: feat: add telemetry",
                progress_delta=3,
                logged_at=_utc_at(1, 17, 0),
            ),
        ]
    )
    db_session.commit()

    resp = client.get("/api/schedule/postmortem")
    assert resp.status_code == 200
    pm = resp.json()

    assert pm["lookback_days"] == 7
    assert pm["schedule"]["planned_blocks"] == 4
    assert pm["schedule"]["completed_blocks"] == 2
    assert pm["schedule"]["missed_blocks"] == 1
    assert pm["schedule"]["rescheduled_blocks"] == 1
    assert pm["schedule"]["completion_rate_pct"] == 50.0
    assert pm["schedule"]["total_adjustments"] == 1
    assert pm["schedule"]["total_shift_minutes"] == 30
    assert pm["schedule"]["most_shifted_hour_window"] == "14:00–16:00 BDT"

    assert pm["habits"]["food_logs_count"] == 1
    assert pm["habits"]["activity_logs_count"] == 2
    assert pm["habits"]["total_activity_minutes"] == 210
    assert pm["habits"]["checkins_sent"] == 2
    assert pm["habits"]["checkins_responded"] == 1
    assert pm["habits"]["checkin_response_rate_pct"] == 50.0
    assert pm["habits"]["heaviest_activity_day"] is not None

    assert pm["skills"]["progress_logs_count"] == 2
    assert pm["skills"]["total_progress_delta"] == 13
    assert pm["skills"]["git_proof_commits"] == 1
    assert pm["skills"]["active_skills_count"] == 1
    assert pm["skills"]["top_progressed_skills"] == ["Python"]
    assert len(pm["recommendations"]) >= 2

    # Verify days clamping (0 -> 1, 999 -> 90 including the 20-day-old block)
    low_resp = client.get("/api/schedule/postmortem?days=0")
    assert low_resp.status_code == 200
    assert low_resp.json()["lookback_days"] == 1

    high_resp = client.get("/api/schedule/postmortem?days=999")
    assert high_resp.status_code == 200
    high_pm = high_resp.json()
    assert high_pm["lookback_days"] == 90
    assert high_pm["schedule"]["planned_blocks"] == 5
