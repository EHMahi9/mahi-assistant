from __future__ import annotations

import json
from collections.abc import Generator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, SQLModel, create_engine, select

from backend.app.connectors import gmail as gmail_connector
from backend.app.connectors.diuroutine import DiuRoutineSyncResult, sync_diu_routine
from backend.app.connectors.telegram_bot import telegram_bot
from backend.app.core.config import get_settings
from backend.app.core.database import get_session
from backend.app.domains.habits import service as habits_service
from backend.app.domains.habits.models import (
    ActivityLog,
    ActivityType,
    CheckInChannel,
    FoodLog,
    MealType,
    TriggerType,
)
from backend.app.domains.habits.parser import get_checkin_parser
from backend.app.domains.habits.schemas import (
    CheckInCreate,
    ParsedActivityItem,
    ParsedCheckIn,
    ParsedMealItem,
)
from backend.app.domains.inbox import service as inbox_service
from backend.app.domains.inbox.models import (
    ConnectedAccount,
    NotificationStatus,
    Platform,
    SourceType,
    UnifiedEvent,
)
from backend.app.domains.inbox.schemas import UnifiedEventIngest
from backend.app.domains.jobs import service as jobs_service
from backend.app.domains.jobs.models import (
    ApplicationPacket,
    JobListing,
    JobPipelineStatus,
    JobSourcePlatform,
    UserProfile,
)
from backend.app.domains.jobs.schemas import (
    GeneratedPacketPayload,
    JobIngestRequest,
)
from backend.app.domains.schedule import service as schedule_service
from backend.app.domains.schedule.models import (
    BlockStatus,
    RoutineTemplate,
    ScheduleBlock,
)
from backend.app.domains.schedule.schemas import RoutineTemplateCreate
from backend.app.main import app

DHAKA_TZ = ZoneInfo("Asia/Dhaka")


@pytest.fixture
def db_session(tmp_path: Path) -> Generator[Session, None, None]:
    """Provide an isolated SQLite Session with foreign keys enabled."""
    db_file = tmp_path / "test_hardening_pass_2.db"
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


class _DeterministicCheckInParser:
    def __init__(self) -> None:
        self.calls = 0

    def parse(self, text: str, reference_time_local: datetime) -> ParsedCheckIn:
        self.calls += 1
        return ParsedCheckIn(
            meals=[
                ParsedMealItem(
                    meal_type=MealType.LUNCH,
                    items_summary=f"Meal: {text[:40]}",
                    eaten_at_local=reference_time_local,
                )
            ],
            activities=[
                ParsedActivityItem(
                    activity_type=ActivityType.STUDY,
                    details="Focused backend study",
                    duration_minutes=45,
                )
            ],
            recommended_next_action="Take a 10m break then review SQL migrations.",
        )


@pytest.fixture
def client(
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> Generator[tuple[TestClient, _DeterministicCheckInParser], None, None]:
    """Provide an authenticated TestClient wired to the isolated DB and deterministic parser."""
    monkeypatch.setenv("SCHEDULER_ENABLED", "false")
    monkeypatch.setenv("OWNER_API_TOKEN", "test-owner-token")
    get_settings.cache_clear()

    parser = _DeterministicCheckInParser()

    def _override_session() -> Generator[Session, None, None]:
        yield db_session

    app.dependency_overrides[get_session] = _override_session
    app.dependency_overrides[get_checkin_parser] = lambda: parser
    try:
        with TestClient(app, headers={"Authorization": "Bearer test-owner-token"}) as test_client:
            yield test_client, parser
    finally:
        app.dependency_overrides.clear()
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_gmail_sync_preserves_account_identity_persists_cursor_and_dedup_counts(
    db_session: Session,
    tmp_path: Path,
) -> None:
    """Gmail sync keeps external_account_id stable, persists cursor, and counts new events."""
    token_file = tmp_path / "gmail_diu_token.json"
    token_file.write_text("{}", encoding="utf-8")

    observed_calls: list[tuple[str | None, set[str]]] = []

    def _msg(msg_id: str, subject: str) -> dict[str, Any]:
        return {
            "id": msg_id,
            "snippet": f"Body for {subject}",
            "payload": {
                "headers": [
                    {"name": "From", "value": "Exam Office <exam@diu.edu.bd>"},
                    {"name": "Subject", "value": subject},
                    {"name": "Date", "value": "Thu, 03 Dec 2026 06:00:00 +0600"},
                ]
            },
        }

    # Run 1: initial sync brings m1 and m2, persists history_id=100
    def fetch_run1(
        _token: str, _max_results: int, cursor: str | None, seen_ids: set[str]
    ) -> tuple[str, list[dict[str, Any]], str | None]:
        observed_calls.append((cursor, set(seen_ids)))
        return (
            "student@diu.edu.bd",
            [_msg("m1", "Regular update 1"), _msg("m2", "Regular update 2")],
            json.dumps({"history_id": "100", "email_address": "student@diu.edu.bd"}),
        )

    count1 = await gmail_connector.sync_gmail_account(
        db_session,
        platform=Platform.GMAIL_DIU,
        account_label="DIU Gmail",
        token_path=str(token_file),
        fetch_messages_fn=fetch_run1,
    )
    assert count1 == 2

    accounts = list(db_session.exec(select(ConnectedAccount)).all())
    assert len(accounts) == 1
    assert accounts[0].external_account_id == Platform.GMAIL_DIU.value
    assert accounts[0].sync_cursor is not None
    assert json.loads(accounts[0].sync_cursor)["history_id"] == "100"

    # Run 2: receives m2 (duplicate) + m3 (new) with persisted cursor & seen_ids -> count == 1
    def fetch_run2(
        _token: str, _max_results: int, cursor: str | None, seen_ids: set[str]
    ) -> tuple[str, list[dict[str, Any]], str | None]:
        observed_calls.append((cursor, set(seen_ids)))
        return (
            "student@diu.edu.bd",
            [_msg("m2", "Regular update 2"), _msg("m3", "Regular update 3")],
            json.dumps({"history_id": "105", "email_address": "student@diu.edu.bd"}),
        )

    count2 = await gmail_connector.sync_gmail_account(
        db_session,
        platform=Platform.GMAIL_DIU,
        account_label="DIU Gmail",
        token_path=str(token_file),
        fetch_messages_fn=fetch_run2,
    )
    assert count2 == 1

    # No duplicate ConnectedAccount created across runs; cursor updated to 105
    accounts_after = list(db_session.exec(select(ConnectedAccount)).all())
    assert len(accounts_after) == 1
    assert accounts_after[0].id == accounts[0].id
    assert accounts_after[0].external_account_id == Platform.GMAIL_DIU.value
    assert accounts_after[0].sync_cursor is not None
    assert json.loads(accounts_after[0].sync_cursor)["history_id"] == "105"

    # Run 3: no new messages -> count == 0
    def fetch_run3(
        _token: str, _max_results: int, cursor: str | None, seen_ids: set[str]
    ) -> tuple[str, list[dict[str, Any]], str | None]:
        observed_calls.append((cursor, set(seen_ids)))
        return (
            "student@diu.edu.bd",
            [],
            json.dumps({"history_id": "105", "email_address": "student@diu.edu.bd"}),
        )

    count3 = await gmail_connector.sync_gmail_account(
        db_session,
        platform=Platform.GMAIL_DIU,
        account_label="DIU Gmail",
        token_path=str(token_file),
        fetch_messages_fn=fetch_run3,
    )
    assert count3 == 0
    assert len(list(db_session.exec(select(UnifiedEvent)).all())) == 3

    assert observed_calls[0] == (None, set())
    assert observed_calls[1][0] is not None
    assert json.loads(observed_calls[1][0])["history_id"] == "100"
    assert observed_calls[1][1] == {"m1", "m2"}
    assert observed_calls[2][1] == {"m1", "m2", "m3"}


def test_gmail_fetch_uses_history_cursor_skips_seen_and_falls_back_on_404(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """_fetch_gmail_messages_sync uses history.list when cursor exists and falls back on 404."""
    token_file = tmp_path / "tok.json"
    token_file.write_text("{}", encoding="utf-8")

    fetched_get_ids: list[str] = []
    history_calls: list[str] = []
    list_calls: int = 0
    fail_history_404 = False

    class _Exec:
        def __init__(self, fn: Any) -> None:
            self._fn = fn

        def execute(self) -> Any:
            return self._fn()

    class _FakeUsers:
        def getProfile(self, userId: str) -> _Exec:  # noqa: N803
            return _Exec(lambda: {"emailAddress": "mahi@diu.edu.bd", "historyId": "200"})

        def history(self) -> Any:
            class _Hist:
                def list(self, **kwargs: Any) -> _Exec:
                    history_calls.append(kwargs["startHistoryId"])

                    def _run() -> dict[str, Any]:
                        if fail_history_404:
                            exc = RuntimeError("404 Requested entity was not found (history)")
                            exc.resp = SimpleNamespace(status=404)  # type: ignore[attr-defined]
                            raise exc
                        return {
                            "historyId": "205",
                            "history": [
                                {
                                    "messagesAdded": [
                                        {"message": {"id": "seen-1"}},
                                        {"message": {"id": "new-2"}},
                                    ]
                                }
                            ],
                        }

                    return _Exec(_run)

            return _Hist()

        def messages(self) -> Any:
            class _Msgs:
                def list(self, **_kwargs: Any) -> _Exec:
                    nonlocal list_calls
                    list_calls += 1
                    return _Exec(
                        lambda: {"messages": [{"id": "seen-1"}, {"id": "fallback-3"}]}
                    )

                def get(self, **kwargs: Any) -> _Exec:
                    mid = kwargs["id"]
                    fetched_get_ids.append(mid)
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

    # Incremental history path: skips seen-1 and fetches only new-2
    email, msgs, next_cursor = gmail_connector._fetch_gmail_messages_sync(
        str(token_file),
        max_results=10,
        cursor=json.dumps({"history_id": "150"}),
        seen_ids={"seen-1"},
    )
    assert email == "mahi@diu.edu.bd"
    assert [m["id"] for m in msgs] == ["new-2"]
    assert fetched_get_ids == ["new-2"]
    assert history_calls == ["150"]
    assert list_calls == 0
    assert next_cursor is not None
    assert json.loads(next_cursor)["history_id"] == "205"

    # Expired historyId (404) -> falls back to messages().list() and still skips seen-1
    fail_history_404 = True
    fetched_get_ids.clear()
    _, fallback_msgs, fallback_cursor = gmail_connector._fetch_gmail_messages_sync(
        str(token_file),
        max_results=10,
        cursor=json.dumps({"history_id": "001"}),
        seen_ids={"seen-1"},
    )
    assert list_calls == 1
    assert [m["id"] for m in fallback_msgs] == ["fallback-3"]
    assert fetched_get_ids == ["fallback-3"]
    assert fallback_cursor is not None
    assert json.loads(fallback_cursor)["history_id"] == "200"


def test_shift_across_days_detects_destination_collisions_and_excludes_completed_blocks(
    db_session: Session,
) -> None:
    """Shifting across days checks destination day collisions and never moves completed blocks."""
    mon_day = date(2026, 12, 7)
    tue_day = date(2026, 12, 8)

    mon_study = ScheduleBlock(
        title="Monday Late Study",
        category="study",
        scheduled_start=datetime(2026, 12, 7, 22, 0, tzinfo=DHAKA_TZ).astimezone(UTC),
        scheduled_end=datetime(2026, 12, 7, 23, 0, tzinfo=DHAKA_TZ).astimezone(UTC),
        status=BlockStatus.PENDING.value,
        flexible=True,
        priority=4,
    )
    tue_early_flex = ScheduleBlock(
        title="Tuesday Early Flex",
        category="study",
        scheduled_start=datetime(2026, 12, 8, 8, 0, tzinfo=DHAKA_TZ).astimezone(UTC),
        scheduled_end=datetime(2026, 12, 8, 9, 0, tzinfo=DHAKA_TZ).astimezone(UTC),
        status=BlockStatus.PENDING.value,
        flexible=True,
        priority=4,
    )
    tue_completed_flex = ScheduleBlock(
        title="Tuesday Completed Flex",
        category="study",
        scheduled_start=datetime(2026, 12, 8, 9, 0, tzinfo=DHAKA_TZ).astimezone(UTC),
        scheduled_end=datetime(2026, 12, 8, 10, 0, tzinfo=DHAKA_TZ).astimezone(UTC),
        status=BlockStatus.COMPLETED.value,
        flexible=True,
        priority=4,
        completion_note="Finished early",
        verified_at=datetime(2026, 12, 8, 4, 0, tzinfo=UTC),
    )
    tue_fixed_class = ScheduleBlock(
        title="Tuesday DIU Fixed Class",
        category="academic",
        scheduled_start=datetime(2026, 12, 8, 10, 0, tzinfo=DHAKA_TZ).astimezone(UTC),
        scheduled_end=datetime(2026, 12, 8, 11, 30, tzinfo=DHAKA_TZ).astimezone(UTC),
        status=BlockStatus.PENDING.value,
        flexible=False,
        priority=5,
    )
    tue_late_flex = ScheduleBlock(
        title="Tuesday Late Flex",
        category="study",
        scheduled_start=datetime(2026, 12, 8, 11, 30, tzinfo=DHAKA_TZ).astimezone(UTC),
        scheduled_end=datetime(2026, 12, 8, 12, 30, tzinfo=DHAKA_TZ).astimezone(UTC),
        status=BlockStatus.PENDING.value,
        flexible=True,
        priority=3,
    )
    db_session.add_all(
        [mon_study, tue_early_flex, tue_completed_flex, tue_fixed_class, tue_late_flex]
    )
    db_session.commit()
    for b in (mon_study, tue_early_flex, tue_completed_flex, tue_fixed_class, tue_late_flex):
        db_session.refresh(b)

    assert mon_study.id is not None
    assert tue_completed_flex.id is not None
    assert tue_late_flex.id is not None

    # Directly shifting a completed block must be rejected
    with pytest.raises(ValueError, match="completed"):
        schedule_service.shift_block(
            db_session, block_id=tue_completed_flex.id, offset_minutes=30
        )

    # Shift Monday block onto Tuesday 09:30 -> must jump past Tue Completed (09-10) AND
    # Tue Fixed (10-11:30), landing at 11:30-12:30, cascading only Tue Late Flex -> 12:30-13:30.
    shifted, adjustments = schedule_service.shift_block(
        db_session,
        block_id=mon_study.id,
        new_start=datetime(2026, 12, 8, 9, 30, tzinfo=DHAKA_TZ),
        reason="Move to Tuesday",
    )

    shifted_start_local = schedule_service._as_utc(shifted.scheduled_start).astimezone(DHAKA_TZ)
    shifted_end_local = schedule_service._as_utc(shifted.scheduled_end).astimezone(DHAKA_TZ)
    assert (shifted_start_local.date(), shifted_start_local.hour, shifted_start_local.minute) == (
        tue_day,
        11,
        30,
    )
    assert (shifted_end_local.hour, shifted_end_local.minute) == (12, 30)

    adjusted_ids = {adj.schedule_block_id for adj in adjustments}
    assert adjusted_ids == {mon_study.id, tue_late_flex.id}

    # Verify completed flexible block history and fixed block are untouched
    db_session.refresh(tue_completed_flex)
    assert tue_completed_flex.status == BlockStatus.COMPLETED.value
    assert tue_completed_flex.completion_note == "Finished early"
    comp_start = schedule_service._as_utc(tue_completed_flex.scheduled_start).astimezone(DHAKA_TZ)
    assert (comp_start.date(), comp_start.hour, comp_start.minute) == (tue_day, 9, 0)

    db_session.refresh(tue_late_flex)
    late_start = schedule_service._as_utc(tue_late_flex.scheduled_start).astimezone(DHAKA_TZ)
    assert (late_start.hour, late_start.minute) == (12, 30)

    # Also test cross-midnight offset_minutes shift (+180m from Mon 22:00 -> Tue 01:00)
    mon_night = ScheduleBlock(
        title="Midnight Crossing Study",
        category="study",
        scheduled_start=datetime(2026, 12, 7, 22, 0, tzinfo=DHAKA_TZ).astimezone(UTC),
        scheduled_end=datetime(2026, 12, 7, 23, 0, tzinfo=DHAKA_TZ).astimezone(UTC),
        status=BlockStatus.PENDING.value,
        flexible=True,
    )
    tue_early_fixed = ScheduleBlock(
        title="Maintenance Window",
        category="work",
        scheduled_start=datetime(2026, 12, 8, 1, 30, tzinfo=DHAKA_TZ).astimezone(UTC),
        scheduled_end=datetime(2026, 12, 8, 2, 30, tzinfo=DHAKA_TZ).astimezone(UTC),
        status=BlockStatus.PENDING.value,
        flexible=False,
    )
    db_session.add_all([mon_night, tue_early_fixed])
    db_session.commit()
    db_session.refresh(mon_night)
    assert mon_night.id is not None and mon_day < tue_day

    shifted_night, _ = schedule_service.shift_block(
        db_session, block_id=mon_night.id, offset_minutes=180
    )
    night_start = schedule_service._as_utc(shifted_night.scheduled_start).astimezone(DHAKA_TZ)
    assert (night_start.date(), night_start.hour, night_start.minute) == (tue_day, 2, 30)


def test_materialize_day_unique_constraint_and_after_shift_idempotency(
    db_session: Session,
) -> None:
    """Materialization enforces DB uniqueness per (template, occurrence_date) even after shifts."""
    target = date(2026, 12, 7)  # Monday
    tmpl = schedule_service.create_template(
        db_session,
        RoutineTemplateCreate(
            title="Flexible Study Slot",
            day_of_week=0,
            start_time="10:00",
            end_time="11:00",
            category="study",
            flexible=True,
            priority=4,
            is_active=True,
        ),
    )
    assert tmpl.id is not None

    blocks1 = schedule_service.materialize_day(db_session, target_date=target)
    assert len(blocks1) == 1
    assert blocks1[0].occurrence_date == target
    assert blocks1[0].id is not None

    # Shift the materialized block to the next day (Tuesday)
    schedule_service.shift_block(
        db_session,
        block_id=blocks1[0].id,
        new_start=datetime(2026, 12, 8, 10, 0, tzinfo=DHAKA_TZ),
    )

    # Re-running materialize_day for Monday must NOT create a duplicate occurrence
    schedule_service.materialize_day(db_session, target_date=target)
    all_template_blocks = list(
        db_session.exec(
            select(ScheduleBlock).where(ScheduleBlock.routine_template_id == tmpl.id)
        ).all()
    )
    assert len(all_template_blocks) == 1

    # Direct duplicate insert for same (routine_template_id, occurrence_date) fails at DB level
    dup = ScheduleBlock(
        routine_template_id=tmpl.id,
        occurrence_date=target,
        title="Duplicate Attempt",
        category="study",
        scheduled_start=datetime(2026, 12, 7, 14, 0, tzinfo=DHAKA_TZ).astimezone(UTC),
        scheduled_end=datetime(2026, 12, 7, 15, 0, tzinfo=DHAKA_TZ).astimezone(UTC),
        status=BlockStatus.PENDING.value,
        flexible=True,
    )
    db_session.add(dup)
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()

    # Multiple ad-hoc blocks (routine_template_id=None, occurrence_date=None) remain allowed
    adhoc_1 = ScheduleBlock(
        title="Adhoc 1",
        category="study",
        scheduled_start=datetime(2026, 12, 7, 15, 0, tzinfo=DHAKA_TZ).astimezone(UTC),
        scheduled_end=datetime(2026, 12, 7, 16, 0, tzinfo=DHAKA_TZ).astimezone(UTC),
        flexible=True,
    )
    adhoc_2 = ScheduleBlock(
        title="Adhoc 2",
        category="study",
        scheduled_start=datetime(2026, 12, 7, 16, 0, tzinfo=DHAKA_TZ).astimezone(UTC),
        scheduled_end=datetime(2026, 12, 7, 17, 0, tzinfo=DHAKA_TZ).astimezone(UTC),
        flexible=True,
    )
    db_session.add_all([adhoc_1, adhoc_2])
    db_session.commit()


@pytest.mark.asyncio
async def test_inbox_notification_delivery_states_and_retries(
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Failed or unconfigured Telegram alerts are never marked delivered and retry cleanly."""
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_OWNER_CHAT_ID", raising=False)
    get_settings.cache_clear()
    telegram_bot._app = None

    # 1. Unconfigured Telegram -> returns False, stored as pending (notified_user=False)
    ev_pending = await inbox_service.ingest_event(
        db_session,
        UnifiedEventIngest(
            platform=Platform.GMAIL_DIU,
            account_label="DIU Gmail",
            external_account_id="gmail_diu",
            external_id="urgent-unconfigured-1",
            source_type=SourceType.EMAIL,
            sender_name="Exam Controller",
            subject_or_chat="Final Exam Notice",
            body_preview="Final exam schedule published for 43-K.",
        ),
    )
    assert ev_pending.urgency_score >= 75
    assert ev_pending.notified_user is False
    assert ev_pending.notification_status == NotificationStatus.PENDING.value
    assert ev_pending.notification_attempts == 1
    assert ev_pending.notification_error is not None

    # 2. Failing notifier -> catches error cleanly, marks failed (notified_user=False)
    async def failing_notify(_msg: str) -> bool:
        raise RuntimeError("Telegram network timeout")

    ev_failed = await inbox_service.ingest_event(
        db_session,
        UnifiedEventIngest(
            platform=Platform.GMAIL_DIU,
            account_label="DIU Gmail",
            external_account_id="gmail_diu",
            external_id="urgent-failed-2",
            source_type=SourceType.EMAIL,
            sender_name="CSE Dept",
            subject_or_chat="Quiz 2 Deadline",
            body_preview="Quiz 2 assignment deadline tonight.",
        ),
        notify_fn=failing_notify,
    )
    assert ev_failed.notified_user is False
    assert ev_failed.notification_status == NotificationStatus.FAILED.value
    assert ev_failed.notification_attempts == 1
    assert "Telegram network timeout" in (ev_failed.notification_error or "")

    # 3. Retry pending/failed alerts once Telegram is available -> delivers both
    delivered_msgs: list[str] = []

    async def working_notify(msg: str) -> bool:
        delivered_msgs.append(msg)
        return True

    retried = await inbox_service.retry_pending_notifications(
        db_session, notify_fn=working_notify
    )
    assert retried == 2
    assert len(delivered_msgs) == 2

    db_session.refresh(ev_pending)
    db_session.refresh(ev_failed)
    assert ev_pending.notified_user is True
    assert ev_pending.notification_status == NotificationStatus.DELIVERED.value
    assert ev_pending.notification_attempts == 2
    assert ev_pending.notification_error is None
    assert ev_failed.notified_user is True
    assert ev_failed.notification_status == NotificationStatus.DELIVERED.value
    assert ev_failed.notification_attempts == 2

    # 4. Subsequent retry does not re-send already delivered alerts
    retried_again = await inbox_service.retry_pending_notifications(
        db_session, notify_fn=working_notify
    )
    assert retried_again == 0
    assert len(delivered_msgs) == 2

    # 5. Remote job ingestion with unconfigured Telegram must NOT falsely mark job 'notified'
    job = await jobs_service.ingest_job_listing(
        db_session,
        JobIngestRequest(
            source_platform=JobSourcePlatform.LINKEDIN,
            title="Python Engineer",
            company="RemoteTest",
            location_or_mode="Remote",
            is_remote=True,
            url="https://example.com/jobs/1",
            required_skills=[],
        ),
    )
    assert job.pipeline_status == JobPipelineStatus.NEW.value


def test_habit_checkin_reply_idempotent_on_retry_and_scoped_per_prompt(
    client: tuple[TestClient, _DeterministicCheckInParser],
    db_session: Session,
) -> None:
    """Duplicate replies on the same check-in do not duplicate logs; new prompts work."""
    test_client, parser = client

    p1 = habits_service.create_checkin_prompt(
        db_session,
        CheckInCreate(
            trigger_type=TriggerType.MEAL_CHECK,
            prompt_text="Afternoon check-in #1",
            channel=CheckInChannel.DESKTOP_UI,
        ),
    )
    assert p1.id is not None

    reply_text = "Ate rice and studied FastAPI"
    resp1 = test_client.post(
        f"/api/habits/checkins/{p1.id}/reply",
        json={"raw_response": reply_text},
    )
    assert resp1.status_code == 200
    body1 = resp1.json()
    assert len(body1["food_logs"]) == 1
    assert len(body1["activity_logs"]) == 1
    assert parser.calls == 1

    # Retry identical reply on same checkin_id -> idempotent, returns existing logs, no re-parse
    resp2 = test_client.post(
        f"/api/habits/checkins/{p1.id}/reply",
        json={"raw_response": f"  {reply_text}  "},
    )
    assert resp2.status_code == 200
    body2 = resp2.json()
    assert [f["id"] for f in body2["food_logs"]] == [f["id"] for f in body1["food_logs"]]
    assert [a["id"] for a in body2["activity_logs"]] == [a["id"] for a in body1["activity_logs"]]
    assert parser.calls == 1
    assert len(list(db_session.exec(select(FoodLog)).all())) == 1
    assert len(list(db_session.exec(select(ActivityLog)).all())) == 1

    # Different reply on already-responded checkin_id -> 409 Conflict, no extra logs
    conflict_resp = test_client.post(
        f"/api/habits/checkins/{p1.id}/reply",
        json={"raw_response": "Different reply payload"},
    )
    assert conflict_resp.status_code == 409
    assert len(list(db_session.exec(select(FoodLog)).all())) == 1
    assert len(list(db_session.exec(select(ActivityLog)).all())) == 1

    # Distinct later check-in prompt with the exact same text must still work normally
    p2 = habits_service.create_checkin_prompt(
        db_session,
        CheckInCreate(
            trigger_type=TriggerType.MEAL_CHECK,
            prompt_text="Evening check-in #2",
            channel=CheckInChannel.DESKTOP_UI,
        ),
    )
    assert p2.id is not None
    resp_p2 = test_client.post(
        f"/api/habits/checkins/{p2.id}/reply",
        json={"raw_response": reply_text},
    )
    assert resp_p2.status_code == 200
    assert parser.calls == 2
    assert len(list(db_session.exec(select(FoodLog)).all())) == 2
    assert len(list(db_session.exec(select(ActivityLog)).all())) == 2


def test_job_state_transitions_and_packet_generation_failure_safety(
    client: tuple[TestClient, _DeterministicCheckInParser],
    db_session: Session,
) -> None:
    """Job transitions guard against applied regression and clean packet generation failures."""
    test_client, _ = client

    db_session.add(
        UserProfile(
            full_name="Mahi",
            headline="Backend Engineer",
            skills_summary_json='["Python", "FastAPI"]',
        )
    )
    job = JobListing(
        source_platform=JobSourcePlatform.LINKEDIN.value,
        title="Backend Developer",
        company="SafeStateCorp",
        location_or_mode="Remote",
        is_remote=True,
        url="https://jobs.example.com/safe",
        match_score=90,
        pipeline_status=JobPipelineStatus.NOTIFIED.value,
    )
    db_session.add(job)
    db_session.commit()
    db_session.refresh(job)
    assert job.id is not None

    # 1. Packet generation failure leaves status clean (does NOT strand in 'approved')
    class _FailingGenerator:
        def generate(self, _profile: UserProfile, _job: JobListing) -> GeneratedPacketPayload:
            raise RuntimeError("Gemini upstream unavailable")

    with pytest.raises(RuntimeError, match="Gemini upstream unavailable"):
        jobs_service.approve_job_and_generate_packet(
            db_session, job.id, generator=_FailingGenerator()
        )
    db_session.refresh(job)
    assert job.pipeline_status == JobPipelineStatus.NOTIFIED.value
    assert (
        db_session.exec(
            select(ApplicationPacket).where(ApplicationPacket.job_listing_id == job.id)
        ).first()
        is None
    )

    # 2. Cannot jump straight from notified -> applied or packet_ready without packet
    bad_applied = test_client.post(f"/api/jobs/{job.id}/status", json={"status": "applied"})
    assert bad_applied.status_code == 400
    bad_packet = test_client.post(f"/api/jobs/{job.id}/status", json={"status": "packet_ready"})
    assert bad_packet.status_code == 400

    # 3. Successful approve transitions notified -> packet_ready
    class _WorkingGenerator:
        def generate(self, _profile: UserProfile, _job: JobListing) -> GeneratedPacketPayload:
            return GeneratedPacketPayload(
                tailored_resume_md="# Mahi\n- Python",
                cover_letter_text="Dear Hiring Team",
                screening_answers={},
                missing_info_flags=[],
            )

    packet = jobs_service.approve_job_and_generate_packet(
        db_session, job.id, generator=_WorkingGenerator()
    )
    db_session.refresh(job)
    assert job.pipeline_status == JobPipelineStatus.PACKET_READY.value

    # 4. Advance to applied, then interview
    jobs_service.update_pipeline_status(db_session, job.id, JobPipelineStatus.APPLIED)
    db_session.refresh(job)
    assert job.pipeline_status == JobPipelineStatus.APPLIED.value

    # Re-approving an applied job returns existing packet WITHOUT regressing status to packet_ready
    re_approved = jobs_service.approve_job_and_generate_packet(
        db_session, job.id, generator=_WorkingGenerator()
    )
    assert re_approved.id == packet.id
    db_session.refresh(job)
    assert job.pipeline_status == JobPipelineStatus.APPLIED.value

    # Explicit status API cannot regress applied -> packet_ready, new, or ignored
    for invalid_target in ("packet_ready", "new", "notified", "ignored"):
        reg_resp = test_client.post(
            f"/api/jobs/{job.id}/status", json={"status": invalid_target}
        )
        assert reg_resp.status_code == 400
        db_session.refresh(job)
        assert job.pipeline_status == JobPipelineStatus.APPLIED.value

    # Applied -> interview is valid, and re-approving interview also preserves interview
    jobs_service.update_pipeline_status(db_session, job.id, JobPipelineStatus.INTERVIEW)
    jobs_service.approve_job_and_generate_packet(
        db_session, job.id, generator=_WorkingGenerator()
    )
    db_session.refresh(job)
    assert job.pipeline_status == JobPipelineStatus.INTERVIEW.value


@pytest.mark.asyncio
async def test_diuroutine_partial_scrape_guard_and_future_block_reconciliation(
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Partial scrapes preserve templates; valid diffs reconcile only future pending blocks."""
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_OWNER_CHAT_ID", raising=False)
    get_settings.cache_clear()
    telegram_bot._app = None

    # Use fixed future/past dates relative to current Dhaka time
    now_local = datetime.now(DHAKA_TZ)
    future_day = (now_local + timedelta(days=7)).date()
    # Align future_mon to Monday (weekday == 0) and past_mon to previous Monday
    days_until_mon = (0 - future_day.weekday()) % 7
    future_mon = future_day + timedelta(days=days_until_mon)
    past_mon = future_mon - timedelta(days=14)

    initial_slots = [
        {
            "day": "Monday",
            "course_code": "SE311",
            "title": "Software Architecture",
            "start_time": "08:30",
            "end_time": "10:00",
            "room": "AB4-502",
        },
        {
            "day": "Monday",
            "course_code": "SE341",
            "title": "Cloud Computing",
            "start_time": "10:00",
            "end_time": "11:30",
            "room": "AB4-503",
        },
        {
            "day": "Tuesday",
            "course_code": "SE321",
            "title": "Software Testing",
            "start_time": "11:30",
            "end_time": "13:00",
            "room": "KT-401",
        },
        {
            "day": "Wednesday",
            "course_code": "SE331",
            "title": "AI Systems",
            "start_time": "14:00",
            "end_time": "15:30",
            "room": "KT-202",
        },
    ]

    res_init = await sync_diu_routine(
        db_session,
        fetch_routine_fn=lambda _u, _s: _async_return(initial_slots),
    )
    assert res_init == DiuRoutineSyncResult(
        added=4,
        updated=0,
        deactivated=0,
        unchanged=0,
        notified=False,  # Telegram is unconfigured, so notified must be False
        skipped_empty_fetch=False,
    )

    # 1. Partial scrape (1 of 4 slots across 1 of 3 days) must NOT deactivate valid templates
    res_partial = await sync_diu_routine(
        db_session,
        fetch_routine_fn=lambda _u, _s: _async_return([initial_slots[0]]),
    )
    assert res_partial.skipped_empty_fetch is True
    assert res_partial.deactivated == 0
    active_templates = list(
        db_session.exec(
            select(RoutineTemplate).where(RoutineTemplate.is_active == True)  # noqa: E712
        ).all()
    )
    assert len(active_templates) == 4

    # 2. Truncated HTML scrape must also be skipped cleanly
    truncated_html = (
        "<html><body><table><tr><td>Monday</td><td>08:30 - 10:00</td>"
        "<td>SE311 Software Architecture</td></tr>"
    )
    res_trunc = await sync_diu_routine(
        db_session,
        fetch_routine_fn=lambda _u, _s: _async_return(truncated_html),
    )
    assert res_trunc.skipped_empty_fetch is True
    assert res_trunc.deactivated == 0

    # Materialize past Monday and future Monday/Tuesday
    future_tue = future_mon + timedelta(days=1)
    past_blocks = schedule_service.materialize_day(db_session, target_date=past_mon)
    future_mon_blocks = schedule_service.materialize_day(db_session, target_date=future_mon)
    future_tue_blocks = schedule_service.materialize_day(db_session, target_date=future_tue)
    assert len(past_blocks) == 2
    assert len(future_mon_blocks) == 2
    assert len(future_tue_blocks) == 1

    # Mark one past block completed, keep the other past block pending
    assert past_blocks[0].id is not None
    schedule_service.update_block_status(db_session, past_blocks[0].id, BlockStatus.COMPLETED)

    # Create a future completed block for SE321 on next Tuesday to ensure completed history is kept
    se321_tmpl = db_session.exec(
        select(RoutineTemplate).where(RoutineTemplate.course_or_tag == "DIU:SE321")
    ).one()
    next_tue = future_tue + timedelta(days=7)
    completed_future_se321 = ScheduleBlock(
        routine_template_id=se321_tmpl.id,
        occurrence_date=next_tue,
        title=se321_tmpl.title,
        category="academic",
        scheduled_start=datetime.combine(
            next_tue, schedule_service._parse_hhmm("11:30"), tzinfo=DHAKA_TZ
        ).astimezone(UTC),
        scheduled_end=datetime.combine(
            next_tue, schedule_service._parse_hhmm("13:00"), tzinfo=DHAKA_TZ
        ).astimezone(UTC),
        status=BlockStatus.COMPLETED.value,
        flexible=False,
    )
    db_session.add(completed_future_se321)
    db_session.commit()
    db_session.refresh(completed_future_se321)

    # 3. Valid diff: update SE311 & SE321, deactivate SE341, add SE351
    diff_slots = [
        {
            "day": "Monday",
            "course_code": "SE311",
            "title": "Software Architecture & Design",
            "start_time": "08:30",
            "end_time": "10:15",
            "room": "AB4-502",
        },
        {
            "day": "Tuesday",
            "course_code": "SE321",
            "title": "Software QA & Testing",
            "start_time": "11:30",
            "end_time": "13:00",
            "room": "KT-401",
        },
        {
            "day": "Wednesday",
            "course_code": "SE331",
            "title": "AI Systems",
            "start_time": "14:00",
            "end_time": "15:30",
            "room": "KT-202",
        },
        {
            "day": "Monday",
            "course_code": "SE351",
            "title": "Distributed Systems",
            "start_time": "12:00",
            "end_time": "13:30",
            "room": "AB4-601",
        },
    ]

    alerts: list[str] = []

    async def fake_notify(msg: str) -> bool:
        alerts.append(msg)
        return True

    res_diff = await sync_diu_routine(
        db_session,
        fetch_routine_fn=lambda _u, _s: _async_return(diff_slots),
        notify_fn=fake_notify,
    )
    assert res_diff == DiuRoutineSyncResult(
        added=1,
        updated=2,
        deactivated=1,
        unchanged=1,
        notified=True,
        skipped_empty_fetch=False,
    )
    assert len(alerts) == 1

    # Verify future Monday blocks reconciled:
    # - SE311 updated title & end_time
    # - SE341 (deactivated) marked skipped
    # - SE351 (added) materialized onto future_mon
    future_mon_after = schedule_service.get_day_blocks(db_session, future_mon)
    by_title = {b.title: b for b in future_mon_after}
    assert "Software Architecture & Design" in by_title
    se311_end = schedule_service._as_utc(
        by_title["Software Architecture & Design"].scheduled_end
    ).astimezone(DHAKA_TZ)
    assert (se311_end.hour, se311_end.minute) == (10, 15)

    assert by_title["Cloud Computing"].status == BlockStatus.SKIPPED.value
    assert "Distributed Systems" in by_title
    assert by_title["Distributed Systems"].status == BlockStatus.PENDING.value

    # Future pending SE321 updated, while completed future SE321 kept its historical title/status
    future_tue_after = schedule_service.get_day_blocks(db_session, future_tue)
    assert future_tue_after[0].title == "Software QA & Testing"
    db_session.refresh(completed_future_se321)
    assert completed_future_se321.title == "Software Testing"
    assert completed_future_se321.status == BlockStatus.COMPLETED.value

    # Past blocks (both completed SE311 and past pending SE341) remain untouched
    past_after = schedule_service.get_day_blocks(db_session, past_mon)
    assert [b.title for b in past_after] == ["Software Architecture", "Cloud Computing"]
    assert past_after[0].status == BlockStatus.COMPLETED.value
    assert past_after[1].status == BlockStatus.PENDING.value


async def _async_return(value: Any) -> Any:
    return value
