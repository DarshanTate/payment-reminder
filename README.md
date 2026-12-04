# Due — Monthly payment reminders (v2)

A working take-home assignment with a responsive frontend, real user accounts, monthly scheduling, a durable database job queue and an in-app inbox. PostgreSQL is the hosted database; SQLite is available for quick local development. **This is an improved deployable MVP, not a certified million-user production system.**

## VS Code / Windows

Install Python 3.11+ and open this folder in VS Code. In its PowerShell terminal:

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m uvicorn app:app --reload
```

Open **http://127.0.0.1:8000**. Create an account with an email and a password of at least 12 characters. No demo token is needed. Emails are identifiers only: no verification or email messages are sent. Keep the server running; the scheduler starts automatically locally. API docs are at `/docs`; use the same browser after signing in to authenticate API requests with the session cookie.

The frontend is served by Python: **do not use VS Code Live Server**. No Node.js or Docker is needed for this quick local path.

## Try it

1. Create a reminder with today's local due day and a time two minutes in the future; use zero advance days.
2. Wait for the inbox notification. At midnight, choose the next local day instead.
3. Edit or pause a reminder. Use the payment-month selector and mark a payment paid; the paid state remains after refresh.
4. Try a second account in an incognito window to check isolation.
5. Read the worker indicator and expand Delivery status to inspect outcomes.

Notifications appear in the website inbox. They are generated even when the browser is closed if the worker remains running, but this version does not alert a closed browser or send email/SMS/push.

## Tests and deterministic demo

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe demo.py
```

The demo uses a temporary database and simulated clock. It shows duplicate prevention and retry without waiting for a real date. Test-only demo bearer tokens are enabled explicitly inside test/demo code and cannot be used in hosted production mode. The actual UI uses cookie sessions.

For PostgreSQL integration tests, set `TEST_DATABASE_URL` to a test database. The suite creates an isolated random `test_*` schema and recreates only that schema between tests. It needs permission to create/drop schemas; never provide your application production credentials. Delete the leftover `test_*` schema after a test run if using a persistent test database.

## PostgreSQL locally with Docker

Copy `.env.example` to `.env`, set a URL-safe random `POSTGRES_PASSWORD`, then:

```powershell
docker compose up --build -d
```

Open **http://localhost:8000** (use this exact host for the configured origin). Compose starts PostgreSQL, the web app and a separate worker. Database data lives in a named volume; `docker compose down -v` removes it.

## Deployment

Read **DEPLOY.md**. `render.yaml` describes an always-on web service, worker and PostgreSQL database. It uses paid plans; review the host's cost summary before deploying. No service has been purchased or published by this task.

## What changed from v1

- PostgreSQL support, pooled connections and `FOR UPDATE SKIP LOCKED` job selection.
- Separate worker deployment rather than relying on web requests to execute reminders.
- Accounts with salted password hashes, HttpOnly expiring sessions, logout, login throttling and same-origin write checks.
- Persistent month-specific paid status, delivery history and worker heartbeat in the UI.
- Repeatable test coverage and explicit boundaries between implemented features and scale proposals.

The old shared `alice`/`bob` prototype data is not attached to newly registered accounts. Use a fresh local database for the new demo, or retain the old one for reference. Do not delete any database you need. New tables are initialized automatically, but this version does not contain a general legacy-data import or schema migration framework.

## Main files

| File | Purpose |
| --- | --- |
| `app.py` | Reminder API, recurrence, queue and worker |
| `database.py` | PostgreSQL pool and SQLite adapter |
| `auth.py` | Accounts, sessions and authentication throttling |
| `static/` | HTML/CSS/JS frontend |
| `tests/test_app.py` | Business logic, security and concurrency tests |
| `DESIGN.md` | Assignment response and million-user reasoning |
| `DEPLOY.md`, `render.yaml` | Hosted deployment instructions and infrastructure definition |
| `VALIDATION*.txt` | Recorded check results |

## Operational boundaries

Hosted mode requires PostgreSQL and an HTTPS `PUBLIC_ORIGIN`, with Secure session cookies. No password recovery, verified email, external notification delivery, billing, account deletion or comprehensive audit system is implemented. Password recovery and ownership verification should use a managed identity service before opening a real consumer service. The application creates its initial schema idempotently; later schema changes need versioned migrations and rollback procedures. Enforce edge rate limits/body limits and configure trusted proxy forwarding before opening registration publicly at scale. Back up and restore-test the database. No million-user performance or availability claim is made.
