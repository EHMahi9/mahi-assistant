---
name: verify-slice
description: Run full verification gate (pytest, OpenAPI schema check, and secret leak scan) before completing any vertical slice or phase.
---

# Verify Slice Skill

Run these checks in order from the repository root (`D:\Code\Python\mahi-assistant`) using the active `.venv`:

1. **Run Test Suite:**
   ```powershell
   pytest backend/tests -v