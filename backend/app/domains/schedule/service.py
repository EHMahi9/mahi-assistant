from datetime import UTC, date, datetime, time, timedelta

from sqlmodel import Session, select

from backend.app.core.config import get_settings
from backend.app.domains.schedule.models import (
    BlockStatus,
    RoutineTemplate,
    ScheduleAdjustment,
    ScheduleBlock,
    utcnow,
)
from backend.app.domains.schedule.schemas import RoutineTemplateCreate


def _local_today() -> date:
    """Return the current date in the configured local timezone (Asia/Dhaka)."""
    settings = get_settings()
    return datetime.now(settings.tz).date()


def _local_to_utc(local_dt: datetime) -> datetime:
    """Convert an aware or local-naive datetime to timezone-aware UTC."""
    settings = get_settings()
    if local_dt.tzinfo is None:
        local_dt = local_dt.replace(tzinfo=settings.tz)
    return local_dt.astimezone(UTC)


def _as_utc(dt: datetime) -> datetime:
    """Ensure a datetime is timezone-aware UTC."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _utc_day_bounds(target_date: date) -> tuple[datetime, datetime]:
    """Return [start_utc, end_utc) aware UTC bounds for a local date in Asia/Dhaka."""
    settings = get_settings()
    local_start = datetime.combine(target_date, time.min, tzinfo=settings.tz)
    local_end = local_start + timedelta(days=1)
    return local_start.astimezone(UTC), local_end.astimezone(UTC)


def _parse_hhmm(hhmm: str) -> time:
    """Parse an HH:MM string into a time object."""
    hour, minute = map(int, hhmm.split(":"))
    return time(hour=hour, minute=minute)


def create_template(session: Session, payload: RoutineTemplateCreate) -> RoutineTemplate:
    """Persist a new RoutineTemplate."""
    template = RoutineTemplate(**payload.model_dump())
    session.add(template)
    session.commit()
    session.refresh(template)
    return template


def list_templates(session: Session, active_only: bool = False) -> list[RoutineTemplate]:
    """List routine templates ordered by day_of_week and start_time."""
    stmt = select(RoutineTemplate)
    if active_only:
        stmt = stmt.where(RoutineTemplate.is_active == True)  # noqa: E712
    stmt = stmt.order_by(RoutineTemplate.day_of_week, RoutineTemplate.start_time)
    return list(session.exec(stmt).all())


def get_day_blocks(session: Session, target_date: date | None = None) -> list[ScheduleBlock]:
    """Return all schedule blocks for the given local date, ordered by scheduled_start."""
    day = target_date or _local_today()
    day_start_utc, day_end_utc = _utc_day_bounds(day)
    stmt = (
        select(ScheduleBlock)
        .where(
            ScheduleBlock.scheduled_start >= day_start_utc,
            ScheduleBlock.scheduled_start < day_end_utc,
        )
        .order_by(ScheduleBlock.scheduled_start, ScheduleBlock.id)
    )
    return list(session.exec(stmt).all())


def materialize_day(session: Session, target_date: date | None = None) -> list[ScheduleBlock]:
    """Idempotently materialize active RoutineTemplates for target_date into UTC blocks."""
    day = target_date or _local_today()
    settings = get_settings()
    day_start_utc, day_end_utc = _utc_day_bounds(day)

    existing_stmt = select(ScheduleBlock.routine_template_id).where(
        ScheduleBlock.scheduled_start >= day_start_utc,
        ScheduleBlock.scheduled_start < day_end_utc,
        ScheduleBlock.routine_template_id.is_not(None),  # type: ignore[union-attr]
    )
    existing_template_ids = set(session.exec(existing_stmt).all())

    templates_stmt = (
        select(RoutineTemplate)
        .where(
            RoutineTemplate.is_active == True,  # noqa: E712
            RoutineTemplate.day_of_week == day.weekday(),
        )
        .order_by(RoutineTemplate.start_time)
    )
    templates = session.exec(templates_stmt).all()

    created = False
    for tmpl in templates:
        if tmpl.id in existing_template_ids:
            continue
        start_local = datetime.combine(day, _parse_hhmm(tmpl.start_time), tzinfo=settings.tz)
        end_local = datetime.combine(day, _parse_hhmm(tmpl.end_time), tzinfo=settings.tz)
        block = ScheduleBlock(
            routine_template_id=tmpl.id,
            title=tmpl.title,
            category=tmpl.category,
            scheduled_start=start_local.astimezone(UTC),
            scheduled_end=end_local.astimezone(UTC),
            status=BlockStatus.PENDING.value,
            priority=tmpl.priority,
            flexible=tmpl.flexible,
        )
        session.add(block)
        created = True

    if created:
        session.commit()

    return get_day_blocks(session, day)


def update_block_status(
    session: Session,
    block_id: int,
    status: BlockStatus,
    completion_note: str | None = None,
) -> ScheduleBlock:
    """Transition a schedule block to completed, missed, or skipped with verification timestamp."""
    block = session.get(ScheduleBlock, block_id)
    if block is None:
        raise LookupError(f"ScheduleBlock {block_id} not found")
    block.status = status.value
    if completion_note is not None:
        block.completion_note = completion_note
    block.verified_at = utcnow()
    session.add(block)
    session.commit()
    session.refresh(block)
    return block


def _resolve_non_overlapping_slot(
    start: datetime,
    duration: timedelta,
    occupied: list[tuple[datetime, datetime]],
) -> tuple[datetime, datetime]:
    """Advance start past any colliding occupied interval while preserving duration."""
    candidate_start = start
    for occ_start, occ_end in sorted(occupied):
        candidate_end = candidate_start + duration
        if candidate_start < occ_end and candidate_end > occ_start:
            candidate_start = occ_end
    return candidate_start, candidate_start + duration


def shift_block(
    session: Session,
    block_id: int,
    offset_minutes: int | None = None,
    new_start: datetime | None = None,
    reason: str | None = None,
) -> tuple[ScheduleBlock, list[ScheduleAdjustment]]:
    """Shift a flexible block and cascade overlapping flexible blocks without moving fixed ones."""
    target = session.get(ScheduleBlock, block_id)
    if target is None:
        raise LookupError(f"ScheduleBlock {block_id} not found")
    if not target.flexible:
        raise ValueError("Cannot shift a non-flexible (fixed) schedule block")

    settings = get_settings()
    target_start_utc = _as_utc(target.scheduled_start)
    target_end_utc = _as_utc(target.scheduled_end)
    local_day = target_start_utc.astimezone(settings.tz).date()
    day_blocks = get_day_blocks(session, local_day)

    duration = target_end_utc - target_start_utc
    if offset_minutes is not None:
        desired_start = target_start_utc + timedelta(minutes=offset_minutes)
    elif new_start is not None:
        desired_start = _local_to_utc(new_start)
    else:
        raise ValueError("Either offset_minutes or new_start must be provided")

    fixed_intervals = [
        (_as_utc(b.scheduled_start), _as_utc(b.scheduled_end))
        for b in day_blocks
        if not b.flexible
    ]
    placed_start, placed_end = _resolve_non_overlapping_slot(
        desired_start, duration, fixed_intervals
    )

    adjustments: list[ScheduleAdjustment] = []
    if placed_start != target_start_utc or placed_end != target_end_utc:
        adj = ScheduleAdjustment(
            schedule_block_id=target.id,  # type: ignore[arg-type]
            old_start=target_start_utc,
            old_end=target_end_utc,
            new_start=placed_start,
            new_end=placed_end,
            reason=reason,
        )
        session.add(adj)
        adjustments.append(adj)
        target.scheduled_start = placed_start
        target.scheduled_end = placed_end
        if target.status == BlockStatus.PENDING.value:
            target.status = BlockStatus.RESCHEDULED.value
        session.add(target)

    # Occupied intervals start with all fixed blocks plus the shifted target block.
    occupied: list[tuple[datetime, datetime]] = [*fixed_intervals, (placed_start, placed_end)]

    # Cascade subsequent flexible blocks on the same day if they overlap occupied intervals.
    other_flexible = [b for b in day_blocks if b.flexible and b.id != target.id]
    for block in other_flexible:
        b_start_utc = _as_utc(block.scheduled_start)
        b_end_utc = _as_utc(block.scheduled_end)
        b_duration = b_end_utc - b_start_utc
        new_b_start, new_b_end = _resolve_non_overlapping_slot(
            b_start_utc, b_duration, occupied
        )
        occupied.append((new_b_start, new_b_end))
        if new_b_start != b_start_utc or new_b_end != b_end_utc:
            cascade_adj = ScheduleAdjustment(
                schedule_block_id=block.id,  # type: ignore[arg-type]
                old_start=b_start_utc,
                old_end=b_end_utc,
                new_start=new_b_start,
                new_end=new_b_end,
                reason=reason or f"Cascaded from block {target.id}",
            )
            session.add(cascade_adj)
            adjustments.append(cascade_adj)
            block.scheduled_start = new_b_start
            block.scheduled_end = new_b_end
            if block.status == BlockStatus.PENDING.value:
                block.status = BlockStatus.RESCHEDULED.value
            session.add(block)

    session.commit()
    session.refresh(target)
    for adj in adjustments:
        session.refresh(adj)
    return target, adjustments


def _merge_intervals(
    intervals: list[tuple[datetime, datetime]],
) -> list[tuple[datetime, datetime]]:
    """Merge overlapping or adjacent [start, end) intervals."""
    if not intervals:
        return []
    sorted_intervals = sorted(intervals, key=lambda pair: (pair[0], pair[1]))
    merged: list[tuple[datetime, datetime]] = [sorted_intervals[0]]
    for start, end in sorted_intervals[1:]:
        prev_start, prev_end = merged[-1]
        if start <= prev_end:
            merged[-1] = (prev_start, max(prev_end, end))
        else:
            merged.append((start, end))
    return merged


def _format_window_label(
    gap_start_local: datetime,
    gap_end_local: datetime,
    today_local: date,
) -> str:
    """Format an open window in Asia/Dhaka for human-readable display."""
    day_prefix = (
        "Today" if gap_start_local.date() == today_local else gap_start_local.strftime("%a")
    )
    minutes = int((gap_end_local - gap_start_local).total_seconds() // 60)
    return (
        f"{day_prefix} {gap_start_local.strftime('%H:%M')}–"
        f"{gap_end_local.strftime('%H:%M')} BDT ({minutes}m open)"
    )


def find_open_study_windows(
    session: Session,
    *,
    start_date: date | None = None,
    days_ahead: int = 3,
    min_duration_minutes: int = 45,
) -> list[tuple[datetime, datetime, str]]:
    """Find contiguous free windows (>= min_duration_minutes) in schedules/templates."""
    settings = get_settings()
    now_local = datetime.now(settings.tz)
    base_day = start_date or now_local.date()
    today_local = now_local.date()
    min_delta = timedelta(minutes=max(15, min_duration_minutes))

    windows: list[tuple[datetime, datetime, str]] = []
    for offset in range(max(1, days_ahead)):
        day = base_day + timedelta(days=offset)
        day_start_local = datetime.combine(day, time(8, 0), tzinfo=settings.tz)
        day_end_local = datetime.combine(day, time(23, 0), tzinfo=settings.tz)

        if start_date is None and day == today_local:
            # Round current local time up to next 15-minute boundary when scanning from now
            minute_rem = now_local.minute % 15
            rounded_now = now_local.replace(second=0, microsecond=0)
            if minute_rem != 0:
                rounded_now += timedelta(minutes=15 - minute_rem)
            if rounded_now > day_start_local:
                day_start_local = rounded_now

        if day_start_local + min_delta > day_end_local:
            continue

        blocks = get_day_blocks(session, day)
        busy_utc: list[tuple[datetime, datetime]] = []
        if blocks:
            for block in blocks:
                if block.status in {BlockStatus.SKIPPED.value, BlockStatus.MISSED.value}:
                    continue
                busy_utc.append((_as_utc(block.scheduled_start), _as_utc(block.scheduled_end)))
        else:
            templates = session.exec(
                select(RoutineTemplate).where(
                    RoutineTemplate.is_active == True,  # noqa: E712
                    RoutineTemplate.day_of_week == day.weekday(),
                )
            ).all()
            for tmpl in templates:
                t_start = datetime.combine(day, _parse_hhmm(tmpl.start_time), tzinfo=settings.tz)
                t_end = datetime.combine(day, _parse_hhmm(tmpl.end_time), tzinfo=settings.tz)
                busy_utc.append((t_start.astimezone(UTC), t_end.astimezone(UTC)))

        window_start_utc = day_start_local.astimezone(UTC)
        window_end_utc = day_end_local.astimezone(UTC)
        clamped_busy = [
            (max(window_start_utc, s), min(window_end_utc, e))
            for s, e in busy_utc
            if e > window_start_utc and s < window_end_utc
        ]
        merged_busy = _merge_intervals(clamped_busy)

        cursor = window_start_utc
        for b_start, b_end in merged_busy:
            if b_start - cursor >= min_delta:
                label = _format_window_label(
                    cursor.astimezone(settings.tz),
                    b_start.astimezone(settings.tz),
                    today_local,
                )
                windows.append((cursor, b_start, label))
            if b_end > cursor:
                cursor = b_end

        if window_end_utc - cursor >= min_delta:
            label = _format_window_label(
                cursor.astimezone(settings.tz),
                window_end_utc.astimezone(settings.tz),
                today_local,
            )
            windows.append((cursor, window_end_utc, label))

    return windows


def schedule_flexible_study_block(
    session: Session,
    *,
    skill_name: str,
    duration_minutes: int = 45,
    start_at: datetime | None = None,
) -> ScheduleBlock:
    """Create a flexible study ScheduleBlock in the requested or earliest open window."""
    settings = get_settings()
    duration = timedelta(minutes=max(15, min(240, duration_minutes)))

    if start_at is not None:
        desired_start_utc = _local_to_utc(start_at)
        local_day = desired_start_utc.astimezone(settings.tz).date()
        day_blocks = get_day_blocks(session, local_day)
        occupied = [
            (_as_utc(b.scheduled_start), _as_utc(b.scheduled_end))
            for b in day_blocks
            if b.status not in {BlockStatus.SKIPPED.value, BlockStatus.MISSED.value}
        ]
        start_utc, end_utc = _resolve_non_overlapping_slot(
            desired_start_utc, duration, occupied
        )
    else:
        open_windows = find_open_study_windows(
            session,
            days_ahead=3,
            min_duration_minutes=duration_minutes,
        )
        if open_windows:
            start_utc = open_windows[0][0]
            end_utc = start_utc + duration
        else:
            tomorrow_morning = datetime.combine(
                _local_today() + timedelta(days=1),
                time(9, 0),
                tzinfo=settings.tz,
            )
            start_utc = tomorrow_morning.astimezone(UTC)
            end_utc = start_utc + duration

    block = ScheduleBlock(
        routine_template_id=None,
        title=f"Skill Study: {skill_name.strip()}",
        category="study",
        scheduled_start=start_utc,
        scheduled_end=end_utc,
        status=BlockStatus.PENDING.value,
        priority=4,
        flexible=True,
    )
    session.add(block)
    session.commit()
    session.refresh(block)
    return block
