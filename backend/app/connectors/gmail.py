import asyncio
import logging
from email.utils import parseaddr, parsedate_to_datetime
from pathlib import Path

from sqlmodel import Session

from backend.app.core.config import get_settings
from backend.app.domains.inbox import service as inbox_service
from backend.app.domains.inbox.models import AccountStatus, Platform, SourceType
from backend.app.domains.inbox.schemas import UnifiedEventIngest
from backend.app.domains.schedule.models import utcnow

logger = logging.getLogger(__name__)

GMAIL_SCOPES = ["https://www.googleapis.com/auth/gmail.readonly"]


def _fetch_gmail_messages_sync(token_path: str, max_results: int = 20) -> tuple[str, list[dict]]:
    """Synchronously fetch recent Gmail message metadata/snippets using google-api-python-client."""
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

    list_resp = (
        service.users()
        .messages()
        .list(userId="me", maxResults=max_results, labelIds=["INBOX"])
        .execute()
    )
    raw_messages: list[dict] = []
    for item in list_resp.get("messages", []):
        msg_id = item.get("id")
        if not msg_id:
            continue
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

    return email_address, raw_messages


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

    try:
        email_address, raw_messages = await asyncio.to_thread(
            _fetch_gmail_messages_sync, token_path, max_results
        )
    except Exception as exc:
        logger.warning("Gmail sync failed for %s: %s", platform, exc)
        account.status = AccountStatus.NEEDS_REAUTH.value
        session.add(account)
        session.commit()
        return 0

    account.external_account_id = email_address
    account.status = AccountStatus.ACTIVE.value
    assert account.id is not None

    ingested_count = 0
    for msg in raw_messages:
        payload = _normalize_gmail_message(account.id, msg)
        await inbox_service.ingest_event(session, payload)
        ingested_count += 1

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
