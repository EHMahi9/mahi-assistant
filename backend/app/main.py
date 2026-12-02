from fastapi import FastAPI

from backend.app.domains.schedule.routes import router as schedule_router

app = FastAPI(
    title="Mahi Personal Assistant",
    version="0.1.0",
    description="Local-first proactive personal assistant API.",
)

app.include_router(schedule_router)


@app.get("/health", tags=["health"])
def health_check() -> dict[str, str]:
    """Basic liveness endpoint."""
    return {"status": "ok"}
