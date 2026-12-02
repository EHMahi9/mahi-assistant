from collections.abc import Generator
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlmodel import Session, SQLModel, create_engine, select

from backend.app.core.config import get_settings
from backend.app.core.database import get_session
from backend.app.domains.schedule.models import ScheduleAdjustment, ScheduleBlock
from backend.app.main import app

DHAKA_TZ = ZoneInfo("Asia/Dhaka")


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Generator[TestClient, None, None]:
    """Provide a TestClient backed by an isolated temporary SQLite database."""
    monkeypatch.setenv("SCHEDULER_ENABLED", "false")
    monkeypatch.setenv("OWNER_API_TOKEN", "test-owner-token")
    get_settings.cache_clear()

    db_path = tmp_path / "test_schedule.db"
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
        with TestClient(app, headers={"Authorization": "Bearer test-owner-token"}) as test_client:
            yield test_client
    finally:
        app.dependency_overrides.clear()
        test_engine.dispose()
        get_settings.cache_clear()


def _create_template(
    client: TestClient,
    *,
    title: str,
    day_of_week: int,
    start_time: str,
    end_time: str,
    flexible: bool,
    category: str = "study",
) -> dict[str, object]:
    resp = client.post(
        "/api/schedule/templates",
        json={
            "title": title,
            "day_of_week": day_of_week,
            "start_time": start_time,
            "end_time": end_time,
            "category": category,
            "flexible": flexible,
            "priority": 4,
            "is_active": True,
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def test_materialize_and_idempotency(client: TestClient) -> None:
    """Materializing the same local date twice must not duplicate schedule blocks."""
    target = date(2026, 12, 7)  # Monday (weekday == 0)
    _create_template(
        client,
        title="Algorithms Lecture",
        day_of_week=0,
        start_time="08:30",
        end_time="10:00",
        flexible=False,
        category="academic",
    )
    _create_template(
        client,
        title="Morning Study",
        day_of_week=0,
        start_time="10:15",
        end_time="11:15",
        flexible=True,
    )
    # Inactive or different weekday should not be materialized
    client.post(
        "/api/schedule/templates",
        json={
            "title": "Inactive Block",
            "day_of_week": 0,
            "start_time": "12:00",
            "end_time": "13:00",
            "flexible": True,
            "is_active": False,
        },
    )

    first = client.post("/api/schedule/materialize", json={"target_date": target.isoformat()})
    assert first.status_code == 200
    blocks_1 = first.json()
    assert len(blocks_1) == 2
    assert [b["title"] for b in blocks_1] == ["Algorithms Lecture", "Morning Study"]

    # Verify Asia/Dhaka (+06:00) conversion at API boundary
    start_dt = datetime.fromisoformat(blocks_1[0]["scheduled_start"])
    assert start_dt.utcoffset() == DHAKA_TZ.utcoffset(start_dt)
    assert start_dt.hour == 8 and start_dt.minute == 30

    # Re-run materialization for the same date
    second = client.post("/api/schedule/materialize", json={"target_date": target.isoformat()})
    assert second.status_code == 200
    blocks_2 = second.json()
    assert len(blocks_2) == 2
    assert [b["id"] for b in blocks_2] == [b["id"] for b in blocks_1]


def test_complete_and_miss_block(client: TestClient) -> None:
    """Completing and missing blocks update status, completion_note, and verified_at."""
    target = date(2026, 12, 7)
    _create_template(
        client,
        title="Block One",
        day_of_week=0,
        start_time="09:00",
        end_time="10:00",
        flexible=True,
    )
    _create_template(
        client,
        title="Block Two",
        day_of_week=0,
        start_time="10:00",
        end_time="11:00",
        flexible=True,
    )

    blocks = client.post(
        "/api/schedule/materialize", json={"target_date": target.isoformat()}
    ).json()
    b1_id, b2_id = blocks[0]["id"], blocks[1]["id"]

    comp = client.post(
        f"/api/schedule/blocks/{b1_id}/complete",
        json={"completion_note": "Finished all exercises"},
    )
    assert comp.status_code == 200
    comp_data = comp.json()
    assert comp_data["status"] == "completed"
    assert comp_data["completion_note"] == "Finished all exercises"
    assert comp_data["verified_at"] is not None

    miss = client.post(
        f"/api/schedule/blocks/{b2_id}/miss",
        json={"completion_note": "Overslept"},
    )
    assert miss.status_code == 200
    miss_data = miss.json()
    assert miss_data["status"] == "missed"
    assert miss_data["completion_note"] == "Overslept"
    assert miss_data["verified_at"] is not None


def test_shift_block_cascades_flexible_blocks(client: TestClient) -> None:
    """Shifting a flexible block cascades subsequent overlapping flexible blocks."""
    target = date(2026, 12, 7)
    _create_template(
        client,
        title="Study A",
        day_of_week=0,
        start_time="09:00",
        end_time="10:00",
        flexible=True,
    )
    _create_template(
        client,
        title="Study B",
        day_of_week=0,
        start_time="10:00",
        end_time="11:00",
        flexible=True,
    )
    _create_template(
        client,
        title="Study C",
        day_of_week=0,
        start_time="11:15",
        end_time="12:15",
        flexible=True,
    )

    blocks = client.post(
        "/api/schedule/materialize", json={"target_date": target.isoformat()}
    ).json()
    a_id, b_id, c_id = blocks[0]["id"], blocks[1]["id"], blocks[2]["id"]

    # Shift Study A by +45 min -> 09:45-10:45; Study B -> 10:45-11:45; Study C -> 11:45-12:45
    resp = client.post(
        f"/api/schedule/blocks/{a_id}/shift",
        json={"offset_minutes": 45, "reason": "Delayed start"},
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert len(data["adjustments"]) == 3

    # Verify via DB session override
    override_gen = app.dependency_overrides[get_session]()
    session = next(override_gen)
    try:
        updated = {
            b.id: b
            for b in session.exec(select(ScheduleBlock).order_by(ScheduleBlock.scheduled_start))
        }
        assert len(session.exec(select(ScheduleAdjustment)).all()) == 3
        a_start = updated[a_id].scheduled_start.replace(tzinfo=ZoneInfo("UTC")).astimezone(DHAKA_TZ)
        b_start = updated[b_id].scheduled_start.replace(tzinfo=ZoneInfo("UTC")).astimezone(DHAKA_TZ)
        c_start = updated[c_id].scheduled_start.replace(tzinfo=ZoneInfo("UTC")).astimezone(DHAKA_TZ)
        assert (a_start.hour, a_start.minute) == (9, 45)
        assert (b_start.hour, b_start.minute) == (10, 45)
        assert (c_start.hour, c_start.minute) == (11, 45)
    finally:
        override_gen.close()


def test_shift_protects_fixed_blocks_and_jumps_after(client: TestClient) -> None:
    """Fixed (flexible=False) blocks never move; colliding flexible blocks jump after them."""
    target = date(2026, 12, 7)
    _create_template(
        client,
        title="Flex Morning",
        day_of_week=0,
        start_time="09:00",
        end_time="10:00",
        flexible=True,
    )
    _create_template(
        client,
        title="Flex Mid",
        day_of_week=0,
        start_time="10:00",
        end_time="11:00",
        flexible=True,
    )
    _create_template(
        client,
        title="DIU Fixed Class",
        day_of_week=0,
        start_time="11:00",
        end_time="12:30",
        flexible=False,
        category="academic",
    )

    blocks = client.post(
        "/api/schedule/materialize", json={"target_date": target.isoformat()}
    ).json()
    flex_morning_id, flex_mid_id, fixed_id = blocks[0]["id"], blocks[1]["id"], blocks[2]["id"]

    # Attempting to shift the fixed block directly must fail with 400
    bad_shift = client.post(
        f"/api/schedule/blocks/{fixed_id}/shift",
        json={"offset_minutes": 30},
    )
    assert bad_shift.status_code == 400

    # Shift Flex Morning by +60 min -> 10:00-11:00.
    # Flex Mid collides with Flex Morning -> pushed to 11:00-12:00 -> collides with DIU Fixed Class
    # (11:00-12:30) -> placed immediately after DIU Fixed Class at 12:30-13:30.
    resp = client.post(
        f"/api/schedule/blocks/{flex_morning_id}/shift",
        json={"offset_minutes": 60, "reason": "Morning errand"},
    )
    assert resp.status_code == 200, resp.text
    adjusted_ids = {adj["schedule_block_id"] for adj in resp.json()["adjustments"]}
    assert adjusted_ids == {flex_morning_id, flex_mid_id}
    assert fixed_id not in adjusted_ids

    override_gen = app.dependency_overrides[get_session]()
    session = next(override_gen)
    try:
        updated = {b.id: b for b in session.exec(select(ScheduleBlock))}
        fixed_start = (
            updated[fixed_id].scheduled_start.replace(tzinfo=ZoneInfo("UTC")).astimezone(DHAKA_TZ)
        )
        mid_start = (
            updated[flex_mid_id].scheduled_start.replace(tzinfo=ZoneInfo("UTC")).astimezone(DHAKA_TZ)
        )
        mid_end = (
            updated[flex_mid_id].scheduled_end.replace(tzinfo=ZoneInfo("UTC")).astimezone(DHAKA_TZ)
        )
        assert (fixed_start.hour, fixed_start.minute) == (11, 0)
        assert (mid_start.hour, mid_start.minute) == (12, 30)
        assert (mid_end.hour, mid_end.minute) == (13, 30)
    finally:
        override_gen.close()
