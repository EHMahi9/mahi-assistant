from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from backend.app.connectors.telegram_bot import telegram_bot
from backend.app.core.config import get_settings
from backend.app.core.scheduler import create_scheduler
from backend.app.domains.habits.routes import router as habits_router
from backend.app.domains.inbox.routes import router as inbox_router
from backend.app.domains.jobs.routes import router as jobs_router
from backend.app.domains.schedule.routes import router as schedule_router
from backend.app.domains.skills.routes import router as skills_router


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncGenerator[None, None]:
    """Manage background scheduler and Telegram bot lifecycle."""
    settings = get_settings()
    scheduler = create_scheduler() if settings.SCHEDULER_ENABLED else None
    if scheduler is not None:
        scheduler.start()
    if settings.SCHEDULER_ENABLED:
        await telegram_bot.start()
    try:
        yield
    finally:
        if settings.SCHEDULER_ENABLED:
            await telegram_bot.stop()
        if scheduler is not None:
            scheduler.shutdown(wait=False)


app = FastAPI(
    title="Mahi Personal Assistant",
    version="0.1.0",
    description="Local-first proactive personal assistant API.",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:3000",
        "http://127.0.0.1:3000",
        "http://localhost:3001",
        "http://127.0.0.1:3001",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(schedule_router)
app.include_router(habits_router)
app.include_router(inbox_router)
app.include_router(skills_router)
app.include_router(jobs_router)


@app.get("/health", tags=["health"])
def health_check() -> dict[str, str]:
    """Basic liveness endpoint."""
    return {"status": "ok"}
