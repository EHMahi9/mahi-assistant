from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from sqlmodel import Session

from backend.app.core.auth import require_owner_auth
from backend.app.core.database import get_session
from backend.app.domains.habits import service
from backend.app.domains.habits.parser import CheckInParser, get_checkin_parser
from backend.app.domains.habits.schemas import (
    ActivityLogRead,
    CheckInCreate,
    CheckInRead,
    CheckInReplyRequest,
    CheckInReplyResponse,
    FoodLogRead,
    HabitsTodaySummary,
)

router = APIRouter(
    prefix="/api/habits",
    tags=["habits"],
    dependencies=[Depends(require_owner_auth)],
)
SessionDep = Annotated[Session, Depends(get_session)]
ParserDep = Annotated[CheckInParser, Depends(get_checkin_parser)]


@router.post(
    "/checkins",
    response_model=CheckInRead,
    status_code=status.HTTP_201_CREATED,
)
def create_checkin(payload: CheckInCreate, session: SessionDep) -> CheckInRead:
    """Create a proactive check-in prompt (manual or test trigger)."""
    prompt = service.create_checkin_prompt(session, payload)
    return CheckInRead.model_validate(prompt)


@router.post("/checkins/{checkin_id}/reply", response_model=CheckInReplyResponse)
def reply_to_checkin(
    checkin_id: int,
    payload: CheckInReplyRequest,
    session: SessionDep,
    parser: ParserDep,
) -> CheckInReplyResponse:
    """Parse and persist a natural-language check-in reply."""
    try:
        prompt, foods, activities, next_action = service.process_checkin_reply(
            session,
            checkin_id=checkin_id,
            raw_response=payload.raw_response,
            parser=parser,
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except service.CheckInAlreadyRespondedError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)
        ) from exc

    return CheckInReplyResponse(
        checkin=CheckInRead.model_validate(prompt),
        food_logs=[FoodLogRead.model_validate(f) for f in foods],
        activity_logs=[ActivityLogRead.model_validate(a) for a in activities],
        recommended_next_action=next_action,
    )


@router.get("/today", response_model=HabitsTodaySummary)
def get_today_habits(session: SessionDep) -> HabitsTodaySummary:
    """Return today's food logs, activity logs, and pending check-ins in Asia/Dhaka."""
    foods, activities, pending = service.get_today_summary(session)
    return HabitsTodaySummary(
        food_logs=[FoodLogRead.model_validate(f) for f in foods],
        activity_logs=[ActivityLogRead.model_validate(a) for a in activities],
        pending_checkins=[CheckInRead.model_validate(c) for c in pending],
    )
