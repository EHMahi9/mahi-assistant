from collections.abc import Generator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlmodel import Session, SQLModel, create_engine, select

from backend.app.connectors.diu_notices import (
    extract_pdf_text,
    filter_pdf_text_for_batch_section,
    sync_diu_notices,
)
from backend.app.connectors.diuroutine import DiuRoutineSyncResult, sync_diu_routine
from backend.app.core.config import get_settings
from backend.app.core.database import get_session
from backend.app.domains.inbox.models import (
    ConnectedAccount,
    EventCategory,
    Platform,
    UnifiedEvent,
)
from backend.app.domains.schedule.models import RoutineTemplate
from backend.app.main import app

FIXTURE_NOTICES_HTML = """
<html>
  <body>
    <article class="notice-card">
      <span class="badge">Examination</span>
      <time>2026-12-01</time>
      <h3>
        <a href="/department/swe/notice/final-exam-routine-fall-2026">
          Final Exam Routine Fall 2026
        </a>
      </h3>
      <a href="/uploads/final-routine-fall-2026.pdf">Download PDF</a>
    </article>
    <article class="notice-card">
      <span class="badge">Academic</span>
      <time>2026-11-30</time>
      <h3>
        <a href="/department/swe/notice/project-defense-guidelines">
          Capstone Project Defense Guidelines
        </a>
      </h3>
    </article>
  </body>
</html>
"""

FIXTURE_PDF_TEXT = """
Daffodil International University - Department of Software Engineering
Fall 2026 Final Examination Routine
43-A | SE311 | 2026-12-10 | 09:00 AM | Room AB4-201
43-K | SE311 | 2026-12-10 | 02:00 PM | Room AB4-502
43K  | SE321 | 2026-12-12 | 10:00 AM | Room KT-401
43 K | SE331 | 2026-12-14 | 02:00 PM | Room AB4-605
43-J | SE311 | 2026-12-10 | 09:00 AM | Room AB4-305
42-K | SE411 | 2026-12-11 | 11:00 AM | Room AB4-102
Batch 43 Section B | SE321 | 2026-12-12 | 02:00 PM | Room KT-201
Batch 43 Section K | SE341 | 2026-12-16 | 09:00 AM | Room KT-502
"""


def _build_minimal_pdf(text: str) -> bytes:
    """Build a valid single-page PDF containing the given ASCII text stream."""
    escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    stream = f"BT /F1 12 Tf 72 720 Td ({escaped}) Tj ET".encode("latin-1")
    objects = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
        (
            b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>\nendobj\n"
        ),
        (
            f"4 0 obj\n<< /Length {len(stream)} >>\nstream\n".encode("latin-1")
            + stream
            + b"\nendstream\nendobj\n"
        ),
        b"5 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets: list[int] = [0]
    for obj in objects:
        offsets.append(len(out))
        out.extend(obj)
    xref_start = len(out)
    out.extend(f"xref\n0 {len(offsets)}\n".encode("latin-1"))
    out.extend(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        out.extend(f"{off:010d} 00000 n \n".encode("latin-1"))
    out.extend(
        (
            f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\n"
            f"startxref\n{xref_start}\n%%EOF\n"
        ).encode("latin-1")
    )
    return bytes(out)


@pytest.fixture
def db_session(tmp_path: Path) -> Generator[Session, None, None]:
    """Provide an isolated SQLite Session for connector tests."""
    db_path = tmp_path / "test_diu.db"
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
        yield session
    test_engine.dispose()


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Generator[TestClient, None, None]:
    """Provide a FastAPI TestClient backed by an isolated temporary SQLite database."""
    monkeypatch.setenv("SCHEDULER_ENABLED", "false")
    monkeypatch.setenv("OWNER_API_TOKEN", "test-owner-token")
    get_settings.cache_clear()

    db_path = tmp_path / "test_diu_api.db"
    test_engine = create_engine(
        f"sqlite:///{db_path}",
        connect_args={"check_same_thread": False},
    )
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


@pytest.mark.asyncio
async def test_diu_notices_html_parsing_and_deduplication(db_session: Session) -> None:
    """SWE notice board HTML parses into unified_events and deduplicates repeated syncs."""
    pdf_downloads: list[str] = []
    alerts: list[str] = []

    async def fake_fetch_html(_url: str) -> str:
        return FIXTURE_NOTICES_HTML

    async def fake_fetch_pdf(url: str) -> bytes:
        pdf_downloads.append(url)
        return _build_minimal_pdf("43-K | SE311 | Room AB4-502")

    async def fake_notify(message: str) -> None:
        alerts.append(message)

    first_count = await sync_diu_notices(
        db_session,
        fetch_html_fn=fake_fetch_html,
        fetch_pdf_bytes_fn=fake_fetch_pdf,
        notify_fn=fake_notify,
    )
    assert first_count == 2
    assert len(pdf_downloads) == 1
    assert pdf_downloads[0] == "https://daffodilvarsity.edu.bd/uploads/final-routine-fall-2026.pdf"

    account = db_session.exec(
        select(ConnectedAccount).where(ConnectedAccount.platform == Platform.DIU_NOTICE.value)
    ).one()
    assert account.account_label == "DIU SWE Notice Board"

    events = list(db_session.exec(select(UnifiedEvent)).all())
    assert len(events) == 2
    assert all(ev.category == EventCategory.ACADEMIC.value for ev in events)
    assert len(alerts) == 2

    # Second run must deduplicate without creating duplicates or re-downloading PDFs
    second_count = await sync_diu_notices(
        db_session,
        fetch_html_fn=fake_fetch_html,
        fetch_pdf_bytes_fn=fake_fetch_pdf,
        notify_fn=fake_notify,
    )
    assert second_count == 0
    assert len(pdf_downloads) == 1
    assert len(list(db_session.exec(select(UnifiedEvent)).all())) == 2


def test_diu_notice_pdf_filtering_extracts_only_43k() -> None:
    """Batch/section PDF filter keeps 43-K / 43K / 43 K rows and ignores other sections."""
    filtered = filter_pdf_text_for_batch_section(FIXTURE_PDF_TEXT, batch="43", section="K")
    lines = filtered.splitlines()

    assert len(lines) == 4
    assert any("43-K | SE311" in line for line in lines)
    assert any("43K | SE321" in line for line in lines)
    assert any("43 K | SE331" in line for line in lines)
    assert any("Batch 43 Section K | SE341" in line for line in lines)

    assert "43-A" not in filtered
    assert "43-J" not in filtered
    assert "42-K" not in filtered
    assert "Section B" not in filtered

    # Verify real pypdf text extraction works on valid PDF bytes
    pdf_bytes = _build_minimal_pdf("43-K SE311 Room AB4-502")
    extracted = extract_pdf_text(pdf_bytes)
    assert "43-K SE311 Room AB4-502" in extracted


@pytest.mark.asyncio
async def test_diuroutine_diff_create_update_unchanged_and_empty_guard(
    db_session: Session,
) -> None:
    """diuroutine diffs templates cleanly, alerts only on changes, and guards empty fetches."""
    alerts: list[str] = []

    async def fake_notify(message: str) -> None:
        alerts.append(message)

    initial_payload = [
        {
            "day": "Monday",
            "course_code": "SE311",
            "title": "Software Architecture",
            "start_time": "08:30 AM",
            "end_time": "10:00 AM",
            "room": "AB4-502",
        },
        {
            "day": "Wednesday",
            "course_code": "SE321",
            "title": "Software Testing",
            "start_time": "13:30",
            "end_time": "15:00",
            "room": "KT-401",
        },
    ]

    async def fetch_initial(_url: str, section_key: str) -> list[dict[str, str]]:
        assert section_key == "43k"
        return initial_payload

    # 1. First sync creates templates and alerts once
    res1 = await sync_diu_routine(
        db_session,
        fetch_routine_fn=fetch_initial,
        notify_fn=fake_notify,
    )
    assert res1 == DiuRoutineSyncResult(
        added=2,
        updated=0,
        deactivated=0,
        unchanged=0,
        notified=True,
        skipped_empty_fetch=False,
    )
    assert len(alerts) == 1
    assert "+2 added" in alerts[0]

    templates = list(db_session.exec(select(RoutineTemplate)).all())
    assert len(templates) == 2
    assert all(t.flexible is False and t.is_active is True for t in templates)
    assert all((t.course_or_tag or "").startswith("DIU:") for t in templates)

    # 2. Identical sync produces no changes and no alert
    res2 = await sync_diu_routine(
        db_session,
        fetch_routine_fn=fetch_initial,
        notify_fn=fake_notify,
    )
    assert res2 == DiuRoutineSyncResult(
        added=0,
        updated=0,
        deactivated=0,
        unchanged=2,
        notified=False,
        skipped_empty_fetch=False,
    )
    assert len(alerts) == 1

    # 3. Room change updates template and triggers alert
    updated_payload = [
        initial_payload[0],
        {
            **initial_payload[1],
            "room": "KT-305",
        },
    ]

    async def fetch_updated(_url: str, _section_key: str) -> list[dict[str, str]]:
        return updated_payload

    res3 = await sync_diu_routine(
        db_session,
        fetch_routine_fn=fetch_updated,
        notify_fn=fake_notify,
    )
    assert res3 == DiuRoutineSyncResult(
        added=0,
        updated=1,
        deactivated=0,
        unchanged=1,
        notified=True,
        skipped_empty_fetch=False,
    )
    assert len(alerts) == 2
    assert "KT-401 -> KT-305" in alerts[1]

    se321 = db_session.exec(
        select(RoutineTemplate).where(RoutineTemplate.course_or_tag == "DIU:SE321")
    ).one()
    assert se321.location == "KT-305"

    # 4. Empty fetch guard: 0 slots must preserve existing templates and send no alert
    async def fetch_empty(_url: str, _section_key: str) -> list[dict[str, str]]:
        return []

    res4 = await sync_diu_routine(
        db_session,
        fetch_routine_fn=fetch_empty,
        notify_fn=fake_notify,
    )
    assert res4.skipped_empty_fetch is True
    assert res4.deactivated == 0
    assert res4.notified is False
    assert len(alerts) == 2

    active_after_empty = list(
        db_session.exec(
            select(RoutineTemplate).where(RoutineTemplate.is_active == True)  # noqa: E712
        ).all()
    )
    assert len(active_after_empty) == 2


def test_schedule_sync_diu_and_inbox_sync_endpoints(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """POST /api/schedule/sync-diu and POST /api/inbox/sync return typed summaries."""

    async def fake_sync_diu_routine(_session: Session) -> DiuRoutineSyncResult:
        return DiuRoutineSyncResult(
            added=1,
            updated=2,
            deactivated=0,
            unchanged=3,
            notified=True,
            skipped_empty_fetch=False,
        )

    async def fake_zero(_session: Session) -> int:
        return 0

    async def fake_diu_notices(_session: Session) -> int:
        return 4

    monkeypatch.setattr(
        "backend.app.domains.schedule.routes.sync_diu_routine",
        fake_sync_diu_routine,
    )
    monkeypatch.setattr(
        "backend.app.domains.inbox.routes.sync_all_gmail_accounts",
        fake_zero,
    )
    monkeypatch.setattr(
        "backend.app.domains.inbox.routes.sync_telegram_watched_chats",
        fake_zero,
    )
    monkeypatch.setattr(
        "backend.app.domains.inbox.routes.sync_diu_notices",
        fake_diu_notices,
    )

    sched_resp = client.post("/api/schedule/sync-diu")
    assert sched_resp.status_code == 200
    assert sched_resp.json() == {
        "added": 1,
        "updated": 2,
        "deactivated": 0,
        "unchanged": 3,
        "notified": True,
        "skipped_empty_fetch": False,
    }

    inbox_resp = client.post("/api/inbox/sync")
    assert inbox_resp.status_code == 200
    assert inbox_resp.json() == {
        "gmail_ingested": 0,
        "telegram_ingested": 0,
        "diu_notices_ingested": 4,
        "total_ingested": 4,
    }
