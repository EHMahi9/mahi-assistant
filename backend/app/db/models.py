"""Central model registry for Alembic autogenerate discovery."""

from backend.app.domains.habits.models import (  # noqa: F401
    ActivityLog,
    CheckInPrompt,
    FoodLog,
)
from backend.app.domains.schedule.models import (  # noqa: F401
    RoutineTemplate,
    ScheduleAdjustment,
    ScheduleBlock,
)
