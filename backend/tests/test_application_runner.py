from collections.abc import Generator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfReader
from sqlalchemy import event
from sqlmodel import Session, SQLModel, create_engine

from backend.app.connectors.application_runner import (
    EmailDispatchResult,
    WebApplicationResult,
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
from backend.app.main import app


class FakePacketGenerator:
    """Deterministic in-memory packet generator for tests."""

    def generate(self, profile: UserProfile, job: JobListing) -> GeneratedPacketPayload:
        assert profile.full_name
        assert job.title
        return GeneratedPacketPayload(
            tailored_resume_md=(
                f"# {profile.full_name}\n"
                f"{profile.headline}\n\n"
                "## Experience & Projects\n"
                "- Built **FastAPI** and *PostgreSQL* backend services — 99.9% uptime.\n"
                "- Automated CI/CD pipelines with [GitHub](https://github.com/mahi).\n\n"
                "## Skills\n"
                "- Python, FastAPI, Docker, SQLModel\n"
            ),
            cover_letter_text=(
                f"Dear {job.company} Hiring Team,\n\n"
                f"I am applying for the {job.title} role.\n\n"
                f"Sincerely,\n{profile.full_name}"
            ),
            screening_answers={"Why remote?": "Strong async communication habits."},
            missing_info_flags=[],
        )


class FakePlaywrightRunner:
    """Deterministic in-memory PlaywrightRunner for tests (zero browser launch)."""

    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []

    async def run_assisted_fill(
        self,
        url: str,
        *,
        resume_pdf_path: Path,
        profile: UserProfile,
        packet: ApplicationPacket,
        headless: bool,
    ) -> WebApplicationResult:
        self.calls.append(
            {
                "url": url,
                "resume_pdf_path": resume_pdf_path,
                "headless": headless,
                "profile_name": profile.full_name,
                "packet_id": packet.id,
            }
        )
        return WebApplicationResult(
            filled_fields={
                "full_name": profile.full_name,
                "cover_letter": packet.cover_letter_text,
                "resume_file": resume_pdf_path.name,
            },
            attached_resume=True,
            paused_for_review=True,
            notes="Populated fields and paused before final submit for human review.",
        )


class FakeEmailDispatcher:
    """Deterministic in-memory EmailDispatcher for tests (zero Gmail network calls)."""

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
        return EmailDispatchResult(message_id="msg-test-123", recipient_email=to_email)


@pytest.fixture
def db_session(tmp_path: Path) -> Generator[Session, None, None]:
    """Provide an isolated SQLite database session with foreign keys enabled."""
    db_file = tmp_path / "test_application_runner.db"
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
def runner_fakes() -> tuple[FakePlaywrightRunner, FakeEmailDispatcher]:
    """Return fake Playwright and Email runners for dependency injection."""
    return FakePlaywrightRunner(), FakeEmailDispatcher()


@pytest.fixture
def client(
    db_session: Session,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    runner_fakes: tuple[FakePlaywrightRunner, FakeEmailDispatcher],
) -> Generator[TestClient, None, None]:
    """Provide a FastAPI TestClient wired to isolated DB, temp exports dir, and fake runners."""
    exports_dir = tmp_path / "exports"
    monkeypatch.setenv("SCHEDULER_ENABLED", "false")
    monkeypatch.setenv("OWNER_API_TOKEN", "test-owner-token")
    monkeypatch.setenv("APPLICATION_EXPORTS_DIR", str(exports_dir))
    monkeypatch.setenv("ALLOW_GMAIL_AUTO_SEND", "false")
    get_settings.cache_clear()

    fake_playwright, fake_email = runner_fakes

    def _override_session() -> Generator[Session, None, None]:
        yield db_session

    app.dependency_overrides[get_session] = _override_session
    app.dependency_overrides[get_playwright_runner] = lambda: fake_playwright
    app.dependency_overrides[get_email_dispatcher] = lambda: fake_email
    with TestClient(app, headers={"Authorization": "Bearer test-owner-token"}) as test_client:
        yield test_client
    app.dependency_overrides.clear()
    get_settings.cache_clear()


def _seed_profile_and_job(
    db_session: Session,
    *,
    url: str = "https://jobs.example.com/apply/backend",
    generate_packet: bool = True,
) -> JobListing:
    """Create a verified UserProfile, a JobListing, and optionally its ApplicationPacket."""
    profile = UserProfile(
        full_name="Ebhul Hasan Mahi",
        headline="Backend & Security Engineer",
        education_json='[{"school": "DIU", "degree": "BSc in SWE"}]',
        projects_json='[{"name": "Mahi Assistant"}]',
        skills_summary_json='["Python", "FastAPI", "PostgreSQL"]',
        links_json='{"github": "https://github.com/mahi"}',
        voice_style_guide="Concise and technical.",
    )
    db_session.add(profile)
    job = JobListing(
        source_platform=JobSourcePlatform.JOB_BOARD.value,
        title="Backend Python Intern",
        company="RemoteCorp",
        location_or_mode="Remote",
        is_remote=True,
        url=url,
        description_text="Looking for Python and FastAPI experience.",
        required_skills_json='["Python", "FastAPI"]',
        match_score=90,
        missing_skills_json="[]",
        pipeline_status=JobPipelineStatus.NEW.value,
    )
    db_session.add(job)
    db_session.commit()
    db_session.refresh(job)

    if generate_packet:
        assert job.id is not None
        jobs_service.approve_job_and_generate_packet(
            db_session,
            job.id,
            generator=FakePacketGenerator(),
        )
        db_session.refresh(job)
    return job


def test_export_packet_pdf_creates_valid_ats_pdf_and_requires_packet(
    client: TestClient,
    db_session: Session,
) -> None:
    """Exporting an ApplicationPacket writes a valid %PDF- file and 404s when missing."""
    job_without_packet = _seed_profile_and_job(db_session, generate_packet=False)
    missing_resp = client.post(f"/api/jobs/{job_without_packet.id}/export-pdf")
    assert missing_resp.status_code == 404

    assert job_without_packet.id is not None
    jobs_service.approve_job_and_generate_packet(
        db_session,
        job_without_packet.id,
        generator=FakePacketGenerator(),
    )

    export_resp = client.post(f"/api/jobs/{job_without_packet.id}/export-pdf")
    assert export_resp.status_code == 200
    payload = export_resp.json()
    assert payload["job_id"] == job_without_packet.id
    assert payload["filename"] == f"job_{job_without_packet.id}_resume.pdf"
    assert payload["size_bytes"] > 0

    pdf_path = Path(payload["file_path"])
    assert pdf_path.is_file()
    raw_bytes = pdf_path.read_bytes()
    assert raw_bytes.startswith(b"%PDF-")

    extracted_text = "\n".join(page.extract_text() or "" for page in PdfReader(pdf_path).pages)
    assert "Ebhul Hasan Mahi" in extracted_text
    assert "FastAPI" in extracted_text


def test_apply_web_form_pauses_for_review_and_enforces_gates(
    client: TestClient,
    db_session: Session,
    runner_fakes: tuple[FakePlaywrightRunner, FakeEmailDispatcher],
) -> None:
    """Web form runner pauses before submit and blocks invalid packets, statuses, and URLs."""
    fake_playwright, fake_email = runner_fakes

    # 1. Job without ApplicationPacket -> 404
    no_packet_job = _seed_profile_and_job(db_session, generate_packet=False)
    no_packet_resp = client.post(f"/api/jobs/{no_packet_job.id}/apply", json={})
    assert no_packet_resp.status_code == 404
    assert len(fake_playwright.calls) == 0

    # 2. Job with packet but ignored/rejected status -> 400
    assert no_packet_job.id is not None
    jobs_service.approve_job_and_generate_packet(
        db_session,
        no_packet_job.id,
        generator=FakePacketGenerator(),
    )
    for blocked_status in (JobPipelineStatus.IGNORED, JobPipelineStatus.REJECTED):
        jobs_service.update_pipeline_status(db_session, no_packet_job.id, blocked_status)
        blocked_resp = client.post(f"/api/jobs/{no_packet_job.id}/apply", json={})
        assert blocked_resp.status_code == 400
        assert len(fake_playwright.calls) == 0

    # 3. Non-HTTP/HTTPS scheme (e.g. file://, javascript:) -> 400
    for unsafe_url in ("file:///etc/passwd", "javascript:alert(1)"):
        unsafe_job = JobListing(
            source_platform=JobSourcePlatform.JOB_BOARD.value,
            title="Unsafe Scheme Role",
            company="BadUrlCorp",
            location_or_mode="Remote",
            is_remote=True,
            url=unsafe_url,
            match_score=80,
            pipeline_status=JobPipelineStatus.NEW.value,
        )
        db_session.add(unsafe_job)
        db_session.commit()
        db_session.refresh(unsafe_job)
        assert unsafe_job.id is not None
        jobs_service.approve_job_and_generate_packet(
            db_session,
            unsafe_job.id,
            generator=FakePacketGenerator(),
        )
        unsafe_approval = client.post(f"/api/jobs/{unsafe_job.id}/apply-approval")
        assert unsafe_approval.status_code == 200
        unsafe_resp = client.post(
            f"/api/jobs/{unsafe_job.id}/apply",
            json={"approval_token": unsafe_approval.json()["approval_token"]},
        )
        assert unsafe_resp.status_code == 400
        assert len(fake_playwright.calls) == 0

    # 4. Valid HTTPS job in packet_ready status -> pauses before submit without auto-applying
    jobs_service.update_pipeline_status(
        db_session, no_packet_job.id, JobPipelineStatus.PACKET_READY
    )
    approval_resp = client.post(f"/api/jobs/{no_packet_job.id}/apply-approval")
    assert approval_resp.status_code == 200
    apply_resp = client.post(
        f"/api/jobs/{no_packet_job.id}/apply",
        json={"approval_token": approval_resp.json()["approval_token"]},
    )
    assert apply_resp.status_code == 200
    data = apply_resp.json()
    assert data["mode"] == "web_form"
    assert data["status"] == "paused_for_review"
    assert data["paused_for_review"] is True
    assert data["submitted"] is False
    assert data["attached_resume"] is True
    assert data["pipeline_status"] == "packet_ready"
    assert Path(data["pdf_path"]).is_file()
    assert len(fake_playwright.calls) == 1
    assert len(fake_email.calls) == 0


def test_apply_direct_email_respects_allow_gmail_auto_send_flag(
    client: TestClient,
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
    runner_fakes: tuple[FakePlaywrightRunner, FakeEmailDispatcher],
) -> None:
    """Direct email mode creates a draft when ALLOW_GMAIL_AUTO_SEND=false and sends only if true."""
    fake_playwright, fake_email = runner_fakes

    mailto_job = _seed_profile_and_job(
        db_session,
        url="mailto:hiring@remotecorp.dev?subject=Backend%20Intern%20Application",
        generate_packet=True,
    )

    # Default ALLOW_GMAIL_AUTO_SEND=false -> draft_ready, zero external dispatches
    draft_approval = client.post(f"/api/jobs/{mailto_job.id}/apply-approval")
    assert draft_approval.status_code == 200
    draft_resp = client.post(
        f"/api/jobs/{mailto_job.id}/apply",
        json={"approval_token": draft_approval.json()["approval_token"]},
    )
    assert draft_resp.status_code == 200
    draft_data = draft_resp.json()
    assert draft_data["mode"] == "email"
    assert draft_data["status"] == "draft_ready"
    assert draft_data["paused_for_review"] is True
    assert draft_data["submitted"] is False
    assert draft_data["attached_resume"] is True
    assert draft_data["recipient_email"] == "hiring@remotecorp.dev"
    assert draft_data["email_subject"] == "Backend Intern Application"
    assert "RemoteCorp" in (draft_data["email_body_preview"] or "")
    assert draft_data["pipeline_status"] == "packet_ready"
    assert len(fake_email.calls) == 0
    assert len(fake_playwright.calls) == 0

    # Explicit opt-in ALLOW_GMAIL_AUTO_SEND=true -> dispatches via EmailDispatcher
    monkeypatch.setenv("ALLOW_GMAIL_AUTO_SEND", "true")
    get_settings.cache_clear()

    send_approval = client.post(f"/api/jobs/{mailto_job.id}/apply-approval")
    assert send_approval.status_code == 200
    send_resp = client.post(
        f"/api/jobs/{mailto_job.id}/apply",
        json={
            "recipient_email": "direct-recruiter@remotecorp.dev",
            "approval_token": send_approval.json()["approval_token"],
        },
    )
    assert send_resp.status_code == 200
    send_data = send_resp.json()
    assert send_data["mode"] == "email"
    assert send_data["status"] == "applied"
    assert send_data["paused_for_review"] is False
    assert send_data["submitted"] is True
    assert send_data["recipient_email"] == "direct-recruiter@remotecorp.dev"
    assert send_data["pipeline_status"] == "applied"
    assert len(fake_email.calls) == 1
    assert Path(str(fake_email.calls[0]["attachment_path"])).is_file()
