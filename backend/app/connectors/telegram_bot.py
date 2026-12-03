import logging
from collections.abc import Callable
from contextlib import AbstractContextManager

from sqlmodel import Session
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from backend.app.core.config import get_settings
from backend.app.core.database import engine
from backend.app.domains.habits import service as habits_service
from backend.app.domains.habits.models import CheckInChannel, TriggerType
from backend.app.domains.habits.parser import CheckInParser
from backend.app.domains.habits.schemas import CheckInCreate
from backend.app.domains.schedule import service as schedule_service
from backend.app.domains.schedule.models import BlockStatus

logger = logging.getLogger(__name__)

SessionFactory = Callable[[], AbstractContextManager[Session]]


def _default_session_factory() -> AbstractContextManager[Session]:
    return Session(engine)


def is_owner_chat(chat_id: int | None, owner_chat_id: int | None = None) -> bool:
    """Return True only when chat_id matches the configured TELEGRAM_OWNER_CHAT_ID."""
    expected = owner_chat_id if owner_chat_id is not None else get_settings().TELEGRAM_OWNER_CHAT_ID
    return expected is not None and chat_id is not None and chat_id == expected


def build_post_task_keyboard(block_id: int) -> InlineKeyboardMarkup:
    """Build inline action buttons for a post-task schedule check-in."""
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("Done", callback_data=f"block:complete:{block_id}"),
                InlineKeyboardButton("Missed", callback_data=f"block:miss:{block_id}"),
                InlineKeyboardButton("Shift +1h", callback_data=f"block:shift60:{block_id}"),
            ]
        ]
    )


def build_job_alert_keyboard(job_id: int) -> InlineKeyboardMarkup:
    """Build inline action buttons for a remote high-match job alert."""
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("Approve", callback_data=f"job:approve:{job_id}"),
                InlineKeyboardButton("Ignore", callback_data=f"job:ignore:{job_id}"),
            ]
        ]
    )


def handle_owner_text(
    chat_id: int | None,
    text: str,
    *,
    owner_chat_id: int | None = None,
    session_factory: SessionFactory = _default_session_factory,
    parser: CheckInParser | None = None,
) -> str | None:
    """Process a free-text message if and only if it comes from TELEGRAM_OWNER_CHAT_ID."""
    if not is_owner_chat(chat_id, owner_chat_id=owner_chat_id):
        logger.warning("Ignored Telegram message from unauthorized chat_id=%s", chat_id)
        return None

    with session_factory() as session:
        prompt = habits_service.get_latest_unanswered_checkin(session)
        if prompt is None:
            prompt = habits_service.create_checkin_prompt(
                session,
                CheckInCreate(
                    trigger_type=TriggerType.SCHEDULED,
                    prompt_text="Ad-hoc Telegram check-in",
                    channel=CheckInChannel.TELEGRAM_BOT,
                ),
            )
        _, foods, activities, next_action = habits_service.process_checkin_reply(
            session,
            checkin_id=prompt.id,  # type: ignore[arg-type]
            raw_response=text,
            parser=parser,
        )

    return (
        f"Logged {len(foods)} meal(s) and {len(activities)} activity(ies).\n"
        f"Next: {next_action}"
    )


def handle_owner_callback(
    chat_id: int | None,
    callback_data: str,
    *,
    owner_chat_id: int | None = None,
    session_factory: SessionFactory = _default_session_factory,
) -> str | None:
    """Process an inline button callback if and only if it comes from TELEGRAM_OWNER_CHAT_ID."""
    if not is_owner_chat(chat_id, owner_chat_id=owner_chat_id):
        logger.warning("Ignored Telegram callback from unauthorized chat_id=%s", chat_id)
        return None

    parts = callback_data.split(":")
    if len(parts) != 3 or parts[0] not in ("block", "job"):
        return "Unknown action."

    entity_type, action, raw_entity_id = parts[0], parts[1], parts[2]
    try:
        entity_id = int(raw_entity_id)
    except ValueError:
        return "Invalid ID."

    if entity_type == "job":
        from backend.app.domains.jobs import service as jobs_service
        from backend.app.domains.jobs.models import JobPipelineStatus

        with session_factory() as session:
            try:
                if action == "approve":
                    packet = jobs_service.approve_job_and_generate_packet(session, entity_id)
                    return (
                        f"Approved job #{entity_id}. Application packet ready "
                        f"({len(packet.missing_info_flags_json)} chars flags)."
                    )
                if action == "ignore":
                    job = jobs_service.update_pipeline_status(
                        session, entity_id, JobPipelineStatus.IGNORED
                    )
                    return f"Ignored '{job.title}' @ {job.company}."
            except (LookupError, ValueError, RuntimeError) as exc:
                return str(exc)
        return "Unsupported job action."

    block_id = entity_id

    with session_factory() as session:
        try:
            if action == "complete":
                block = schedule_service.update_block_status(
                    session, block_id, BlockStatus.COMPLETED
                )
                habits_service.mark_checkin_responded(session, block_id, "button:done")
                return f"Marked '{block.title}' as completed."
            if action == "miss":
                block = schedule_service.update_block_status(
                    session, block_id, BlockStatus.MISSED
                )
                habits_service.mark_checkin_responded(session, block_id, "button:missed")
                return f"Marked '{block.title}' as missed."
            if action == "shift60":
                block, adjustments = schedule_service.shift_block(
                    session,
                    block_id=block_id,
                    offset_minutes=60,
                    reason="Telegram Shift +1h",
                )
                habits_service.mark_checkin_responded(session, block_id, "button:shift_1h")
                return (
                    f"Shifted '{block.title}' by +1h "
                    f"({len(adjustments)} block(s) adjusted)."
                )
        except (LookupError, ValueError) as exc:
            return str(exc)

    return "Unsupported action."


class TelegramBotService:
    """Manages the async python-telegram-bot lifecycle when credentials are configured."""

    def __init__(self) -> None:
        self._app: Application | None = None

    @property
    def is_configured(self) -> bool:
        """Return True if both TELEGRAM_BOT_TOKEN and TELEGRAM_OWNER_CHAT_ID are set."""
        settings = get_settings()
        return bool(settings.TELEGRAM_BOT_TOKEN and settings.TELEGRAM_OWNER_CHAT_ID is not None)

    async def start(self) -> None:
        """Initialize and start Telegram polling if configured; otherwise no-op."""
        settings = get_settings()
        if not self.is_configured or settings.TELEGRAM_BOT_TOKEN is None:
            logger.info("Telegram bot not configured; skipping startup.")
            return

        app = Application.builder().token(settings.TELEGRAM_BOT_TOKEN).build()
        app.add_handler(CallbackQueryHandler(self._on_callback))
        app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, self._on_text))
        await app.initialize()
        await app.start()
        if app.updater is not None:
            await app.updater.start_polling()
        self._app = app

    async def stop(self) -> None:
        """Gracefully stop Telegram polling and shutdown the application."""
        if self._app is None:
            return
        if self._app.updater is not None:
            await self._app.updater.stop()
        await self._app.stop()
        await self._app.shutdown()
        self._app = None

    async def send_message(self, text: str) -> bool:
        """Send a plain text message to the configured owner chat. Return True if sent."""
        settings = get_settings()
        if self._app is None or settings.TELEGRAM_OWNER_CHAT_ID is None:
            return False
        await self._app.bot.send_message(chat_id=settings.TELEGRAM_OWNER_CHAT_ID, text=text)
        return True

    async def send_post_task_checkin(self, block_id: int, text: str) -> bool:
        """Send a post-task check-in message with [Done], [Missed], [Shift +1h] buttons."""
        settings = get_settings()
        if self._app is None or settings.TELEGRAM_OWNER_CHAT_ID is None:
            return False
        await self._app.bot.send_message(
            chat_id=settings.TELEGRAM_OWNER_CHAT_ID,
            text=text,
            reply_markup=build_post_task_keyboard(block_id),
        )
        return True

    async def send_job_alert(self, job_id: int, text: str) -> bool:
        """Send a remote-first job match alert with [Approve] and [Ignore] buttons."""
        settings = get_settings()
        if self._app is None or settings.TELEGRAM_OWNER_CHAT_ID is None:
            return False
        await self._app.bot.send_message(
            chat_id=settings.TELEGRAM_OWNER_CHAT_ID,
            text=text,
            reply_markup=build_job_alert_keyboard(job_id),
        )
        return True

    async def _on_text(self, update: Update, _context: ContextTypes.DEFAULT_TYPE) -> None:
        if update.effective_chat is None or update.message is None or not update.message.text:
            return
        reply_text = handle_owner_text(update.effective_chat.id, update.message.text)
        if reply_text is not None:
            await update.message.reply_text(reply_text)

    async def _on_callback(self, update: Update, _context: ContextTypes.DEFAULT_TYPE) -> None:
        query = update.callback_query
        if query is None or update.effective_chat is None or query.data is None:
            return
        result_text = handle_owner_callback(update.effective_chat.id, query.data)
        if result_text is None:
            return
        await query.answer()
        await query.edit_message_text(text=result_text)


telegram_bot = TelegramBotService()
