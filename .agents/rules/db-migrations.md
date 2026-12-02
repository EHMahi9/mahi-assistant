---
trigger: model_decision
description: Enforce Alembic migration generation and verification whenever SQLModel database models are created or modified.
---

# Database Migration Rules

Whenever you add, rename, or alter any SQLModel table, column, index, or foreign key under `backend/app/domains/*/models.py`:

1. **Import Registration:** Ensure the new or updated model is imported in `backend/migrations/env.py` (or a central `backend/app/db/models.py` registry) so Alembic autogenerate detects it.
2. **Generate Migration:** Run `alembic revision --autogenerate -m "<concise_snake_case_description>"` from the `backend/` directory.
3. **Inspect Generated File:** Verify the generated migration uses portable types compatible with both SQLite (`render_as_batch=True`) and PostgreSQL.
4. **Verify Upgrade:** Run `alembic upgrade head` against a clean local SQLite database and confirm it completes with zero errors.
5. **No Silent Schema Drift:** Never rely on `SQLModel.metadata.create_all()` in production code paths—Alembic is the single source of truth for schema state.