from collections.abc import Generator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlmodel import Session, SQLModel, create_engine, select

from backend.app.core.config import get_settings
from backend.app.core.database import get_session
from backend.app.domains.inbox import service as inbox_service
from backend.app.domains.inbox.models import (
    EventCategory,
    Platform,
    SourceType,
    UnifiedEvent,
)
from backend.app.domains.inbox.schemas import TriageResult, UnifiedEventIngest
from backend.app.main import app


class FakeTriageClassifier:
    """Deterministic in-memory Stage 2 classifier for unit tests (zero network calls)."""

    def __init__(self, result: TriageResult | None = None) -> None:
        self.calls: int = 0
        self._result = result or TriageResult(
            category=EventCategory.SOCIAL,
            urgency_score=42,
            action_required=False,
            reason="Mocked LLM classification",
        )

    def classify(self, event: UnifiedEventIngest) -> TriageResult:
        self.calls += 1
        return self._result


@pytest.fixture
def db_session(tmp_path: Path) -> Generator[Session, None, None]:
    """Provide an isolated SQLite database session with foreign keys enabled."""
    db_file = tmp_path / "test_inbox.db"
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


@pytest.fixture
def client(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> Generator[TestClient, None, None]:
    """Provide a FastAPI TestClient wired to the isolated test DB."""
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


@pytest.mark.asyncio
async def test_ingest_deduplication_and_no_double_notify(db_session: Session) -> None:
    """Ingesting the same (account_id, external_id) twice creates 1 row and notifies once."""
    account = inbox_service.get_or_create_account(
        db_session,
        platform=Platform.GMAIL_DIU,
        account_label="DIU Gmail",
        external_account_id="student@diu.edu.bd",
    )
    assert account.id is not None

    notifications: list[str] = []

    async def fake_notify(message: str) -> None:
        notifications.append(message)

    payload = UnifiedEventIngest(
        account_id=account.id,
        external_id="msg-dup-001",
        source_type=SourceType.EMAIL,
        sender_name="Exam Controller",
        sender_handle="exam@diu.edu.bd",
        subject_or_chat="Final Exam Schedule Update",
        body_preview="Your CSE final exam deadline has been updated.",
    )

    first = await inbox_service.ingest_event(db_session, payload, notify_fn=fake_notify)
    second = await inbox_service.ingest_event(db_session, payload, notify_fn=fake_notify)

    rows = db_session.exec(select(UnifiedEvent)).all()
    assert len(rows) == 1
    assert first.id == second.id
    assert len(notifications) == 1
    assert first.notified_user is True


@pytest.mark.asyncio
async def test_stage1_deterministic_rule_boost(db_session: Session) -> None:
    """DIU exam/deadline email hits Stage 1 (>= 75), triggers notification, and skips LLM."""
    classifier = FakeTriageClassifier()
    notifications: list[str] = []

    async def fake_notify(message: str) -> None:
        notifications.append(message)

    payload = UnifiedEventIngest(
        platform=Platform.GMAIL_DIU,
        account_label="DIU Gmail",
        external_account_id="diu-acc",
        external_id="msg-diu-exam-01",
        source_type=SourceType.EMAIL,
        sender_name="CSE Dept",
        sender_handle="office@diu.edu.bd",
        subject_or_chat="Quiz 2 & Assignment Deadline",
        body_preview="Reminder: Quiz 2 is tomorrow and assignment deadline is Friday.",
    )

    event_row = await inbox_service.ingest_event(
        db_session,
        payload,
        classifier=classifier,
        notify_fn=fake_notify,
    )

    assert classifier.calls == 0
    assert event_row.category == EventCategory.ACADEMIC.value
    assert event_row.urgency_score >= 75
    assert event_row.action_required is True
    assert event_row.notified_user is True
    assert len(notifications) == 1


@pytest.mark.asyncio
async def test_stage2_mocked_llm_classifier_for_ambiguous_message(db_session: Session) -> None:
    """Ambiguous messages bypass Stage 1 and use the injected Stage 2 classifier."""
    classifier = FakeTriageClassifier(
        result=TriageResult(
            category=EventCategory.URGENT_PERSONAL,
            urgency_score=80,
            action_required=True,
            reason="Family follow-up needed",
        )
    )
    notifications: list[str] = []

    async def fake_notify(message: str) -> None:
        notifications.append(message)

    payload = UnifiedEventIngest(
        platform=Platform.TELEGRAM,
        account_label="Telegram User",
        external_account_id="tg-user",
        external_id="tg-msg-99",
        source_type=SourceType.CHAT_DM,
        sender_name="Brother",
        sender_handle="@bro_handle",
        subject_or_chat="Family Chat",
        body_preview="Please call mom when you get home tonight.",
    )

    event_row = await inbox_service.ingest_event(
        db_session,
        payload,
        classifier=classifier,
        notify_fn=fake_notify,
    )

    assert classifier.calls == 1
    assert event_row.category == EventCategory.URGENT_PERSONAL.value
    assert event_row.urgency_score == 80
    assert event_row.action_required is True
    assert event_row.notified_user is True
    assert len(notifications) == 1


def test_priority_feed_sorting_and_filters(
    client: TestClient,
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """GET /api/inbox/feed sorts by urgency_score DESC and honors unread_only & category."""
    account = inbox_service.get_or_create_account(
        db_session,
        platform=Platform.GMAIL_PERSONAL,
        account_label="Personal Gmail",
        external_account_id="me@gmail.com",
    )
    assert account.id is not None

    now_utc = datetime.now(UTC)
    events = [
        UnifiedEvent(
            account_id=account.id,
            external_id="e-low",
            source_type=SourceType.EMAIL.value,
            sender_name="Newsletter",
            subject_or_chat="Weekly Digest",
            body_preview="Top 10 links this week",
            received_at=now_utc - timedelta(minutes=10),
            urgency_score=20,
            category=EventCategory.LOW_PRIORITY.value,
            is_read=False,
        ),
        UnifiedEvent(
            account_id=account.id,
            external_id="e-job-read",
            source_type=SourceType.EMAIL.value,
            sender_name="Recruiter",
            subject_or_chat="Backend Internship Interview",
            body_preview="We would like to schedule your interview.",
            received_at=now_utc - timedelta(minutes=5),
            urgency_score=92,
            category=EventCategory.JOB_OPPORTUNITY.value,
            is_read=True,
        ),
        UnifiedEvent(
            account_id=account.id,
            external_id="e-acad-unread",
            source_type=SourceType.EMAIL.value,
            sender_name="DIU Faculty",
            subject_or_chat="Midterm Exam Notice",
            body_preview="Midterm starts at 9:00 AM.",
            received_at=now_utc,
            urgency_score=85,
            category=EventCategory.ACADEMIC.value,
            is_read=False,
        ),
    ]
    for ev in events:
        db_session.add(ev)
    db_session.commit()

    # Unfiltered feed sorted by urgency_score DESC
    resp = client.get("/api/inbox/feed")
    assert resp.status_code == 200
    data = resp.json()
    assert [item["external_id"] for item in data] == ["e-job-read", "e-acad-unread", "e-low"]
    # Verify Asia/Dhaka (+06:00) conversion at API boundary
    assert data[0]["received_at"].endswith("+06:00")

    # unread_only=true excludes e-job-read
    resp_unread = client.get("/api/inbox/feed", params={"unread_only": "true"})
    assert resp_unread.status_code == 200
    assert [item["external_id"] for item in resp_unread.json()] == ["e-acad-unread", "e-low"]

    # category=academic filter
    resp_cat = client.get("/api/inbox/feed", params={"category": "academic"})
    assert resp_cat.status_code == 200
    assert [item["external_id"] for item in resp_cat.json()] == ["e-acad-unread"]

    # Mark e-acad-unread as read via POST /api/inbox/events/{id}/read
    acad_id = data[1]["id"]
    mark_resp = client.post(f"/api/inbox/events/{acad_id}/read")
    assert mark_resp.status_code == 200
    assert mark_resp.json()["is_read"] is True

    # POST /api/inbox/sync gracefully no-ops when connectors are unconfigured
    from backend.app.core.config import get_settings

    monkeypatch.setenv("DIU_NOTICE_URL", "")
    get_settings.cache_clear()
    try:
        sync_resp = client.post("/api/inbox/sync")
    finally:
        monkeypatch.delenv("DIU_NOTICE_URL", raising=False)
        get_settings.cache_clear()
    assert sync_resp.status_code == 200
    assert sync_resp.json() == {
        "gmail_ingested": 0,
        "telegram_ingested": 0,
        "diu_notices_ingested": 0,
        "total_ingested": 0,
    }
