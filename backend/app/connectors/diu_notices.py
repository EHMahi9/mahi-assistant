from __future__ import annotations

import hashlib
import io
import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime
from urllib.parse import urljoin

import httpx
from bs4 import BeautifulSoup
from pypdf import PdfReader
from sqlmodel import Session, select

from backend.app.core.config import get_settings
from backend.app.domains.inbox import service as inbox_service
from backend.app.domains.inbox.models import AccountStatus, Platform, SourceType, UnifiedEvent
from backend.app.domains.inbox.schemas import UnifiedEventIngest
from backend.app.domains.inbox.service import NotifyFn
from backend.app.domains.schedule.models import utcnow

logger = logging.getLogger(__name__)

FetchHtmlFn = Callable[[str], Awaitable[str]]
FetchPdfBytesFn = Callable[[str], Awaitable[bytes]]
ExtractPdfTextFn = Callable[[bytes], str]

_EXAM_ROUTINE_KEYWORDS = (
    "exam",
    "routine",
    "seat",
    "seat plan",
    "midterm",
    "final",
    "retake",
    "schedule",
)

_GENERIC_LINK_LABELS = {"read more", "view", "details", "download", "click here", "more"}

_DATE_PATTERNS = (
    "%Y-%m-%d",
    "%d-%m-%Y",
    "%d/%m/%Y",
    "%d %b %Y",
    "%d %B %Y",
    "%b %d, %Y",
    "%B %d, %Y",
)


@dataclass(slots=True)
class DiuNoticeItem:
    """Parsed notice item from the DIU SWE notice board."""

    external_id: str
    title: str
    category: str
    url: str
    published_date: str | None = None
    received_at: datetime | None = None
    attachment_urls: list[str] = field(default_factory=list)
    summary: str = ""


async def default_fetch_html(url: str) -> str:
    """Fetch HTML content asynchronously via httpx."""
    async with httpx.AsyncClient(timeout=20.0, follow_redirects=True) as client:
        response = await client.get(url)
        response.raise_for_status()
        return response.text


async def default_fetch_pdf_bytes(url: str) -> bytes:
    """Download PDF attachment bytes asynchronously via httpx."""
    async with httpx.AsyncClient(timeout=30.0, follow_redirects=True) as client:
        response = await client.get(url)
        response.raise_for_status()
        return response.content


def extract_pdf_text(pdf_bytes: bytes) -> str:
    """Extract plain text across all pages of a PDF document using pypdf."""
    reader = PdfReader(io.BytesIO(pdf_bytes))
    pages: list[str] = []
    for page in reader.pages:
        text = page.extract_text() or ""
        if text.strip():
            pages.append(text)
    return "\n".join(pages)


def filter_pdf_text_for_batch_section(text: str, batch: str, section: str) -> str:
    """Extract lines matching the configured DIU batch and section, ignoring other sections."""
    clean_batch = batch.strip()
    clean_section = section.strip()
    if not clean_batch or not clean_section:
        return ""

    # Matches 43-K, 43K, 43 K, 43_K, 43/K
    batch_section_re = re.compile(
        rf"\b{re.escape(clean_batch)}\s*[-_/]?\s*{re.escape(clean_section)}\b",
        re.IGNORECASE,
    )
    # Matches "Batch 43 ... Section K"
    batch_word_section_re = re.compile(
        rf"\bBatch\s*[:-]?\s*{re.escape(clean_batch)}\b.*\bSec(?:tion)?\s*[:-]?\s*{re.escape(clean_section)}\b",
        re.IGNORECASE,
    )
    # Matches "Batch 43" without mentioning a different section
    batch_only_re = re.compile(
        rf"\bBatch\s*[:-]?\s*{re.escape(clean_batch)}\b",
        re.IGNORECASE,
    )
    other_batch_section_re = re.compile(
        rf"\b{re.escape(clean_batch)}\s*[-_/]?\s*([A-Za-z])\b",
        re.IGNORECASE,
    )
    other_section_word_re = re.compile(
        r"\bSec(?:tion)?\s*[:-]?\s*([A-Za-z])\b",
        re.IGNORECASE,
    )

    matched_lines: list[str] = []
    for raw_line in text.splitlines():
        line = " ".join(raw_line.split())
        if not line:
            continue

        if batch_section_re.search(line) or batch_word_section_re.search(line):
            matched_lines.append(line)
            continue

        if batch_only_re.search(line):
            other_bs = other_batch_section_re.findall(line)
            other_sw = other_section_word_re.findall(line)
            conflicting = any(
                sec.upper() != clean_section.upper() for sec in (*other_bs, *other_sw)
            )
            if not conflicting:
                matched_lines.append(line)

    return "\n".join(matched_lines)


def _parse_notice_date(raw_date: str | None) -> datetime | None:
    """Attempt to parse a notice date string into an aware UTC datetime."""
    if not raw_date:
        return None
    cleaned = " ".join(raw_date.replace("Published:", "").split()).strip(" |-,")
    settings = get_settings()
    for fmt in _DATE_PATTERNS:
        try:
            dt = datetime.strptime(cleaned, fmt)
            return dt.replace(tzinfo=settings.tz)
        except ValueError:
            continue
    return None


def _infer_category(text: str) -> str:
    """Infer academic notice category from notice text or badge."""
    lowered = text.lower()
    if any(kw in lowered for kw in ("exam", "midterm", "final", "seat plan", "retake")):
        return "Examination"
    if any(kw in lowered for kw in ("class", "routine", "schedule", "makeup")):
        return "Class Schedule"
    return "Academic"


def _make_external_id(url: str, title: str, published_date: str | None) -> str:
    """Create a deterministic external_id <= 255 chars for deduplication."""
    raw = url.strip() or f"{title.strip()}|{published_date or ''}"
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]
    return f"diu-notice-{digest}"


def _extract_date_from_text(text: str) -> str | None:
    """Find a common date string inside a notice container's text."""
    patterns = (
        r"\b\d{4}-\d{2}-\d{2}\b",
        r"\b\d{1,2}[-/]\d{1,2}[-/]\d{4}\b",
        r"\b\d{1,2}\s+[A-Za-z]{3,9}\s+\d{4}\b",
        r"\b[A-Za-z]{3,9}\s+\d{1,2},\s+\d{4}\b",
    )
    for pat in patterns:
        if match := re.search(pat, text):
            return match.group(0)
    return None


def parse_diu_notices_html(html: str, base_url: str) -> list[DiuNoticeItem]:
    """Parse DIU SWE notice board HTML into normalized DiuNoticeItem records."""
    soup = BeautifulSoup(html, "html.parser")

    containers = soup.select(
        "article, .notice-item, .notice-card, .single-notice, "
        ".card, table tbody tr, ul.notice-list li"
    )
    if not containers:
        containers = soup.select("li")

    items: list[DiuNoticeItem] = []
    seen_ids: set[str] = set()

    for container in containers:
        links = container.find_all("a", href=True)
        if not links:
            continue

        attachment_urls: list[str] = []
        primary_url = ""
        title = ""

        for link in links:
            href = str(link["href"]).strip()
            if not href or href.startswith("#") or href.lower().startswith("javascript:"):
                continue
            abs_url = urljoin(base_url, href)
            link_text = " ".join(link.get_text(" ", strip=True).split())

            if ".pdf" in href.lower():
                if abs_url not in attachment_urls:
                    attachment_urls.append(abs_url)
            if not primary_url:
                primary_url = abs_url
            if link_text and link_text.lower() not in _GENERIC_LINK_LABELS and not title:
                title = link_text

        if not title:
            heading = container.find(["h1", "h2", "h3", "h4", "h5", "strong"])
            if heading:
                title = " ".join(heading.get_text(" ", strip=True).split())
            else:
                first_td = container.find("td")
                if first_td:
                    title = " ".join(first_td.get_text(" ", strip=True).split())

        if not title or not primary_url:
            continue

        container_text = " ".join(container.get_text(" ", strip=True).split())

        date_el = container.select_one("time, .date, .notice-date, .published-date")
        published_date = (
            " ".join(date_el.get_text(" ", strip=True).split())
            if date_el is not None
            else _extract_date_from_text(container_text)
        )

        cat_el = container.select_one(".category, .badge, .notice-category, .tag")
        raw_cat = (
            " ".join(cat_el.get_text(" ", strip=True).split())
            if cat_el is not None
            else ""
        )
        category = raw_cat or _infer_category(f"{title} {container_text}")

        ext_id = _make_external_id(primary_url, title, published_date)
        if ext_id in seen_ids:
            continue
        seen_ids.add(ext_id)

        items.append(
            DiuNoticeItem(
                external_id=ext_id,
                title=title[:400],
                category=category[:80],
                url=primary_url,
                published_date=published_date,
                received_at=_parse_notice_date(published_date),
                attachment_urls=attachment_urls,
                summary=container_text[:1000],
            )
        )

    return items


def _is_exam_or_routine_notice(item: DiuNoticeItem) -> bool:
    """Return True if a notice appears to be an exam routine/seat plan with PDF attachments."""
    if not item.attachment_urls:
        return False
    combined = f"{item.title} {item.category} {item.summary}".lower()
    return any(kw in combined for kw in _EXAM_ROUTINE_KEYWORDS)


async def sync_diu_notices(
    session: Session,
    *,
    fetch_html_fn: FetchHtmlFn | None = None,
    fetch_pdf_bytes_fn: FetchPdfBytesFn | None = None,
    extract_pdf_text_fn: ExtractPdfTextFn | None = None,
    notify_fn: NotifyFn | None = None,
) -> int:
    """Fetch DIU SWE notices, filter attached exam PDFs for batch/section, and ingest."""
    settings = get_settings()
    if not settings.DIU_NOTICE_URL:
        return 0
    account = inbox_service.get_or_create_account(
        session,
        platform=Platform.DIU_NOTICE,
        account_label="DIU SWE Notice Board",
        external_account_id=settings.DIU_NOTICE_URL,
    )
    if account.status == AccountStatus.PAUSED.value:
        return 0
    assert account.id is not None

    html_fetcher = fetch_html_fn or default_fetch_html
    pdf_fetcher = fetch_pdf_bytes_fn or default_fetch_pdf_bytes
    pdf_extractor = extract_pdf_text_fn or extract_pdf_text

    try:
        html = await html_fetcher(settings.DIU_NOTICE_URL)
    except Exception as exc:
        logger.warning("DIU notice board fetch failed (%s): %s", settings.DIU_NOTICE_URL, exc)
        return 0

    notices = parse_diu_notices_html(html, settings.DIU_NOTICE_URL)
    if not notices:
        account.last_synced_at = utcnow()
        session.add(account)
        session.commit()
        return 0

    existing_ids = set(
        session.exec(
            select(UnifiedEvent.external_id).where(UnifiedEvent.account_id == account.id)
        ).all()
    )

    ingested_count = 0
    batch_tag = f"{settings.DIU_BATCH}-{settings.DIU_SECTION}"

    for item in notices:
        if item.external_id in existing_ids:
            continue

        body_parts: list[str] = [f"[{item.category}] {item.title}"]
        if item.published_date:
            body_parts.append(f"Date: {item.published_date}")
        body_parts.append(f"URL: {item.url}")

        if _is_exam_or_routine_notice(item):
            filtered_chunks: list[str] = []
            for pdf_url in item.attachment_urls:
                try:
                    pdf_bytes = await pdf_fetcher(pdf_url)
                    pdf_text = pdf_extractor(pdf_bytes)
                    filtered = filter_pdf_text_for_batch_section(
                        pdf_text,
                        settings.DIU_BATCH,
                        settings.DIU_SECTION,
                    )
                    if filtered:
                        filtered_chunks.append(filtered)
                except Exception as exc:
                    logger.warning("Failed parsing DIU notice PDF %s: %s", pdf_url, exc)

            if filtered_chunks:
                body_parts.append(
                    f"Filtered for {batch_tag}:\n" + "\n".join(filtered_chunks)
                )
            elif item.attachment_urls:
                body_parts.append(
                    f"Attachments: {', '.join(item.attachment_urls)} (no {batch_tag} rows matched)"
                )
        elif item.attachment_urls:
            body_parts.append(f"Attachments: {', '.join(item.attachment_urls)}")

        body_preview = "\n".join(body_parts)[:2000]
        payload = UnifiedEventIngest(
            account_id=account.id,
            external_id=item.external_id,
            source_type=SourceType.CHANNEL_POST,
            sender_name="DIU SWE Notice Board",
            sender_handle="swe-notice@diu.edu.bd",
            subject_or_chat=f"[{item.category}] {item.title}"[:500],
            body_preview=body_preview,
            received_at=item.received_at,
        )
        await inbox_service.ingest_event(session, payload, notify_fn=notify_fn)
        existing_ids.add(item.external_id)
        ingested_count += 1

    account.last_synced_at = utcnow()
    session.add(account)
    session.commit()
    return ingested_count
