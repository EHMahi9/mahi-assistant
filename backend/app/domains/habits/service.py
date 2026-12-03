import json
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from sqlalchemy import update
from sqlmodel import Session, select

from backend.app.core.config import get_settings
from backend.app.domains.habits.models import (
    ActivityLog,
    CheckInChannel,
    CheckInPrompt,
    FoodLog,
    TriggerType,
)
from backend.app.domains.habits.parser import CheckInParser, get_checkin_parser
from backend.app.domains.habits.schemas import CheckInCreate
from backend.app.domains.schedule.models import BlockStatus, ScheduleBlock, utcnow
from backend.app.domains.schedule.service import (
    _as_utc,
    _local_to_utc,
    _local_today,
    _utc_day_bounds,
)


class CheckInAlreadyRespondedError(Exception):
    """Raised when a different reply is submitted for an already-responded check-in prompt."""


def find_overdue_blocks_needing_checkin(
    session: Session,
    now_utc: datetime | None = None,
    grace_minutes: int = 10,
) -> list[ScheduleBlock]:
    """Find pending ScheduleBlocks ended >= grace_minutes ago with no post_task prompt yet."""
    current_utc = _as_utc(now_utc) if now_utc is not None else utcnow()
    cutoff = current_utc - timedelta(minutes=grace_minutes)

    existing_prompt_block_ids = set(
        session.exec(
            select(CheckInPrompt.related_block_id).where(
                CheckInPrompt.trigger_type == TriggerType.POST_TASK.value,
                CheckInPrompt.related_block_id.is_not(None),  # type: ignore[union-attr]
            )
        ).all()
    )

    pending_overdue = session.exec(
        select(ScheduleBlock)
        .where(
            ScheduleBlock.status == BlockStatus.PENDING.value,
            ScheduleBlock.scheduled_end <= cutoff,
        )
        .order_by(ScheduleBlock.scheduled_end)
    ).all()

    return [b for b in pending_overdue if b.id not in existing_prompt_block_ids]


def create_checkin_prompt(session: Session, payload: CheckInCreate) -> CheckInPrompt:
    """Persist a new CheckInPrompt."""
    prompt = CheckInPrompt(
        trigger_type=payload.trigger_type.value,
        related_block_id=payload.related_block_id,
        prompt_text=payload.prompt_text,
        channel=payload.channel.value,
    )
    session.add(prompt)
    session.commit()
    session.refresh(prompt)
    return prompt


def create_overdue_checkins(
    session: Session,
    channel: CheckInChannel = CheckInChannel.TELEGRAM_BOT,
    now_utc: datetime | None = None,
    grace_minutes: int = 10,
) -> list[CheckInPrompt]:
    """Create post_task CheckInPrompt rows idempotently for overdue pending blocks."""
    overdue_blocks = find_overdue_blocks_needing_checkin(
        session, now_utc=now_utc, grace_minutes=grace_minutes
    )
    created_prompts: list[CheckInPrompt] = []
    for block in overdue_blocks:
        prompt = CheckInPrompt(
            trigger_type=TriggerType.POST_TASK.value,
            related_block_id=block.id,
            prompt_text=f"How did '{block.title}' go? Mark it or reply with what you did.",
            channel=channel.value,
        )
        session.add(prompt)
        created_prompts.append(prompt)

    if created_prompts:
        session.commit()
        for prompt in created_prompts:
            session.refresh(prompt)
    return created_prompts


def get_latest_unanswered_checkin(session: Session) -> CheckInPrompt | None:
    """Return the most recent unanswered CheckInPrompt, if any."""
    stmt = (
        select(CheckInPrompt)
        .where(CheckInPrompt.responded_at.is_(None))  # type: ignore[union-attr]
        .order_by(CheckInPrompt.asked_at.desc(), CheckInPrompt.id.desc())  # type: ignore[union-attr]
    )
    return session.exec(stmt).first()


def mark_checkin_responded(
    session: Session,
    related_block_id: int,
    raw_response: str,
) -> CheckInPrompt | None:
    """Mark the latest unanswered CheckInPrompt for a block as responded via button action."""
    stmt = (
        select(CheckInPrompt)
        .where(
            CheckInPrompt.related_block_id == related_block_id,
            CheckInPrompt.responded_at.is_(None),  # type: ignore[union-attr]
        )
        .order_by(CheckInPrompt.asked_at.desc(), CheckInPrompt.id.desc())  # type: ignore[union-attr]
    )
    prompt = session.exec(stmt).first()
    if prompt is None:
        return None
    prompt.raw_response = raw_response
    prompt.responded_at = utcnow()
    session.add(prompt)
    session.commit()
    session.refresh(prompt)
    return prompt


def _load_existing_checkin_logs(
    session: Session,
    checkin_id: int,
) -> tuple[list[FoodLog], list[ActivityLog]]:
    """Fetch existing FoodLog and ActivityLog rows recorded for a check-in prompt."""
    foods = list(
        session.exec(
            select(FoodLog)
            .where(FoodLog.checkin_id == checkin_id)
            .order_by(FoodLog.id)
        ).all()
    )
    activities = list(
        session.exec(
            select(ActivityLog)
            .where(ActivityLog.checkin_id == checkin_id)
            .order_by(ActivityLog.id)
        ).all()
    )
    return foods, activities


def _extract_existing_next_action(
    prompt: CheckInPrompt,
    activities: list[ActivityLog],
) -> str:
    """Recover recommended_next_action from a previously responded CheckInPrompt."""
    if prompt.parsed_payload_json:
        try:
            payload = json.loads(prompt.parsed_payload_json)
            if isinstance(payload, dict) and payload.get("recommended_next_action"):
                return str(payload["recommended_next_action"])
        except json.JSONDecodeError:
            pass
    for act in activities:
        if act.recommended_next_action:
            return act.recommended_next_action
    return "Check-in already recorded."


def process_checkin_reply(
    session: Session,
    checkin_id: int,
    raw_response: str,
    parser: CheckInParser | None = None,
) -> tuple[CheckInPrompt, list[FoodLog], list[ActivityLog], str]:
    """Idempotently parse a check-in reply and persist FoodLog/ActivityLog rows."""
    prompt = session.get(CheckInPrompt, checkin_id)
    if prompt is None:
        raise LookupError(f"CheckInPrompt {checkin_id} not found")

    normalized_response = raw_response.strip()
    if prompt.responded_at is not None:
        if (prompt.raw_response or "").strip() == normalized_response:
            existing_foods, existing_activities = _load_existing_checkin_logs(session, checkin_id)
            next_action = _extract_existing_next_action(prompt, existing_activities)
            return prompt, existing_foods, existing_activities, next_action
        raise CheckInAlreadyRespondedError(
            f"CheckInPrompt {checkin_id} has already been responded to."
        )

    settings = get_settings()
    active_parser = parser or get_checkin_parser()
    now_local = datetime.now(settings.tz)
    parsed = active_parser.parse(raw_response, now_local)
    now_utc = utcnow()
    parsed_json = parsed.model_dump_json()

    claim_stmt = (
        update(CheckInPrompt)
        .where(
            CheckInPrompt.id == checkin_id,  # type: ignore[arg-type]
            CheckInPrompt.responded_at.is_(None),  # type: ignore[union-attr]
        )
        .values(
            raw_response=raw_response,
            responded_at=now_utc,
            parsed_payload_json=parsed_json,
        )
    )
    claim_result = session.execute(claim_stmt)
    if getattr(claim_result, "rowcount", 0) != 1:
        session.rollback()
        refreshed = session.get(CheckInPrompt, checkin_id)
        if refreshed is not None and (refreshed.raw_response or "").strip() == normalized_response:
            existing_foods, existing_activities = _load_existing_checkin_logs(session, checkin_id)
            next_action = _extract_existing_next_action(refreshed, existing_activities)
            return refreshed, existing_foods, existing_activities, next_action
        raise CheckInAlreadyRespondedError(
            f"CheckInPrompt {checkin_id} has already been responded to."
        )

    created_foods: list[FoodLog] = []
    for meal in parsed.meals:
        eaten_utc = _local_to_utc(meal.eaten_at_local) if meal.eaten_at_local else now_utc
        food = FoodLog(
            checkin_id=prompt.id,
            meal_type=meal.meal_type.value,
            items_summary=meal.items_summary,
            eaten_at=eaten_utc,
            notes=meal.notes,
        )
        session.add(food)
        created_foods.append(food)

    created_activities: list[ActivityLog] = []
    for act in parsed.activities:
        started_utc = _local_to_utc(act.started_at_local) if act.started_at_local else now_utc
        ended_utc = _local_to_utc(act.ended_at_local) if act.ended_at_local else None
        activity = ActivityLog(
            checkin_id=prompt.id,
            schedule_block_id=prompt.related_block_id,
            activity_type=act.activity_type.value,
            details=act.details,
            started_at=started_utc,
            ended_at=ended_utc,
            duration_minutes=act.duration_minutes,
            recommended_next_action=parsed.recommended_next_action,
        )
        session.add(activity)
        created_activities.append(activity)

    session.commit()
    session.refresh(prompt)
    for food in created_foods:
        session.refresh(food)
    for activity in created_activities:
        session.refresh(activity)

    return prompt, created_foods, created_activities, parsed.recommended_next_action


def get_today_summary(
    session: Session,
    target_date: date | None = None,
) -> tuple[list[FoodLog], list[ActivityLog], list[CheckInPrompt]]:
    """Return today's food logs, activity logs, and unanswered check-ins."""
    day = target_date or _local_today()
    day_start_utc, day_end_utc = _utc_day_bounds(day)

    foods = list(
        session.exec(
            select(FoodLog)
            .where(FoodLog.eaten_at >= day_start_utc, FoodLog.eaten_at < day_end_utc)
            .order_by(FoodLog.eaten_at)
        ).all()
    )
    activities = list(
        session.exec(
            select(ActivityLog)
            .where(
                ActivityLog.started_at >= day_start_utc,
                ActivityLog.started_at < day_end_utc,
            )
            .order_by(ActivityLog.started_at)
        ).all()
    )
    pending_checkins = list(
        session.exec(
            select(CheckInPrompt)
            .where(
                CheckInPrompt.responded_at.is_(None),  # type: ignore[union-attr]
                CheckInPrompt.asked_at >= day_start_utc,
                CheckInPrompt.asked_at < day_end_utc,
            )
            .order_by(CheckInPrompt.asked_at)
        ).all()
    )
    return foods, activities, pending_checkins


@dataclass(frozen=True)
class HabitsWindowSummary:
    """Cross-domain read summary of habits, food, and check-ins over a UTC window."""

    food_logs_count: int
    meals_by_type: dict[str, int]
    activity_logs_count: int
    total_activity_minutes: int
    activity_minutes_by_type: dict[str, int]
    checkins_sent: int
    checkins_responded: int
    checkin_response_rate_pct: float
    heaviest_activity_day: str | None


def get_habits_window_summary(
    session: Session,
    start_utc: datetime,
    end_utc: datetime,
) -> HabitsWindowSummary:
    """Aggregate FoodLog, ActivityLog, and CheckInPrompt stats over [start_utc, end_utc)."""
    settings = get_settings()
    foods = list(
        session.exec(
            select(FoodLog).where(
                FoodLog.eaten_at >= start_utc,
                FoodLog.eaten_at < end_utc,
            )
        ).all()
    )
    activities = list(
        session.exec(
            select(ActivityLog).where(
                ActivityLog.started_at >= start_utc,
                ActivityLog.started_at < end_utc,
            )
        ).all()
    )
    checkins = list(
        session.exec(
            select(CheckInPrompt).where(
                CheckInPrompt.asked_at >= start_utc,
                CheckInPrompt.asked_at < end_utc,
            )
        ).all()
    )

    meals_counter: Counter[str] = Counter(f.meal_type for f in foods)

    activity_minutes_counter: Counter[str] = Counter()
    minutes_by_local_day: Counter[str] = Counter()
    total_minutes = 0
    for act in activities:
        mins = act.duration_minutes
        if mins is None and act.ended_at is not None:
            delta_s = (_as_utc(act.ended_at) - _as_utc(act.started_at)).total_seconds()
            mins = max(0, int(round(delta_s / 60)))
        effective_mins = max(0, mins or 0)
        total_minutes += effective_mins
        activity_minutes_counter[act.activity_type] += effective_mins
        local_day = _as_utc(act.started_at).astimezone(settings.tz).date().isoformat()
        minutes_by_local_day[local_day] += effective_mins

    heaviest_day: str | None = None
    if minutes_by_local_day:
        top_day, top_mins = max(
            minutes_by_local_day.items(),
            key=lambda kv: (kv[1], kv[0]),
        )
        if top_mins > 0:
            heaviest_day = f"{top_day} ({top_mins}m)"
        else:
            heaviest_day = top_day

    sent_count = len(checkins)
    responded_count = sum(1 for c in checkins if c.responded_at is not None)
    response_rate = round((responded_count / sent_count) * 100.0, 1) if sent_count else 0.0

    return HabitsWindowSummary(
        food_logs_count=len(foods),
        meals_by_type=dict(sorted(meals_counter.items())),
        activity_logs_count=len(activities),
        total_activity_minutes=total_minutes,
        activity_minutes_by_type=dict(sorted(activity_minutes_counter.items())),
        checkins_sent=sent_count,
        checkins_responded=responded_count,
        checkin_response_rate_pct=response_rate,
        heaviest_activity_day=heaviest_day,
    )
