# Due — Monthly Payment Reminders

A web application for managing monthly staff salaries and household bills, built with FastAPI, PostgreSQL and a lightweight HTML/CSS/JavaScript frontend.

**[Live demo](https://due-reminders-web.onrender.com)** · **[API documentation](https://due-reminders-web.onrender.com/docs)** · **[System design](DESIGN.md)**

## Features

- Create, view, edit, pause and delete reminders for cooks, cleaners, drivers, dog-walkers, rent and electricity.
- Configure monthly due dates, local timezones, optional amounts and advance reminders.
- Mark a selected month's payment as paid without stopping future reminders.
- View in-app notifications, payment status, delivery history and worker health.
- Account-based access with password hashing, expiring sessions and ownership checks.
- Duplicate prevention, version-checked edits and persistent scheduling.

## Run locally

Requires **Python 3.11+**. Open a terminal in the project folder.

### Windows / PowerShell

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m uvicorn app:app --reload
```

### Linux / macOS

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m uvicorn app:app --reload
```

Open **http://127.0.0.1:8000** and create an account with a password of at least 12 characters. The frontend and API share the same server; no frontend build step is needed. SQLite is used locally unless `DATABASE_URL` is set. The scheduler starts automatically and requires the server to remain running.

For a quick demonstration, schedule a reminder two minutes ahead in your timezone with zero advance days. Check the inbox after it becomes due. API documentation is available at `/docs`; sign in through the frontend first to use authenticated endpoints in the same browser.

## How it works

1. Save each monthly rule and its next execution time in UTC.
2. Poll indexed due reminders in batches every five seconds.
3. Create a unique monthly job and advance the schedule in one transaction.
4. Recheck payment and reminder status before writing the inbox notification and completing the job.

PostgreSQL workers use `FOR UPDATE SKIP LOCKED` to avoid claiming the same work concurrently. Calendar calculations handle month-end dates and daylight saving changes. See [DESIGN.md](DESIGN.md) for API choices, error handling and the approach to one million users.

## Tests

```powershell
# Windows
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe demo.py
```

```bash
# Linux / macOS, with the virtual environment active
python -m unittest discover -s tests -v
python demo.py
```

The 28 tests passed against both SQLite and PostgreSQL. They cover ownership, sessions, validation, recurrence, concurrent workers, duplicate requests, cancellation, payments and retries. `demo.py` uses temporary data and a simulated clock.

To run the suite against PostgreSQL, set `TEST_DATABASE_URL` to a dedicated test database with schema creation permissions. Tests use a random `test_*` schema; remove that schema after testing. Do not use production credentials.

## Configuration

| Variable | Purpose |
| --- | --- |
| `DATABASE_URL` | PostgreSQL connection URL; omit for local SQLite |
| `PUBLIC_ORIGIN` | Exact application URL without a trailing slash |
| `APP_ENV` | Set to `production` for hosted mode; requires PostgreSQL and an HTTPS origin |
| `RUN_SCHEDULER` | `1` runs the scheduler within the web process; `0` disables it |
| `ALLOW_REGISTRATION` | `1` enables account creation; `0` closes registration |

For a separate worker, set `RUN_SCHEDULER=0` on the web service and run `python app.py worker` with the same database. `compose.yaml` provides PostgreSQL, web and worker services for local Docker use; configure `POSTGRES_PASSWORD` using `.env.example` first.

## Demo limitations

- Notifications are in-app only; email, SMS and push delivery are not implemented.
- Payments are user-reported; no money is transferred.
- The free Render configuration runs the scheduler inside the web service. Processing pauses when the service sleeps; the free database expires after 30 days.
- Stored occurrences up to 24 hours late are processed; older ones are skipped.
- Password recovery, email verification and versioned schema migrations remain future work.
- One-million-user capacity is a design target, not a measured result. The included deployment is an assessment demo.
