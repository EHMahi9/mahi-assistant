import asyncio
import base64
import json
import logging
from dataclasses import dataclass, field
from email.message import EmailMessage
from pathlib import Path
from typing import Any, Literal, Protocol
from urllib.parse import parse_qs, unquote, urlparse

from backend.app.core.config import get_settings
from backend.app.core.network import DEFAULT_MAX_REDIRECTS, validate_external_url
from backend.app.domains.jobs.models import (
    ApplicationPacket,
    JobListing,
    JobPipelineStatus,
    UserProfile,
)

logger = logging.getLogger(__name__)

GMAIL_SEND_SCOPES = ["https://www.googleapis.com/auth/gmail.send"]


class DuplicateApplicationError(RuntimeError):
    """Raised when an application dispatch is attempted for an already applied/dispatched job."""


@dataclass(frozen=True)
class WebApplicationResult:
    """Outcome of a Playwright-assisted form fill (always paused before submit)."""

    filled_fields: dict[str, str] = field(default_factory=dict)
    attached_resume: bool = False
    paused_for_review: bool = True
    notes: str = "Form fields populated; paused before final submission for human review."


@dataclass(frozen=True)
class EmailDispatchResult:
    """Outcome of sending an application email."""

    message_id: str
    recipient_email: str


@dataclass(frozen=True)
class ApplicationRunResult:
    """Unified result returned by the assisted job application runner."""

    job_id: int
    mode: Literal["web_form", "email"]
    status: Literal["paused_for_review", "draft_ready", "applied"]
    paused_for_review: bool
    submitted: bool
    pdf_path: str
    filled_fields: dict[str, str] = field(default_factory=dict)
    attached_resume: bool = False
    recipient_email: str | None = None
    email_subject: str | None = None
    email_body_preview: str | None = None
    message: str = ""


class PlaywrightRunner(Protocol):
    """Protocol for Playwright-based assisted web form filling."""

    async def run_assisted_fill(
        self,
        url: str,
        *,
        resume_pdf_path: Path,
        profile: UserProfile,
        packet: ApplicationPacket,
        headless: bool,
    ) -> WebApplicationResult:
        """Navigate to url, fill matched inputs, attach PDF, and pause before submit."""
        ...


class EmailDispatcher(Protocol):
    """Protocol for dispatching an email job application with resume PDF attached."""

    async def send_application_email(
        self,
        *,
        to_email: str,
        subject: str,
        body: str,
        attachment_path: Path,
    ) -> EmailDispatchResult:
        """Send an email with the tailored cover letter and PDF attachment."""
        ...


def validate_web_application_url(url: str, *, resolve_dns: bool = False) -> str:
    """Validate that a web/ATS application URL uses http/https with a public host."""
    try:
        return validate_external_url(url, resolve_dns=resolve_dns)
    except ValueError as exc:
        raise ValueError(f"Unsafe or unsupported web application URL: {exc}") from exc


def is_email_application_mode(
    *,
    job_url: str,
    recipient_email: str | None = None,
) -> bool:
    """Return True when the job target uses direct email or mailto dispatch."""
    explicit_email = (
        recipient_email.strip()
        if recipient_email and recipient_email.strip()
        else None
    )
    return bool(explicit_email or job_url.strip().lower().startswith("mailto:"))


def resolve_effective_recipient_email(
    *,
    job_url: str,
    recipient_email: str | None = None,
) -> str | None:
    """Return normalized recipient email from explicit override or mailto: URL, if any."""
    explicit_email = (
        recipient_email.strip().lower()
        if recipient_email and recipient_email.strip()
        else None
    )
    if explicit_email:
        return explicit_email
    if job_url.strip().lower().startswith("mailto:"):
        parsed_address, _ = _parse_mailto(job_url)
        cleaned = parsed_address.strip().lower()
        return cleaned or None
    return None


def validate_application_target(
    *,
    job_url: str,
    recipient_email: str | None = None,
) -> None:
    """Validate the target URL or mailto/email recipient before executing assisted apply."""
    explicit_email = (
        recipient_email.strip()
        if recipient_email and recipient_email.strip()
        else None
    )
    is_mailto = job_url.strip().lower().startswith("mailto:")
    if explicit_email or is_mailto:
        parsed_address, _ = _parse_mailto(job_url) if is_mailto else ("", None)
        _validate_email_address(explicit_email or parsed_address)
    else:
        validate_web_application_url(job_url)


def validate_email_dispatcher_ready(email_dispatcher: EmailDispatcher | None = None) -> None:
    """Verify the default Gmail email dispatcher has a token file before claiming dispatch."""
    if email_dispatcher is not None and not isinstance(
        email_dispatcher, GmailApplicationDispatcher
    ):
        return
    settings = get_settings()
    token_path = settings.GMAIL_PERSONAL_TOKEN_PATH or settings.GMAIL_DIU_TOKEN_PATH
    if not token_path or not Path(token_path).is_file():
        raise RuntimeError(
            "No Gmail OAuth token file is configured or present for sending application email."
        )


def _count_redirect_hops(request: Any) -> int:
    """Count how many HTTP redirects preceded this Playwright request."""
    hops = 0
    prev = getattr(request, "redirected_from", None)
    while prev is not None and hops < 20:
        hops += 1
        prev = getattr(prev, "redirected_from", None)
    return hops


def is_playwright_request_allowed(
    url: str,
    *,
    is_navigation: bool,
    redirect_hops: int = 0,
    max_redirects: int = DEFAULT_MAX_REDIRECTS,
) -> bool:
    """Check whether a Playwright navigation or subresource request is safe to allow."""
    cleaned = url.strip()
    lowered = cleaned.lower()
    if is_navigation:
        if redirect_hops > max_redirects:
            return False
        try:
            validate_external_url(cleaned, resolve_dns=False)
        except ValueError:
            return False
        return True

    if lowered.startswith(("data:", "blob:", "about:")):
        return True
    try:
        validate_external_url(cleaned, resolve_dns=False)
    except ValueError:
        return False
    return True


def _parse_mailto(url: str) -> tuple[str, str | None]:
    """Extract recipient address and optional subject from a mailto: URL."""
    parsed = urlparse(url.strip())
    address = unquote(parsed.path).strip()
    query = parse_qs(parsed.query)
    subject_values = query.get("subject")
    subject = subject_values[0].strip() if subject_values and subject_values[0].strip() else None
    return address, subject


def _validate_email_address(address: str) -> str:
    """Perform basic structural validation on a recipient email address."""
    cleaned = address.strip()
    if not cleaned or "@" not in cleaned:
        raise ValueError(f"Invalid recipient email address: '{address}'.")
    local, _, domain = cleaned.partition("@")
    if not local or not domain or "." not in domain or any(ch.isspace() for ch in cleaned):
        raise ValueError(f"Invalid recipient email address: '{address}'.")
    return cleaned


async def _cleanup_playwright_on_close(playwright_ctx: Any, browser: Any, page: Any) -> None:
    """Keep a visible Chromium review window open until the user closes the page."""
    try:
        await page.wait_for_event("close", timeout=0)
    except Exception:
        pass
    finally:
        try:
            await browser.close()
        except Exception:
            pass
        try:
            await playwright_ctx.stop()
        except Exception:
            pass


class PlaywrightApplicationRunner:
    """Playwright runner that populates ATS/web forms and pauses before final submit."""

    async def run_assisted_fill(
        self,
        url: str,
        *,
        resume_pdf_path: Path,
        profile: UserProfile,
        packet: ApplicationPacket,
        headless: bool,
    ) -> WebApplicationResult:
        from playwright.async_api import async_playwright

        settings = get_settings()
        validated_url = validate_web_application_url(url, resolve_dns=True)
        links: dict[str, str] = json.loads(profile.links_json or "{}")
        screening_answers: dict[str, str] = json.loads(packet.screening_answers_json or "{}")

        filled_fields: dict[str, str] = {}
        attached_resume = False

        playwright_ctx = await async_playwright().start()
        browser = await playwright_ctx.chromium.launch(headless=headless)
        try:
            page = await browser.new_page()

            async def _guard_route(route: Any) -> None:
                req = route.request
                allowed = is_playwright_request_allowed(
                    req.url,
                    is_navigation=req.is_navigation_request(),
                    redirect_hops=_count_redirect_hops(req),
                    max_redirects=settings.OUTBOUND_MAX_REDIRECTS,
                )
                if not allowed:
                    await route.abort()
                    return
                await route.continue_()

            await page.route("**/*", _guard_route)
            await page.goto(validated_url, wait_until="domcontentloaded", timeout=30000)
            validate_web_application_url(page.url, resolve_dns=True)

            candidate_inputs: list[tuple[list[str], str, str]] = [
                (
                    ["full_name", "name", "candidate_name", "applicant"],
                    "full_name",
                    profile.full_name,
                ),
                (["github"], "github", links.get("github", "")),
                (["linkedin"], "linkedin", links.get("linkedin", "")),
                (["portfolio", "website"], "portfolio", links.get("portfolio", "")),
                (
                    ["cover_letter", "coverletter", "message", "note"],
                    "cover_letter",
                    packet.cover_letter_text,
                ),
            ]

            for keywords, field_key, value in candidate_inputs:
                if not value.strip():
                    continue
                if await self._try_fill_matching_input(page, keywords, value):
                    filled_fields[field_key] = value

            for question, answer in screening_answers.items():
                if not answer.strip():
                    continue
                tokens = [t.lower() for t in question.split() if len(t) >= 4][:3]
                if tokens and await self._try_fill_matching_input(page, tokens, answer):
                    filled_fields[f"screening:{question[:40]}"] = answer

            file_inputs = page.locator('input[type="file"]')
            if await file_inputs.count() > 0:
                await file_inputs.first.set_input_files(str(resume_pdf_path))
                attached_resume = True
                filled_fields["resume_file"] = resume_pdf_path.name

            if headless:
                await browser.close()
                await playwright_ctx.stop()
            else:
                asyncio.create_task(_cleanup_playwright_on_close(playwright_ctx, browser, page))
        except Exception:
            await browser.close()
            await playwright_ctx.stop()
            raise

        return WebApplicationResult(
            filled_fields=filled_fields,
            attached_resume=attached_resume,
            paused_for_review=True,
            notes=(
                "Playwright navigated to the application page, populated matched fields, "
                "and paused before clicking submit for human review."
            ),
        )

    async def _try_fill_matching_input(
        self,
        page: Any,
        keywords: list[str],
        value: str,
    ) -> bool:
        """Best-effort fill for visible text/textarea inputs whose attributes match keywords."""
        elements = page.locator(
            'input:not([type="hidden"]):not([type="file"])'
            ':not([type="submit"]):not([type="button"]), textarea'
        )
        count = await elements.count()
        for idx in range(count):
            locator = elements.nth(idx)
            try:
                if not await locator.is_visible():
                    continue
                attrs = " ".join(
                    [
                        (await locator.get_attribute("name")) or "",
                        (await locator.get_attribute("id")) or "",
                        (await locator.get_attribute("placeholder")) or "",
                        (await locator.get_attribute("aria-label")) or "",
                    ]
                ).lower()
                if any(kw in attrs for kw in keywords):
                    await locator.fill(value)
                    return True
            except Exception:
                continue
        return False


def _send_gmail_message_sync(
    *,
    token_path: str,
    to_email: str,
    subject: str,
    body: str,
    attachment_path: Path,
) -> EmailDispatchResult:
    """Synchronously send an email with PDF attachment via Gmail API."""
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build

    creds = Credentials.from_authorized_user_file(token_path, GMAIL_SEND_SCOPES)
    if creds.expired and creds.refresh_token:
        creds.refresh(Request())
        Path(token_path).write_text(creds.to_json(), encoding="utf-8")

    msg = EmailMessage()
    msg["To"] = to_email
    msg["Subject"] = subject
    msg.set_content(body)
    pdf_bytes = attachment_path.read_bytes()
    msg.add_attachment(
        pdf_bytes,
        maintype="application",
        subtype="pdf",
        filename=attachment_path.name,
    )

    encoded_message = base64.urlsafe_b64encode(msg.as_bytes()).decode("ascii")
    gmail_service = build("gmail", "v1", credentials=creds, cache_discovery=False)
    sent = (
        gmail_service.users()
        .messages()
        .send(userId="me", body={"raw": encoded_message})
        .execute()
    )
    return EmailDispatchResult(
        message_id=str(sent.get("id", "")),
        recipient_email=to_email,
    )


class GmailApplicationDispatcher:
    """Gmail API email dispatcher guarded by ALLOW_GMAIL_AUTO_SEND."""

    async def send_application_email(
        self,
        *,
        to_email: str,
        subject: str,
        body: str,
        attachment_path: Path,
    ) -> EmailDispatchResult:
        settings = get_settings()
        token_path = settings.GMAIL_PERSONAL_TOKEN_PATH or settings.GMAIL_DIU_TOKEN_PATH
        if not token_path or not Path(token_path).is_file():
            raise RuntimeError(
                "No Gmail OAuth token file is configured or present for sending application email."
            )
        return await asyncio.to_thread(
            _send_gmail_message_sync,
            token_path=token_path,
            to_email=to_email,
            subject=subject,
            body=body,
            attachment_path=attachment_path,
        )


async def run_assisted_application(
    *,
    job: JobListing,
    profile: UserProfile,
    packet: ApplicationPacket,
    resume_pdf_path: Path,
    recipient_email: str | None = None,
    email_subject: str | None = None,
    playwright_runner: PlaywrightRunner | None = None,
    email_dispatcher: EmailDispatcher | None = None,
    allow_preclaimed: bool = False,
) -> ApplicationRunResult:
    """Execute assisted web form fill or email preparation/dispatch for an approved job."""
    assert job.id is not None
    if job.pipeline_status in {
        JobPipelineStatus.APPLIED.value,
        JobPipelineStatus.INTERVIEW.value,
    }:
        raise DuplicateApplicationError(
            f"JobListing {job.id} is already '{job.pipeline_status}' and cannot be re-applied."
        )
    if job.dispatched_at is not None and not allow_preclaimed:
        raise DuplicateApplicationError(
            f"JobListing {job.id} already has a recorded application dispatch."
        )
    if job.pipeline_status in {
        JobPipelineStatus.IGNORED.value,
        JobPipelineStatus.REJECTED.value,
    }:
        raise ValueError(
            f"JobListing {job.id} has status '{job.pipeline_status}' "
            "and cannot run assisted application."
        )
    if not resume_pdf_path.is_file():
        raise ValueError(f"Resume PDF attachment does not exist: {resume_pdf_path}")

    settings = get_settings()

    explicit_email = (
        recipient_email.strip()
        if recipient_email and recipient_email.strip()
        else None
    )
    is_mailto = job.url.strip().lower().startswith("mailto:")

    if explicit_email or is_mailto:
        parsed_address, mailto_subject = _parse_mailto(job.url) if is_mailto else ("", None)
        target_email = _validate_email_address(explicit_email or parsed_address)
        subject = (
            email_subject.strip()
            if email_subject and email_subject.strip()
            else mailto_subject or f"Application for {job.title} - {profile.full_name}"
        )
        body = packet.cover_letter_text

        if not settings.ALLOW_GMAIL_AUTO_SEND:
            return ApplicationRunResult(
                job_id=job.id,
                mode="email",
                status="draft_ready",
                paused_for_review=True,
                submitted=False,
                pdf_path=str(resume_pdf_path),
                filled_fields={"to": target_email, "subject": subject},
                attached_resume=True,
                recipient_email=target_email,
                email_subject=subject,
                email_body_preview=body,
                message=(
                    "Direct email prepared as draft preview (ALLOW_GMAIL_AUTO_SEND=false). "
                    "Review the cover letter and attached PDF before sending."
                ),
            )

        dispatcher = (
            email_dispatcher if email_dispatcher is not None else GmailApplicationDispatcher()
        )
        dispatch_result = await dispatcher.send_application_email(
            to_email=target_email,
            subject=subject,
            body=body,
            attachment_path=resume_pdf_path,
        )
        return ApplicationRunResult(
            job_id=job.id,
            mode="email",
            status="applied",
            paused_for_review=False,
            submitted=True,
            pdf_path=str(resume_pdf_path),
            filled_fields={
                "to": dispatch_result.recipient_email,
                "subject": subject,
                "gmail_message_id": dispatch_result.message_id,
            },
            attached_resume=True,
            recipient_email=dispatch_result.recipient_email,
            email_subject=subject,
            email_body_preview=body,
            message=f"Application email dispatched to {dispatch_result.recipient_email}.",
        )

    validated_url = validate_web_application_url(job.url)
    runner = playwright_runner if playwright_runner is not None else PlaywrightApplicationRunner()
    web_result = await runner.run_assisted_fill(
        validated_url,
        resume_pdf_path=resume_pdf_path,
        profile=profile,
        packet=packet,
        headless=settings.PLAYWRIGHT_HEADLESS,
    )
    return ApplicationRunResult(
        job_id=job.id,
        mode="web_form",
        status="paused_for_review",
        paused_for_review=True,
        submitted=False,
        pdf_path=str(resume_pdf_path),
        filled_fields=web_result.filled_fields,
        attached_resume=web_result.attached_resume,
        message=web_result.notes,
    )
