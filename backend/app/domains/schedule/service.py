from datetime import UTC, date, datetime, time, timedelta

from sqlalchemy import and_, or_
from sqlalchemy.exc import IntegrityError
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


def _get_overlapping_blocks(
    session: Session,
    start_utc: datetime,
    end_utc: datetime,
) -> list[ScheduleBlock]:
    """Return all schedule blocks overlapping [start_utc, end_utc), ordered by start."""
    stmt = (
        select(ScheduleBlock)
        .where(
            ScheduleBlock.scheduled_end > start_utc,
            ScheduleBlock.scheduled_start < end_utc,
        )
        .order_by(ScheduleBlock.scheduled_start, ScheduleBlock.id)
    )
    return list(session.exec(stmt).all())


def _get_legacy_shifted_template_ids_for_day(
    session: Session,
    day_start_utc: datetime,
    day_end_utc: datetime,
) -> dict[int, ScheduleBlock]:
    """Find legacy (occurrence_date=None) template blocks whose earliest shift was from this day."""
    legacy_blocks = list(
        session.exec(
            select(ScheduleBlock).where(
                ScheduleBlock.routine_template_id.is_not(None),  # type: ignore[union-attr]
                ScheduleBlock.occurrence_date.is_(None),  # type: ignore[union-attr]
            )
        ).all()
    )
    matched: dict[int, ScheduleBlock] = {}
    for block in legacy_blocks:
        if block.id is None or block.routine_template_id is None:
            continue
        earliest_adj = session.exec(
            select(ScheduleAdjustment)
            .where(ScheduleAdjustment.schedule_block_id == block.id)
            .order_by(ScheduleAdjustment.created_at, ScheduleAdjustment.id)
        ).first()
        if earliest_adj is None:
            continue
        orig_start = _as_utc(earliest_adj.old_start)
        if day_start_utc <= orig_start < day_end_utc:
            matched[block.routine_template_id] = block
    return matched


def _infer_legacy_occurrence_date(session: Session, block: ScheduleBlock) -> date:
    """Infer original local occurrence_date for a legacy template-backed ScheduleBlock."""
    if block.occurrence_date is not None:
        return block.occurrence_date
    settings = get_settings()
    if block.id is not None:
        earliest_adj = session.exec(
            select(ScheduleAdjustment)
            .where(ScheduleAdjustment.schedule_block_id == block.id)
            .order_by(ScheduleAdjustment.created_at, ScheduleAdjustment.id)
        ).first()
        if earliest_adj is not None:
            return _as_utc(earliest_adj.old_start).astimezone(settings.tz).date()
    return _as_utc(block.scheduled_start).astimezone(settings.tz).date()


def _backfill_block_occurrence_date_if_missing(
    session: Session,
    block: ScheduleBlock,
) -> None:
    """Populate occurrence_date on a legacy template block if no duplicate row owns that date."""
    if block.routine_template_id is None or block.occurrence_date is not None:
        return
    inferred_day = _infer_legacy_occurrence_date(session, block)
    conflict = session.exec(
        select(ScheduleBlock.id).where(
            ScheduleBlock.routine_template_id == block.routine_template_id,
            ScheduleBlock.occurrence_date == inferred_day,
            ScheduleBlock.id != block.id,
        )
    ).first()
    if conflict is None:
        block.occurrence_date = inferred_day
        session.add(block)


def _get_day_materialized_template_ids(session: Session, day: date) -> set[int]:
    """Return routine_template_ids already materialized for day (including legacy/shifted rows)."""
    day_start_utc, day_end_utc = _utc_day_bounds(day)
    existing_stmt = select(ScheduleBlock.routine_template_id).where(
        ScheduleBlock.routine_template_id.is_not(None),  # type: ignore[union-attr]
        or_(
            ScheduleBlock.occurrence_date == day,
            and_(
                ScheduleBlock.occurrence_date.is_(None),  # type: ignore[union-attr]
                ScheduleBlock.scheduled_start >= day_start_utc,
                ScheduleBlock.scheduled_start < day_end_utc,
            ),
        ),
    )
    template_ids = {tid for tid in session.exec(existing_stmt).all() if tid is not None}
    legacy_shifted = _get_legacy_shifted_template_ids_for_day(session, day_start_utc, day_end_utc)
    template_ids.update(legacy_shifted.keys())
    return template_ids


def materialize_day(session: Session, target_date: date | None = None) -> list[ScheduleBlock]:
    """Idempotently materialize active RoutineTemplates for target_date into UTC blocks."""
    day = target_date or _local_today()
    settings = get_settings()
    existing_template_ids = _get_day_materialized_template_ids(session, day)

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
            occurrence_date=day,
            title=tmpl.title,
            category=tmpl.category,
            scheduled_start=start_local.astimezone(UTC),
            scheduled_end=end_local.astimezone(UTC),
            status=BlockStatus.PENDING.value,
            priority=tmpl.priority,
            flexible=tmpl.flexible,
        )
        try:
            with session.begin_nested():
                session.add(block)
                session.flush()
            created = True
        except IntegrityError:
            # Concurrent materialization already inserted this (routine_template_id, day).
            continue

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


_CASCADEABLE_STATUSES = frozenset({
    BlockStatus.PENDING.value,
    BlockStatus.RESCHEDULED.value,
})
_IMMOVABLE_FLEXIBLE_STATUSES = frozenset({
    BlockStatus.COMPLETED.value,
    BlockStatus.IN_PROGRESS.value,
})
_NON_BLOCKING_STATUSES = frozenset({
    BlockStatus.SKIPPED.value,
    BlockStatus.MISSED.value,
})


class NoOpenStudyWindowError(ValueError):
    """Raised when no collision-free open study window is found in the search horizon."""


class ShiftUndoConflictError(ValueError):
    """Raised when undoing a shift would collide with existing blocks or newer changes."""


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


def _intervals_overlap(
    start_a: datetime,
    end_a: datetime,
    start_b: datetime,
    end_b: datetime,
) -> bool:
    """Return True if two half-open UTC intervals [start, end) overlap."""
    return _as_utc(start_a) < _as_utc(end_b) and _as_utc(end_a) > _as_utc(start_b)


def _has_interval_overlap(
    start: datetime,
    end: datetime,
    occupied: list[tuple[datetime, datetime]],
) -> bool:
    """Return True if [start, end) overlaps any interval in occupied."""
    return any(_intervals_overlap(start, end, occ_s, occ_e) for occ_s, occ_e in occupied)


def _resolve_non_overlapping_slot(
    start: datetime,
    duration: timedelta,
    occupied: list[tuple[datetime, datetime]],
) -> tuple[datetime, datetime]:
    """Advance start past any colliding occupied interval while preserving duration."""
    candidate_start = _as_utc(start)
    merged_occupied = _merge_intervals([(_as_utc(s), _as_utc(e)) for s, e in occupied])
    for occ_start, occ_end in merged_occupied:
        candidate_end = candidate_start + duration
        if _intervals_overlap(candidate_start, candidate_end, occ_start, occ_end):
            candidate_start = occ_end
    return candidate_start, candidate_start + duration


def shift_block(
    session: Session,
    block_id: int,
    offset_minutes: int | None = None,
    new_start: datetime | None = None,
    reason: str | None = None,
) -> tuple[ScheduleBlock, list[ScheduleAdjustment]]:
    """Shift a flexible block across days without colliding or moving completed blocks."""
    target = session.get(ScheduleBlock, block_id)
    if target is None:
        raise LookupError(f"ScheduleBlock {block_id} not found")
    if not target.flexible:
        raise ValueError("Cannot shift a non-flexible (fixed) schedule block")
    if target.status == BlockStatus.COMPLETED.value:
        raise ValueError("Cannot shift a completed schedule block")

    settings = get_settings()
    target_start_utc = _as_utc(target.scheduled_start)
    target_end_utc = _as_utc(target.scheduled_end)
    duration = target_end_utc - target_start_utc
    if offset_minutes is not None:
        desired_start = target_start_utc + timedelta(minutes=offset_minutes)
    elif new_start is not None:
        desired_start = _local_to_utc(new_start)
    else:
        raise ValueError("Either offset_minutes or new_start must be provided")

    _backfill_block_occurrence_date_if_missing(session, target)

    dest_start_day = desired_start.astimezone(settings.tz).date()
    dest_end_day = (desired_start + duration).astimezone(settings.tz).date()
    window_start_utc, _ = _utc_day_bounds(dest_start_day)
    _, window_end_utc = _utc_day_bounds(max(dest_start_day, dest_end_day) + timedelta(days=1))

    window_blocks = _get_overlapping_blocks(session, window_start_utc, window_end_utc)

    def _build_occupied(blocks: list[ScheduleBlock]) -> list[tuple[datetime, datetime]]:
        intervals: list[tuple[datetime, datetime]] = []
        for b in blocks:
            if b.id == target.id:
                continue
            if not b.flexible and b.status not in _NON_BLOCKING_STATUSES:
                intervals.append((_as_utc(b.scheduled_start), _as_utc(b.scheduled_end)))
            elif b.flexible and b.status in _IMMOVABLE_FLEXIBLE_STATUSES:
                intervals.append((_as_utc(b.scheduled_start), _as_utc(b.scheduled_end)))
        return intervals

    occupied = _build_occupied(window_blocks)
    placed_start, placed_end = _resolve_non_overlapping_slot(
        desired_start, duration, occupied
    )

    # If collision resolution pushed target past our initial window, expand and re-check.
    while placed_end > window_end_utc:
        next_end_day = placed_end.astimezone(settings.tz).date() + timedelta(days=1)
        _, next_window_end_utc = _utc_day_bounds(next_end_day)
        if next_window_end_utc <= window_end_utc:
            break
        window_end_utc = next_window_end_utc
        window_blocks = _get_overlapping_blocks(session, window_start_utc, window_end_utc)
        occupied = _build_occupied(window_blocks)
        placed_start, placed_end = _resolve_non_overlapping_slot(
            desired_start, duration, occupied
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

    # Occupied intervals start with immovable blocks plus the placed target block.
    occupied.append((placed_start, placed_end))

    # Cascade only non-completed, non-terminal flexible blocks in the destination window.
    cascade_candidates = [
        b
        for b in window_blocks
        if b.flexible and b.id != target.id and b.status in _CASCADEABLE_STATUSES
    ]
    seen_candidate_ids = {b.id for b in cascade_candidates if b.id is not None}
    idx = 0
    while idx < len(cascade_candidates):
        block = cascade_candidates[idx]
        idx += 1
        b_start_utc = _as_utc(block.scheduled_start)
        b_end_utc = _as_utc(block.scheduled_end)
        b_duration = b_end_utc - b_start_utc
        new_b_start, new_b_end = _resolve_non_overlapping_slot(
            b_start_utc, b_duration, occupied
        )
        while new_b_end > window_end_utc:
            next_end_day = new_b_end.astimezone(settings.tz).date() + timedelta(days=1)
            _, next_window_end_utc = _utc_day_bounds(next_end_day)
            if next_window_end_utc <= window_end_utc:
                break
            extra_blocks = _get_overlapping_blocks(session, window_end_utc, next_window_end_utc)
            window_end_utc = next_window_end_utc
            occupied.extend(_build_occupied(extra_blocks))
            for extra in extra_blocks:
                if (
                    extra.flexible
                    and extra.id != target.id
                    and extra.id not in seen_candidate_ids
                    and extra.status in _CASCADEABLE_STATUSES
                ):
                    seen_candidate_ids.add(extra.id)
                    cascade_candidates.append(extra)
            new_b_start, new_b_end = _resolve_non_overlapping_slot(
                b_start_utc, b_duration, occupied
            )

        occupied.append((new_b_start, new_b_end))
        if new_b_start != b_start_utc or new_b_end != b_end_utc:
            _backfill_block_occurrence_date_if_missing(session, block)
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


def undo_shift_adjustments(
    session: Session,
    adjustment_ids: list[int],
) -> tuple[list[ScheduleBlock], list[ScheduleAdjustment]]:
    """Safely undo a shift batch after verifying no newer edits or slot collisions exist."""
    unique_ids: list[int] = list(dict.fromkeys(adjustment_ids))
    if not unique_ids:
        raise ValueError("At least one adjustment_id is required.")

    pairs: list[tuple[ScheduleBlock, ScheduleAdjustment]] = []
    seen_block_ids: set[int] = set()
    for adj_id in unique_ids:
        adj = session.get(ScheduleAdjustment, adj_id)
        if adj is None:
            raise LookupError(f"ScheduleAdjustment {adj_id} not found")
        if adj.schedule_block_id in seen_block_ids:
            raise ValueError(
                f"Multiple adjustments for ScheduleBlock {adj.schedule_block_id} "
                "cannot be undone together."
            )
        seen_block_ids.add(adj.schedule_block_id)

        block = session.get(ScheduleBlock, adj.schedule_block_id)
        if block is None or block.id is None:
            raise LookupError(f"ScheduleBlock {adj.schedule_block_id} not found")

        if block.status == BlockStatus.COMPLETED.value:
            raise ShiftUndoConflictError(
                f"Cannot undo shift for completed block '{block.title}'."
            )

        newer_adj = session.exec(
            select(ScheduleAdjustment).where(
                ScheduleAdjustment.schedule_block_id == block.id,
                ScheduleAdjustment.id > adj.id,  # type: ignore[operator]
            )
        ).first()
        if newer_adj is not None:
            raise ShiftUndoConflictError(
                f"Cannot undo shift for '{block.title}': a newer schedule adjustment exists."
            )

        if (
            _as_utc(block.scheduled_start) != _as_utc(adj.new_start)
            or _as_utc(block.scheduled_end) != _as_utc(adj.new_end)
        ):
            raise ShiftUndoConflictError(
                f"Cannot undo shift for '{block.title}': "
                "block times have changed since this adjustment."
            )

        pairs.append((block, adj))

    restored_slots: list[tuple[ScheduleBlock, datetime, datetime]] = [
        (block, _as_utc(adj.old_start), _as_utc(adj.old_end)) for block, adj in pairs
    ]

    # Check pairwise collisions among blocks being restored together.
    for i, (block_a, start_a, end_a) in enumerate(restored_slots):
        for block_b, start_b, end_b in restored_slots[i + 1 :]:
            if _intervals_overlap(start_a, end_a, start_b, end_b):
                raise ShiftUndoConflictError(
                    f"Cannot undo shift: restored slots for '{block_a.title}' "
                    f"and '{block_b.title}' overlap."
                )

    # Check collisions against all other active blocks outside this undo batch.
    min_start = min(s for _, s, _ in restored_slots)
    max_end = max(e for _, _, e in restored_slots)
    nearby_blocks = _get_overlapping_blocks(session, min_start, max_end)
    for other in nearby_blocks:
        if other.id in seen_block_ids or other.status in _NON_BLOCKING_STATUSES:
            continue
        other_start = _as_utc(other.scheduled_start)
        other_end = _as_utc(other.scheduled_end)
        for block, restore_start, restore_end in restored_slots:
            if _intervals_overlap(restore_start, restore_end, other_start, other_end):
                raise ShiftUndoConflictError(
                    f"Cannot undo shift for '{block.title}': "
                    f"restored time collides with '{other.title}'."
                )

    restored_blocks: list[ScheduleBlock] = []
    undo_adjustments: list[ScheduleAdjustment] = []
    for block, adj in pairs:
        assert block.id is not None and adj.id is not None
        restore_start = _as_utc(adj.old_start)
        restore_end = _as_utc(adj.old_end)
        cur_start = _as_utc(block.scheduled_start)
        cur_end = _as_utc(block.scheduled_end)

        prior_adj = session.exec(
            select(ScheduleAdjustment).where(
                ScheduleAdjustment.schedule_block_id == block.id,
                ScheduleAdjustment.id < adj.id,  # type: ignore[operator]
            )
        ).first()

        block.scheduled_start = restore_start
        block.scheduled_end = restore_end
        if block.status == BlockStatus.RESCHEDULED.value and prior_adj is None:
            block.status = BlockStatus.PENDING.value

        undo_adj = ScheduleAdjustment(
            schedule_block_id=block.id,
            old_start=cur_start,
            old_end=cur_end,
            new_start=restore_start,
            new_end=restore_end,
            reason=f"Undo adjustment #{adj.id}",
        )
        session.add(block)
        session.add(undo_adj)
        restored_blocks.append(block)
        undo_adjustments.append(undo_adj)

    session.commit()
    for block in restored_blocks:
        session.refresh(block)
    for u_adj in undo_adjustments:
        session.refresh(u_adj)
    return restored_blocks, undo_adjustments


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


def _collect_day_busy_intervals(
    session: Session,
    day: date,
) -> list[tuple[datetime, datetime]]:
    """Collect active ScheduleBlocks and unmaterialized active RoutineTemplates for a local day."""
    settings = get_settings()
    day_start_utc, day_end_utc = _utc_day_bounds(day)
    blocks = _get_overlapping_blocks(session, day_start_utc, day_end_utc)
    busy_utc: list[tuple[datetime, datetime]] = [
        (_as_utc(block.scheduled_start), _as_utc(block.scheduled_end))
        for block in blocks
        if block.status not in _NON_BLOCKING_STATUSES
    ]

    materialized_template_ids = _get_day_materialized_template_ids(session, day)
    templates = session.exec(
        select(RoutineTemplate).where(
            RoutineTemplate.is_active == True,  # noqa: E712
            RoutineTemplate.day_of_week == day.weekday(),
        )
    ).all()
    for tmpl in templates:
        if tmpl.id is not None and tmpl.id in materialized_template_ids:
            continue
        t_start = datetime.combine(day, _parse_hhmm(tmpl.start_time), tzinfo=settings.tz)
        t_end = datetime.combine(day, _parse_hhmm(tmpl.end_time), tzinfo=settings.tz)
        busy_utc.append((t_start.astimezone(UTC), t_end.astimezone(UTC)))

    return busy_utc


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

        busy_utc = _collect_day_busy_intervals(session, day)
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
    search_days_ahead: int = 3,
) -> ScheduleBlock:
    """Create a flexible study ScheduleBlock in the requested or earliest collision-free window."""
    settings = get_settings()
    duration = timedelta(minutes=max(15, min(240, duration_minutes)))
    clamped_minutes = int(duration.total_seconds() // 60)
    horizon_days = max(1, search_days_ahead)

    if start_at is not None:
        desired_start_utc = _local_to_utc(start_at)
        local_day = desired_start_utc.astimezone(settings.tz).date()
        max_horizon_day = local_day + timedelta(days=horizon_days)
        scanned_end_day = local_day
        occupied = _collect_day_busy_intervals(session, local_day)
        _, window_end_utc = _utc_day_bounds(local_day + timedelta(days=1))
        start_utc, end_utc = _resolve_non_overlapping_slot(
            desired_start_utc, duration, occupied
        )

        while end_utc > window_end_utc or _has_interval_overlap(start_utc, end_utc, occupied):
            next_end_day = end_utc.astimezone(settings.tz).date()
            if next_end_day > max_horizon_day:
                raise NoOpenStudyWindowError(
                    "No collision-free study slot available within the search window."
                )
            while scanned_end_day < next_end_day:
                scanned_end_day += timedelta(days=1)
                occupied.extend(_collect_day_busy_intervals(session, scanned_end_day))
            _, window_end_utc = _utc_day_bounds(scanned_end_day + timedelta(days=1))
            start_utc, end_utc = _resolve_non_overlapping_slot(
                desired_start_utc, duration, occupied
            )

        if _has_interval_overlap(start_utc, end_utc, occupied):
            raise NoOpenStudyWindowError(
                "No collision-free study slot available within the search window."
            )
    else:
        open_windows = find_open_study_windows(
            session,
            days_ahead=horizon_days,
            min_duration_minutes=clamped_minutes,
        )
        chosen: tuple[datetime, datetime] | None = None
        for win_start, _win_end, _label in open_windows:
            cand_start = _as_utc(win_start)
            cand_end = cand_start + duration
            cand_start_day = cand_start.astimezone(settings.tz).date()
            cand_end_day = cand_end.astimezone(settings.tz).date()
            busy = _collect_day_busy_intervals(session, cand_start_day)
            if cand_end_day != cand_start_day:
                busy.extend(_collect_day_busy_intervals(session, cand_end_day))
            if not _has_interval_overlap(cand_start, cand_end, busy):
                chosen = (cand_start, cand_end)
                break

        if chosen is None:
            raise NoOpenStudyWindowError(
                f"No open study window >= {clamped_minutes} minutes found in the next "
                f"{horizon_days} days."
            )
        start_utc, end_utc = chosen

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
