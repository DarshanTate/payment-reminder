# Monthly payment reminders at one million users

## Product scope

I would let a user create monthly obligations for a cook, cleaner, driver, dog-walker, rent and electricity. Each has a title, optional amount, monthly due day, local reminder time, timezone and an optional advance notice of up to seven days. Users can edit, pause, delete and mark a particular month's obligation paid.

This is a reminder service, not a payment processor. “Paid” means user-confirmed, not bank-verified. Variable electricity amounts may be unknown. The first version sends one reminder per obligation per month. Daily overdue reminders, bank integrations and multiple notification offsets are separate features.

The working build uses an in-app inbox. A real consumer launch also needs an external channel such as opted-in push or email so a closed app can alert the user. That adapter is not included; the queue/worker boundary is the place to add it.

## Capacity: averages are not enough

Assuming all one million users have six obligations gives six million active schedules and six million monthly reminder occurrences. Over 30 days, that is approximately 200,000/day or 2.3/second. Salaries and rent can cluster at 9 AM on the first of the month.

If six million occurrences land in a five-minute delivery window, required processing throughput is approximately 20,000/second. This is an extreme planning scenario, not measured performance. A proposed objective is 99% of inbox reminders available within five minutes of their scheduled time; I would verify it against realistic and worst-case distributions before promising it. External channel receipt needs separate metrics.

At a rough assumed 1 KB per active schedule including indexes, active schedules consume about 6 GB. History grows by millions of rows per month and needs retention/archival. Measure real row/index sizes and distinguish user count from concurrent API request load.

## Architecture and services

Start with a modular application deployed as an API/frontend process and independent worker processes. PostgreSQL is the source of truth and initially also the durable work queue. This avoids an unnecessary cross-system write in the first working implementation.

| Component | Choice and reason |
| --- | --- |
| Frontend | HTML/CSS/JavaScript served by the API; no separate build or CORS setup |
| API | FastAPI; input schemas, documented endpoints and stateless request handlers |
| Database | Managed PostgreSQL; transactions, unique constraints, indexed due queries and row locking |
| Connections | Psycopg pool, up to 10 connections/process; account for the total before scaling replicas |
| Scheduler | Bounded polling of due rows using `FOR UPDATE SKIP LOCKED`; durable calendar rules |
| Queue | PostgreSQL jobs table; scheduling advance and insertion commit together |
| Delivery | Separate worker writes inbox and completion state in one DB transaction |
| Hosting | Always-on web service and worker plus managed Postgres; included Render Blueprint |
| Identity | Implemented salted PBKDF2 passwords and expiring server-side cookie sessions; managed OIDC preferred for a consumer launch |

Redis, Kafka and a cloud queue are not required just because there are one million registered users. If measured contention or provider burst handling requires a separate queue, add an outbox relay and SQS Standard. Commit the outbox record with the schedule update, publish with retry, and use deduplicating consumers. SQS Standard can deliver duplicates; never treat transport as exactly-once processing.

## Data and CRUD

| Table | Important fields and constraints |
| --- | --- |
| `users` | ID, unique email, salt, password hash |
| `sessions` | SHA-256 digest of random session token, user ID, expiry; raw token only in HttpOnly cookie |
| `reminders` | ID, owner, validated rule, version, active/deleted flags, next UTC time, due-period |
| `payments` | Reminder ID, due-period, paid timestamp; unique reminder/period |
| `jobs` | Stable ID, reminder ID, period, rule version, status, attempts, retry time; unique reminder/period |
| `inbox` | Unique job ID, owner, reminder ID, period, message, timestamp |
| `requests` | Owner, idempotency key, body hash and original create response |
| `worker_health` | Last successful worker cycle |

Create validates the rule and calculates the first future occurrence. An idempotency key and stored response prevent duplicate creation on retry. An advisory transaction lock serializes creates for the same owner and enforces a maximum of 100 live/paused reminders per account. The same key with a different body returns 409.

Reads are owner-scoped. Updates lock the reminder, compare versions, replace the configuration, increment the version, recalculate the schedule and cancel pending old-version work. Delete soft-deletes, stops scheduling and cancels unsent work. Payment confirmation locks the same reminder and records only the selected month; future months continue.

The current implementation stores validated rule JSON and canonical UTC ISO timestamps as text for SQLite/PostgreSQL portability. Values written by the application always use UTC and a consistent format. A database-focused production schema should normalize frequently queried business fields and use native timestamp types through versioned migrations.

Indexes cover active due time, owner/ID pagination, pending job availability, session expiry and inbox owner/time. Large histories need partitioning/retention only when measured requirements justify them.

## API choices

| Endpoint | Reason |
| --- | --- |
| `POST /v1/auth/register`, `/login`, `/logout`; `GET /v1/auth/me` | Account lifecycle and revocable seven-day sessions |
| `POST /v1/reminders` | Create with `Idempotency-Key` |
| `GET /v1/reminders?after=...&limit=20` | Owner-scoped cursor pagination; page size at most 100 |
| `GET /v1/reminders/{id}` | Retrieve the owned resource and its current version |
| `PUT /v1/reminders/{id}` | Replace the rule with expected version; `active=false` pauses |
| `DELETE /v1/reminders/{id}` | Version-checked soft deletion |
| `PUT /v1/reminders/{id}/payments/{YYYY-MM}` | Idempotently mark only this monthly obligation paid |
| `GET /v1/payments?period=YYYY-MM` | Persistently display paid state for the selected month |
| `GET /v1/notifications`, `/v1/deliveries` | Bounded recent inbox and delivery state |
| `GET /v1/status` | Authenticated worker freshness indicator |

Example create:

```json
{
  "title": "Cook salary",
  "category": "cook",
  "amount_minor": 500000,
  "currency": "INR",
  "due_day": 5,
  "local_time": "09:00",
  "timezone": "Asia/Kolkata",
  "days_before": 0,
  "active": true
}
```

`500000` integer paise represents INR 5,000. Ownership comes from the authenticated session, never a client-supplied user ID. PUT and DELETE currently use a numeric `If-Match` header and 409 on a stale version; a standardized HTTP contract would instead use quoted ETags and 412 consistently. Recent inbox/delivery APIs cap results; full history would add cursors.

## Scheduling and concurrency

1. Preserve the original monthly due day. Clamp day 29/30/31 to that month's last day, without changing the original rule. A day-31 rule becomes February 28/29, then March 31.
2. Subtract advance days in the local calendar, apply the local reminder time and convert to UTC using an IANA timezone. Keep the due-period separately: January's advance reminder may occur in December.
3. Select the first occurrence strictly after creation/update time. Adding 30 days to a timestamp is not monthly recurrence.
4. Poll every five seconds. In one transaction, lock up to 500 due reminders with `FOR UPDATE SKIP LOCKED`, check whether the period is paid, insert a uniquely keyed job and advance the next run. A rollback loses neither a committed schedule nor its corresponding job.
5. Workers lock eligible jobs and their reminder rows using `FOR UPDATE OF r,j SKIP LOCKED`. They recheck paid status, deletion, active state and version. Inbox insertion and job completion commit together. Another worker skips locked rows; a crash rolls back unfinished work, making it eligible again.

No network call occurs while holding these locks. The current inbox is transactional: this is why no lease is needed for the implemented delivery action. A real external adapter must claim work with an expiring lease, commit the claim, call the provider outside the transaction, then record success only if it still owns that lease. Provider timeouts, 429 and 5xx responses need bounded retry with jitter; permanent errors should stop retrying. Use provider idempotency where offered, but a send-then-crash can still produce duplicate external notifications.

The current retry/dead-letter behavior is tested with explicitly injected failures, not an actual external provider. Pending jobs retry with exponential delay and become dead after five failed attempts. The UI exposes recent status; operator-authenticated redrive and alerts remain future work.

DST policy: first occurrence for an ambiguous time; shift nonexistent time forward by the DST gap. Both have tests. Outage policy: deliver a stored occurrence once if it is at most 24 hours late; otherwise skip it and move directly to the next future occurrence. Do not flood users with every missed month after a long outage. A previously sent monthly notification is not sent again just because its rule changes.

## Validation, errors and security

Validate category, title length, due day 1–31, advance days 0–7, valid `HH:MM`, valid IANA zone, bounded integer amount or null, supported INR currency, and payment period. Limit reminder count and page size. Return 401 for invalid sessions, 404 for missing/unowned resources, 409 for version/idempotency conflicts, 422 for invalid input, 429 for excessive authentication attempts and 503 for temporary database unavailability.

Passwords use a per-account random salt and PBKDF2-HMAC-SHA256 with 600,000 iterations. Session tokens are random, stored only as hashes in the database and issued as HttpOnly/SameSite=Strict cookies, Secure in hosted mode. Cross-origin writes are rejected. Per-account and client-IP authentication throttles reduce brute force; proxy IP trust and general edge rate limiting must be configured by the host. Sessions and old throttle buckets are cleaned by the worker. Email verification, recovery, MFA, comprehensive audit records and account deletion are not implemented; managed identity is a sensible launch extension.

## Operations and the path to one million users

Monitor scheduler lag, oldest pending job, completion latency, retry/dead counts, skipped occurrences, worker heartbeat, API errors, database lock waits and connection use. The build exposes a worker heartbeat and delivery status; it does not provision a full monitoring/alerting stack.

Before promising capacity, load-test six million schedules with realistic month-start concentration, simultaneous edits and payments, concurrent schedulers, crashes and database failover. Benchmark the current per-row query loops and batches; replace them with bulk operations and separate scheduling buckets as evidence requires. Introduce outbox/SQS and external delivery workers when needed. Protect database connection budgets, test backups/restores, use schema migrations and establish history retention. A single small deployment is for assessment, not the million-user capacity configuration.

## What is built versus proposed

Implemented: frontend, accounts/sessions, ownership checks, CRUD, optimistic versions, idempotent create, monthly recurrence, PostgreSQL row locking and pooled connections, SQLite local mode, a durable job queue, in-app delivery, payment history, worker status and separate web/worker deployment configuration.

Proposed before consumer launch: external notifications, managed identity/recovery, versioned schema migrations, operational alerts, retention, disaster-recovery drills, deployment hardening and measured scale capacity. The repository's validation reports describe the checks actually run. No external alerts, live deployment, Docker-build verification or million-user load benchmark is claimed.

## References

- PostgreSQL row locking: https://www.postgresql.org/docs/current/sql-select.html
- Psycopg transaction management: https://www.psycopg.org/psycopg3/docs/basic/transactions.html
- SQS Standard semantics: https://docs.aws.amazon.com/AWSSimpleQueueService/latest/SQSDeveloperGuide/standard-queues.html
- Render deployment model: https://render.com/docs/background-workers

Capacity calculations, product policies and architecture choices above are design assumptions; they are not claims of observed throughput.
