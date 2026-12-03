import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime

from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, col, select

from backend.app.connectors.telegram_bot import telegram_bot
from backend.app.core.config import get_settings
from backend.app.domains.inbox.models import (
    AccountStatus,
    ConnectedAccount,
    EventCategory,
    NotificationStatus,
    Platform,
    UnifiedEvent,
)
from backend.app.domains.inbox.schemas import UnifiedEventIngest
from backend.app.domains.inbox.triage import TriageClassifier, triage_event
from backend.app.domains.schedule.models import utcnow
from backend.app.domains.schedule.schemas import to_local_tz

logger = logging.getLogger(__name__)

NotifyFn = Callable[[str], Awaitable[bool | None]]


def _normalize_to_utc(dt: datetime | None) -> datetime:
    """Convert an optional aware/naive datetime to timezone-aware UTC for storage."""
    if dt is None:
        return utcnow()
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def get_or_create_account(
    session: Session,
    *,
    platform: Platform | str,
    account_label: str,
    external_account_id: str,
) -> ConnectedAccount:
    """Return an existing ConnectedAccount or create a new active one."""
    platform_val = platform.value if isinstance(platform, Platform) else platform
    stmt = select(ConnectedAccount).where(
        ConnectedAccount.platform == platform_val,
        ConnectedAccount.external_account_id == external_account_id,
    )
    account = session.exec(stmt).first()
    if account is not None:
        return account

    account = ConnectedAccount(
        platform=platform_val,
        account_label=account_label,
        external_account_id=external_account_id,
        status=AccountStatus.ACTIVE.value,
    )
    session.add(account)
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        existing = session.exec(stmt).first()
        if existing is not None:
            return existing
        raise
    session.refresh(account)
    return account


def _format_urgent_alert(event: UnifiedEvent) -> str:
    """Format an urgent inbox alert in Asia/Dhaka local time."""
    local_ts = to_local_tz(event.received_at).strftime("%Y-%m-%d %H:%M")
    subject_part = f" | {event.subject_or_chat}" if event.subject_or_chat else ""
    preview = event.body_preview[:240]
    return (
        f"[Urgent {event.urgency_score}/100 | {event.category}] "
        f"{event.sender_name}{subject_part}\n"
        f"{preview}\n"
        f"Received: {local_ts} (Asia/Dhaka)"
    )


async def _deliver_event_notification(
    session: Session,
    event: UnifiedEvent,
    *,
    notify_fn: NotifyFn | None = None,
) -> bool:
    """Attempt Telegram delivery for an urgent UnifiedEvent and persist accurate delivery state."""
    alert_text = _format_urgent_alert(event)
    sender = notify_fn if notify_fn is not None else telegram_bot.send_message
    event.notification_attempts += 1
    event.last_notification_attempt_at = utcnow()

    delivered = False
    try:
        result = await sender(alert_text)
    except Exception as exc:
        logger.warning("Inbox urgent alert delivery failed for event %s: %s", event.id, exc)
        event.notified_user = False
        event.notification_status = NotificationStatus.FAILED.value
        event.notification_error = str(exc)[:500]
    else:
        if result is False:
            event.notified_user = False
            event.notification_status = NotificationStatus.PENDING.value
            event.notification_error = "Telegram bot unconfigured or unavailable"
        else:
            event.notified_user = True
            event.notification_status = NotificationStatus.DELIVERED.value
            event.notification_error = None
            delivered = True

    session.add(event)
    session.commit()
    session.refresh(event)
    return delivered


async def ingest_event_with_status(
    session: Session,
    payload: UnifiedEventIngest,
    *,
    classifier: TriageClassifier | None = None,
    notify_fn: NotifyFn | None = None,
) -> tuple[UnifiedEvent, bool]:
    """Deduplicate, triage, persist, and notify; return (event, newly_created)."""
    if payload.account_id is not None:
        account = session.get(ConnectedAccount, payload.account_id)
        if account is None:
            raise LookupError(f"ConnectedAccount {payload.account_id} not found")
        account_id = payload.account_id
    else:
        assert payload.platform is not None and payload.external_account_id is not None
        account = get_or_create_account(
            session,
            platform=payload.platform,
            account_label=payload.account_label or payload.external_account_id,
            external_account_id=payload.external_account_id,
        )
        assert account.id is not None
        account_id = account.id

    existing_stmt = select(UnifiedEvent).where(
        UnifiedEvent.account_id == account_id,
        UnifiedEvent.external_id == payload.external_id,
    )
    existing = session.exec(existing_stmt).first()
    if existing is not None:
        return existing, False

    settings = get_settings()
    triage = triage_event(payload, classifier=classifier)
    requires_notification = triage.urgency_score >= settings.URGENCY_NOTIFY_THRESHOLD
    event = UnifiedEvent(
        account_id=account_id,
        external_id=payload.external_id,
        source_type=payload.source_type.value,
        sender_name=payload.sender_name,
        sender_handle=payload.sender_handle,
        subject_or_chat=payload.subject_or_chat,
        body_preview=payload.body_preview,
        received_at=_normalize_to_utc(payload.received_at),
        urgency_score=triage.urgency_score,
        category=triage.category.value,
        notified_user=False,
        notification_status=(
            NotificationStatus.PENDING.value
            if requires_notification
            else NotificationStatus.NOT_REQUIRED.value
        ),
        notification_attempts=0,
        is_read=False,
        action_required=triage.action_required,
    )
    session.add(event)
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        raced = session.exec(existing_stmt).first()
        if raced is not None:
            return raced, False
        raise
    session.refresh(event)

    if requires_notification and not event.notified_user:
        await _deliver_event_notification(session, event, notify_fn=notify_fn)

    return event, True


async def ingest_event(
    session: Session,
    payload: UnifiedEventIngest,
    *,
    classifier: TriageClassifier | None = None,
    notify_fn: NotifyFn | None = None,
) -> UnifiedEvent:
    """Deduplicate, triage, persist, and optionally notify for an incoming inbox event."""
    event, _ = await ingest_event_with_status(
        session,
        payload,
        classifier=classifier,
        notify_fn=notify_fn,
    )
    return event


async def retry_pending_notifications(
    session: Session,
    *,
    notify_fn: NotifyFn | None = None,
    max_attempts: int = 5,
    limit: int = 50,
) -> int:
    """Retry undelivered urgent inbox alerts (pending or failed) up to max_attempts."""
    settings = get_settings()
    stmt = (
        select(UnifiedEvent)
        .where(
            UnifiedEvent.notified_user.is_(False),  # type: ignore[attr-defined]
            UnifiedEvent.urgency_score >= settings.URGENCY_NOTIFY_THRESHOLD,
            col(UnifiedEvent.notification_status).in_(
                [NotificationStatus.PENDING.value, NotificationStatus.FAILED.value]
            ),
            UnifiedEvent.notification_attempts < max_attempts,
        )
        .order_by(
            col(UnifiedEvent.urgency_score).desc(),
            col(UnifiedEvent.received_at).desc(),
        )
        .limit(limit)
    )
    pending_events = list(session.exec(stmt).all())
    delivered_count = 0
    for event in pending_events:
        if await _deliver_event_notification(session, event, notify_fn=notify_fn):
            delivered_count += 1
    return delivered_count


def list_priority_feed(
    session: Session,
    *,
    min_urgency: int | None = None,
    category: EventCategory | None = None,
    unread_only: bool = False,
    limit: int = 50,
) -> list[UnifiedEvent]:
    """Return triaged events sorted by urgency_score DESC, received_at DESC."""
    stmt = select(UnifiedEvent)
    if min_urgency is not None:
        stmt = stmt.where(UnifiedEvent.urgency_score >= min_urgency)
    if category is not None:
        stmt = stmt.where(UnifiedEvent.category == category.value)
    if unread_only:
        stmt = stmt.where(UnifiedEvent.is_read.is_(False))  # type: ignore[attr-defined]

    stmt = stmt.order_by(
        col(UnifiedEvent.urgency_score).desc(),
        col(UnifiedEvent.received_at).desc(),
    ).limit(limit)
    return list(session.exec(stmt).all())


def mark_event_read(session: Session, event_id: int) -> UnifiedEvent:
    """Mark a unified inbox event as read."""
    event = session.get(UnifiedEvent, event_id)
    if event is None:
        raise LookupError(f"UnifiedEvent {event_id} not found")
    event.is_read = True
    session.add(event)
    session.commit()
    session.refresh(event)
    return event
