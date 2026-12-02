from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from datetime import datetime

try:
    from mcp.server.mcpserver import MCPServer
except ModuleNotFoundError:  # pragma: no cover - mcp 1.x compatibility fallback
    from mcp.server.fastmcp import FastMCP as MCPServer  # type: ignore[no-redef]

from sqlmodel import Session

from backend.app.core.config import get_settings
from backend.app.core.database import engine
from backend.app.core.firewall import ActionTier, TrustLevel, enforce_action_policy
from backend.app.domains.habits import service as habits_service
from backend.app.domains.habits.models import CheckInChannel, TriggerType
from backend.app.domains.habits.schemas import (
    ActivityLogRead,
    CheckInCreate,
    CheckInRead,
    CheckInReplyResponse,
    FoodLogRead,
    HabitsTodaySummary,
)
from backend.app.domains.inbox import service as inbox_service
from backend.app.domains.inbox.schemas import UnifiedEventRead
from backend.app.domains.jobs import service as jobs_service
from backend.app.domains.jobs.schemas import JobListingRead
from backend.app.domains.schedule import service as schedule_service
from backend.app.domains.schedule.schemas import (
    BlockShiftResponse,
    ScheduleAdjustmentRead,
    ScheduleBlockRead,
)
from backend.app.domains.skills import service as skills_service
from backend.app.domains.skills.schemas import (
    SkillNodeRead,
    SkillProgressCreate,
    SkillProgressRead,
    SkillProgressResponse,
)

SessionScopeFactory = Callable[[], AbstractContextManager[Session]]


@contextmanager
def _default_session_scope() -> Iterator[Session]:
    """Yield a SQLModel session bound to the configured database engine."""
    with Session(engine) as session:
        yield session


_session_scope_factory: SessionScopeFactory = _default_session_scope


@contextmanager
def override_session_scope(factory: SessionScopeFactory) -> Iterator[None]:
    """Temporarily override the MCP server database session factory (for isolated testing)."""
    global _session_scope_factory
    previous = _session_scope_factory
    _session_scope_factory = factory
    try:
        yield
    finally:
        _session_scope_factory = previous


@contextmanager
def _get_session() -> Iterator[Session]:
    """Open a session using the active session scope factory."""
    with _session_scope_factory() as session:
        yield session


def create_mcp_server() -> MCPServer:
    """Construct and register the local read/local-write FastMCP/MCPServer instance."""
    settings = get_settings()
    server = MCPServer(
        name=settings.MCP_SERVER_NAME,
        instructions=(
            "Local-first personal assistant tools for schedule, habits, priority inbox, "
            "skill progression, and matched jobs. External side effects are not exposed here."
        ),
    )

    @server.tool()
    def get_today_schedule() -> list[dict[str, object]]:
        """Return today's schedule blocks in Asia/Dhaka ordered by scheduled_start."""
        enforce_action_policy(ActionTier.READ, TrustLevel.TRUSTED_USER, has_explicit_approval=True)
        with _get_session() as session:
            blocks = schedule_service.get_day_blocks(session)
            return [
                ScheduleBlockRead.model_validate(block).model_dump(mode="json")
                for block in blocks
            ]

    @server.tool()
    def shift_schedule_block(
        block_id: int,
        offset_minutes: int | None = None,
        new_start_iso: str | None = None,
        reason: str | None = None,
    ) -> dict[str, object]:
        """Shift a flexible schedule block by offset_minutes or to new_start_iso (Asia/Dhaka)."""
        enforce_action_policy(
            ActionTier.WRITE_LOCAL, TrustLevel.TRUSTED_USER, has_explicit_approval=True
        )
        parsed_new_start = datetime.fromisoformat(new_start_iso) if new_start_iso else None
        with _get_session() as session:
            shifted, adjustments = schedule_service.shift_block(
                session,
                block_id=block_id,
                offset_minutes=offset_minutes,
                new_start=parsed_new_start,
                reason=reason,
            )
            payload = BlockShiftResponse(
                shifted_block=ScheduleBlockRead.model_validate(shifted),
                adjustments=[ScheduleAdjustmentRead.model_validate(adj) for adj in adjustments],
            )
            return payload.model_dump(mode="json")

    @server.tool()
    def get_today_habits() -> dict[str, object]:
        """Return today's food logs, activity logs, and unanswered check-in prompts."""
        enforce_action_policy(ActionTier.READ, TrustLevel.TRUSTED_USER, has_explicit_approval=True)
        with _get_session() as session:
            foods, activities, pending = habits_service.get_today_summary(session)
            summary = HabitsTodaySummary(
                food_logs=[FoodLogRead.model_validate(food) for food in foods],
                activity_logs=[ActivityLogRead.model_validate(act) for act in activities],
                pending_checkins=[CheckInRead.model_validate(prompt) for prompt in pending],
            )
            return summary.model_dump(mode="json")

    @server.tool()
    def log_habit_checkin(
        raw_response: str,
        checkin_id: int | None = None,
    ) -> dict[str, object]:
        """Parse and log a natural-language habit/food/activity check-in reply locally."""
        enforce_action_policy(
            ActionTier.WRITE_LOCAL, TrustLevel.TRUSTED_USER, has_explicit_approval=True
        )
        with _get_session() as session:
            target_id = checkin_id
            if target_id is None:
                latest = habits_service.get_latest_unanswered_checkin(session)
                if latest is not None and latest.id is not None:
                    target_id = latest.id
                else:
                    created = habits_service.create_checkin_prompt(
                        session,
                        CheckInCreate(
                            trigger_type=TriggerType.SCHEDULED,
                            prompt_text="MCP habit check-in",
                            channel=CheckInChannel.DESKTOP_UI,
                        ),
                    )
                    assert created.id is not None
                    target_id = created.id

            prompt, foods, activities, next_action = habits_service.process_checkin_reply(
                session,
                checkin_id=target_id,
                raw_response=raw_response,
            )
            response = CheckInReplyResponse(
                checkin=CheckInRead.model_validate(prompt),
                food_logs=[FoodLogRead.model_validate(food) for food in foods],
                activity_logs=[ActivityLogRead.model_validate(act) for act in activities],
                recommended_next_action=next_action,
            )
            return response.model_dump(mode="json")

    @server.tool()
    def get_priority_inbox(
        min_urgency: int | None = None,
        unread_only: bool = False,
        limit: int = 20,
    ) -> list[dict[str, object]]:
        """Return prioritized unified inbox events sorted by urgency_score DESC."""
        enforce_action_policy(ActionTier.READ, TrustLevel.TRUSTED_USER, has_explicit_approval=True)
        with _get_session() as session:
            events = inbox_service.list_priority_feed(
                session,
                min_urgency=min_urgency,
                unread_only=unread_only,
                limit=limit,
            )
            return [
                UnifiedEventRead.model_validate(event).model_dump(mode="json")
                for event in events
            ]

    @server.tool()
    def get_next_skill() -> dict[str, object] | None:
        """Recommend the highest-leverage next skill to study based on remote job gaps."""
        enforce_action_policy(ActionTier.READ, TrustLevel.TRUSTED_USER, has_explicit_approval=True)
        with _get_session() as session:
            recommendation = skills_service.recommend_next_skill(session)
            if recommendation is None:
                return None
            return recommendation.model_dump(mode="json")

    @server.tool()
    def log_skill_progress(
        skill_node_id: int,
        summary: str,
        progress_delta: int,
        activity_log_id: int | None = None,
    ) -> dict[str, object]:
        """Log local progress against a tracked skill node."""
        enforce_action_policy(
            ActionTier.WRITE_LOCAL, TrustLevel.TRUSTED_USER, has_explicit_approval=True
        )
        with _get_session() as session:
            node, log_entry = skills_service.log_skill_progress(
                session,
                node_id=skill_node_id,
                payload=SkillProgressCreate(
                    summary=summary,
                    progress_delta=progress_delta,
                    activity_log_id=activity_log_id,
                ),
            )
            response = SkillProgressResponse(
                node=SkillNodeRead.model_validate(node),
                log=SkillProgressRead.model_validate(log_entry),
            )
            return response.model_dump(mode="json")

    @server.tool()
    def list_matched_jobs(
        remote_only: bool = False,
        min_score: int | None = None,
        limit: int = 20,
    ) -> list[dict[str, object]]:
        """List matched job listings ordered by remote priority and match_score DESC."""
        enforce_action_policy(ActionTier.READ, TrustLevel.TRUSTED_USER, has_explicit_approval=True)
        with _get_session() as session:
            jobs = jobs_service.list_jobs(
                session,
                remote_only=remote_only,
                min_score=min_score,
                limit=limit,
            )
            return [JobListingRead.from_model(job).model_dump(mode="json") for job in jobs]

    return server


mcp = create_mcp_server()


def main() -> None:
    """Run the local MCP server over stdio transport."""
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
