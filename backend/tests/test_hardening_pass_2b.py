from __future__ import annotations

import json
import sqlite3
from collections.abc import Generator
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlmodel import Session, SQLModel, create_engine, select

from backend.app.connectors import gmail as gmail_connector
from backend.app.connectors.application_runner import (
    DuplicateApplicationError,
    EmailDispatchResult,
    WebApplicationResult,
    run_assisted_application,
)
from backend.app.core.config import get_settings
from backend.app.core.database import get_session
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
from backend.app.domains.schedule import service as schedule_service
from backend.app.domains.schedule.models import (
    BlockStatus,
    RoutineTemplate,
    ScheduleAdjustment,
    ScheduleBlock,
)
from backend.app.main import app

DHAKA_TZ = ZoneInfo("Asia/Dhaka")
REPO_ROOT = Path(__file__).resolve().parents[2]


def _alembic_config_for(db_file: Path) -> Config:
    cfg = Config(str(REPO_ROOT / "backend" / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{db_file.as_posix()}")
    return cfg


@pytest.fixture
def db_session(tmp_path: Path) -> Generator[Session, None, None]:
    """Provide an isolated SQLite Session with foreign keys enabled."""
    db_file = tmp_path / "test_hardening_pass_2b.db"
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


class _FakePacketGenerator:
    def generate(self, profile: UserProfile, job: JobListing) -> GeneratedPacketPayload:
        return GeneratedPacketPayload(
            tailored_resume_md=f"# {profile.full_name}\n- Python, FastAPI",
            cover_letter_text=f"Dear {job.company} team,\nApplying for {job.title}.",
            screening_answers={"Remote?": "Yes"},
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
        self.calls: list[dict[str, object]] = []

    async def send_application_email(
        self,
        *,
        to_email: str,
        subject: str,
        body: str,
        attachment_path: Path,
    ) -> EmailDispatchResult:
        self.calls.append(
            {
                "to_email": to_email,
                "subject": subject,
                "body": body,
                "attachment_path": attachment_path,
            }
        )
        return EmailDispatchResult(message_id="msg-2b-001", recipient_email=to_email)


@pytest.fixture
def client(
    db_session: Session,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Generator[tuple[TestClient, _FakePlaywrightRunner, _FakeEmailDispatcher], None, None]:
    """Provide an authenticated TestClient wired to isolated DB and fake runners."""
    monkeypatch.setenv("SCHEDULER_ENABLED", "false")
    monkeypatch.setenv("OWNER_API_TOKEN", "test-owner-token")
    monkeypatch.setenv("APPLICATION_EXPORTS_DIR", str(tmp_path / "exports"))
    monkeypatch.setenv("FIREWALL_STRICT_MODE", "true")
    get_settings.cache_clear()

    fake_playwright = _FakePlaywrightRunner()
    fake_email = _FakeEmailDispatcher()

    def _override_session() -> Generator[Session, None, None]:
        yield db_session

    app.dependency_overrides[get_session] = _override_session
    app.dependency_overrides[get_playwright_runner] = lambda: fake_playwright
    app.dependency_overrides[get_email_dispatcher] = lambda: fake_email
    try:
        with TestClient(app, headers={"Authorization": "Bearer test-owner-token"}) as test_client:
            yield test_client, fake_playwright, fake_email
    finally:
        app.dependency_overrides.clear()
        get_settings.cache_clear()


def test_populated_legacy_db_upgrade_reconciles_duplicates_and_backfills_occurrence_dates(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Upgrading a populated legacy DB reconciles duplicate accounts and backfills dates."""
    legacy_db = tmp_path / "legacy_populated.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{legacy_db.as_posix()}")
    get_settings.cache_clear()

    try:
        cfg = _alembic_config_for(legacy_db)
        # Upgrade only up to pre-Hardening-Pass-2 revision (75b9955d6ddc)
        command.upgrade(cfg, "75b9955d6ddc")

        conn = sqlite3.connect(legacy_db)
        try:
            conn.execute("PRAGMA foreign_keys=ON")
            # Duplicate ConnectedAccounts with same (platform, external_account_id)
            conn.execute(
                """
                INSERT INTO connected_accounts (
                  id, platform, account_label, external_account_id, status, last_synced_at
                )
                VALUES
                  (1, 'gmail_diu', 'DIU Gmail', 'student@diu.edu.bd',
                   'active', '2026-12-01 05:00:00'),
                  (2, 'gmail_diu', 'DIU Gmail Duplicate', 'student@diu.edu.bd',
                   'active', '2026-12-02 05:00:00'),
                  (3, 'gmail_personal', 'Personal Gmail', 'personal@gmail.com',
                   'active', '2026-12-01 06:00:00')
                """
            )
            # UnifiedEvents across duplicate accounts (overlap has is_read=1 on dup)
            conn.execute(
                """
                INSERT INTO unified_events (
                  id, account_id, external_id, source_type, sender_name, sender_handle,
                  subject_or_chat, body_preview, received_at, urgency_score, category,
                  notified_user, is_read, action_required
                )
                VALUES
                  (10, 1, 'unique-1', 'email', 'Exam Office', 'exam@diu.edu.bd',
                   'Notice 1', 'Body 1', '2026-12-01 05:00:00', 80, 'academic', 1, 0, 1),
                  (11, 1, 'overlap-1', 'email', 'Recruiter', 'hr@corp.dev',
                   'Overlap', 'Body O', '2026-12-01 06:00:00', 85, 'job_opportunity', 0, 0, 1),
                  (12, 2, 'overlap-1', 'email', 'Recruiter', 'hr@corp.dev',
                   'Overlap', 'Body O', '2026-12-01 06:00:00', 85, 'job_opportunity', 1, 1, 1),
                  (13, 2, 'unique-2', 'email', 'Dept', 'dept@diu.edu.bd',
                   'Notice 2', 'Body 2', '2026-12-02 04:00:00', 70, 'academic', 0, 1, 0)
                """
            )
            # JobListing referencing dup event id=12
            conn.execute(
                """
                INSERT INTO job_listings (
                  id, source_event_id, source_platform, title, company, location_or_mode,
                  is_remote, url, description_text, required_skills_json, match_score,
                  missing_skills_json, pipeline_status, discovered_at
                )
                VALUES (
                  100, 12, 'email', 'Backend Intern', 'Corp', 'Remote', 1,
                  'https://corp.dev/jobs/1', 'Python', '["Python"]', 90, '[]',
                  'new', '2026-12-02 06:00:00'
                )
                """
            )
            # RoutineTemplate + legacy schedule blocks (one unshifted, one shifted)
            conn.execute(
                """
                INSERT INTO routine_templates (
                  id, title, course_or_tag, day_of_week, start_time, end_time,
                  location, category, flexible, priority, is_active
                )
                VALUES (1, 'Monday Study', NULL, 0, '10:00', '11:00', NULL, 'study', 1, 4, 1)
                """
            )
            # Block 1: Mon 2026-12-07 10:00 BDT (04:00 UTC)
            # Block 2: Materialized Mon 2026-11-30, shifted to Tue 2026-12-01 10:00 BDT
            conn.execute(
                """
                INSERT INTO schedule_blocks (
                  id, routine_template_id, title, category, scheduled_start, scheduled_end,
                  status, priority, flexible, completion_note, verified_at
                )
                VALUES
                  (1, 1, 'Monday Study', 'study', '2026-12-07 04:00:00',
                   '2026-12-07 05:00:00', 'pending', 4, 1, NULL, NULL),
                  (2, 1, 'Monday Study', 'study', '2026-12-01 04:00:00',
                   '2026-12-01 05:00:00', 'rescheduled', 4, 1, NULL, NULL)
                """
            )
            conn.execute(
                """
                INSERT INTO schedule_adjustments (
                  id, schedule_block_id, old_start, old_end, new_start, new_end, reason, created_at
                )
                VALUES (
                  1, 2, '2026-11-30 04:00:00', '2026-11-30 05:00:00',
                  '2026-12-01 04:00:00', '2026-12-01 05:00:00',
                  'Legacy shift', '2026-11-30 03:30:00'
                )
                """
            )
            conn.commit()
        finally:
            conn.close()

        # Upgrade to head and run alembic check
        command.upgrade(cfg, "head")
        command.check(cfg)

        verify_conn = sqlite3.connect(legacy_db)
        try:
            accounts = verify_conn.execute(
                "SELECT id, platform, external_account_id, last_synced_at "
                "FROM connected_accounts ORDER BY id"
            ).fetchall()
            assert len(accounts) == 2
            assert [(a[1], a[2]) for a in accounts] == [
                ("gmail_diu", "student@diu.edu.bd"),
                ("gmail_personal", "personal@gmail.com"),
            ]
            # Latest last_synced_at preserved on survivor
            assert str(accounts[0][3]).startswith("2026-12-02")

            events = verify_conn.execute(
                "SELECT id, account_id, external_id, is_read, notified_user "
                "FROM unified_events ORDER BY external_id"
            ).fetchall()
            assert len(events) == 3
            by_ext = {e[2]: e for e in events}
            assert by_ext["overlap-1"][1] == accounts[0][0]
            assert by_ext["overlap-1"][3] == 1  # is_read preserved via OR
            assert by_ext["overlap-1"][4] == 1  # notified_user preserved via OR
            assert by_ext["unique-2"][1] == accounts[0][0]
            assert by_ext["unique-2"][3] == 1

            job_source_event = verify_conn.execute(
                "SELECT source_event_id FROM job_listings WHERE id = 100"
            ).fetchone()
            assert job_source_event is not None
            assert job_source_event[0] == by_ext["overlap-1"][0]

            blocks = verify_conn.execute(
                "SELECT id, occurrence_date FROM schedule_blocks ORDER BY id"
            ).fetchall()
            assert blocks == [(1, "2026-12-07"), (2, "2026-11-30")]
        finally:
            verify_conn.close()

        # Verify materialize_day on shifted legacy occurrence_date (2026-11-30) does not duplicate
        test_engine = create_engine(
            f"sqlite:///{legacy_db.as_posix()}",
            connect_args={"check_same_thread": False},
        )
        try:
            with Session(test_engine) as session:
                schedule_service.materialize_day(session, target_date=date(2026, 11, 30))
                all_blocks = list(session.exec(select(ScheduleBlock)).all())
                assert len(all_blocks) == 2
        finally:
            test_engine.dispose()
    finally:
        monkeypatch.delenv("DATABASE_URL", raising=False)
        get_settings.cache_clear()


def test_gmail_multipage_history_cursor_safety_and_404_backlog_recovery(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Cursor never advances past unconsumed pages/messages and 404 drains paginated backlog."""
    token_file = tmp_path / "tok.json"
    token_file.write_text("{}", encoding="utf-8")

    mode = "history_multipage"

    class _Exec:
        def __init__(self, fn: Any) -> None:
            self._fn = fn

        def execute(self) -> Any:
            return self._fn()

    class _FakeUsers:
        def getProfile(self, userId: str) -> _Exec:  # noqa: N803
            return _Exec(lambda: {"emailAddress": "mahi@diu.edu.bd", "historyId": "500"})

        def history(self) -> Any:
            class _Hist:
                def list(self, **kwargs: Any) -> _Exec:
                    page_token = kwargs.get("pageToken")

                    def _run() -> dict[str, Any]:
                        if mode == "history_multipage":
                            if page_token is None:
                                return {
                                    "historyId": "300",
                                    "nextPageToken": "hist-p2",
                                    "history": [
                                        {
                                            "messagesAdded": [
                                                {"message": {"id": "h1"}},
                                                {"message": {"id": "h2"}},
                                            ]
                                        }
                                    ],
                                }
                            return {
                                "historyId": "300",
                                "history": [
                                    {
                                        "messagesAdded": [
                                            {"message": {"id": "h3"}},
                                        ]
                                    }
                                ],
                            }
                        if mode == "history_single_page_truncated":
                            return {
                                "historyId": "400",
                                "history": [
                                    {
                                        "messagesAdded": [
                                            {"message": {"id": "h4"}},
                                            {"message": {"id": "h5"}},
                                            {"message": {"id": "h6"}},
                                        ]
                                    }
                                ],
                            }
                        exc = RuntimeError("404 history expired")
                        exc.resp = SimpleNamespace(status=404)  # type: ignore[attr-defined]
                        raise exc

                    return _Exec(_run)

            return _Hist()

        def messages(self) -> Any:
            class _Msgs:
                def list(self, **kwargs: Any) -> _Exec:
                    page_token = kwargs.get("pageToken")

                    def _run() -> dict[str, Any]:
                        if page_token is None:
                            return {
                                "nextPageToken": "msg-p2",
                                "messages": [{"id": "b1"}, {"id": "b2"}],
                            }
                        return {"messages": [{"id": "b3"}]}

                    return _Exec(_run)

                def get(self, **kwargs: Any) -> _Exec:
                    mid = kwargs["id"]
                    return _Exec(lambda: {"id": mid, "snippet": "hi", "payload": {"headers": []}})

            return _Msgs()

    class _FakeService:
        def users(self) -> _FakeUsers:
            return _FakeUsers()

    fake_creds = SimpleNamespace(expired=False, refresh_token=None)
    monkeypatch.setattr(
        "google.oauth2.credentials.Credentials.from_authorized_user_file",
        lambda *_args, **_kwargs: fake_creds,
    )
    monkeypatch.setattr(
        "googleapiclient.discovery.build",
        lambda *_args, **_kwargs: _FakeService(),
    )

    # 1. Multi-page history with max_results=2: Page 1 fills batch; cursor stays at 100!
    _, msgs1, cur1 = gmail_connector._fetch_gmail_messages_sync(
        str(token_file),
        max_results=2,
        cursor=json.dumps({"history_id": "100"}),
        seen_ids=set(),
    )
    assert [m["id"] for m in msgs1] == ["h1", "h2"]
    assert cur1 is not None
    assert json.loads(cur1)["history_id"] == "100"

    # Run 2 skips h1/h2, reaches Page 2 for h3, and NOW advances cursor to 300
    _, msgs2, cur2 = gmail_connector._fetch_gmail_messages_sync(
        str(token_file),
        max_results=2,
        cursor=cur1,
        seen_ids={"h1", "h2"},
    )
    assert [m["id"] for m in msgs2] == ["h3"]
    assert cur2 is not None
    assert json.loads(cur2)["history_id"] == "300"

    # 2. Single-page truncated batch (3 unseen > max_results=2): cursor stays at 300 until h6
    mode = "history_single_page_truncated"
    _, msgs3, cur3 = gmail_connector._fetch_gmail_messages_sync(
        str(token_file),
        max_results=2,
        cursor=cur2,
        seen_ids={"h1", "h2", "h3"},
    )
    assert [m["id"] for m in msgs3] == ["h4", "h5"]
    assert cur3 is not None
    assert json.loads(cur3)["history_id"] == "300"

    _, msgs4, cur4 = gmail_connector._fetch_gmail_messages_sync(
        str(token_file),
        max_results=2,
        cursor=cur3,
        seen_ids={"h1", "h2", "h3", "h4", "h5"},
    )
    assert [m["id"] for m in msgs4] == ["h6"]
    assert cur4 is not None
    assert json.loads(cur4)["history_id"] == "400"

    # 3. Expired 404 fallback with multi-page backlog: clears expired history_id while draining
    mode = "expired_404"
    _, fb1, fb_cur1 = gmail_connector._fetch_gmail_messages_sync(
        str(token_file),
        max_results=2,
        cursor=json.dumps({"history_id": "001"}),
        seen_ids=set(),
    )
    assert [m["id"] for m in fb1] == ["b1", "b2"]
    assert fb_cur1 is not None
    assert "history_id" not in json.loads(fb_cur1)

    _, fb2, fb_cur2 = gmail_connector._fetch_gmail_messages_sync(
        str(token_file),
        max_results=2,
        cursor=fb_cur1,
        seen_ids={"b1", "b2"},
    )
    assert [m["id"] for m in fb2] == ["b3"]
    assert fb_cur2 is not None
    assert json.loads(fb_cur2)["history_id"] == "500"


def test_legacy_block_shift_no_duplication_and_study_block_non_overlap(
    client: tuple[TestClient, _FakePlaywrightRunner, _FakeEmailDispatcher],
    db_session: Session,
) -> None:
    """Legacy block shifts never duplicate on materialize; study placement never overlaps."""
    test_client, _, _ = client
    mon_day = date(2026, 12, 7)  # Monday
    tue_day = date(2026, 12, 8)  # Tuesday

    tmpl = RoutineTemplate(
        title="Legacy Flex Study",
        day_of_week=0,
        start_time="09:00",
        end_time="10:00",
        category="study",
        flexible=True,
        priority=4,
        is_active=True,
    )
    db_session.add(tmpl)
    db_session.commit()
    db_session.refresh(tmpl)
    assert tmpl.id is not None

    # Legacy block with occurrence_date=None
    legacy_block = ScheduleBlock(
        routine_template_id=tmpl.id,
        occurrence_date=None,
        title="Legacy Flex Study",
        category="study",
        scheduled_start=datetime(2026, 12, 7, 9, 0, tzinfo=DHAKA_TZ).astimezone(UTC),
        scheduled_end=datetime(2026, 12, 7, 10, 0, tzinfo=DHAKA_TZ).astimezone(UTC),
        status=BlockStatus.PENDING.value,
        flexible=True,
    )
    db_session.add(legacy_block)
    db_session.commit()
    db_session.refresh(legacy_block)
    assert legacy_block.id is not None

    # Shift legacy block from Monday to Tuesday, then materialize Monday -> must NOT duplicate
    schedule_service.shift_block(
        db_session,
        block_id=legacy_block.id,
        new_start=datetime(2026, 12, 8, 14, 0, tzinfo=DHAKA_TZ),
    )
    db_session.refresh(legacy_block)
    assert legacy_block.occurrence_date == mon_day

    schedule_service.materialize_day(db_session, target_date=mon_day)
    tmpl_blocks = list(
        db_session.exec(
            select(ScheduleBlock).where(ScheduleBlock.routine_template_id == tmpl.id)
        ).all()
    )
    assert len(tmpl_blocks) == 1

    # Also test a pre-shifted legacy block still having occurrence_date=None + ScheduleAdjustment
    wed_day = date(2026, 12, 9)
    wed_tmpl = RoutineTemplate(
        title="Wed Flex Study",
        day_of_week=2,
        start_time="10:00",
        end_time="11:00",
        category="study",
        flexible=True,
        is_active=True,
    )
    db_session.add(wed_tmpl)
    db_session.commit()
    db_session.refresh(wed_tmpl)
    assert wed_tmpl.id is not None

    preshifted_legacy = ScheduleBlock(
        routine_template_id=wed_tmpl.id,
        occurrence_date=None,
        title="Wed Flex Study",
        category="study",
        scheduled_start=datetime(2026, 12, 10, 10, 0, tzinfo=DHAKA_TZ).astimezone(UTC),
        scheduled_end=datetime(2026, 12, 10, 11, 0, tzinfo=DHAKA_TZ).astimezone(UTC),
        status=BlockStatus.RESCHEDULED.value,
        flexible=True,
    )
    db_session.add(preshifted_legacy)
    db_session.commit()
    db_session.refresh(preshifted_legacy)
    assert preshifted_legacy.id is not None
    db_session.add(
        ScheduleAdjustment(
            schedule_block_id=preshifted_legacy.id,
            old_start=datetime(2026, 12, 9, 10, 0, tzinfo=DHAKA_TZ).astimezone(UTC),
            old_end=datetime(2026, 12, 9, 11, 0, tzinfo=DHAKA_TZ).astimezone(UTC),
            new_start=datetime(2026, 12, 10, 10, 0, tzinfo=DHAKA_TZ).astimezone(UTC),
            new_end=datetime(2026, 12, 10, 11, 0, tzinfo=DHAKA_TZ).astimezone(UTC),
            reason="Historical shift",
        )
    )
    db_session.commit()

    schedule_service.materialize_day(db_session, target_date=wed_day)
    wed_blocks = list(
        db_session.exec(
            select(ScheduleBlock).where(ScheduleBlock.routine_template_id == wed_tmpl.id)
        ).all()
    )
    assert len(wed_blocks) == 1

    # Study block placement must respect unmaterialized fixed RoutineTemplate on non-empty day
    tue_fixed_tmpl = RoutineTemplate(
        title="Tuesday Fixed DIU Class",
        day_of_week=tue_day.weekday(),
        start_time="09:00",
        end_time="11:00",
        category="academic",
        flexible=False,
        is_active=True,
    )
    db_session.add(tue_fixed_tmpl)
    db_session.commit()

    placed_study = schedule_service.schedule_flexible_study_block(
        db_session,
        skill_name="Docker",
        duration_minutes=60,
        start_at=datetime(2026, 12, 8, 9, 30, tzinfo=DHAKA_TZ),
    )
    placed_start = schedule_service._as_utc(placed_study.scheduled_start).astimezone(DHAKA_TZ)
    placed_end = schedule_service._as_utc(placed_study.scheduled_end).astimezone(DHAKA_TZ)
    # Must jump past 09:00-11:00 fixed template -> 11:00-12:00
    assert (placed_start.date(), placed_start.hour, placed_start.minute) == (tue_day, 11, 0)
    assert (placed_end.hour, placed_end.minute) == (12, 0)

    # When all days in search window are completely occupied, never fall back onto an occupied slot
    today_local = datetime.now(DHAKA_TZ).date()
    for offset in range(4):
        day = today_local + timedelta(days=offset)
        db_session.add(
            ScheduleBlock(
                title=f"Full Day Fixed {offset}",
                category="academic",
                scheduled_start=datetime.combine(day, time(8, 0), tzinfo=DHAKA_TZ).astimezone(UTC),
                scheduled_end=datetime.combine(day, time(23, 0), tzinfo=DHAKA_TZ).astimezone(UTC),
                status=BlockStatus.PENDING.value,
                flexible=False,
            )
        )
    db_session.commit()

    with pytest.raises(schedule_service.NoOpenStudyWindowError):
        schedule_service.schedule_flexible_study_block(
            db_session,
            skill_name="Kubernetes",
            duration_minutes=45,
        )

    conflict_resp = test_client.post(
        "/api/skills/leverage/schedule",
        json={"skill_name": "Kubernetes", "duration_minutes": 45},
    )
    assert conflict_resp.status_code == 409


@pytest.mark.asyncio
async def test_job_approval_binding_and_duplicate_send_protection(
    client: tuple[TestClient, _FakePlaywrightRunner, _FakeEmailDispatcher],
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Approval tokens bind to target/packet/recipient and duplicate external sends are blocked."""
    test_client, fake_playwright, fake_email = client

    profile = UserProfile(
        full_name="Mahi",
        headline="Backend Engineer",
        skills_summary_json='["Python", "FastAPI"]',
    )
    db_session.add(profile)
    job = JobListing(
        source_platform=JobSourcePlatform.JOB_BOARD.value,
        title="Backend Engineer",
        company="SecureCorp",
        location_or_mode="Remote",
        is_remote=True,
        url="mailto:hr@securecorp.dev?subject=Backend%20Application",
        match_score=92,
        pipeline_status=JobPipelineStatus.NEW.value,
    )
    db_session.add(job)
    db_session.commit()
    db_session.refresh(job)
    assert job.id is not None

    packet = jobs_service.approve_job_and_generate_packet(
        db_session,
        job.id,
        generator=_FakePacketGenerator(),
    )

    # 1. Bound recipient_email & subject mismatch -> 403 Forbidden
    mint_bound = test_client.post(
        f"/api/jobs/{job.id}/apply-approval",
        json={
            "action": "apply",
            "recipient_email": "hr@securecorp.dev",
            "subject": "Approved Subject",
        },
    )
    assert mint_bound.status_code == 200
    bound_token = mint_bound.json()["approval_token"]

    bad_email_resp = test_client.post(
        f"/api/jobs/{job.id}/apply",
        json={
            "recipient_email": "attacker@evil.example",
            "subject": "Approved Subject",
            "approval_token": bound_token,
        },
    )
    assert bad_email_resp.status_code == 403
    assert len(fake_email.calls) == 0

    bad_subject_resp = test_client.post(
        f"/api/jobs/{job.id}/apply",
        json={
            "recipient_email": "hr@securecorp.dev",
            "subject": "Tampered Subject",
            "approval_token": bound_token,
        },
    )
    assert bad_subject_resp.status_code == 403
    assert len(fake_email.calls) == 0

    # 2. Minting a new token revokes the prior unused token -> 409 Conflict if old token used
    mint_second = test_client.post(
        f"/api/jobs/{job.id}/apply-approval",
        json={
            "action": "apply",
            "recipient_email": "hr@securecorp.dev",
            "subject": "Approved Subject",
        },
    )
    assert mint_second.status_code == 200
    second_token = mint_second.json()["approval_token"]

    revoked_resp = test_client.post(
        f"/api/jobs/{job.id}/apply",
        json={
            "recipient_email": "hr@securecorp.dev",
            "subject": "Approved Subject",
            "approval_token": bound_token,
        },
    )
    assert revoked_resp.status_code == 409

    # 3. Mutating packet content after token issuance invalidates context_hash -> 403 Forbidden
    original_cover = packet.cover_letter_text
    packet.cover_letter_text = "Tampered cover letter text"
    db_session.add(packet)
    db_session.commit()

    tampered_packet_resp = test_client.post(
        f"/api/jobs/{job.id}/apply",
        json={
            "recipient_email": "hr@securecorp.dev",
            "subject": "Approved Subject",
            "approval_token": second_token,
        },
    )
    assert tampered_packet_resp.status_code == 403

    # Restore original cover letter
    packet.cover_letter_text = original_cover
    db_session.add(packet)
    db_session.commit()

    # 4. Enable ALLOW_GMAIL_AUTO_SEND=true -> valid token succeeds once, blocks retries
    monkeypatch.setenv("ALLOW_GMAIL_AUTO_SEND", "true")
    get_settings.cache_clear()

    ok_resp = test_client.post(
        f"/api/jobs/{job.id}/apply",
        json={
            "recipient_email": "hr@securecorp.dev",
            "subject": "Approved Subject",
            "approval_token": second_token,
        },
    )
    assert ok_resp.status_code == 200
    assert ok_resp.json()["submitted"] is True
    assert ok_resp.json()["pipeline_status"] == "applied"
    assert len(fake_email.calls) == 1
    assert len(fake_playwright.calls) == 0

    db_session.refresh(job)
    assert job.dispatched_at is not None
    assert job.dispatch_message_id == "msg-2b-001"

    # Minting another approval after applied/dispatched -> 409 Conflict
    remint_resp = test_client.post(f"/api/jobs/{job.id}/apply-approval")
    assert remint_resp.status_code == 409

    # Retrying /apply after applied/dispatched -> 409 Conflict, zero duplicate sends
    retry_resp = test_client.post(
        f"/api/jobs/{job.id}/apply",
        json={
            "recipient_email": "hr@securecorp.dev",
            "subject": "Approved Subject",
            "approval_token": second_token,
        },
    )
    assert retry_resp.status_code == 409
    assert len(fake_email.calls) == 1

    # Direct runner call on already-applied/dispatched job is also blocked
    dummy_pdf = tmp_path / "dummy.pdf"
    dummy_pdf.write_bytes(b"%PDF-1.4\n%%EOF\n")
    with pytest.raises(DuplicateApplicationError):
        await run_assisted_application(
            job=job,
            profile=profile,
            packet=packet,
            resume_pdf_path=dummy_pdf,
            email_dispatcher=fake_email,
        )
    assert len(fake_email.calls) == 1

    # 5. Pre-claimed dispatched_at (crash before status commit) still blocks duplicate send -> 409
    claimed_job = JobListing(
        source_platform=JobSourcePlatform.JOB_BOARD.value,
        title="Platform Engineer",
        company="RetryCorp",
        location_or_mode="Remote",
        is_remote=True,
        url="mailto:jobs@retrycorp.dev",
        match_score=88,
        pipeline_status=JobPipelineStatus.NEW.value,
    )
    db_session.add(claimed_job)
    db_session.commit()
    db_session.refresh(claimed_job)
    assert claimed_job.id is not None

    jobs_service.approve_job_and_generate_packet(
        db_session,
        claimed_job.id,
        generator=_FakePacketGenerator(),
    )
    claimed_mint = test_client.post(f"/api/jobs/{claimed_job.id}/apply-approval")
    assert claimed_mint.status_code == 200
    claimed_job.dispatched_at = datetime.now(UTC)
    db_session.add(claimed_job)
    db_session.commit()

    blocked_claimed = test_client.post(
        f"/api/jobs/{claimed_job.id}/apply",
        json={"approval_token": claimed_mint.json()["approval_token"]},
    )
    assert blocked_claimed.status_code == 409
    assert len(fake_email.calls) == 1
