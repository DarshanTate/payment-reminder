# Deploy Due on Render

This guide deploys a working assignment MVP with **PostgreSQL + one web service + one always-on worker**. The supplied Blueprint uses paid plans. Review the price shown by Render before accepting. No deployment has been performed for you.

## Recommended: Blueprint

1. Extract the ZIP and open `payment_reminders` in VS Code. Run locally and verify account creation first.
2. Create a GitHub repository. Upload the **contents** of `payment_reminders` so `render.yaml`, `Dockerfile`, `app.py` and `requirements.txt` are at the repository root. Do not upload `.venv`, `.env`, databases, or cache files.
3. On Render, select **New → Blueprint**, connect GitHub and choose the repository.
4. Review the three resources: `due-reminders-web`, `due-reminders-worker` and `due-reminders-db`. Approve only after checking the cost summary.
5. When asked for `PUBLIC_ORIGIN`, enter the web service's exact HTTPS URL, with no trailing slash. If the final assigned URL is not known yet, use `https://pending.invalid`, then correct it in the web service's **Environment** settings as soon as the final URL is shown and redeploy the web service. Sign-in will not work correctly until the origin matches.
6. Wait for the web and worker deployments to finish. Open the web service URL, create an account and check that the inbox indicator says **Worker active**.
7. Add a reminder two minutes ahead in your timezone. Verify one inbox entry, then verify edit, pause and paid-state behavior. Refresh and restart/redeploy to confirm data persistence.

`DATABASE_URL` is wired from the database to both services automatically. The web service uses `RUN_SCHEDULER=0`; the worker runs `python app.py worker`. Both initialize the same schema safely under a PostgreSQL advisory lock. The app has no paid external API dependency.

After creating accounts for the review, optionally set `ALLOW_REGISTRATION=0` on the web service to close registration. Existing users can still log in. If you add a custom domain, update `PUBLIC_ORIGIN` to that exact origin.

## Manual equivalent

- Create a managed PostgreSQL instance in the same region as the app services.
- Create a Docker web service from the repository. Use its Dockerfile command, `/health` as health check, and set `DATABASE_URL`, `APP_ENV=production`, `PUBLIC_ORIGIN=https://your-exact-host`, `RUN_SCHEDULER=0` and `ALLOW_REGISTRATION=1`.
- Create a Docker background worker from the same repository. Set the same `DATABASE_URL`; set its Docker command to `python app.py worker`.
- Choose always-on compute for dependable scheduled processing. Keep the database private; do not expose credentials in the browser or Git repository.

## Free preview option and its limitations

For a temporary zero-cost review, a free web service can use PostgreSQL and `RUN_SCHEDULER=1` without a separate worker. However, Render free web services sleep after 15 minutes without inbound traffic, so reminders cannot run on time while asleep. Free Render PostgreSQL currently expires after 30 days. The app's catch-up policy also deliberately skips stored occurrences more than 24 hours late. This option is a preview, not a reliable reminder service. Do not describe a sleeping deployment as always-on.

## Troubleshooting

- **Startup says PostgreSQL/origin required:** set `DATABASE_URL` and an HTTPS `PUBLIC_ORIGIN` on the hosted web service.
- **Cross-origin writes rejected:** the address in your browser must exactly match `PUBLIC_ORIGIN`, including scheme and any port.
- **Worker delayed:** check the worker logs, database URL and running state; the UI marks a heartbeat older than 30 seconds delayed.
- **Login works locally but not on HTTP hosting:** production cookies require HTTPS.
- **Old demo-token login fails:** expected; create an account. Shared demo tokens are no longer the deployed sign-in method.
- **No external alert:** this build writes in-app notifications only; there is no email/SMS/push adapter.
- **Database errors:** verify database availability, connection limit, private network region and service credentials. Each process uses a pool of up to 10 connections; provision accordingly before adding replicas.

## What remains before a real consumer launch

Use managed identity or implement verified email/password recovery, external notifications with consent, versioned migrations, database backups and restore drills, edge abuse controls, alerting, retention and deletion policies. Load-test concentrated first-of-month bursts and provider failures. The included tests do not substitute for these launch checks.

Sources checked for this guide:
- https://render.com/docs/blueprint-spec
- https://render.com/docs/background-workers
- https://render.com/docs/free
