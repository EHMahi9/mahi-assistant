import json
import subprocess
import sys
from collections.abc import Generator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlmodel import Session, SQLModel, create_engine

from backend.app import mcp_server
from backend.app.connectors.application_runner import (
    EmailDispatchResult,
    WebApplicationResult,
)
from backend.app.core.config import get_settings
from backend.app.core.database import get_session
from backend.app.core.firewall import (
    ActionTier,
    FirewallPolicyError,
    TrustLevel,
    classify_content_trust,
    enforce_action_policy,
)
from backend.app.domains.habits import service as habits_service
from backend.app.domains.habits.models import ActivityType, MealType
from backend.app.domains.habits.schemas import (
    ParsedActivityItem,
    ParsedCheckIn,
    ParsedMealItem,
)
from backend.app.domains.inbox.models import (
    ConnectedAccount,
    EventCategory,
    Platform,
    SourceType,
    UnifiedEvent,
)
from backend.app.domains.jobs import service as jobs_service
from backend.app.domains.jobs.models import (
    ApplicationPacket,
    JobListing,
    JobPipelineStatus,
    JobSourcePlatform,
    UserProfile,
)
from backend.app.domains.jobs.routes import get_email_dispatcher, get_playwright_runner
from backend.app.domains.jobs.schemas import GeneratedPacketPayload
from backend.app.domains.schedule.models import BlockStatus, ScheduleBlock
from backend.app.domains.skills.models import SkillDomain, SkillNode, SkillStatus
from backend.app.main import app


class _FakePacketGenerator:
    def generate(self, profile: UserProfile, job: JobListing) -> GeneratedPacketPayload:
        return GeneratedPacketPayload(
            tailored_resume_md=f"# {profile.full_name}\n\n- Python, FastAPI",
            cover_letter_text=f"Dear {job.company}, applying for {job.title}.",
            screening_answers={},
            missing_info_flags=[],
        )


class _FakePlaywrightRunner:
    def __init__(self) -> None:
        self.calls: list[str] = []

    async def run_assisted_fill(
        self,
        url: str,
        *,
        resume_pdf_path: Path,
        profile: UserProfile,
        packet: ApplicationPacket,
        headless: bool,
    ) -> WebApplicationResult:
        self.calls.append(url)
        return WebApplicationResult(
            filled_fields={"full_name": profile.full_name},
            attached_resume=True,
            paused_for_review=True,
        )


class _FakeEmailDispatcher:
    def __init__(self) -> None:
        self.calls: list[str] = []

    async def send_application_email(
        self,
        *,
        to_email: str,
        subject: str,
        body: str,
        attachment_path: Path,
    ) -> EmailDispatchResult:
        self.calls.append(to_email)
        return EmailDispatchResult(message_id="msg-fw-1", recipient_email=to_email)


class _FakeCheckInParser:
    def parse(self, text: str, reference_time_local: datetime) -> ParsedCheckIn:
        return ParsedCheckIn(
            meals=[
                ParsedMealItem(
                    meal_type=MealType.LUNCH,
                    items_summary=f"Meal from: {text}",
                    eaten_at_local=reference_time_local,
                )
            ],
            activities=[
                ParsedActivityItem(
                    activity_type=ActivityType.STUDY,
                    details="Studied MCP & Zero-Trust Firewall",
                    started_at_local=reference_time_local - timedelta(minutes=30),
                    ended_at_local=reference_time_local,
                    duration_minutes=30,
                )
            ],
            recommended_next_action="Take a 5-minute hydration break.",
        )


@pytest.fixture
def db_session(tmp_path: Path) -> Generator[Session, None, None]:
    """Provide an isolated SQLite database session with foreign keys enabled."""
    db_file = tmp_path / "test_firewall_mcp.db"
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
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Generator[tuple[TestClient, _FakePlaywrightRunner, _FakeEmailDispatcher], None, None]:
    """Provide a FastAPI TestClient wired to isolated DB and fake runners."""
    monkeypatch.setenv("SCHEDULER_ENABLED", "false")
    monkeypatch.setenv("OWNER_API_TOKEN", "test-owner-token")
    monkeypatch.setenv("APPLICATION_EXPORTS_DIR", str(tmp_path / "exports"))
    monkeypatch.setenv("ALLOW_GMAIL_AUTO_SEND", "false")
    monkeypatch.setenv("FIREWALL_STRICT_MODE", "true")
    get_settings.cache_clear()

    fake_playwright = _FakePlaywrightRunner()
    fake_email = _FakeEmailDispatcher()

    def _override_session() -> Generator[Session, None, None]:
        yield db_session

    app.dependency_overrides[get_session] = _override_session
    app.dependency_overrides[get_playwright_runner] = lambda: fake_playwright
    app.dependency_overrides[get_email_dispatcher] = lambda: fake_email
    with TestClient(app, headers={"Authorization": "Bearer test-owner-token"}) as test_client:
        yield test_client, fake_playwright, fake_email
    app.dependency_overrides.clear()
    get_settings.cache_clear()


@pytest.mark.parametrize(
    ("source_type", "platform", "expected"),
    [
        ("email_diu", None, TrustLevel.UNTRUSTED_EXTERNAL),
        ("email_personal", None, TrustLevel.UNTRUSTED_EXTERNAL),
        ("chat_group", "whatsapp", TrustLevel.UNTRUSTED_EXTERNAL),
        ("chat_dm", "telegram", TrustLevel.UNTRUSTED_EXTERNAL),
        ("channel_post", "telegram", TrustLevel.UNTRUSTED_EXTERNAL),
        ("scraped_job_description", "job_board", TrustLevel.UNTRUSTED_EXTERNAL),
        (None, "linkedin", TrustLevel.UNTRUSTED_EXTERNAL),
        (None, None, TrustLevel.UNTRUSTED_EXTERNAL),
        ("trusted_user", None, TrustLevel.TRUSTED_USER),
        ("desktop_ui", "manual", TrustLevel.TRUSTED_USER),
    ],
)
def test_classify_content_trust(
    source_type: str | None,
    platform: str | None,
    expected: TrustLevel,
) -> None:
    """External ingested items and scraped job descriptions default to UNTRUSTED_EXTERNAL."""
    assert classify_content_trust(source_type=source_type, platform=platform) == expected


def test_enforce_action_policy_gates_untrusted_external_side_effects(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Firewall blocks unapproved EXTERNAL_SIDE_EFFECT on untrusted content in strict mode."""
    monkeypatch.setenv("FIREWALL_STRICT_MODE", "true")
    get_settings.cache_clear()

    with pytest.raises(FirewallPolicyError, match="Explicit user approval is required"):
        enforce_action_policy(
            ActionTier.EXTERNAL_SIDE_EFFECT,
            TrustLevel.UNTRUSTED_EXTERNAL,
            has_explicit_approval=False,
            reason="Send application email from scraped posting",
        )

    # Allowed when explicit approval is granted
    enforce_action_policy(
        ActionTier.EXTERNAL_SIDE_EFFECT,
        TrustLevel.UNTRUSTED_EXTERNAL,
        has_explicit_approval=True,
        reason="User clicked approve",
    )

    # READ and WRITE_LOCAL remain allowed
    enforce_action_policy(
        ActionTier.READ,
        TrustLevel.UNTRUSTED_EXTERNAL,
        has_explicit_approval=False,
    )
    enforce_action_policy(
        ActionTier.WRITE_LOCAL,
        TrustLevel.UNTRUSTED_EXTERNAL,
        has_explicit_approval=False,
    )

    # Allowed when strict mode is disabled
    monkeypatch.setenv("FIREWALL_STRICT_MODE", "false")
    get_settings.cache_clear()
    enforce_action_policy(
        ActionTier.EXTERNAL_SIDE_EFFECT,
        TrustLevel.UNTRUSTED_EXTERNAL,
        has_explicit_approval=False,
        reason="Strict mode off",
    )
    get_settings.cache_clear()


def test_apply_route_enforces_firewall_403_until_explicit_approval(
    client: tuple[TestClient, _FakePlaywrightRunner, _FakeEmailDispatcher],
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """POST /api/jobs/{id}/apply returns 403 when unapproved and succeeds when approved."""
    test_client, fake_playwright, _ = client

    profile = UserProfile(
        full_name="Mahi Test",
        headline="Backend Engineer",
        skills_summary_json='["Python", "FastAPI"]',
    )
    db_session.add(profile)
    account = ConnectedAccount(
        platform=Platform.GMAIL_DIU.value,
        account_label="DIU Gmail",
        external_account_id="mahi@diu.edu.bd",
    )
    db_session.add(account)
    db_session.commit()
    db_session.refresh(account)
    assert account.id is not None

    event_row = UnifiedEvent(
        account_id=account.id,
        external_id="msg-job-1",
        source_type=SourceType.EMAIL.value,
        sender_name="Recruiter",
        subject_or_chat="Backend Role",
        body_preview="Apply via our portal",
        urgency_score=80,
        category=EventCategory.JOB_OPPORTUNITY.value,
    )
    db_session.add(event_row)
    db_session.commit()
    db_session.refresh(event_row)

    job = JobListing(
        source_event_id=event_row.id,
        source_platform=JobSourcePlatform.EMAIL.value,
        title="Backend Developer",
        company="ZeroTrust Labs",
        location_or_mode="Remote",
        is_remote=True,
        url="https://jobs.example.com/zerotrust/apply",
        description_text="Python FastAPI role",
        required_skills_json='["Python", "FastAPI"]',
        match_score=95,
        missing_skills_json="[]",
        pipeline_status=JobPipelineStatus.NEW.value,
    )
    db_session.add(job)
    db_session.commit()
    db_session.refresh(job)
    assert job.id is not None

    jobs_service.approve_job_and_generate_packet(
        db_session,
        job.id,
        generator=_FakePacketGenerator(),
    )

    # Omitted body -> 403 Forbidden
    omitted_resp = test_client.post(f"/api/jobs/{job.id}/apply")
    assert omitted_resp.status_code == 403
    assert "Zero-Trust Action Firewall" in omitted_resp.json()["detail"]
    assert len(fake_playwright.calls) == 0

    # Raw explicit_approval=true without server-issued approval_token -> 403 Forbidden
    spoofed_resp = test_client.post(
        f"/api/jobs/{job.id}/apply",
        json={"explicit_approval": True},
    )
    assert spoofed_resp.status_code == 403
    assert len(fake_playwright.calls) == 0

    # Server-issued single-use approval_token -> 200 OK
    approval_resp = test_client.post(f"/api/jobs/{job.id}/apply-approval")
    assert approval_resp.status_code == 200
    token = approval_resp.json()["approval_token"]

    approved_resp = test_client.post(
        f"/api/jobs/{job.id}/apply",
        json={"approval_token": token},
    )
    assert approved_resp.status_code == 200
    assert approved_resp.json()["status"] == "paused_for_review"
    assert len(fake_playwright.calls) == 1

    # Replaying the consumed single-use token -> 409 Conflict
    replay_resp = test_client.post(
        f"/api/jobs/{job.id}/apply",
        json={"approval_token": token},
    )
    assert replay_resp.status_code == 409
    assert len(fake_playwright.calls) == 1

    # strict mode disabled -> allowed even without approval_token
    monkeypatch.setenv("FIREWALL_STRICT_MODE", "false")
    get_settings.cache_clear()
    relaxed_resp = test_client.post(f"/api/jobs/{job.id}/apply", json={})
    assert relaxed_resp.status_code == 200
    assert len(fake_playwright.calls) == 2


def test_mcp_server_import_has_no_side_effects(tmp_path: Path) -> None:
    """Importing backend.app.mcp_server does not touch the database or start stdio loops."""
    missing_db = tmp_path / "never_created.db"
    env_script = (
        "import os; "
        f"os.environ['DATABASE_URL'] = 'sqlite:///{missing_db.as_posix()}'; "
        "import backend.app.mcp_server as m; "
        "assert m.mcp is not None"
    )
    result = subprocess.run(
        [sys.executable, "-c", env_script],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert not missing_db.exists()


async def test_mcp_server_registers_and_executes_domain_tools(
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """MCP server exposes all 8 expected tools and executes them against an isolated session."""
    tools = await mcp_server.mcp.list_tools()
    tool_names = {tool.name for tool in tools}
    expected_tools = {
        "get_today_schedule",
        "shift_schedule_block",
        "get_today_habits",
        "log_habit_checkin",
        "get_priority_inbox",
        "get_next_skill",
        "log_skill_progress",
        "list_matched_jobs",
    }
    assert expected_tools.issubset(tool_names)

    # Seed isolated data across domains
    settings = get_settings()
    now_local = datetime.now(settings.tz).replace(hour=10, minute=0, second=0, microsecond=0)
    start_utc = now_local.astimezone(UTC)
    block = ScheduleBlock(
        title="Deep Work: FastMCP",
        category="skill",
        scheduled_start=start_utc,
        scheduled_end=start_utc + timedelta(minutes=60),
        status=BlockStatus.PENDING.value,
        priority=4,
        flexible=True,
    )
    db_session.add(block)

    account = ConnectedAccount(
        platform=Platform.TELEGRAM.value,
        account_label="Telegram",
        external_account_id="tg-1",
    )
    db_session.add(account)
    db_session.commit()
    db_session.refresh(block)
    db_session.refresh(account)
    assert block.id is not None and account.id is not None

    event_item = UnifiedEvent(
        account_id=account.id,
        external_id="tg-msg-99",
        source_type=SourceType.CHAT_DM.value,
        sender_name="Course Advisor",
        subject_or_chat="Project Deadline",
        body_preview="Submit report tonight",
        urgency_score=92,
        category=EventCategory.ACADEMIC.value,
        action_required=True,
    )
    db_session.add(event_item)

    skill = SkillNode(
        name="Docker",
        domain=SkillDomain.SYSTEMS.value,
        proficiency_level=20,
        status=SkillStatus.LEARNING.value,
        target_priority=5,
    )
    db_session.add(skill)

    job = JobListing(
        source_platform=JobSourcePlatform.JOB_BOARD.value,
        title="Remote Python Intern",
        company="CloudCo",
        location_or_mode="Remote",
        is_remote=True,
        url="https://jobs.example.com/cloudco",
        required_skills_json=json.dumps(["Python", "Docker"]),
        match_score=85,
        missing_skills_json=json.dumps(["Docker"]),
        pipeline_status=JobPipelineStatus.NOTIFIED.value,
    )
    db_session.add(job)
    db_session.commit()
    db_session.refresh(skill)
    assert skill.id is not None

    monkeypatch.setattr(habits_service, "get_checkin_parser", lambda: _FakeCheckInParser())

    @contextmanager
    def _test_scope() -> Generator[Session, None, None]:
        yield db_session

    with mcp_server.override_session_scope(_test_scope):
        sched_res = await mcp_server.mcp.call_tool("get_today_schedule", {})
        assert not sched_res.is_error
        sched_items = [json.loads(item.text) for item in sched_res.content]
        assert len(sched_items) == 1
        assert sched_items[0]["title"] == "Deep Work: FastMCP"

        shift_res = await mcp_server.mcp.call_tool(
            "shift_schedule_block",
            {"block_id": block.id, "offset_minutes": 30, "reason": "MCP shift test"},
        )
        assert not shift_res.is_error
        shift_payload = json.loads(shift_res.content[0].text)
        assert shift_payload["shifted_block"]["status"] == BlockStatus.RESCHEDULED.value

        checkin_res = await mcp_server.mcp.call_tool(
            "log_habit_checkin",
            {"raw_response": "Had rice and chicken for lunch, studied 30m"},
        )
        assert not checkin_res.is_error
        checkin_payload = json.loads(checkin_res.content[0].text)
        assert len(checkin_payload["food_logs"]) == 1
        assert len(checkin_payload["activity_logs"]) == 1

        habits_res = await mcp_server.mcp.call_tool("get_today_habits", {})
        assert not habits_res.is_error
        habits_payload = json.loads(habits_res.content[0].text)
        assert len(habits_payload["food_logs"]) == 1

        inbox_res = await mcp_server.mcp.call_tool(
            "get_priority_inbox",
            {"min_urgency": 80, "limit": 5},
        )
        assert not inbox_res.is_error
        inbox_payload = [json.loads(item.text) for item in inbox_res.content]
        assert len(inbox_payload) == 1
        assert inbox_payload[0]["sender_name"] == "Course Advisor"

        next_skill_res = await mcp_server.mcp.call_tool("get_next_skill", {})
        assert not next_skill_res.is_error
        next_skill_payload = json.loads(next_skill_res.content[0].text)
        assert next_skill_payload["skill_name"] == "Docker"

        log_skill_res = await mcp_server.mcp.call_tool(
            "log_skill_progress",
            {
                "skill_node_id": skill.id,
                "summary": "Built multi-stage Dockerfile",
                "progress_delta": 15,
            },
        )
        assert not log_skill_res.is_error
        log_skill_payload = json.loads(log_skill_res.content[0].text)
        assert log_skill_payload["node"]["proficiency_level"] == 35

        jobs_res = await mcp_server.mcp.call_tool(
            "list_matched_jobs",
            {"remote_only": True, "min_score": 80},
        )
        assert not jobs_res.is_error
        jobs_payload = [json.loads(item.text) for item in jobs_res.content]
        assert len(jobs_payload) == 1
        assert jobs_payload[0]["company"] == "CloudCo"
