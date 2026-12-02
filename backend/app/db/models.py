"""Central model registry for Alembic autogenerate discovery."""

from backend.app.domains.habits.models import (  # noqa: F401
    ActivityLog,
    CheckInPrompt,
    FoodLog,
)
from backend.app.domains.inbox.models import (  # noqa: F401
    ConnectedAccount,
    UnifiedEvent,
)
from backend.app.domains.jobs.models import (  # noqa: F401
    ApplicationPacket,
    JobActionApproval,
    JobListing,
    UserProfile,
)
from backend.app.domains.schedule.models import (  # noqa: F401
    RoutineTemplate,
    ScheduleAdjustment,
    ScheduleBlock,
)
from backend.app.domains.skills.models import (  # noqa: F401
    SkillNode,
    SkillProgressLog,
)
