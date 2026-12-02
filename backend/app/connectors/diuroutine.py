from __future__ import annotations

import json
import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import httpx
from bs4 import BeautifulSoup
from sqlmodel import Session, select

from backend.app.connectors.telegram_bot import telegram_bot
from backend.app.core.config import get_settings
from backend.app.core.network import MAX_HTML_BYTES, safe_fetch_bytes
from backend.app.domains.inbox.service import NotifyFn
from backend.app.domains.schedule.models import RoutineTemplate

logger = logging.getLogger(__name__)

FetchRoutineFn = Callable[[str, str], Awaitable[Any]]

_DAY_NAME_MAP: dict[str, int] = {
    "mon": 0,
    "monday": 0,
    "tue": 1,
    "tues": 1,
    "tuesday": 1,
    "wed": 2,
    "wednesday": 2,
    "thu": 3,
    "thur": 3,
    "thurs": 3,
    "thursday": 3,
    "fri": 4,
    "friday": 4,
    "sat": 5,
    "saturday": 5,
    "sun": 6,
    "sunday": 6,
}

_TIME_RANGE_RE = re.compile(
    r"(\d{1,2}:\d{2}\s*(?:AM|PM)?)\s*[-–to]+\s*(\d{1,2}:\d{2}\s*(?:AM|PM)?)",
    re.IGNORECASE,
)


@dataclass(slots=True)
class DiuRoutineSlot:
    """Normalized weekly class slot parsed from diuroutine."""

    day_of_week: int
    course_code: str
    title: str
    start_time: str
    end_time: str
    location: str | None = None

    @property
    def course_tag(self) -> str:
        """Canonical RoutineTemplate.course_or_tag value marking DIU-synced rows."""
        code = self.course_code.strip() or self.title.strip()
        return f"DIU:{code}"[:100]


@dataclass(slots=True)
class DiuRoutineSyncResult:
    """Summary of a DIU routine diff & sync run."""

    added: int = 0
    updated: int = 0
    deactivated: int = 0
    unchanged: int = 0
    notified: bool = False
    skipped_empty_fetch: bool = False


def _parse_day_of_week(raw_day: Any) -> int | None:
    """Convert weekday name or integer (0=Monday..6=Sunday) to int 0..6."""
    if isinstance(raw_day, int) and 0 <= raw_day <= 6:
        return raw_day
    if raw_day is None:
        return None
    text = str(raw_day).strip().lower()
    if text.isdigit():
        val = int(text)
        return val if 0 <= val <= 6 else None
    return _DAY_NAME_MAP.get(text)


def _to_24h_hhmm(raw_time: str) -> str | None:
    """Convert '08:30 AM', '1:30 PM', or '13:30' into 'HH:MM' 24-hour format."""
    cleaned = " ".join(raw_time.strip().upper().split())
    match = re.match(r"^(\d{1,2}):(\d{2})(?:\s*(AM|PM))?$", cleaned)
    if not match:
        return None
    hour = int(match.group(1))
    minute = int(match.group(2))
    meridiem = match.group(3)

    if meridiem == "AM":
        if hour == 12:
            hour = 0
    elif meridiem == "PM":
        if hour != 12:
            hour += 12

    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    return f"{hour:02d}:{minute:02d}"


def _parse_slot_dict(
    entry: dict[str, Any], default_day: int | None = None
) -> DiuRoutineSlot | None:
    """Parse a single JSON slot dictionary into a DiuRoutineSlot."""
    day = _parse_day_of_week(
        entry.get("day_of_week") or entry.get("day") or entry.get("weekday")
    )
    if day is None:
        day = default_day
    if day is None:
        return None

    start_raw = entry.get("start_time") or entry.get("start")
    end_raw = entry.get("end_time") or entry.get("end")
    if (not start_raw or not end_raw) and entry.get("time"):
        if match := _TIME_RANGE_RE.search(str(entry["time"])):
            start_raw, end_raw = match.group(1), match.group(2)

    if not start_raw or not end_raw:
        return None

    start_hhmm = _to_24h_hhmm(str(start_raw))
    end_hhmm = _to_24h_hhmm(str(end_raw))
    if not start_hhmm or not end_hhmm or end_hhmm <= start_hhmm:
        return None

    course_code = str(
        entry.get("course_code") or entry.get("course") or entry.get("code") or ""
    ).strip()
    title = str(
        entry.get("title") or entry.get("course_title") or entry.get("subject") or course_code
    ).strip()
    if not title:
        return None
    if not course_code:
        course_code = title

    raw_loc = entry.get("room") or entry.get("location")
    location = str(raw_loc).strip()[:200] if raw_loc is not None and str(raw_loc).strip() else None

    return DiuRoutineSlot(
        day_of_week=day,
        course_code=course_code,
        title=title[:200],
        start_time=start_hhmm,
        end_time=end_hhmm,
        location=location,
    )


def _parse_html_routine(html: str) -> list[DiuRoutineSlot]:
    """Parse HTML routine tables or cards from diuroutine.com into DiuRoutineSlot rows."""
    soup = BeautifulSoup(html, "html.parser")
    slots: list[DiuRoutineSlot] = []

    for row in soup.select("table tr, .routine-slot, .class-card"):
        row_text = " ".join(row.get_text(" | ", strip=True).split())
        if not row_text:
            continue

        day: int | None = None
        for token, idx in _DAY_NAME_MAP.items():
            if re.search(rf"\b{re.escape(token)}\b", row_text, re.IGNORECASE):
                day = idx
                break
        if day is None:
            continue

        time_match = _TIME_RANGE_RE.search(row_text)
        if not time_match:
            continue
        start_hhmm = _to_24h_hhmm(time_match.group(1))
        end_hhmm = _to_24h_hhmm(time_match.group(2))
        if not start_hhmm or not end_hhmm or end_hhmm <= start_hhmm:
            continue

        cells = [
            " ".join(td.get_text(" ", strip=True).split())
            for td in row.find_all(["td", "span", "div"])
            if td.get_text(strip=True)
        ]
        course_code = ""
        title = ""
        location: str | None = None

        code_match = re.search(r"\b([A-Z]{2,4}[- ]?\d{3}[A-Z]?)\b", row_text)
        if code_match:
            course_code = code_match.group(1).replace(" ", "")

        room_match = re.search(
            r"\b(?:Room\s*[:#-]?\s*)?((?:AB|KT|DT)\d*[- ]?\d+[A-Z]?|\d{3,4}[A-Z]?)\b",
            row_text,
            re.IGNORECASE,
        )
        if room_match:
            location = room_match.group(1).strip()

        for cell in cells:
            if (
                not title
                and not _TIME_RANGE_RE.search(cell)
                and cell.lower() not in _DAY_NAME_MAP
                and cell != location
            ):
                title = cell

        title = title or course_code or "DIU Class"
        course_code = course_code or title
        slots.append(
            DiuRoutineSlot(
                day_of_week=day,
                course_code=course_code,
                title=title[:200],
                start_time=start_hhmm,
                end_time=end_hhmm,
                location=location[:200] if location else None,
            )
        )

    return slots


def parse_diu_routine_payload(payload: Any) -> list[DiuRoutineSlot]:
    """Normalize a JSON object/list or HTML string from diuroutine into DiuRoutineSlot list."""
    if payload is None:
        return []

    if isinstance(payload, str):
        stripped = payload.strip()
        if not stripped:
            return []
        return _parse_html_routine(stripped)

    slots: list[DiuRoutineSlot] = []
    if isinstance(payload, list):
        for item in payload:
            if isinstance(item, dict):
                if parsed := _parse_slot_dict(item):
                    slots.append(parsed)
        return slots

    if isinstance(payload, dict):
        for list_key in ("slots", "routine", "classes", "data"):
            nested = payload.get(list_key)
            if isinstance(nested, list):
                return parse_diu_routine_payload(nested)

        for key, value in payload.items():
            default_day = _parse_day_of_week(key)
            if default_day is not None and isinstance(value, list):
                for item in value:
                    if isinstance(item, dict):
                        if parsed := _parse_slot_dict(item, default_day=default_day):
                            slots.append(parsed)
        return slots

    return []


async def default_fetch_routine(
    base_url: str,
    section_key: str,
    *,
    resolve_dns: bool = True,
    transport: httpx.AsyncBaseTransport | None = None,
) -> Any:
    """Query diuroutine.com safely with URL, redirect, timeout, and byte-size guards."""
    settings = get_settings()
    body, content_type, _final_url = await safe_fetch_bytes(
        base_url,
        max_bytes=MAX_HTML_BYTES,
        max_redirects=settings.OUTBOUND_MAX_REDIRECTS,
        timeout_seconds=20.0,
        resolve_dns=resolve_dns,
        params={"section": section_key},
        transport=transport,
    )
    text = body.decode("utf-8", errors="replace")
    if "application/json" in content_type.lower():
        return json.loads(text)
    return text


async def sync_diu_routine(
    session: Session,
    *,
    fetch_routine_fn: FetchRoutineFn | None = None,
    notify_fn: NotifyFn | None = None,
) -> DiuRoutineSyncResult:
    """Fetch weekly DIU class routine, diff against RoutineTemplate, and alert on changes."""
    settings = get_settings()
    section_key = f"{settings.DIU_BATCH}{settings.DIU_SECTION}".strip().lower()
    fetcher = fetch_routine_fn or default_fetch_routine
    notifier = notify_fn or telegram_bot.send_message

    try:
        raw_payload = await fetcher(settings.DIU_ROUTINE_URL, section_key)
    except Exception as exc:
        logger.warning("DIU routine fetch failed (%s): %s", settings.DIU_ROUTINE_URL, exc)
        return DiuRoutineSyncResult(skipped_empty_fetch=True)

    incoming_slots = parse_diu_routine_payload(raw_payload)
    # Empty-fetch guard: never deactivate existing templates when 0 slots are returned
    if not incoming_slots:
        logger.warning(
            "DIU routine returned 0 slots for '%s'; skipping sync to preserve existing templates.",
            section_key,
        )
        return DiuRoutineSyncResult(skipped_empty_fetch=True)

    existing_stmt = select(RoutineTemplate).where(
        RoutineTemplate.is_active == True,  # noqa: E712
        RoutineTemplate.course_or_tag.is_not(None),  # type: ignore[union-attr]
        RoutineTemplate.course_or_tag.startswith("DIU:"),  # type: ignore[union-attr]
    )
    existing_templates = list(session.exec(existing_stmt).all())
    existing_by_key: dict[tuple[int, str, str], RoutineTemplate] = {
        (t.day_of_week, t.start_time, t.course_or_tag or ""): t
        for t in existing_templates
    }

    incoming_by_key: dict[tuple[int, str, str], DiuRoutineSlot] = {}
    for slot in incoming_slots:
        key = (slot.day_of_week, slot.start_time, slot.course_tag)
        incoming_by_key[key] = slot

    result = DiuRoutineSyncResult()
    change_lines: list[str] = []

    for key, slot in incoming_by_key.items():
        existing = existing_by_key.get(key)
        if existing is None:
            session.add(
                RoutineTemplate(
                    title=slot.title,
                    course_or_tag=slot.course_tag,
                    day_of_week=slot.day_of_week,
                    start_time=slot.start_time,
                    end_time=slot.end_time,
                    location=slot.location,
                    category="academic",
                    flexible=False,
                    priority=4,
                    is_active=True,
                )
            )
            result.added += 1
            room_label = f" ({slot.location})" if slot.location else ""
            change_lines.append(
                f"+ Added {slot.title} [{slot.start_time}-{slot.end_time}]{room_label}"
            )
            continue

        diffs: list[str] = []
        if existing.title != slot.title:
            diffs.append(f"title {existing.title!r} -> {slot.title!r}")
            existing.title = slot.title
        if existing.end_time != slot.end_time:
            diffs.append(f"end {existing.end_time} -> {slot.end_time}")
            existing.end_time = slot.end_time
        if existing.location != slot.location:
            diffs.append(f"room {existing.location or '-'} -> {slot.location or '-'}")
            existing.location = slot.location
        if existing.flexible:
            existing.flexible = False

        if diffs:
            session.add(existing)
            result.updated += 1
            change_lines.append(f"~ Updated {slot.title}: {', '.join(diffs)}")
        else:
            result.unchanged += 1

    for key, existing in existing_by_key.items():
        if key not in incoming_by_key:
            existing.is_active = False
            session.add(existing)
            result.deactivated += 1
            change_lines.append(
                f"- Deactivated {existing.title} [{existing.start_time}-{existing.end_time}]"
            )

    if result.added or result.updated or result.deactivated:
        session.commit()
        summary_msg = (
            f"[DIU Routine Sync | {settings.DIU_BATCH}-{settings.DIU_SECTION}] "
            f"+{result.added} added, ~{result.updated} updated, -{result.deactivated} removed:\n"
            + "\n".join(change_lines[:10])
        )
        try:
            await notifier(summary_msg)
            result.notified = True
        except Exception as exc:
            logger.warning("Failed sending DIU routine Telegram alert: %s", exc)

    return result
