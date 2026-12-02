from collections import Counter
from datetime import date, datetime, timedelta

from sqlmodel import Session, select

from backend.app.core.config import get_settings
from backend.app.domains.habits import service as habits_service
from backend.app.domains.schedule.models import (
    BlockStatus,
    ScheduleAdjustment,
    ScheduleBlock,
)
from backend.app.domains.schedule.schemas import (
    PostMortemHabitsStats,
    PostMortemScheduleStats,
    PostMortemSkillsStats,
    WeeklyPostMortemRead,
)
from backend.app.domains.schedule.service import (
    _as_utc,
    _local_today,
    _utc_day_bounds,
)
from backend.app.domains.skills import service as skills_service

MIN_POSTMORTEM_DAYS = 1
MAX_POSTMORTEM_DAYS = 90


def clamp_postmortem_days(days: int | None) -> int:
    """Clamp post-mortem lookback window to [1, 90] days, defaulting to config."""
    settings = get_settings()
    raw = settings.POSTMORTEM_LOOKBACK_DAYS if days is None else days
    return max(MIN_POSTMORTEM_DAYS, min(MAX_POSTMORTEM_DAYS, raw))


def _format_two_hour_bucket(local_dt: datetime) -> str:
    """Group a local Asia/Dhaka timestamp into a 2-hour window label."""
    bucket_start = (local_dt.hour // 2) * 2
    bucket_end = (bucket_start + 2) % 24
    return f"{bucket_start:02d}:00–{bucket_end:02d}:00 BDT"


def _build_recommendations(
    *,
    lookback_days: int,
    schedule_stats: PostMortemScheduleStats,
    habits_stats: PostMortemHabitsStats,
    skills_stats: PostMortemSkillsStats,
) -> list[str]:
    """Generate deterministic, data-backed recommendations from cross-domain metrics."""
    recs: list[str] = []

    if schedule_stats.planned_blocks == 0:
        recs.append(
            f"No schedule blocks were materialized in the last {lookback_days} day(s) — "
            "run Materialize Today or enable daily DIU routine sync."
        )
    else:
        if schedule_stats.completion_rate_pct < 70.0 or schedule_stats.missed_blocks >= 2:
            window_hint = (
                f" (drift clustered in {schedule_stats.most_shifted_hour_window})"
                if schedule_stats.most_shifted_hour_window
                else ""
            )
            recs.append(
                f"Schedule completion is {schedule_stats.completion_rate_pct}% "
                f"({schedule_stats.missed_blocks} missed, {schedule_stats.total_adjustments} "
                f"shifts totaling {schedule_stats.total_shift_minutes}m){window_hint} — "
                "protect fixed deep-work blocks and mark volatile slots flexible."
            )
        elif (
            schedule_stats.total_shift_minutes >= 90
            and schedule_stats.most_shifted_hour_window
        ):
            recs.append(
                f"High plan drift ({schedule_stats.total_shift_minutes}m shifted) around "
                f"{schedule_stats.most_shifted_hour_window} — "
                "consider pre-shifting flexible blocks."
            )
        elif schedule_stats.completion_rate_pct >= 80.0:
            recs.append(
                f"Strong execution consistency: {schedule_stats.completion_rate_pct}% of "
                f"{schedule_stats.planned_blocks} planned blocks completed."
            )

    if habits_stats.food_logs_count < lookback_days:
        recs.append(
            f"Only {habits_stats.food_logs_count} meal log(s) recorded across "
            f"{lookback_days} day(s) — reply to afternoon/evening check-ins to track "
            "nutrition alongside focus."
        )

    gaming_mins = habits_stats.activity_minutes_by_type.get("gaming", 0)
    deep_mins = (
        habits_stats.activity_minutes_by_type.get("coding", 0)
        + habits_stats.activity_minutes_by_type.get("study", 0)
    )
    if gaming_mins > 0 and gaming_mins > deep_mins:
        recs.append(
            f"Gaming logged {gaming_mins}m vs {deep_mins}m of coding/study — "
            "cap evening gaming windows before high-priority study blocks."
        )
    elif habits_stats.heaviest_activity_day:
        recs.append(
            f"Peak activity volume landed on {habits_stats.heaviest_activity_day}; "
            "anchor lighter recovery or review blocks on similar days."
        )

    if skills_stats.progress_logs_count == 0:
        recs.append(
            f"No skill progress logged in the last {lookback_days} day(s) — "
            "sync local Git telemetry or schedule a 45-minute leveraged skill block."
        )
    elif skills_stats.git_proof_commits == 0:
        recs.append(
            f"Logged +{skills_stats.total_progress_delta}% across "
            f"{skills_stats.active_skills_count} skill(s) manually, with 0 Git "
            "proof-of-work commits — configure GIT_SCAN_ROOTS to auto-verify."
        )
    else:
        recs.append(
            f"Verified {skills_stats.git_proof_commits} Git proof-of-work commit(s) and "
            f"+{skills_stats.total_progress_delta}% total skill delta across "
            f"{skills_stats.active_skills_count} skill(s)."
        )

    return recs


def compute_weekly_postmortem(
    session: Session,
    *,
    days: int | None = None,
    reference_date: date | None = None,
) -> WeeklyPostMortemRead:
    """Compute cross-domain weekly engineering post-mortem in Asia/Dhaka."""
    settings = get_settings()
    lookback_days = clamp_postmortem_days(days)
    end_day = reference_date or _local_today()
    start_day = end_day - timedelta(days=lookback_days - 1)

    start_utc, _ = _utc_day_bounds(start_day)
    _, end_utc = _utc_day_bounds(end_day)

    blocks = list(
        session.exec(
            select(ScheduleBlock).where(
                ScheduleBlock.scheduled_start >= start_utc,
                ScheduleBlock.scheduled_start < end_utc,
            )
        ).all()
    )
    adjustments = list(
        session.exec(
            select(ScheduleAdjustment).where(
                ScheduleAdjustment.created_at >= start_utc,
                ScheduleAdjustment.created_at < end_utc,
            )
        ).all()
    )

    planned_count = len(blocks)
    completed_count = sum(1 for b in blocks if b.status == BlockStatus.COMPLETED.value)
    missed_count = sum(1 for b in blocks if b.status == BlockStatus.MISSED.value)
    rescheduled_count = sum(1 for b in blocks if b.status == BlockStatus.RESCHEDULED.value)
    pending_or_skipped = planned_count - completed_count - missed_count - rescheduled_count
    completion_rate = (
        round((completed_count / planned_count) * 100.0, 1) if planned_count else 0.0
    )

    total_shift_minutes = 0
    drift_hour_buckets: Counter[str] = Counter()

    for adj in adjustments:
        old_utc = _as_utc(adj.old_start)
        new_utc = _as_utc(adj.new_start)
        diff_minutes = int(round(abs((new_utc - old_utc).total_seconds()) / 60.0))
        total_shift_minutes += diff_minutes
        drift_hour_buckets[_format_two_hour_bucket(old_utc.astimezone(settings.tz))] += 1

    for block in blocks:
        if block.status == BlockStatus.MISSED.value:
            local_start = _as_utc(block.scheduled_start).astimezone(settings.tz)
            drift_hour_buckets[_format_two_hour_bucket(local_start)] += 1

    most_shifted_window: str | None = None
    if drift_hour_buckets:
        most_shifted_window = max(
            drift_hour_buckets.items(),
            key=lambda kv: (kv[1], kv[0]),
        )[0]

    schedule_stats = PostMortemScheduleStats(
        planned_blocks=planned_count,
        completed_blocks=completed_count,
        missed_blocks=missed_count,
        rescheduled_blocks=rescheduled_count,
        pending_or_skipped_blocks=pending_or_skipped,
        completion_rate_pct=completion_rate,
        total_adjustments=len(adjustments),
        total_shift_minutes=total_shift_minutes,
        most_shifted_hour_window=most_shifted_window,
    )

    habits_summary = habits_service.get_habits_window_summary(session, start_utc, end_utc)
    habits_stats = PostMortemHabitsStats(
        food_logs_count=habits_summary.food_logs_count,
        meals_by_type=habits_summary.meals_by_type,
        activity_logs_count=habits_summary.activity_logs_count,
        total_activity_minutes=habits_summary.total_activity_minutes,
        activity_minutes_by_type=habits_summary.activity_minutes_by_type,
        checkins_sent=habits_summary.checkins_sent,
        checkins_responded=habits_summary.checkins_responded,
        checkin_response_rate_pct=habits_summary.checkin_response_rate_pct,
        heaviest_activity_day=habits_summary.heaviest_activity_day,
    )

    skills_summary = skills_service.get_skill_window_summary(session, start_utc, end_utc)
    skills_stats = PostMortemSkillsStats(
        progress_logs_count=skills_summary.progress_logs_count,
        total_progress_delta=skills_summary.total_progress_delta,
        git_proof_commits=skills_summary.git_proof_commits,
        active_skills_count=skills_summary.active_skills_count,
        top_progressed_skills=skills_summary.top_progressed_skills,
    )

    recommendations = _build_recommendations(
        lookback_days=lookback_days,
        schedule_stats=schedule_stats,
        habits_stats=habits_stats,
        skills_stats=skills_stats,
    )

    return WeeklyPostMortemRead(
        lookback_days=lookback_days,
        window_start_local=start_day,
        window_end_local=end_day,
        schedule=schedule_stats,
        habits=habits_stats,
        skills=skills_stats,
        recommendations=recommendations,
    )
