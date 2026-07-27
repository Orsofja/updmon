# UpdMon v0.5.0 - Mail Worker Queue Finalization

## Scope

This local follow-up closes the production SMTP acceptance findings from 2026-07-26/27 without changing Brevo, VPS configuration, DNS, Cloudflare, or production secrets.

The change focuses on queue behavior after real SMTP delivery became available:

- due temporary failures can be returned to the queue automatically by the worker;
- stale `sending` attempts are closed as `submission_unknown`;
- the management command text no longer describes the worker as file/test-only;
- examples document the stale-sending timeout setting.

## Production Finding

The first production controlled-send exposed an infrastructure issue, not an UpdMon or Brevo configuration issue:

- the VPS provider blocked outgoing SMTP traffic by default;
- after the provider removed the block, `smtp-relay.brevo.com:587`, STARTTLS, SMTP authentication, and delivery worked;
- new Brevo webhook events matched current emails and moved delivery state to `delivered`;
- old synthetic and pre-webhook events remained unmatched by design.

## Queue Behavior

### Automatic due retry

When a send attempt ends in `temporary_failed`, the attempt stores `next_retry_at`.

The worker now checks due retry attempts before claiming new queued emails. If the retry is due and still belongs to the latest attempt for that email, the email is returned to `queued` and can be processed by the same worker run.

The consumed attempt is marked `can_retry=false` to prevent two workers from re-queueing the same retry.

### Stale sending recovery

If a worker is interrupted after a send attempt starts, the email can remain in `sending`.

The worker now checks stale started attempts older than `MAIL_STALE_SENDING_SECONDS` and closes them as:

- email status: `submission_unknown`;
- attempt result: `submission_unknown`;
- automatic retry: disabled.

This avoids both a stuck row and an unsafe duplicate send. Manual retry of `submission_unknown` remains a separate, permission-protected action with risk acknowledgement.

Default timeout:

- `MAIL_STALE_SENDING_SECONDS=1800`

Thirty minutes is intentionally conservative: it is far longer than normal SMTP timeout settings but short enough to surface interrupted workers during operations.

## Files Changed

- `.env.example`
- `.env.production.example`
- `config/settings.py`
- `updates/email_queue.py`
- `updates/management/commands/process_mail_queue.py`
- `updates/tests/test_communications.py`
- `docs/PHASE_V0_5_0_MAIL_WORKER_QUEUE_FINALIZATION_REPORT.md`

## Tests Added

- worker requeues a due temporary failure without manual retry;
- worker does not requeue before `next_retry_at`;
- worker marks stale `sending` attempt as `submission_unknown`;
- worker does not touch a recent active `sending` attempt.

## Local Checks

Completed:

- Python syntax check for changed Python files;
- targeted queue tests: `updates.tests.test_communications.CommunicationQueueTests` - 64 tests OK;
- full Django test suite - 339 tests OK;
- `python manage.py check` - OK;
- `python manage.py makemigrations --check --dry-run` - no changes detected;
- production Compose validation with `--no-interpolate --quiet` - OK;
- `git diff --check` - OK.

During the full run one date-sensitive package UI test was corrected to use relative dates. The previous fixed date naturally reached the package expiration boundary on 2026-07-27 and no longer represented the intended test state.

## Production Notes

This change does not start the production worker by itself.

Production still requires a separate operational decision before enabling:

```bash
docker compose -p updmon -f docker-compose.prod.yml --profile mail up -d mail_worker
```

Normal production safety values before controlled operations remain:

- `EMAIL_SENDING_ENABLED=false`;
- `MAIL_EMERGENCY_STOP=true`.

When the worker is deliberately enabled for real operation, it should be monitored together with:

- queued/sending counts;
- temporary/permanent failed counts;
- `submission_unknown` rows;
- Brevo webhook delivery events.
