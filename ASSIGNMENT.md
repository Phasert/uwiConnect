# UWI Connect — student brief

Scenario slug: `uwi-connect`  
Starter version: `0.2.0` (FastStart base)

You inherit a runnable FastStart app with a flawed alumni-reconnect domain API under `/api`. Stakeholder interviews (Phase 1) should surface who the users are and what “done” means; public acceptance criteria live in [`docs/ACCEPTANCE.md`](docs/ACCEPTANCE.md).

## Setup

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env
python manage.py init
python manage.py run
```

Open http://127.0.0.1:5000 — SSR auth shell from FastStart; scenario JSON under `/api`.

## Expectations

1. Run the app, explore the interface and API behaviour, and map behaviour to elicitable requirements.
2. Find and fix defects (boards publish gate, verification, campaigns, notification fan-out, tests).
3. Pay special attention to **notifications** on listing publish and campaign send. The starter's global callback list had inconsistent subjects and audiences; the current Observer implementation is in `app/services/observer.py`, while `app/services/notifications.py` provides inbox queries.
4. Add meaningful tests; shallow starter tests are not enough for a grade.
5. Keep the FastStart layered architecture (routes → services → repositories → models) when you extend or fix behaviour.
6. Use GitHub + Trello for work tracking outside the interview platform.

Private defect manifests and hidden regression tests are instructor-only and are never committed here.
