import logging
from pathlib import Path

from sqlmodel import Session

from backend.app.core.config import REPO_ROOT, get_settings
from backend.app.domains.inbox import service as inbox_service
from backend.app.domains.inbox.models import AccountStatus, Platform, SourceType
from backend.app.domains.inbox.schemas import UnifiedEventIngest
from backend.app.domains.schedule.models import utcnow

logger = logging.getLogger(__name__)


def _parse_watched_chats(raw_chats: str | None) -> list[int | str]:
    """Parse comma-separated chat IDs or usernames from TELEGRAM_WATCHED_CHATS."""
    if not raw_chats:
        return []
    chats: list[int | str] = []
    for item in raw_chats.split(","):
        cleaned = item.strip()
        if not cleaned:
            continue
        try:
            chats.append(int(cleaned))
        except ValueError:
            chats.append(cleaned)
    return chats


async def sync_telegram_watched_chats(session: Session, limit_per_chat: int = 20) -> int:
    """Read-only Telethon sync for TELEGRAM_WATCHED_CHATS; no-ops if unconfigured."""
    settings = get_settings()
    if settings.TELEGRAM_API_ID is None or not settings.TELEGRAM_API_HASH:
        logger.debug("Telegram user API credentials not configured; skipping.")
        return 0

    watched_chats = _parse_watched_chats(settings.TELEGRAM_WATCHED_CHATS)
    if not watched_chats:
        logger.debug("No TELEGRAM_WATCHED_CHATS configured; skipping.")
        return 0

    from telethon import TelegramClient
    from telethon.tl.types import Channel, Chat

    session_path = settings.TELEGRAM_SESSION_PATH or str(
        (REPO_ROOT / "telegram_user.session").resolve()
    )
    if not Path(session_path).exists() and not Path(f"{session_path}.session").exists():
        logger.info("Telethon session file not found at %s; skipping sync.", session_path)
        return 0

    account = inbox_service.get_or_create_account(
        session,
        platform=Platform.TELEGRAM,
        account_label="Telegram User",
        external_account_id="telegram_user",
    )
    if account.status == AccountStatus.PAUSED.value:
        return 0

    client = TelegramClient(
        session_path,
        settings.TELEGRAM_API_ID,
        settings.TELEGRAM_API_HASH,
    )
    ingested_count = 0
    try:
        await client.connect()
        if not await client.is_user_authorized():
            logger.warning("Telethon session is not authorized; marking needs_reauth.")
            account.status = AccountStatus.NEEDS_REAUTH.value
            session.add(account)
            session.commit()
            return 0

        account.status = AccountStatus.ACTIVE.value
        assert account.id is not None

        for chat_ref in watched_chats:
            entity = await client.get_entity(chat_ref)
            chat_title = getattr(entity, "title", None) or getattr(
                entity, "username", str(chat_ref)
            )
            if isinstance(entity, Channel) and getattr(entity, "broadcast", False):
                source_type = SourceType.CHANNEL_POST
            elif isinstance(entity, (Channel, Chat)):
                source_type = SourceType.CHAT_GROUP
            else:
                source_type = SourceType.CHAT_DM

            async for message in client.iter_messages(entity, limit=limit_per_chat):
                text = message.message or ""
                if not text.strip():
                    continue
                sender = await message.get_sender()
                sender_name = (
                    getattr(sender, "first_name", None)
                    or getattr(sender, "title", None)
                    or chat_title
                )
                sender_handle = getattr(sender, "username", None)
                payload = UnifiedEventIngest(
                    account_id=account.id,
                    external_id=f"{getattr(entity, 'id', chat_ref)}:{message.id}",
                    source_type=source_type,
                    sender_name=str(sender_name)[:200],
                    sender_handle=f"@{sender_handle}" if sender_handle else None,
                    subject_or_chat=str(chat_title)[:500],
                    body_preview=text[:2000],
                    received_at=message.date,
                )
                _, created = await inbox_service.ingest_event_with_status(session, payload)
                if created:
                    ingested_count += 1

        account.last_synced_at = utcnow()
        session.add(account)
        session.commit()
    finally:
        await client.disconnect()

    return ingested_count
