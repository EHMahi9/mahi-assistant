from collections.abc import Generator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlmodel import Session, SQLModel, create_engine

from backend.app.core.config import get_settings
from backend.app.core.database import get_session
from backend.app.domains.schedule.models import BlockStatus, ScheduleBlock
from backend.app.domains.schedule.routes import get_window_observer
from backend.app.domains.schedule.schemas import WindowGuardMode, WindowSnapshot
from backend.app.domains.schedule.window_guardian import (
    ZorinWindowObserver,
    evaluate_window_state,
    is_alert_suppressed_in_flow,
    reset_drift_tracker,
)
from backend.app.main import app


class FakeWindowObserver:
    """Offline WindowObserver stub returning a predetermined snapshot (or None)."""

    def __init__(self, snapshot: WindowSnapshot | None) -> None:
        self._snapshot = snapshot

    def observe(self) -> WindowSnapshot | None:
        return self._snapshot


@pytest.fixture
def db_session(tmp_path: Path) -> Generator[Session, None, None]:
    """Provide an isolated SQLite database session with foreign keys enabled."""
    db_file = tmp_path / "test_phase9.db"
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
    reset_drift_tracker()
    monkeypatch.setenv("SCHEDULER_ENABLED", "false")
    monkeypatch.setenv("OWNER_API_TOKEN", "test-owner-token")
    get_settings.cache_clear()

    def _override_session() -> Generator[Session, None, None]:
        yield db_session

    app.dependency_overrides[get_session] = _override_session
    with TestClient(app, headers={"Authorization": "Bearer test-owner-token"}) as test_client:
        yield test_client
    app.dependency_overrides.clear()
    reset_drift_tracker()
    get_settings.cache_clear()


def test_flow_mode_detection_and_urgency_floor_suppression(
    client: TestClient,
    db_session: Session,
) -> None:
    """Flow Mode detects IDE/terminal focus during a study block and suppresses <90 alerts."""
    now_utc = datetime.now(UTC)
    study_block = ScheduleBlock(
        title="FastAPI Deep Work",
        category="study",
        scheduled_start=now_utc - timedelta(minutes=20),
        scheduled_end=now_utc + timedelta(minutes=40),
        status=BlockStatus.IN_PROGRESS.value,
        priority=5,
        flexible=True,
    )
    db_session.add(study_block)
    db_session.commit()
    db_session.refresh(study_block)

    resp = client.post(
        "/api/schedule/window-check",
        json={
            "app_name": "Code",
            "window_title": "window_guardian.py - mahi-assistant - Visual Studio Code",
            "idle_seconds": 12,
        },
    )
    assert resp.status_code == 200
    data = resp.json()

    assert data["mode"] == WindowGuardMode.FLOW.value
    assert data["observer_available"] is True
    assert data["suppress_low_urgency_alerts"] is True
    assert data["effective_urgency_floor"] == 90
    assert data["drift_detected"] is False
    assert data["active_block_id"] == study_block.id
    assert data["checked_at"].endswith("+06:00")

    # Also verify pure suppression helper directly
    status_obj = evaluate_window_state(
        db_session,
        WindowSnapshot(app_name="nvim", window_title="service.py", idle_seconds=5),
        now=now_utc,
    )
    assert is_alert_suppressed_in_flow(80, status_obj) is True
    assert is_alert_suppressed_in_flow(92, status_obj) is False


def test_drift_detection_proposes_shift_without_mutating_schedule(
    client: TestClient,
    db_session: Session,
) -> None:
    """Off-task distraction during active study/work proposes +30m shift without mutating DB."""
    now_utc = datetime.now(UTC)
    orig_start = now_utc - timedelta(minutes=25)
    orig_end = now_utc + timedelta(minutes=35)
    work_block = ScheduleBlock(
        title="System Design Study",
        category="study",
        scheduled_start=orig_start,
        scheduled_end=orig_end,
        status=BlockStatus.PENDING.value,
        priority=4,
        flexible=True,
    )
    db_session.add(work_block)
    db_session.commit()
    db_session.refresh(work_block)

    # First stateful observation at t=0: below 15m drift threshold
    t0 = now_utc
    early_status = evaluate_window_state(
        db_session,
        WindowSnapshot(
            app_name="firefox",
            window_title="YouTube - Gaming Stream",
            idle_seconds=4,
            observed_at=t0,
        ),
        now=t0,
    )
    assert early_status.mode == WindowGuardMode.NORMAL
    assert early_status.drift_detected is False
    assert early_status.off_task_minutes == 0

    # Sustained off-task observation at t=+16m triggers drifting +30m proposal
    t16 = t0 + timedelta(minutes=16)
    drift_status = evaluate_window_state(
        db_session,
        WindowSnapshot(
            app_name="firefox",
            window_title="YouTube - Gaming Stream",
            idle_seconds=6,
            observed_at=t16,
        ),
        now=t16,
    )
    assert drift_status.mode == WindowGuardMode.DRIFTING
    assert drift_status.drift_detected is True
    assert drift_status.off_task_minutes == 16
    assert drift_status.proposed_shift_minutes == 30
    assert drift_status.active_block_id == work_block.id
    assert drift_status.active_block_flexible is True

    # Single-shot API call with explicit sustained_minutes also detects drift cleanly
    api_resp = client.post(
        "/api/schedule/window-check",
        json={
            "app_name": "firefox",
            "window_title": "Reddit - r/programmingmemes",
            "idle_seconds": 3,
            "sustained_minutes": 20,
        },
    )
    assert api_resp.status_code == 200
    api_data = api_resp.json()
    assert api_data["mode"] == WindowGuardMode.DRIFTING.value
    assert api_data["drift_detected"] is True
    assert api_data["proposed_shift_minutes"] == 30
    assert api_data["active_block_id"] == work_block.id
    assert api_data["active_block_title"] == "System Design Study"
    assert api_data["active_block_flexible"] is True

    # Confirm schedule block was NOT mutated automatically by window-check
    db_session.refresh(work_block)
    assert work_block.status == BlockStatus.PENDING.value
    assert work_block.scheduled_start.replace(tzinfo=None) == orig_start.replace(tzinfo=None)
    assert work_block.scheduled_end.replace(tzinfo=None) == orig_end.replace(tzinfo=None)


def test_window_observer_unavailable_and_idle_fallbacks(
    client: TestClient,
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Unavailable, disabled, empty, or idle snapshots fall back cleanly on headless hosts."""
    # Disabled live observer returns None without error
    monkeypatch.setenv("WINDOW_GUARD_ENABLED", "false")
    get_settings.cache_clear()
    assert ZorinWindowObserver().observe() is None

    # Headless (no DISPLAY/WAYLAND_DISPLAY) even when enabled returns None safely
    monkeypatch.setenv("WINDOW_GUARD_ENABLED", "true")
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    get_settings.cache_clear()
    assert ZorinWindowObserver().observe() is None

    # Inject unavailable observer into FastAPI route
    app.dependency_overrides[get_window_observer] = lambda: FakeWindowObserver(None)
    resp_unavail = client.post("/api/schedule/window-check")
    assert resp_unavail.status_code == 200
    unavail = resp_unavail.json()
    assert unavail["mode"] == WindowGuardMode.NORMAL.value
    assert unavail["observer_available"] is False
    assert unavail["drift_detected"] is False
    assert unavail["suppress_low_urgency_alerts"] is False

    # Empty snapshot payload falls back cleanly
    resp_empty = client.post(
        "/api/schedule/window-check",
        json={"app_name": "", "window_title": "", "idle_seconds": 0},
    )
    assert resp_empty.status_code == 200
    assert resp_empty.json()["observer_available"] is False

    # High idle time transitions cleanly to idle mode
    app.dependency_overrides[get_window_observer] = lambda: FakeWindowObserver(
        WindowSnapshot(app_name="Code", window_title="main.py", idle_seconds=360)
    )
    resp_idle = client.post("/api/schedule/window-check")
    assert resp_idle.status_code == 200
    idle_data = resp_idle.json()
    assert idle_data["mode"] == WindowGuardMode.IDLE.value
    assert idle_data["observer_available"] is True
    assert idle_data["suppress_low_urgency_alerts"] is False
