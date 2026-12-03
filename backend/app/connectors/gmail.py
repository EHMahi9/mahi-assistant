import asyncio
import json
import logging
from collections.abc import Callable
from email.utils import parseaddr, parsedate_to_datetime
from pathlib import Path
from typing import Any

from sqlmodel import Session, select

from backend.app.core.config import get_settings
from backend.app.domains.inbox import service as inbox_service
from backend.app.domains.inbox.models import AccountStatus, Platform, SourceType, UnifiedEvent
from backend.app.domains.inbox.schemas import UnifiedEventIngest
from backend.app.domains.schedule.models import utcnow

logger = logging.getLogger(__name__)

GMAIL_SCOPES = ["https://www.googleapis.com/auth/gmail.readonly"]

FetchGmailFn = Callable[
    [str, int, str | None, set[str]],
    tuple[str, list[dict[str, Any]], str | None],
]


def _parse_gmail_cursor(raw_cursor: str | None) -> tuple[str | None, str | None]:
    """Parse persisted Gmail cursor JSON into (history_id, email_address)."""
    if not raw_cursor or not raw_cursor.strip():
        return None, None
    stripped = raw_cursor.strip()
    try:
        parsed = json.loads(stripped)
        if isinstance(parsed, dict):
            hist = parsed.get("history_id")
            email = parsed.get("email_address")
            return (str(hist) if hist else None), (str(email) if email else None)
    except json.JSONDecodeError:
        pass
    return stripped, None


def _format_gmail_cursor(history_id: str | None, email_address: str | None) -> str | None:
    """Serialize Gmail cursor checkpoint into a compact JSON string."""
    payload: dict[str, str] = {}
    if history_id:
        payload["history_id"] = str(history_id)
    if email_address:
        payload["email_address"] = str(email_address)
    if not payload:
        return None
    return json.dumps(payload)[:500]


def _is_expired_history_error(exc: Exception) -> bool:
    """Return True if a Google API exception indicates an expired/invalid startHistoryId (404)."""
    resp = getattr(exc, "resp", None)
    status = getattr(resp, "status", None)
    if status == 404:
        return True
    status_code = getattr(exc, "status_code", None)
    if status_code == 404:
        return True
    text = str(exc).lower()
    return "404" in text and "history" in text


def _list_recent_inbox_ids(
    service: Any,
    max_results: int,
    *,
    known_ids: set[str] | None = None,
    max_pages: int = 20,
) -> tuple[list[str], bool]:
    """Paginate INBOX message IDs skipping known_ids; return (unseen_ids, has_more)."""
    effective_limit = max(1, max_results)
    known = known_ids or set()
    unseen_ids: list[str] = []
    seen_in_batch: set[str] = set()
    page_token: str | None = None
    has_more = False

    for _ in range(max(1, max_pages)):
        kwargs: dict[str, Any] = {
            "userId": "me",
            "maxResults": effective_limit,
            "labelIds": ["INBOX"],
        }
        if page_token:
            kwargs["pageToken"] = page_token
        list_resp = service.users().messages().list(**kwargs).execute()
        page_token = list_resp.get("nextPageToken")

        for item in list_resp.get("messages", []):
            raw_id = item.get("id")
            if not raw_id:
                continue
            mid = str(raw_id)
            if mid in known or mid in seen_in_batch:
                continue
            seen_in_batch.add(mid)
            if len(unseen_ids) < effective_limit:
                unseen_ids.append(mid)
            else:
                has_more = True
                break

        if has_more:
            break
        if not page_token:
            break
        if len(unseen_ids) >= effective_limit:
            has_more = True
            break
    else:
        if page_token:
            has_more = True

    return unseen_ids, has_more


def _list_history_inbox_ids(
    service: Any,
    start_history_id: str,
    max_results: int,
    *,
    known_ids: set[str] | None = None,
    max_pages: int = 20,
) -> tuple[list[str], str | None, bool]:
    """Paginate INBOX history additions skipping known_ids."""
    effective_limit = max(1, max_results)
    known = known_ids or set()
    unseen_ids: list[str] = []
    seen_in_batch: set[str] = set()
    page_token: str | None = None
    latest_history_id: str | None = None
    has_more = False

    for _ in range(max(1, max_pages)):
        kwargs: dict[str, Any] = {
            "userId": "me",
            "startHistoryId": start_history_id,
            "labelId": "INBOX",
            "historyTypes": ["messageAdded"],
        }
        if page_token:
            kwargs["pageToken"] = page_token
        hist_resp = service.users().history().list(**kwargs).execute()
        if hist_resp.get("historyId"):
            latest_history_id = str(hist_resp["historyId"])
        page_token = hist_resp.get("nextPageToken")

        for record in hist_resp.get("history", []):
            for added in record.get("messagesAdded", []):
                msg_obj = added.get("message", {})
                raw_id = msg_obj.get("id")
                if not raw_id:
                    continue
                mid = str(raw_id)
                if mid in known or mid in seen_in_batch:
                    continue
                seen_in_batch.add(mid)
                if len(unseen_ids) < effective_limit:
                    unseen_ids.append(mid)
                else:
                    has_more = True
                    break
            if has_more:
                break

        if has_more:
            break
        if not page_token:
            break
        if len(unseen_ids) >= effective_limit:
            has_more = True
            break
    else:
        if page_token:
            has_more = True

    return unseen_ids, latest_history_id, has_more


def _fetch_gmail_messages_sync(
    token_path: str,
    max_results: int = 20,
    cursor: str | None = None,
    seen_ids: set[str] | None = None,
) -> tuple[str, list[dict[str, Any]], str | None]:
    """Synchronously fetch unseen Gmail messages using persisted historyId cursor when available."""
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build

    creds = Credentials.from_authorized_user_file(token_path, GMAIL_SCOPES)
    if creds.expired and creds.refresh_token:
        creds.refresh(Request())
        Path(token_path).write_text(creds.to_json(), encoding="utf-8")

    service = build("gmail", "v1", credentials=creds, cache_discovery=False)
    profile = service.users().getProfile(userId="me").execute()
    email_address: str = profile.get("emailAddress", "unknown@gmail.com")
    profile_history_id: str | None = (
        str(profile["historyId"]) if profile.get("historyId") is not None else None
    )

    known = seen_ids or set()
    start_history_id, _ = _parse_gmail_cursor(cursor)
    unseen_ids: list[str]
    next_history_id: str | None

    if start_history_id:
        try:
            unseen_ids, hist_id, has_more = _list_history_inbox_ids(
                service,
                start_history_id,
                max_results,
                known_ids=known,
            )
            if has_more:
                # Never advance historyId past unconsumed pages or truncated messages.
                next_history_id = start_history_id
            else:
                next_history_id = hist_id or profile_history_id
        except Exception as exc:
            if not _is_expired_history_error(exc):
                raise
            logger.info(
                "Gmail historyId %s expired for %s; falling back to INBOX list.",
                start_history_id,
                email_address,
            )
            unseen_ids, has_more = _list_recent_inbox_ids(
                service,
                max_results,
                known_ids=known,
            )
            # Clear expired historyId while backlog pages remain so next sync drains them.
            next_history_id = None if has_more else profile_history_id
    else:
        unseen_ids, has_more = _list_recent_inbox_ids(
            service,
            max_results,
            known_ids=known,
        )
        next_history_id = None if has_more else profile_history_id

    raw_messages: list[dict[str, Any]] = []
    for msg_id in unseen_ids:
        msg = (
            service.users()
            .messages()
            .get(
                userId="me",
                id=msg_id,
                format="metadata",
                metadataHeaders=["From", "Subject", "Date"],
            )
            .execute()
        )
        raw_messages.append(msg)

    next_cursor = _format_gmail_cursor(next_history_id, email_address)
    return email_address, raw_messages, next_cursor


def _normalize_gmail_message(account_id: int, msg: dict) -> UnifiedEventIngest:
    """Convert a Gmail API message resource into UnifiedEventIngest."""
    headers = {
        h["name"].lower(): h["value"]
        for h in msg.get("payload", {}).get("headers", [])
        if "name" in h and "value" in h
    }
    sender_name, sender_handle = parseaddr(headers.get("from", ""))
    if not sender_name:
        sender_name = sender_handle or "Unknown Sender"

    received_at = None
    if raw_date := headers.get("date"):
        try:
            received_at = parsedate_to_datetime(raw_date)
        except (TypeError, ValueError):
            received_at = None

    return UnifiedEventIngest(
        account_id=account_id,
        external_id=str(msg["id"]),
        source_type=SourceType.EMAIL,
        sender_name=sender_name[:200],
        sender_handle=(sender_handle or None),
        subject_or_chat=(headers.get("subject") or "(No Subject)")[:500],
        body_preview=str(msg.get("snippet", ""))[:2000],
        received_at=received_at,
    )


async def sync_gmail_account(
    session: Session,
    *,
    platform: Platform,
    account_label: str,
    token_path: str | None,
    max_results: int = 20,
    fetch_messages_fn: FetchGmailFn | None = None,
) -> int:
    """Poll a single configured Gmail account asynchronously and ingest new messages."""
    if not token_path or not Path(token_path).is_file():
        logger.debug("Gmail token path not configured or missing for %s; skipping.", platform)
        return 0

    account = inbox_service.get_or_create_account(
        session,
        platform=platform,
        account_label=account_label,
        external_account_id=platform.value,
    )
    if account.status == AccountStatus.PAUSED.value:
        return 0
    assert account.id is not None

    seen_ids = set(
        session.exec(
            select(UnifiedEvent.external_id).where(UnifiedEvent.account_id == account.id)
        ).all()
    )

    try:
        if fetch_messages_fn is not None:
            _email_address, raw_messages, next_cursor = await asyncio.to_thread(
                fetch_messages_fn,
                token_path,
                max_results,
                account.sync_cursor,
                seen_ids,
            )
        else:
            _email_address, raw_messages, next_cursor = await asyncio.to_thread(
                _fetch_gmail_messages_sync,
                token_path,
                max_results,
                account.sync_cursor,
                seen_ids,
            )
    except Exception as exc:
        logger.warning("Gmail sync failed for %s: %s", platform, exc)
        account.status = AccountStatus.NEEDS_REAUTH.value
        session.add(account)
        session.commit()
        return 0

    account.status = AccountStatus.ACTIVE.value

    ingested_count = 0
    for msg in raw_messages:
        payload = _normalize_gmail_message(account.id, msg)
        _, created = await inbox_service.ingest_event_with_status(session, payload)
        if created:
            ingested_count += 1

    if next_cursor is not None:
        account.sync_cursor = next_cursor
    account.last_synced_at = utcnow()
    session.add(account)
    session.commit()
    return ingested_count


async def sync_all_gmail_accounts(session: Session) -> int:
    """Sync both DIU and Personal Gmail accounts if their token files are configured."""
    settings = get_settings()
    if not settings.GMAIL_CREDENTIALS_PATH and not (
        settings.GMAIL_DIU_TOKEN_PATH or settings.GMAIL_PERSONAL_TOKEN_PATH
    ):
        return 0

    total = 0
    total += await sync_gmail_account(
        session,
        platform=Platform.GMAIL_DIU,
        account_label="DIU Gmail",
        token_path=settings.GMAIL_DIU_TOKEN_PATH,
    )
    total += await sync_gmail_account(
        session,
        platform=Platform.GMAIL_PERSONAL,
        account_label="Personal Gmail",
        token_path=settings.GMAIL_PERSONAL_TOKEN_PATH,
    )
    return total
