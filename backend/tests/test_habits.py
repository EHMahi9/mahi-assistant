from collections.abc import Generator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlalchemy.engine import Engine
from sqlmodel import Session, SQLModel, create_engine, select

from backend.app.connectors.telegram_bot import handle_owner_callback, handle_owner_text
from backend.app.core.config import get_settings
from backend.app.core.database import get_session
from backend.app.domains.habits.models import (
    ActivityLog,
    ActivityType,
    CheckInPrompt,
    FoodLog,
    MealType,
)
from backend.app.domains.habits.parser import get_checkin_parser
from backend.app.domains.habits.schemas import (
    ParsedActivityItem,
    ParsedCheckIn,
    ParsedMealItem,
)
from backend.app.domains.habits.service import create_overdue_checkins
from backend.app.domains.schedule.models import BlockStatus, ScheduleBlock
from backend.app.main import app


class FakeCheckInParser:
    """Deterministic in-memory parser for unit tests (zero network calls)."""

    def parse(self, text: str, reference_time_local: datetime) -> ParsedCheckIn:
        return ParsedCheckIn(
            meals=[
                ParsedMealItem(
                    meal_type=MealType.LUNCH,
                    items_summary="Rice and chicken",
                    eaten_at_local=reference_time_local.replace(hour=14, minute=15, second=0),
                )
            ],
            activities=[
                ParsedActivityItem(
                    activity_type=ActivityType.GAMING,
                    details="Played MLBB",
                    duration_minutes=60,
                ),
                ParsedActivityItem(
                    activity_type=ActivityType.STUDY,
                    details="Studying Django",
                    duration_minutes=30,
                ),
            ],
            recommended_next_action="Continue Django models tutorial for 45 minutes.",
        )


@pytest.fixture
def test_engine(tmp_path: Path) -> Generator[Engine, None, None]:
    """Provide an isolated temporary SQLite engine."""
    db_path = tmp_path / "test_habits.db"
    engine = create_engine(
        f"sqlite:///{db_path}",
        connect_args={"check_same_thread": False},
    )

    @event.listens_for(engine, "connect")
    def _set_sqlite_pragma(dbapi_connection: object, _connection_record: object) -> None:
        cursor = dbapi_connection.cursor()  # type: ignore[attr-defined]
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    SQLModel.metadata.create_all(engine)
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture
def client(
    test_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> Generator[TestClient, None, None]:
    """Provide a TestClient with isolated DB, disabled scheduler, and mocked parser."""
    monkeypatch.setenv("SCHEDULER_ENABLED", "false")
    monkeypatch.setenv("OWNER_API_TOKEN", "test-owner-token")
    get_settings.cache_clear()

    def _override_get_session() -> Generator[Session, None, None]:
        with Session(test_engine) as session:
            yield session

    app.dependency_overrides[get_session] = _override_get_session
    app.dependency_overrides[get_checkin_parser] = FakeCheckInParser
    try:
        with TestClient(app, headers={"Authorization": "Bearer test-owner-token"}) as test_client:
            yield test_client
    finally:
        app.dependency_overrides.clear()
        get_settings.cache_clear()


def test_overdue_block_detection_idempotent(test_engine: Engine) -> None:
    """Overdue pending block creates one post_task check-in and does not duplicate on re-run."""
    now = datetime(2026, 12, 7, 10, 0, tzinfo=UTC)
    with Session(test_engine) as session:
        overdue_block = ScheduleBlock(
            title="Morning DSA",
            category="study",
            scheduled_start=now - timedelta(minutes=75),
            scheduled_end=now - timedelta(minutes=15),
            status=BlockStatus.PENDING.value,
            flexible=True,
        )
        not_yet_overdue = ScheduleBlock(
            title="Recent Block",
            category="study",
            scheduled_start=now - timedelta(minutes=30),
            scheduled_end=now - timedelta(minutes=5),
            status=BlockStatus.PENDING.value,
            flexible=True,
        )
        completed_block = ScheduleBlock(
            title="Completed Block",
            category="study",
            scheduled_start=now - timedelta(minutes=120),
            scheduled_end=now - timedelta(minutes=60),
            status=BlockStatus.COMPLETED.value,
            flexible=True,
        )
        session.add_all([overdue_block, not_yet_overdue, completed_block])
        session.commit()

        first_prompts = create_overdue_checkins(session, now_utc=now, grace_minutes=10)
        assert len(first_prompts) == 1
        assert first_prompts[0].related_block_id == overdue_block.id
        assert first_prompts[0].trigger_type == "post_task"

        second_prompts = create_overdue_checkins(session, now_utc=now, grace_minutes=10)
        assert len(second_prompts) == 0
        assert len(session.exec(select(CheckInPrompt)).all()) == 1


def test_reply_to_checkin_persists_food_and_activity_logs(
    client: TestClient, test_engine: Engine
) -> None:
    """Replying to a check-in persists FoodLog, ActivityLog, and returns next action."""
    create_resp = client.post(
        "/api/habits/checkins",
        json={
            "trigger_type": "meal_check",
            "prompt_text": "Afternoon Check-In: What have you eaten and worked on?",
            "channel": "desktop_ui",
        },
    )
    assert create_resp.status_code == 201, create_resp.text
    checkin_id = create_resp.json()["id"]

    reply_resp = client.post(
        f"/api/habits/checkins/{checkin_id}/reply",
        json={
            "raw_response": (
                "Ate rice and chicken at 2:15 PM, played MLBB for an hour, "
                "now studying Django"
            )
        },
    )
    assert reply_resp.status_code == 200, reply_resp.text
    data = reply_resp.json()
    assert data["recommended_next_action"] == "Continue Django models tutorial for 45 minutes."
    assert len(data["food_logs"]) == 1
    assert data["food_logs"][0]["items_summary"] == "Rice and chicken"
    assert len(data["activity_logs"]) == 2

    with Session(test_engine) as session:
        assert len(session.exec(select(FoodLog)).all()) == 1
        assert len(session.exec(select(ActivityLog)).all()) == 2
        prompt = session.get(CheckInPrompt, checkin_id)
        assert prompt is not None
        assert prompt.responded_at is not None
        assert prompt.parsed_payload_json is not None


def test_telegram_owner_guard_and_handlers(test_engine: Engine) -> None:
    """Unauthorized chat IDs are ignored; owner texts and button callbacks work end-to-end."""
    owner_id = 123456789
    intruder_id = 999999999

    @contextmanager
    def _session_factory() -> Generator[Session, None, None]:
        with Session(test_engine) as session:
            yield session

    # 1. Unauthorized chat ID must be ignored for both text and callback
    assert (
        handle_owner_text(
            intruder_id,
            "Ate biryani",
            owner_chat_id=owner_id,
            session_factory=_session_factory,
            parser=FakeCheckInParser(),
        )
        is None
    )
    assert (
        handle_owner_callback(
            intruder_id,
            "block:complete:1",
            owner_chat_id=owner_id,
            session_factory=_session_factory,
        )
        is None
    )

    # 2. Owner free-text with no open prompt auto-creates an ad-hoc CheckInPrompt & logs it
    reply = handle_owner_text(
        owner_id,
        "Ate rice and chicken at 2:15 PM, played MLBB for an hour",
        owner_chat_id=owner_id,
        session_factory=_session_factory,
        parser=FakeCheckInParser(),
    )
    assert reply is not None
    assert "Logged 1 meal(s) and 2 activity(ies)." in reply
    assert "Next: Continue Django models tutorial for 45 minutes." in reply

    # 3. Owner inline button updates ScheduleBlock AND marks associated CheckInPrompt responded
    now = datetime(2026, 12, 7, 10, 0, tzinfo=UTC)
    with Session(test_engine) as session:
        block = ScheduleBlock(
            title="Evening Study",
            category="study",
            scheduled_start=now - timedelta(minutes=75),
            scheduled_end=now - timedelta(minutes=15),
            status=BlockStatus.PENDING.value,
            flexible=True,
        )
        session.add(block)
        session.commit()
        session.refresh(block)
        block_id = block.id
        prompts = create_overdue_checkins(session, now_utc=now, grace_minutes=10)
        prompt_id = prompts[0].id

    cb_reply = handle_owner_callback(
        owner_id,
        f"block:complete:{block_id}",
        owner_chat_id=owner_id,
        session_factory=_session_factory,
    )
    assert cb_reply == "Marked 'Evening Study' as completed."

    with Session(test_engine) as session:
        updated_block = session.get(ScheduleBlock, block_id)
        updated_prompt = session.get(CheckInPrompt, prompt_id)
        assert updated_block is not None and updated_block.status == BlockStatus.COMPLETED.value
        assert updated_prompt is not None and updated_prompt.responded_at is not None
        assert updated_prompt.raw_response == "button:done"
