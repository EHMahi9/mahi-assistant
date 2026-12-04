from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from sqlmodel import Session

from backend.app.connectors.diuroutine import sync_diu_routine
from backend.app.core.auth import require_owner_auth
from backend.app.core.database import get_session
from backend.app.domains.schedule import postmortem, service
from backend.app.domains.schedule.models import BlockStatus
from backend.app.domains.schedule.schemas import (
    BlockShiftRequest,
    BlockShiftResponse,
    BlockStatusUpdate,
    DiuRoutineSyncSummary,
    MaterializeRequest,
    RoutineTemplateCreate,
    RoutineTemplateRead,
    ScheduleAdjustmentRead,
    ScheduleBlockRead,
    ShiftUndoRequest,
    ShiftUndoResponse,
    WeeklyPostMortemRead,
    WindowGuardStatus,
    WindowSnapshot,
)
from backend.app.domains.schedule.window_guardian import (
    WindowObserver,
    ZorinWindowObserver,
    evaluate_window_state,
)

router = APIRouter(
    prefix="/api/schedule",
    tags=["schedule"],
    dependencies=[Depends(require_owner_auth)],
)
SessionDep = Annotated[Session, Depends(get_session)]


def get_window_observer() -> WindowObserver:
    """Provide the default Zorin OS window observer (overridable in tests)."""
    return ZorinWindowObserver()


ObserverDep = Annotated[WindowObserver, Depends(get_window_observer)]


@router.post(
    "/templates",
    response_model=RoutineTemplateRead,
    status_code=status.HTTP_201_CREATED,
)
def create_routine_template(
    payload: RoutineTemplateCreate,
    session: SessionDep,
) -> RoutineTemplateRead:
    """Create a new recurring routine template."""
    template = service.create_template(session, payload)
    return RoutineTemplateRead.model_validate(template)


@router.get("/templates", response_model=list[RoutineTemplateRead])
def list_routine_templates(
    session: SessionDep,
    active_only: bool = False,
) -> list[RoutineTemplateRead]:
    """List recurring routine templates."""
    templates = service.list_templates(session, active_only=active_only)
    return [RoutineTemplateRead.model_validate(t) for t in templates]


@router.post("/materialize", response_model=list[ScheduleBlockRead])
def materialize_schedule(
    session: SessionDep,
    payload: MaterializeRequest | None = None,
) -> list[ScheduleBlockRead]:
    """Materialize active routine templates for target_date (defaults to today in Asia/Dhaka)."""
    target_date = payload.target_date if payload else None
    blocks = service.materialize_day(session, target_date=target_date)
    return [ScheduleBlockRead.model_validate(b) for b in blocks]


@router.get("/today", response_model=list[ScheduleBlockRead])
def get_today_schedule(session: SessionDep) -> list[ScheduleBlockRead]:
    """Return today's schedule blocks in Asia/Dhaka ordered by scheduled_start."""
    blocks = service.get_day_blocks(session)
    return [ScheduleBlockRead.model_validate(b) for b in blocks]


@router.post("/blocks/{block_id}/complete", response_model=ScheduleBlockRead)
def complete_schedule_block(
    block_id: int,
    session: SessionDep,
    payload: BlockStatusUpdate | None = None,
) -> ScheduleBlockRead:
    """Mark a schedule block as completed."""
    note = payload.completion_note if payload else None
    try:
        block = service.update_block_status(
            session, block_id, BlockStatus.COMPLETED, completion_note=note
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return ScheduleBlockRead.model_validate(block)


@router.post("/blocks/{block_id}/miss", response_model=ScheduleBlockRead)
def miss_schedule_block(
    block_id: int,
    session: SessionDep,
    payload: BlockStatusUpdate | None = None,
) -> ScheduleBlockRead:
    """Mark a schedule block as missed."""
    note = payload.completion_note if payload else None
    try:
        block = service.update_block_status(
            session, block_id, BlockStatus.MISSED, completion_note=note
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return ScheduleBlockRead.model_validate(block)


@router.post("/blocks/{block_id}/shift", response_model=BlockShiftResponse)
def shift_schedule_block(
    block_id: int,
    payload: BlockShiftRequest,
    session: SessionDep,
) -> BlockShiftResponse:
    """Shift a flexible block and cascade overlapping flexible blocks."""
    try:
        shifted, adjustments = service.shift_block(
            session,
            block_id=block_id,
            offset_minutes=payload.offset_minutes,
            new_start=payload.new_start,
            reason=payload.reason,
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    return BlockShiftResponse(
        shifted_block=ScheduleBlockRead.model_validate(shifted),
        adjustments=[ScheduleAdjustmentRead.model_validate(a) for a in adjustments],
    )


@router.post("/adjustments/undo", response_model=ShiftUndoResponse)
def undo_schedule_shift(
    payload: ShiftUndoRequest,
    session: SessionDep,
) -> ShiftUndoResponse:
    """Undo a prior shift adjustment batch if restored slots are conflict-free."""
    try:
        restored_blocks, undo_adjustments = service.undo_shift_adjustments(
            session,
            adjustment_ids=payload.adjustment_ids,
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except service.ShiftUndoConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    return ShiftUndoResponse(
        restored_blocks=[ScheduleBlockRead.model_validate(b) for b in restored_blocks],
        undo_adjustments=[ScheduleAdjustmentRead.model_validate(a) for a in undo_adjustments],
    )


@router.post("/sync-diu", response_model=DiuRoutineSyncSummary)
async def sync_diu_schedule(session: SessionDep) -> DiuRoutineSyncSummary:
    """Sync weekly DIU class routine into RoutineTemplate rows."""
    result = await sync_diu_routine(session)
    return DiuRoutineSyncSummary(
        added=result.added,
        updated=result.updated,
        deactivated=result.deactivated,
        unchanged=result.unchanged,
        notified=result.notified,
        skipped_empty_fetch=result.skipped_empty_fetch,
    )


@router.get("/postmortem", response_model=WeeklyPostMortemRead)
def get_schedule_postmortem(
    session: SessionDep,
    days: int | None = None,
) -> WeeklyPostMortemRead:
    """Compute cross-domain weekly engineering post-mortem in Asia/Dhaka (clamped 1..90 days)."""
    return postmortem.compute_weekly_postmortem(session, days=days)


@router.post("/window-check", response_model=WindowGuardStatus)
def check_window_guard(
    session: SessionDep,
    observer: ObserverDep,
    payload: WindowSnapshot | None = None,
) -> WindowGuardStatus:
    """Evaluate Flow Mode or off-task Drift from an explicit snapshot or live Zorin observer."""
    snapshot = payload if payload is not None else observer.observe()
    return evaluate_window_state(session, snapshot)
