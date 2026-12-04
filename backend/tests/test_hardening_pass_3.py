from collections.abc import Generator
from datetime import date, datetime, timedelta
from io import BytesIO
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfReader
from sqlalchemy import event
from sqlmodel import Session, SQLModel, create_engine

from backend.app.core.config import get_settings
from backend.app.core.database import get_session
from backend.app.domains.jobs.models import (
    ApplicationPacket,
    JobListing,
    JobPipelineStatus,
    JobSourcePlatform,
)
from backend.app.domains.schedule.models import BlockStatus, ScheduleBlock
from backend.app.main import app

DHAKA_TZ = ZoneInfo("Asia/Dhaka")


@pytest.fixture
def client_and_engine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Generator[tuple[TestClient, object], None, None]:
    """Provide an authenticated TestClient and isolated SQLite engine."""
    monkeypatch.setenv("SCHEDULER_ENABLED", "false")
    monkeypatch.setenv("OWNER_API_TOKEN", "pass3-test-token")
    monkeypatch.setenv("APPLICATION_EXPORTS_DIR", str(tmp_path / "exports"))
    get_settings.cache_clear()

    db_path = tmp_path / "test_pass3.db"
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

    def _override_get_session() -> Generator[Session, None, None]:
        with Session(test_engine) as session:
            yield session

    app.dependency_overrides[get_session] = _override_get_session
    try:
        with TestClient(app, headers={"Authorization": "Bearer pass3-test-token"}) as test_client:
            yield test_client, test_engine
    finally:
        app.dependency_overrides.clear()
        test_engine.dispose()
        get_settings.cache_clear()


def test_download_exported_pdf_auth_and_bytes(client_and_engine: tuple[TestClient, object]) -> None:
    """GET /api/jobs/{job_id}/export-pdf requires auth, 404s when missing, and streams PDF."""
    client, test_engine = client_and_engine

    unauth = client.get("/api/jobs/1/export-pdf", headers={"Authorization": ""})
    assert unauth.status_code == 401

    missing = client.get("/api/jobs/999/export-pdf")
    assert missing.status_code == 404

    with Session(test_engine) as session:  # type: ignore[arg-type]
        job = JobListing(
            source_platform=JobSourcePlatform.LINKEDIN.value,
            title="Backend Engineer",
            company="Acme Remote",
            location_or_mode="Remote",
            is_remote=True,
            url="https://example.com/jobs/1",
            match_score=92,
            pipeline_status=JobPipelineStatus.PACKET_READY.value,
        )
        session.add(job)
        session.commit()
        session.refresh(job)
        assert job.id is not None

        packet = ApplicationPacket(
            job_listing_id=job.id,
            tailored_resume_md="# Mahi Hasan\n\n## Skills\n- Python, FastAPI, SQLModel\n",
            cover_letter_text="Dear Hiring Team...",
            screening_answers_json="{}",
            missing_info_flags_json="[]",
        )
        session.add(packet)
        session.commit()
        job_id = job.id

    resp = client.get(f"/api/jobs/{job_id}/export-pdf")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("application/pdf")
    assert f'filename="job_{job_id}_resume.pdf"' in resp.headers["content-disposition"]
    assert resp.content.startswith(b"%PDF")

    reader = PdfReader(BytesIO(resp.content))
    extracted = "\n".join(page.extract_text() or "" for page in reader.pages)
    assert "Mahi Hasan" in extracted


def test_undo_cascaded_shift_and_reject_duplicate(
    client_and_engine: tuple[TestClient, object],
) -> None:
    """POST /api/schedule/adjustments/undo restores cascaded blocks and rejects re-undo."""
    client, _ = client_and_engine
    target = date(2026, 12, 7)

    for title, start_t, end_t in [
        ("Block A", "10:00", "11:00"),
        ("Block B", "11:00", "12:00"),
    ]:
        r = client.post(
            "/api/schedule/templates",
            json={
                "title": title,
                "day_of_week": 0,
                "start_time": start_t,
                "end_time": end_t,
                "category": "study",
                "flexible": True,
                "priority": 3,
                "is_active": True,
            },
        )
        assert r.status_code == 201

    mat = client.post("/api/schedule/materialize", json={"target_date": target.isoformat()})
    assert mat.status_code == 200
    blocks = mat.json()
    assert len(blocks) == 2
    block_a_orig_start = blocks[0]["scheduled_start"]
    block_b_orig_start = blocks[1]["scheduled_start"]

    shift_resp = client.post(
        f"/api/schedule/blocks/{blocks[0]['id']}/shift",
        json={"offset_minutes": 60, "reason": "Late start"},
    )
    assert shift_resp.status_code == 200
    adjustments = shift_resp.json()["adjustments"]
    assert len(adjustments) == 2
    adj_ids = [adj["id"] for adj in adjustments]

    unauth = client.post(
        "/api/schedule/adjustments/undo",
        json={"adjustment_ids": adj_ids},
        headers={"Authorization": ""},
    )
    assert unauth.status_code == 401

    undo_resp = client.post(
        "/api/schedule/adjustments/undo",
        json={"adjustment_ids": adj_ids},
    )
    assert undo_resp.status_code == 200, undo_resp.text
    restored = undo_resp.json()["restored_blocks"]
    assert len(restored) == 2
    assert restored[0]["scheduled_start"] == block_a_orig_start
    assert restored[0]["status"] == "pending"
    assert restored[1]["scheduled_start"] == block_b_orig_start
    assert restored[1]["status"] == "pending"

    # Re-undoing the same adjustment IDs must fail with 409 Conflict
    dup_resp = client.post(
        "/api/schedule/adjustments/undo",
        json={"adjustment_ids": adj_ids},
    )
    assert dup_resp.status_code == 409


def test_undo_shift_rejects_slot_collision_with_newer_block(
    client_and_engine: tuple[TestClient, object],
) -> None:
    """Undo must return 409 Conflict if the original slot is now occupied by a newer block."""
    client, test_engine = client_and_engine
    target = date(2026, 12, 8)

    r = client.post(
        "/api/schedule/templates",
        json={
            "title": "Deep Work",
            "day_of_week": 1,
            "start_time": "14:00",
            "end_time": "15:00",
            "category": "study",
            "flexible": True,
            "priority": 4,
            "is_active": True,
        },
    )
    assert r.status_code == 201

    mat = client.post("/api/schedule/materialize", json={"target_date": target.isoformat()})
    assert mat.status_code == 200
    block = mat.json()[0]

    shift_resp = client.post(
        f"/api/schedule/blocks/{block['id']}/shift",
        json={"offset_minutes": 90, "reason": "Errand"},
    )
    assert shift_resp.status_code == 200
    adj_id = shift_resp.json()["adjustments"][0]["id"]

    # Insert a newer block occupying the original 14:00-15:00 BDT slot
    orig_start = datetime.fromisoformat(block["scheduled_start"])
    orig_end = orig_start + timedelta(minutes=60)
    with Session(test_engine) as session:  # type: ignore[arg-type]
        conflicting = ScheduleBlock(
            title="Scheduled Skill Study",
            category="study",
            scheduled_start=orig_start,
            scheduled_end=orig_end,
            status=BlockStatus.PENDING.value,
            priority=4,
            flexible=True,
        )
        session.add(conflicting)
        session.commit()

    undo_resp = client.post(
        "/api/schedule/adjustments/undo",
        json={"adjustment_ids": [adj_id]},
    )
    assert undo_resp.status_code == 409
    assert "collides" in undo_resp.json()["detail"].lower()
