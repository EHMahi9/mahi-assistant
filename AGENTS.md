# AGENTS.md — Mahi Personal Assistant

## Project Overview
Local-first, proactive personal assistant for academic schedule management (DIU routine), habit/food/activity tracking, unified inbox triage (DIU Gmail, Personal Gmail, Telegram, LinkedIn alerts), skill progression, and skill-matched job radar.

## Tech Stack
- **Language:** Python 3.12+
- **Backend:** FastAPI, SQLModel (SQLAlchemy 2.0 + Pydantic v2), Alembic, APScheduler
- **Database:** SQLite locally (`assistant.db`), strictly compatible with PostgreSQL (no SQLite-only raw SQL)
- **Testing:** pytest, httpx, pytest-asyncio
- **Frontend (Phase 5):** Next.js (TypeScript)

## Architecture & Directory Boundaries
All backend code lives under `backend/app/`. Organize business logic into strict domain-driven bounded contexts under `backend/app/domains/`:
- `schedule/` — `routine_templates`, `schedule_blocks`, `schedule_adjustments`, daily materializer, dynamic plan shifter
- `habits/` — `checkin_prompts`, `food_logs`, `activity_logs`, natural-language parser
- `inbox/` — `connected_accounts`, `unified_events`, 2-stage triage engine
- `skills/` — `skill_nodes`, `skill_progress_logs`, next-skill recommender
- `jobs/` — `job_listings`, skill matcher, gap detector

Each domain owns its own `models.py`, `schemas.py`, `service.py`, and `routes.py`.
- Routes must remain thin: validate input, call `service.py`, return typed response schemas.
- Cross-domain reads should go through service functions, not direct cross-domain table mutations.
- External platform integrations live strictly under `backend/app/connectors/`.

## Coding & Data Standards
- **Timezones:** Store all timestamps in UTC in the database. Convert to `Asia/Dhaka` (`UTC+6`) only at the API, notification, or UI boundary.
- **Type Safety:** Use explicit Python type hints everywhere. Avoid `Any` unless strictly necessary.
- **Secrets & Privacy:** NEVER hardcode API keys, OAuth tokens, chat IDs, or personal email addresses. Load all configuration from `.env` via `backend/app/core/config.py`.
- **Database Portability:** Use standard SQLModel/SQLAlchemy types. Store structured lists as JSON strings or portable JSON columns so migrations work on both SQLite and PostgreSQL.

## Workflow & Verification Rules
1. Always propose a brief plan before modifying multiple files.
2. Keep changes scoped to the active phase—do not build future-phase stubs unless requested.
3. Every feature or bug fix MUST include `pytest` unit/integration tests under `backend/tests/`.
4. Never mark a task complete until `pytest` passes with zero errors.