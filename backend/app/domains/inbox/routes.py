import hmac
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Query, status
from sqlmodel import Session

from backend.app.connectors.diu_notices import sync_diu_notices
from backend.app.connectors.gmail import sync_all_gmail_accounts
from backend.app.connectors.telegram_user import sync_telegram_watched_chats
from backend.app.core.config import get_settings
from backend.app.core.database import get_session
from backend.app.domains.inbox import service
from backend.app.domains.inbox.models import EventCategory, Platform, SourceType
from backend.app.domains.inbox.schemas import (
    SyncSummary,
    UnifiedEventIngest,
    UnifiedEventRead,
    WhatsAppWebhookPayload,
    WhatsAppWebhookResponse,
)

router = APIRouter(prefix="/api/inbox", tags=["inbox"])
SessionDep = Annotated[Session, Depends(get_session)]


@router.get("/feed", response_model=list[UnifiedEventRead])
def get_priority_feed(
    session: SessionDep,
    min_urgency: int | None = Query(default=None, ge=1, le=100),
    category: EventCategory | None = None,
    unread_only: bool = False,
    limit: int = Query(default=50, ge=1, le=200),
) -> list[UnifiedEventRead]:
    """Return triaged inbox events sorted by urgency_score DESC, received_at DESC."""
    events = service.list_priority_feed(
        session,
        min_urgency=min_urgency,
        category=category,
        unread_only=unread_only,
        limit=limit,
    )
    return [UnifiedEventRead.model_validate(event) for event in events]


@router.post(
    "/ingest",
    response_model=UnifiedEventRead,
    status_code=status.HTTP_201_CREATED,
)
async def ingest_event(payload: UnifiedEventIngest, session: SessionDep) -> UnifiedEventRead:
    """Ingest, deduplicate, and triage an external event (connectors/webhooks)."""
    try:
        event = await service.ingest_event(session, payload)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return UnifiedEventRead.model_validate(event)


@router.post("/events/{event_id}/read", response_model=UnifiedEventRead)
def mark_event_read(event_id: int, session: SessionDep) -> UnifiedEventRead:
    """Mark an inbox event as read."""
    try:
        event = service.mark_event_read(session, event_id)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return UnifiedEventRead.model_validate(event)


@router.post("/sync", response_model=SyncSummary)
async def sync_connectors(session: SessionDep) -> SyncSummary:
    """Manually trigger Gmail, Telegram, and DIU SWE notice ingestion."""
    gmail_count = await sync_all_gmail_accounts(session)
    telegram_count = await sync_telegram_watched_chats(session)
    diu_count = await sync_diu_notices(session)
    return SyncSummary(
        gmail_ingested=gmail_count,
        telegram_ingested=telegram_count,
        diu_notices_ingested=diu_count,
        total_ingested=gmail_count + telegram_count + diu_count,
    )


@router.post("/webhooks/whatsapp", response_model=WhatsAppWebhookResponse)
async def receive_whatsapp_webhook(
    payload: WhatsAppWebhookPayload,
    session: SessionDep,
    x_webhook_secret: Annotated[str | None, Header(alias="X-Webhook-Secret")] = None,
) -> WhatsAppWebhookResponse:
    """Ingest read-only WhatsApp messages forwarded from an external Baileys bridge."""
    settings = get_settings()
    if settings.WHATSAPP_WEBHOOK_SECRET:
        if not x_webhook_secret or not hmac.compare_digest(
            x_webhook_secret, settings.WHATSAPP_WEBHOOK_SECRET
        ):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid or missing X-Webhook-Secret",
            )

    cleaned_text = (payload.text or "").strip()
    if not cleaned_text:
        return WhatsAppWebhookResponse(ignored=True, reason="empty_or_non_text")

    ingest_payload = UnifiedEventIngest(
        platform=Platform.WHATSAPP,
        account_label="WhatsApp (Read-Only)",
        external_account_id="whatsapp-baileys",
        external_id=f"{payload.chatId}:{payload.messageId}"[:255],
        source_type=SourceType.CHAT_GROUP if payload.isGroup else SourceType.CHAT_DM,
        sender_name=(payload.fromName.strip() or "Unknown")[:200],
        sender_handle=(payload.fromNumber or payload.chatId)[:200],
        subject_or_chat=(payload.chatName or payload.chatId)[:500],
        body_preview=cleaned_text[:2000],
        received_at=payload.received_at_utc(),
    )
    event = await service.ingest_event(session, ingest_payload)
    return WhatsAppWebhookResponse(
        ignored=False,
        event=UnifiedEventRead.model_validate(event),
    )
