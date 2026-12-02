from collections.abc import Generator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlmodel import Session, SQLModel, create_engine, select

from backend.app.core.config import get_settings
from backend.app.core.database import get_session
from backend.app.domains.inbox.models import EventCategory, SourceType, UnifiedEvent
from backend.app.main import app


@pytest.fixture
def client_and_session(
    tmp_path: Path,
) -> Generator[tuple[TestClient, Session], None, None]:
    """Provide a TestClient and Session backed by an isolated SQLite database."""
    db_path = tmp_path / "test_whatsapp_webhook.db"
    test_engine = create_engine(
        f"sqlite:///{db_path}",
        connect_args={"check_same_thread": False},
    )

    @event.listens_for(test_engine, "connect")
    def _set_sqlite_pragma(dbapi_connection: object, _connection_record: object) -> None:
        cursor = dbapi_connection.cursor()  # type: ignore[attr-defined]
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    SQLModel.metadata.create_all(test_engine)

    with Session(test_engine) as session:

        def _override_get_session() -> Generator[Session, None, None]:
            yield session

        app.dependency_overrides[get_session] = _override_get_session
        try:
            with TestClient(app) as test_client:
                yield test_client, session
        finally:
            app.dependency_overrides.clear()

    test_engine.dispose()


def test_whatsapp_group_and_dm_ingest_triage_and_dedup(
    client_and_session: tuple[TestClient, Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Valid group & DM payloads ingest, triage, deduplicate, and avoid cross-chat collisions."""
    client, session = client_and_session
    monkeypatch.setenv("WHATSAPP_WEBHOOK_SECRET", "test-wa-secret")
    get_settings.cache_clear()
    webhook_headers = {"X-Webhook-Secret": "test-wa-secret"}

    async def fake_send_message(_text: str) -> None:
        return None

    monkeypatch.setattr(
        "backend.app.domains.inbox.service.telegram_bot.send_message",
        fake_send_message,
    )

    try:
        group_payload = {
            "messageId": "MSG-100",
            "chatId": "1203630001@g.us",
            "chatName": "DIU SWE 43-K",
            "fromName": "CR Mahi",
            "fromNumber": "8801711000000",
            "isGroup": True,
            "text": "Reminder: SE311 quiz tomorrow at 9:00 AM in AB4-502.",
            "timestamp": 1733180400,
        }
        resp1 = client.post(
            "/api/inbox/webhooks/whatsapp", json=group_payload, headers=webhook_headers
        )
        assert resp1.status_code == 200
        body1 = resp1.json()
        assert body1["ignored"] is False
        assert body1["event"]["source_type"] == SourceType.CHAT_GROUP.value
        assert body1["event"]["external_id"] == "1203630001@g.us:MSG-100"
        assert body1["event"]["category"] == EventCategory.ACADEMIC.value
        assert body1["event"]["subject_or_chat"] == "DIU SWE 43-K"

        # Retry of the exact same chatId + messageId deduplicates
        resp_dup = client.post(
            "/api/inbox/webhooks/whatsapp", json=group_payload, headers=webhook_headers
        )
        assert resp_dup.status_code == 200
        assert resp_dup.json()["event"]["id"] == body1["event"]["id"]

        # Same messageId in a different DM chat does NOT collide
        dm_payload = {
            "messageId": "MSG-100",
            "chatId": "8801811000000@s.whatsapp.net",
            "chatName": "Recruiter",
            "fromName": "HR Lead",
            "isGroup": False,
            "text": "Are you free for a backend internship interview tomorrow?",
            "timestamp": 1733180500000,
        }
        resp2 = client.post(
            "/api/inbox/webhooks/whatsapp", json=dm_payload, headers=webhook_headers
        )
        assert resp2.status_code == 200
        body2 = resp2.json()
        assert body2["ignored"] is False
        assert body2["event"]["source_type"] == SourceType.CHAT_DM.value
        assert body2["event"]["external_id"] == "8801811000000@s.whatsapp.net:MSG-100"
        assert body2["event"]["category"] == EventCategory.JOB_OPPORTUNITY.value
        assert body2["event"]["id"] != body1["event"]["id"]

        rows = list(session.exec(select(UnifiedEvent)).all())
        assert len(rows) == 2
    finally:
        monkeypatch.delenv("WHATSAPP_WEBHOOK_SECRET", raising=False)
        get_settings.cache_clear()


def test_whatsapp_webhook_secret_enforcement(
    client_and_session: tuple[TestClient, Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When WHATSAPP_WEBHOOK_SECRET is configured, require matching X-Webhook-Secret header."""
    client, _session = client_and_session
    monkeypatch.setenv("WHATSAPP_WEBHOOK_SECRET", "super-secret-token")
    get_settings.cache_clear()

    payload = {
        "messageId": "MSG-SEC-1",
        "chatId": "8801911000000@s.whatsapp.net",
        "fromName": "Friend",
        "isGroup": False,
        "text": "Exam schedule updated!",
    }

    try:
        missing = client.post("/api/inbox/webhooks/whatsapp", json=payload)
        assert missing.status_code == 401

        wrong = client.post(
            "/api/inbox/webhooks/whatsapp",
            json=payload,
            headers={"X-Webhook-Secret": "wrong-token"},
        )
        assert wrong.status_code == 401

        valid = client.post(
            "/api/inbox/webhooks/whatsapp",
            json=payload,
            headers={"X-Webhook-Secret": "super-secret-token"},
        )
        assert valid.status_code == 200
        assert valid.json()["ignored"] is False
        assert valid.json()["event"]["external_id"] == "8801911000000@s.whatsapp.net:MSG-SEC-1"
    finally:
        monkeypatch.delenv("WHATSAPP_WEBHOOK_SECRET", raising=False)
        get_settings.cache_clear()


def test_whatsapp_empty_or_media_payload_ignored(
    client_and_session: tuple[TestClient, Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Empty or media-only payloads return 200 with ignored=True and insert no DB rows."""
    client, session = client_and_session
    monkeypatch.setenv("WHATSAPP_WEBHOOK_SECRET", "test-wa-secret")
    get_settings.cache_clear()

    try:
        for empty_text in ("", "   ", None):
            resp = client.post(
                "/api/inbox/webhooks/whatsapp",
                headers={"X-Webhook-Secret": "test-wa-secret"},
                json={
                    "messageId": f"MEDIA-{empty_text}",
                    "chatId": "1203630001@g.us",
                    "fromName": "Classmate",
                    "isGroup": True,
                    "text": empty_text,
                },
            )
            assert resp.status_code == 200
            data = resp.json()
            assert data["ignored"] is True
            assert data["reason"] == "empty_or_non_text"
            assert data["event"] is None

        assert list(session.exec(select(UnifiedEvent)).all()) == []
    finally:
        monkeypatch.delenv("WHATSAPP_WEBHOOK_SECRET", raising=False)
        get_settings.cache_clear()
