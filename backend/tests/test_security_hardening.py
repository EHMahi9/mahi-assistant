from collections.abc import Generator
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlmodel import Session, SQLModel, create_engine, select
from starlette.requests import Request

from backend.app.connectors.application_runner import (
    EmailDispatchResult,
    WebApplicationResult,
    is_playwright_request_allowed,
    validate_web_application_url,
)
from backend.app.connectors.diu_notices import (
    default_fetch_html,
    default_fetch_pdf_bytes,
    extract_pdf_text,
    parse_diu_notices_html,
    sync_diu_notices,
)
from backend.app.connectors.diuroutine import default_fetch_routine
from backend.app.core.auth import require_owner_auth
from backend.app.core.config import get_settings
from backend.app.core.database import get_session
from backend.app.core.network import safe_fetch_bytes, validate_external_url
from backend.app.domains.inbox.models import UnifiedEvent
from backend.app.domains.jobs import service as jobs_service
from backend.app.domains.jobs.models import (
    ApplicationPacket,
    JobActionApproval,
    JobListing,
    JobPipelineStatus,
    JobSourcePlatform,
    UserProfile,
    utcnow,
)
from backend.app.domains.jobs.pdf_exporter import export_resume_markdown_to_pdf
from backend.app.domains.jobs.routes import get_email_dispatcher, get_playwright_runner
from backend.app.domains.jobs.schemas import GeneratedPacketPayload
from backend.app.main import app


class _FakePacketGenerator:
    def generate(self, profile: UserProfile, job: JobListing) -> GeneratedPacketPayload:
        return GeneratedPacketPayload(
            tailored_resume_md=f"# {profile.full_name}\n\n- FastAPI, Python",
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
    async def send_application_email(
        self,
        *,
        to_email: str,
        subject: str,
        body: str,
        attachment_path: Path,
    ) -> EmailDispatchResult:
        return EmailDispatchResult(message_id="msg-sec-1", recipient_email=to_email)


def _build_pdf_with_pages(page_texts: list[str]) -> bytes:
    """Construct a valid multi-page PDF with one text stream per page."""
    objects: list[bytes] = []
    # 1 = Catalog, 2 = Pages, 3 = Font
    page_obj_nums = [4 + i * 2 for i in range(len(page_texts))]
    kids_str = " ".join(f"{num} 0 R" for num in page_obj_nums)
    objects.append(b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n")
    objects.append(
        f"2 0 obj\n<< /Type /Pages /Kids [{kids_str}] /Count {len(page_texts)} >>\nendobj\n".encode(
            "latin-1"
        )
    )
    objects.append(b"3 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n")

    for idx, raw_text in enumerate(page_texts):
        page_num = 4 + idx * 2
        content_num = page_num + 1
        escaped = raw_text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        stream = f"BT /F1 12 Tf 72 720 Td ({escaped}) Tj ET".encode("latin-1")
        objects.append(
            (
                f"{page_num} 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
                f"/Contents {content_num} 0 R /Resources << /Font << /F1 3 0 R >> >> >>\nendobj\n"
            ).encode("latin-1")
        )
        objects.append(
            f"{content_num} 0 obj\n<< /Length {len(stream)} >>\nstream\n".encode("latin-1")
            + stream
            + b"\nendstream\nendobj\n"
        )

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
    """Provide an isolated SQLite session."""
    db_file = tmp_path / "test_security.db"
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
) -> Generator[tuple[TestClient, _FakePlaywrightRunner], None, None]:
    """Provide a TestClient with NO default auth headers (for explicit security tests)."""
    monkeypatch.setenv("SCHEDULER_ENABLED", "false")
    monkeypatch.setenv("APPLICATION_EXPORTS_DIR", str(tmp_path / "exports"))
    monkeypatch.setenv("FIREWALL_STRICT_MODE", "true")
    monkeypatch.delenv("OWNER_API_TOKEN", raising=False)
    monkeypatch.delenv("CONNECTOR_API_TOKEN", raising=False)
    monkeypatch.delenv("WHATSAPP_WEBHOOK_SECRET", raising=False)
    get_settings.cache_clear()

    fake_playwright = _FakePlaywrightRunner()
    fake_email = _FakeEmailDispatcher()

    def _override_session() -> Generator[Session, None, None]:
        yield db_session

    app.dependency_overrides[get_session] = _override_session
    app.dependency_overrides[get_playwright_runner] = lambda: fake_playwright
    app.dependency_overrides[get_email_dispatcher] = lambda: fake_email
    with TestClient(app) as test_client:
        yield test_client, fake_playwright
    app.dependency_overrides.clear()
    get_settings.cache_clear()


def _make_request(
    *,
    client_host: str,
    headers: dict[str, str] | None = None,
) -> Request:
    """Build a synthetic Starlette Request for testing loopback/proxy auth boundaries."""
    raw_headers = [
        (k.lower().encode("latin-1"), v.encode("latin-1"))
        for k, v in (headers or {}).items()
    ]
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/api/inbox/feed",
        "headers": raw_headers,
        "client": (client_host, 50000),
    }
    return Request(scope)


def test_unauthenticated_requests_to_protected_endpoints_rejected(
    client: tuple[TestClient, _FakePlaywrightRunner],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Protected routes reject unauthenticated calls (401); /health and /openapi.json stay open."""
    test_client, _ = client

    assert test_client.get("/health").status_code == 200
    assert test_client.get("/openapi.json").status_code == 200

    protected_calls = [
        ("GET", "/api/inbox/feed"),
        ("POST", "/api/inbox/sync"),
        ("POST", "/api/inbox/ingest"),
        ("GET", "/api/schedule/today"),
        ("POST", "/api/schedule/sync-diu"),
        ("GET", "/api/habits/today"),
        ("GET", "/api/skills/nodes"),
        ("GET", "/api/jobs/"),
        ("POST", "/api/jobs/1/apply-approval"),
        ("POST", "/api/jobs/1/apply"),
    ]

    # 1. With OWNER_API_TOKEN unset, non-loopback TestClient fails closed (401)
    for method, path in protected_calls:
        resp = test_client.request(method, path)
        assert resp.status_code == 401, f"{method} {path} returned {resp.status_code}"

    # 2. With OWNER_API_TOKEN configured, missing or wrong token fails (401), valid succeeds
    monkeypatch.setenv("OWNER_API_TOKEN", "owner-secret-123")
    get_settings.cache_clear()

    assert test_client.get("/api/schedule/today").status_code == 401
    assert (
        test_client.get(
            "/api/schedule/today",
            headers={"Authorization": "Bearer wrong-secret"},
        ).status_code
        == 401
    )
    assert (
        test_client.get(
            "/api/schedule/today",
            headers={"Authorization": "Bearer owner-secret-123"},
        ).status_code
        == 200
    )
    assert (
        test_client.get(
            "/api/jobs/",
            headers={"X-API-Key": "owner-secret-123"},
        ).status_code
        == 200
    )


def test_loopback_ergonomics_and_proxy_header_rejection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Direct loopback succeeds when OWNER_API_TOKEN is unset, but proxy/foreign-origin fails."""
    monkeypatch.delenv("OWNER_API_TOKEN", raising=False)
    monkeypatch.setenv("AUTH_ALLOW_LOOPBACK_BYPASS", "true")
    get_settings.cache_clear()

    try:
        # Direct loopback allowed in local dev mode
        assert require_owner_auth(_make_request(client_host="127.0.0.1")) == "owner:loopback"
        assert (
            require_owner_auth(
                _make_request(
                    client_host="::1",
                    headers={"Origin": "http://localhost:3000"},
                )
            )
            == "owner:loopback"
        )

        # Spoofed proxy headers on loopback -> 401
        for bad_headers in (
            {"X-Forwarded-For": "203.0.113.10"},
            {"Forwarded": "for=203.0.113.10"},
            {"X-Real-IP": "203.0.113.10"},
            {"Origin": "https://evil.example.com"},
        ):
            with pytest.raises(Exception) as exc_info:
                require_owner_auth(_make_request(client_host="127.0.0.1", headers=bad_headers))
            assert getattr(exc_info.value, "status_code", None) == 401

        # Setting OWNER_API_TOKEN locks down even direct loopback
        monkeypatch.setenv("OWNER_API_TOKEN", "strict-token")
        get_settings.cache_clear()
        with pytest.raises(Exception) as exc_info2:
            require_owner_auth(_make_request(client_host="127.0.0.1"))
        assert getattr(exc_info2.value, "status_code", None) == 401
    finally:
        monkeypatch.delenv("OWNER_API_TOKEN", raising=False)
        get_settings.cache_clear()


def test_connector_ingest_auth_fails_closed_and_accepts_connector_secret(
    client: tuple[TestClient, _FakePlaywrightRunner],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """POST /api/inbox/ingest requires CONNECTOR_API_TOKEN or OWNER_API_TOKEN."""
    test_client, _ = client

    async def _noop_notify(_text: str) -> None:
        return None

    monkeypatch.setattr(
        "backend.app.domains.inbox.service.telegram_bot.send_message",
        _noop_notify,
    )

    payload = {
        "platform": "telegram",
        "account_label": "Telegram",
        "external_account_id": "tg-1",
        "external_id": "msg-conn-1",
        "source_type": "chat_dm",
        "sender_name": "DIU Faculty",
        "subject_or_chat": "Quiz 2 & Assignment Deadline",
        "body_preview": "Reminder: Quiz 2 is tomorrow.",
    }

    assert test_client.post("/api/inbox/ingest", json=payload).status_code == 401

    monkeypatch.setenv("CONNECTOR_API_TOKEN", "conn-secret-xyz")
    get_settings.cache_clear()

    assert (
        test_client.post(
            "/api/inbox/ingest",
            json=payload,
            headers={"X-Connector-Secret": "wrong"},
        ).status_code
        == 401
    )
    ok_resp = test_client.post(
        "/api/inbox/ingest",
        json=payload,
        headers={"X-Connector-Secret": "conn-secret-xyz"},
    )
    assert ok_resp.status_code == 201


def test_single_use_job_approval_replay_mismatch_expiry_and_raw_boolean_rejected(
    client: tuple[TestClient, _FakePlaywrightRunner],
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Raw explicit_approval=true, mismatched, expired, and replayed tokens all fail."""
    test_client, fake_playwright = client
    monkeypatch.setenv("OWNER_API_TOKEN", "owner-sec-token")
    get_settings.cache_clear()
    auth_headers = {"Authorization": "Bearer owner-sec-token"}

    profile = UserProfile(
        full_name="Mahi Security",
        headline="Backend Engineer",
        skills_summary_json='["Python"]',
    )
    db_session.add(profile)
    job_a = JobListing(
        source_platform=JobSourcePlatform.JOB_BOARD.value,
        title="Backend Role A",
        company="AlphaCorp",
        location_or_mode="Remote",
        is_remote=True,
        url="https://jobs.example.com/a",
        match_score=90,
        pipeline_status=JobPipelineStatus.NEW.value,
    )
    job_b = JobListing(
        source_platform=JobSourcePlatform.JOB_BOARD.value,
        title="Backend Role B",
        company="BetaCorp",
        location_or_mode="Remote",
        is_remote=True,
        url="https://jobs.example.com/b",
        match_score=88,
        pipeline_status=JobPipelineStatus.NEW.value,
    )
    db_session.add(job_a)
    db_session.add(job_b)
    db_session.commit()
    db_session.refresh(job_a)
    db_session.refresh(job_b)
    assert job_a.id is not None and job_b.id is not None

    jobs_service.approve_job_and_generate_packet(
        db_session, job_a.id, generator=_FakePacketGenerator()
    )
    jobs_service.approve_job_and_generate_packet(
        db_session, job_b.id, generator=_FakePacketGenerator()
    )

    # 1. Raw explicit_approval=true without approval_token -> 403
    raw_bool_resp = test_client.post(
        f"/api/jobs/{job_a.id}/apply",
        headers=auth_headers,
        json={"explicit_approval": True},
    )
    assert raw_bool_resp.status_code == 403
    assert len(fake_playwright.calls) == 0

    # 2. Fake/unknown token -> 403
    fake_tok_resp = test_client.post(
        f"/api/jobs/{job_a.id}/apply",
        headers=auth_headers,
        json={"approval_token": "forged-token-value-123456"},
    )
    assert fake_tok_resp.status_code == 403

    # 3. Mint approval token for Job A; trying to use it on Job B -> 403
    mint_a = test_client.post(f"/api/jobs/{job_a.id}/apply-approval", headers=auth_headers)
    assert mint_a.status_code == 200
    token_a = mint_a.json()["approval_token"]

    cross_job_resp = test_client.post(
        f"/api/jobs/{job_b.id}/apply",
        headers=auth_headers,
        json={"approval_token": token_a},
    )
    assert cross_job_resp.status_code == 403
    assert len(fake_playwright.calls) == 0

    # 4. Valid single-use token on Job A succeeds once (200), then replay fails (409)
    apply_ok = test_client.post(
        f"/api/jobs/{job_a.id}/apply",
        headers=auth_headers,
        json={"approval_token": token_a},
    )
    assert apply_ok.status_code == 200
    assert len(fake_playwright.calls) == 1

    replay_resp = test_client.post(
        f"/api/jobs/{job_a.id}/apply",
        headers=auth_headers,
        json={"approval_token": token_a},
    )
    assert replay_resp.status_code == 409
    assert len(fake_playwright.calls) == 1

    # 5. Expired token -> 403
    mint_b = test_client.post(f"/api/jobs/{job_b.id}/apply-approval", headers=auth_headers)
    assert mint_b.status_code == 200
    approval_b = db_session.get(JobActionApproval, mint_b.json()["approval_id"])
    assert approval_b is not None
    approval_b.expires_at = utcnow() - timedelta(minutes=5)
    db_session.add(approval_b)
    db_session.commit()

    expired_resp = test_client.post(
        f"/api/jobs/{job_b.id}/apply",
        headers=auth_headers,
        json={"approval_token": mint_b.json()["approval_token"]},
    )
    assert expired_resp.status_code == 403
    assert len(fake_playwright.calls) == 1


def test_whatsapp_webhook_blank_or_missing_secret_never_fails_open(
    client: tuple[TestClient, _FakePlaywrightRunner],
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Blank, whitespace, or missing WHATSAPP_WEBHOOK_SECRET rejects all webhook calls."""
    test_client, _ = client
    payload = {
        "messageId": "WA-FAIL-CLOSED-1",
        "chatId": "1203630001@g.us",
        "fromName": "Attacker",
        "isGroup": True,
        "text": "Urgent fake exam notice",
    }

    for env_val in (None, "", "   "):
        if env_val is None:
            monkeypatch.delenv("WHATSAPP_WEBHOOK_SECRET", raising=False)
        else:
            monkeypatch.setenv("WHATSAPP_WEBHOOK_SECRET", env_val)
        get_settings.cache_clear()

        resp_no_header = test_client.post("/api/inbox/webhooks/whatsapp", json=payload)
        assert resp_no_header.status_code == 503

        resp_empty_header = test_client.post(
            "/api/inbox/webhooks/whatsapp",
            json=payload,
            headers={"X-Webhook-Secret": ""},
        )
        assert resp_empty_header.status_code == 503

    assert list(db_session.exec(select(UnifiedEvent)).all()) == []


def test_outbound_url_and_redirect_validation(monkeypatch: pytest.MonkeyPatch) -> None:
    """Block private/loopback/metadata URLs and unsafe redirects; allow public redirects."""
    for bad_url in (
        "",
        "file:///etc/passwd",
        "javascript:alert(1)",
        "ftp://example.com/file",
        "https://user:pass@example.com/path",
        "http://localhost:8000/api/inbox/feed",
        "http://127.0.0.1:8000/health",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.5/internal",
        "http://192.168.1.1/admin",
        "http://[::1]:8000/",
        "http://metadata.google.internal/computeMetadata/v1/",
    ):
        with pytest.raises(ValueError):
            validate_external_url(bad_url)
        with pytest.raises(ValueError):
            validate_web_application_url(bad_url)

    assert validate_external_url("https://jobs.example.com/apply") == "https://jobs.example.com/apply"

    # DNS resolving to private/loopback IP is rejected
    monkeypatch.setattr(
        "backend.app.core.network.socket.getaddrinfo",
        lambda *_args, **_kwargs: [(2, 1, 6, "", ("127.0.0.1", 443))],
    )
    with pytest.raises(ValueError, match="not a public address"):
        validate_external_url("https://rebind.example.com/hook", resolve_dns=True)

    # Playwright request guard checks schemes, private IPs, and redirect caps
    assert is_playwright_request_allowed(
        "https://boards.greenhouse.io/acme/jobs/1",
        is_navigation=True,
        redirect_hops=2,
        max_redirects=3,
    )
    assert not is_playwright_request_allowed(
        "https://boards.greenhouse.io/acme/jobs/1",
        is_navigation=True,
        redirect_hops=4,
        max_redirects=3,
    )
    assert not is_playwright_request_allowed(
        "http://127.0.0.1:8000/api/jobs/",
        is_navigation=False,
    )
    assert is_playwright_request_allowed("data:image/png;base64,AA==", is_navigation=False)


@pytest.mark.asyncio
async def test_safe_fetch_and_diu_connectors_redirect_and_size_guards() -> None:
    """Public redirects succeed, unsafe/excessive redirects fail, and byte limits hold."""

    def _public_redirect_handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "daffodilvarsity.edu.bd":
            return httpx.Response(
                302,
                headers={"Location": "https://cdn.example.org/notice.html"},
            )
        return httpx.Response(200, text="<html><body>OK</body></html>")

    html = await default_fetch_html(
        "https://daffodilvarsity.edu.bd/department/swe/notice",
        resolve_dns=False,
        transport=httpx.MockTransport(_public_redirect_handler),
    )
    assert "OK" in html

    # Redirect into loopback/metadata IP is blocked before fetching target
    visited: list[str] = []

    def _ssrf_redirect_handler(request: httpx.Request) -> httpx.Response:
        visited.append(str(request.url))
        return httpx.Response(
            302,
            headers={"Location": "http://169.254.169.254/latest/meta-data/"},
        )

    with pytest.raises(ValueError, match="non-public IP"):
        await safe_fetch_bytes(
            "https://daffodilvarsity.edu.bd/redirect",
            max_bytes=1024,
            resolve_dns=False,
            transport=httpx.MockTransport(_ssrf_redirect_handler),
        )
    assert visited == ["https://daffodilvarsity.edu.bd/redirect"]

    # Exceeding max_redirects fails cleanly
    def _loop_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"Location": "https://www.diuroutine.com/next"})

    with pytest.raises(ValueError, match="Exceeded maximum allowed redirects"):
        await default_fetch_routine(
            "https://www.diuroutine.com/",
            "43k",
            resolve_dns=False,
            transport=httpx.MockTransport(_loop_handler),
        )

    # Streaming byte cap blocks oversized PDFs even without Content-Length
    class _ChunkedStream(httpx.AsyncByteStream):
        async def __aiter__(self):  # type: ignore[override]
            for _ in range(10):
                yield b"A" * 256

    def _huge_pdf_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, stream=_ChunkedStream())

    with pytest.raises(ValueError, match="exceeded maximum allowed"):
        await safe_fetch_bytes(
            "https://daffodilvarsity.edu.bd/big.pdf",
            max_bytes=512,
            resolve_dns=False,
            transport=httpx.MockTransport(_huge_pdf_handler),
        )

    # Declared Content-Length exceeding DIU_MAX_PDF_BYTES is rejected immediately
    def _cl_pdf_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"Content-Length": "999999999"}, content=b"")

    with pytest.raises(ValueError, match="Content-Length"):
        await default_fetch_pdf_bytes(
            "https://daffodilvarsity.edu.bd/declared-huge.pdf",
            resolve_dns=False,
            transport=httpx.MockTransport(_cl_pdf_handler),
        )


@pytest.mark.asyncio
async def test_pdf_resource_guards_and_html_disallowed_links(
    db_session: Session,
    tmp_path: Path,
) -> None:
    """PDF extractor and exporter enforce caps; notice HTML drops unsafe links."""
    # 1. Invalid header rejected
    with pytest.raises(ValueError, match="%PDF-"):
        extract_pdf_text(b"not-a-pdf")

    # 2. Byte-size cap enforced
    small_pdf = _build_pdf_with_pages(["43-K SE311"])
    with pytest.raises(ValueError, match="maximum allowed"):
        extract_pdf_text(small_pdf, max_bytes=10)

    # 3. Page-count cap enforced
    three_page_pdf = _build_pdf_with_pages(["Page 1", "Page 2", "Page 3"])
    with pytest.raises(ValueError, match="page count"):
        extract_pdf_text(three_page_pdf, max_pages=2)

    # 4. Decompression / text-char bomb cap enforced
    text_pdf = _build_pdf_with_pages(["43-K Software Engineering Routine 2026"])
    with pytest.raises(ValueError, match="characters"):
        extract_pdf_text(text_pdf, max_chars=5)

    # 5. Timeout cap enforced
    with pytest.raises(ValueError, match="timeout"):
        extract_pdf_text(three_page_pdf, max_parse_seconds=-0.001)

    # 6. Malicious links in notice HTML are stripped during parsing and never fetched
    malicious_html = """
    <html><body>
      <article class="notice-card">
        <h3><a href="http://127.0.0.1:8000/api/inbox/feed">Exam Routine</a></h3>
        <a href="http://169.254.169.254/secret.pdf">Download PDF</a>
        <a href="file:///etc/passwd.pdf">Local File</a>
      </article>
      <article class="notice-card">
        <h3><a href="/department/swe/notice/exam-2026">Final Exam Routine</a></h3>
        <a href="/uploads/huge.pdf">Download PDF</a>
      </article>
    </body></html>
    """
    parsed = parse_diu_notices_html(
        malicious_html, "https://daffodilvarsity.edu.bd/department/swe/notice"
    )
    assert len(parsed) == 1
    assert parsed[0].url == "https://daffodilvarsity.edu.bd/department/swe/notice/exam-2026"

    fetched_pdf_urls: list[str] = []

    async def _fake_html(_url: str) -> str:
        return malicious_html

    async def _fake_oversized_pdf(url: str) -> bytes:
        fetched_pdf_urls.append(url)
        return three_page_pdf

    # Sync gracefully catches PDF guard failure without crashing
    orig_pages = get_settings().DIU_MAX_PDF_PAGES
    try:
        # Force small page cap via direct extractor test + verify sync completes cleanly
        ingested = await sync_diu_notices(
            db_session,
            fetch_html_fn=_fake_html,
            fetch_pdf_bytes_fn=_fake_oversized_pdf,
            extract_pdf_text_fn=lambda data: extract_pdf_text(data, max_pages=1),
        )
        assert ingested == 1
        assert fetched_pdf_urls == ["https://daffodilvarsity.edu.bd/uploads/huge.pdf"]
    finally:
        assert orig_pages >= 1

    # 7. pdf_exporter resource guards
    with pytest.raises(ValueError, match="positive integer"):
        export_resume_markdown_to_pdf(job_id=0, resume_md="# Test", exports_dir=tmp_path)

    with pytest.raises(ValueError, match="Markdown length"):
        export_resume_markdown_to_pdf(
            job_id=1,
            resume_md="x" * 200,
            exports_dir=tmp_path,
            max_markdown_chars=100,
        )

    long_md = "\n".join(f"- Bullet line {i} with enough content to fill pages" for i in range(180))
    with pytest.raises(ValueError, match="pages"):
        export_resume_markdown_to_pdf(
            job_id=1,
            resume_md=long_md,
            exports_dir=tmp_path,
            max_pages=1,
        )
    assert not (tmp_path / "job_1_resume.pdf").exists()

    with pytest.raises(ValueError, match="exceeds maximum allowed"):
        export_resume_markdown_to_pdf(
            job_id=2,
            resume_md="# Mahi\n- Python",
            exports_dir=tmp_path,
            max_pdf_bytes=100,
        )
    assert not (tmp_path / "job_2_resume.pdf").exists()


def test_unused_simple_namespace_import_sanity() -> None:
    """Verify helper redirect chain structure behaves as expected."""
    leaf = SimpleNamespace(redirected_from=None)
    hop1 = SimpleNamespace(redirected_from=leaf)
    hop2 = SimpleNamespace(redirected_from=hop1)
    from backend.app.connectors.application_runner import _count_redirect_hops

    assert _count_redirect_hops(hop2) == 2
