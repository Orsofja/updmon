# Production Mail Queue Worker

## Scope

This checkpoint promotes `mail_worker` to a normal production Compose service.

Implemented:

- `mail_worker` is no longer hidden behind the `mail` Compose profile in `docker-compose.prod.yml`;
- the service keeps `restart: unless-stopped`;
- the worker shares the same application image, `.env`, database dependency and private update package volume;
- the worker healthcheck verifies Django can start without requiring mail sending to be enabled;
- the continuous worker process can start while `EMAIL_SENDING_ENABLED=false` or `MAIL_EMERGENCY_STOP=true` and waits safely;
- strict validation remains in place for `process_mail_queue --once` and for actual queue processing.

## Safety Model

The container being up does not mean mail is sent.

Actual processing still requires:

- `EMAIL_SENDING_ENABLED=true`;
- `MAIL_EMERGENCY_STOP=false`;
- a valid configured backend;
- active channel;
- allowlist validation for SMTP, when configured;
- normal queue, retry, attachment and snapshot checks.

When sending is disabled or emergency stop is enabled, the permanent worker stays idle and does not claim queued mail.

## Not Included

This stage does not add the user-facing queue controls yet.

Still separate:

- queue status panel;
- "Поставить в очередь" button;
- cancel/retry UI;
- worker activity dashboard;
- user-facing audit view for queue actions.

## Verification

- Added command-level tests for idle permanent-worker startup and strict `--once` behavior.
- Production Compose config should include `mail_worker` in the default service set.
- `docker compose -p updmon -f docker-compose.prod.yml config --services`: `db`, `mail_worker`, `web`.
- `docker compose -p updmon -f docker-compose.prod.yml config --quiet --no-interpolate`: OK.
- `python manage.py check`: OK.
- `python manage.py makemigrations --check --dry-run`: no changes detected.
- Targeted queue tests: 66 tests OK.
- Full test suite: 344 tests OK.
- `git diff --check`: OK.
