# Explain this solution confidently

## One-minute overview

“I store monthly rules and the next execution time in the database. The scheduler claims due rows in bounded batches, creates a unique monthly job and advances the schedule in one transaction. Workers recheck the reminder and payment state, then commit an inbox notification with job completion. PostgreSQL row locks prevent competing workers from processing the same work. The API handles account ownership, input validation, idempotent creation and version-checked edits. The UI supports the full reminder flow. The build can run with PostgreSQL and a separate worker, but one million users is a design target to benchmark, not something this demo proves.”

## Why these choices?

- **Why not cron per user?** Durable rules are easier to edit and batch-query than millions of cron definitions.
- **Why not add 30 days?** Monthly dates and daylight saving changes are calendar rules, not fixed intervals.
- **Why PostgreSQL rather than SQLite when hosted?** Row-level locking and multiple concurrent writers. SQLite remains a convenient local-development path.
- **Why no Redis/SQS in the build?** A transactional jobs table is adequate for proving the workflow and avoids a second infrastructure dependency. Introduce a separate queue when benchmarks show the need.
- **What is an outbox?** A committed record of work to publish to another system. It closes the “saved in DB but not queued” failure window; duplicate publication remains possible.
- **Exactly once?** The current inbox and job completion are atomic in one DB transaction. An external send cannot be made atomic with the database, so use leases/idempotency and explain residual duplicates.
- **What about simultaneous edit and send?** They lock the reminder. An edit committed before delivery is checked suppresses stale work; a completed delivery remains in history.
- **Why a worker instead of FastAPI BackgroundTasks?** Reminder work must survive request completion and server restarts. It belongs in a persistent queue and independent process.
- **What breaks on free sleeping hosting?** No code runs while asleep, so scheduled processing is delayed. PostgreSQL preserves the schedules but cannot make a stopped worker execute.
- **Is it a complete consumer app?** No. Email/push, verified ownership/recovery, migration operations and scale benchmarking remain. It is a realistic assignment MVP.

Review `schedule`, `deliver`, `create`, `owned` and `transaction` before the interview. Be candid about AI assistance, and only claim knowledge you can explain without reading generated text.
