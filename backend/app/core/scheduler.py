import logging

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from sqlmodel import Session

from backend.app.connectors.diu_notices import sync_diu_notices
from backend.app.connectors.diuroutine import sync_diu_routine
from backend.app.connectors.gmail import sync_all_gmail_accounts
from backend.app.connectors.telegram_bot import telegram_bot
from backend.app.connectors.telegram_user import sync_telegram_watched_chats
from backend.app.core.config import get_settings
from backend.app.core.database import engine
from backend.app.domains.habits import service as habits_service
from backend.app.domains.habits.models import CheckInChannel, TriggerType
from backend.app.domains.habits.schemas import CheckInCreate
from backend.app.domains.inbox import service as inbox_service

logger = logging.getLogger(__name__)


async def run_overdue_checkin_job() -> None:
    """Create post_task check-ins for overdue pending blocks and notify via Telegram."""
    with Session(engine) as session:
        prompts = habits_service.create_overdue_checkins(
            session, channel=CheckInChannel.TELEGRAM_BOT
        )
    for prompt in prompts:
        if prompt.related_block_id is not None:
            await telegram_bot.send_post_task_checkin(
                block_id=prompt.related_block_id,
                text=prompt.prompt_text,
            )


async def run_daily_meal_activity_checkin(label: str) -> None:
    """Create a scheduled meal/activity check-in and notify via Telegram."""
    prompt_text = f"{label}: What have you eaten and worked on recently?"
    with Session(engine) as session:
        habits_service.create_checkin_prompt(
            session,
            CheckInCreate(
                trigger_type=TriggerType.MEAL_CHECK,
                prompt_text=prompt_text,
                channel=CheckInChannel.TELEGRAM_BOT,
            ),
        )
    await telegram_bot.send_message(prompt_text)


async def run_inbox_sync_job() -> None:
    """Poll configured Gmail and Telegram user-channel connectors into the unified inbox."""
    with Session(engine) as session:
        gmail_count = await sync_all_gmail_accounts(session)
        telegram_count = await sync_telegram_watched_chats(session)
        retried_alerts = await inbox_service.retry_pending_notifications(session)
    if gmail_count or telegram_count or retried_alerts:
        logger.info(
            "Inbox sync completed: gmail=%d, telegram=%d, retried_alerts=%d",
            gmail_count,
            telegram_count,
            retried_alerts,
        )


async def run_diu_notices_job() -> None:
    """Poll the DIU SWE notice board every 4 hours."""
    with Session(engine) as session:
        count = await sync_diu_notices(session)
    if count:
        logger.info("DIU notice sync ingested %d new notice(s)", count)


async def run_diu_routine_job() -> None:
    """Daily diff & sync of the DIU class routine."""
    with Session(engine) as session:
        summary = await sync_diu_routine(session)
    logger.info(
        "DIU routine sync finished: added=%d updated=%d deactivated=%d skipped=%s",
        summary.added,
        summary.updated,
        summary.deactivated,
        summary.skipped_empty_fetch,
    )


def create_scheduler() -> AsyncIOScheduler:
    """Configure APScheduler jobs in Asia/Dhaka."""
    settings = get_settings()
    scheduler = AsyncIOScheduler(timezone=settings.tz)
    scheduler.add_job(
        run_overdue_checkin_job,
        trigger="interval",
        minutes=5,
        id="overdue_block_checkin",
        replace_existing=True,
    )
    scheduler.add_job(
        run_daily_meal_activity_checkin,
        trigger="cron",
        hour=14,
        minute=30,
        args=["Afternoon Check-In"],
        id="daily_afternoon_checkin",
        replace_existing=True,
    )
    scheduler.add_job(
        run_daily_meal_activity_checkin,
        trigger="cron",
        hour=21,
        minute=0,
        args=["Evening Check-In"],
        id="daily_evening_checkin",
        replace_existing=True,
    )
    scheduler.add_job(
        run_inbox_sync_job,
        trigger="interval",
        minutes=10,
        id="inbox_connector_sync",
        replace_existing=True,
    )
    scheduler.add_job(
        run_diu_notices_job,
        trigger="interval",
        hours=4,
        id="diu_notices_sync",
        replace_existing=True,
    )
    scheduler.add_job(
        run_diu_routine_job,
        trigger="cron",
        hour=6,
        minute=30,
        id="diu_routine_sync",
        replace_existing=True,
    )
    return scheduler
