# v0.5.0 Block E1 - Provider-neutral SMTP Backend

## Scope

Block E1 adds provider-neutral SMTP backend code, configuration and safety checks for the existing mail queue.

This block does not include:

- Brevo connection;
- real SMTP credentials;
- external test messages;
- DNS, Cloudflare, VPS or production `.env` changes;
- automatic production worker startup;
- release tag or push.

## Starting Point

Initial checkpoint:

- `1cffe1d456e6b2d62d1c5f4acbdf6fb64675a499`
- `v0.5.0 Block D update packages and ZIP attachments`

Read-only diagnostics confirmed:

- existing `file` and `locmem` backends were present;
- `EmailChannel` stores channel metadata and an environment prefix, not SMTP secrets;
- Block D package snapshots and ZIP integrity checks were already in place;
- `mail_worker` remains behind the `mail` Compose profile.

## Implemented

### Backends

Supported backend modes are now:

- `file`
- `locmem`
- `smtp`

`file` and `locmem` behavior is preserved by regression tests.

The SMTP backend is generic and uses Python `smtplib`; it contains no Brevo-specific code.

### Configuration

New non-secret settings:

- `EMAIL_SMTP_RECIPIENT_ALLOWLIST`
- `SMTP_HOST`
- `SMTP_PORT`
- `SMTP_USERNAME`
- `SMTP_PASSWORD`
- `SMTP_USE_TLS`
- `SMTP_USE_SSL`
- `SMTP_TIMEOUT`

Example files were updated with empty or disabled values only.

`SMTP_USE_TLS=true` and `SMTP_USE_SSL=true` at the same time is rejected.

### Sender Headers

Prepared emails snapshot sender headers from server configuration:

- `EMAIL_FROM_NAME`
- `EMAIL_FROM_ADDRESS`
- `EMAIL_REPLY_TO`

Approved current values remain:

- `From: Baltikons <baltikon@baltikon.lv>`
- `Reply-To: baltikon@baltikon.lv`

### SMTP Safety Checks

Before SMTP processing, the queue validates:

- backend is allowed;
- `EMAIL_SENDING_ENABLED=true`;
- emergency stop is disabled;
- SMTP configuration is valid;
- recipient is in `EMAIL_SMTP_RECIPIENT_ALLOWLIST` when allowlist is set;
- hourly and daily queue limits;
- email was claimed from queue and is in `sending`;
- channel is active;
- no previous successful send attempt exists;
- immutable email snapshot is intact;
- ZIP attachment snapshot exists when a package is attached;
- ZIP exists and matches SHA-256;
- attached package is not revoked, expired or age-blocked.

Allowlist validation is performed before opening an SMTP connection. When an
allowlist is configured, any other recipient is blocked without a network
attempt.

### Error Classification

SMTP errors are classified as:

- SMTP 4xx and timeouts: temporary failure with retry eligibility;
- SMTP 5xx and authentication/configuration errors: permanent/configuration failure;
- disconnect after DATA / unknown post-submission outcome: `submission_unknown`,
  displayed as `Результат отправки неизвестен`, not treated as delivery and
  not retried automatically.

Manual retry from `submission_unknown` requires a separate
`updates.retry_test_email` permission or superuser status, plus explicit user
confirmation of duplicate-send risk.

### Stored Technical Data

`EmailSendAttempt` now stores safe SMTP diagnostics:

- backend;
- attempt number;
- timing;
- SMTP response code;
- sanitized SMTP response;
- message id;
- MIME SHA-256.

SMTP password and full credentials are not stored in models, admin, logs, snapshots, migrations or test fixtures.

Configuration and authentication failures become permanent failures. They do
not create an infinite retry loop.

## Migration

New migration:

- `updates.0019_emailsendattempt_smtp_response_and_more`

It adds:

- `EmailSendAttempt.smtp_response_code`
- `EmailSendAttempt.smtp_response`
- `OutgoingEmail.Status.SUBMISSION_UNKNOWN`
- `EmailSendAttempt.AttemptResult.SUBMISSION_UNKNOWN`

The migration was applied to the local development database only.

## Tests

Targeted communication tests:

- 90 passed

Full test suite:

- 233 passed

Covered scenarios:

- provider-neutral SMTP mock without network;
- file backend regression;
- locmem backend regression;
- TLS/SSL validation;
- disabled sending;
- emergency stop;
- recipient allowlist;
- allowlist blocks before SMTP client creation;
- SMTP processing rechecks emergency stop;
- SMTP processing rechecks hourly and daily limits;
- SMTP processing rechecks immutable snapshot;
- SMTP processing rechecks absence of previous successful attempt;
- SMTP 4xx temporary failure;
- SMTP 5xx permanent failure;
- authentication error sanitization;
- `submission_unknown` display label and terminal behavior;
- manual retry for unknown submission result only with permission and explicit risk confirmation;
- queue limits;
- two workers do not claim the same email;
- ZIP attachment snapshot and SHA-256 through fake SMTP;
- SMTP processing rechecks package status, ZIP SHA-256 and age before connection;
- no secrets in saved errors or `UserActionLog`;
- approved From/Reply-To from server configuration.

## Checks

- `python manage.py check`: OK
- `python manage.py makemigrations --check --dry-run`: OK
- `docker compose --profile mail -p updmon -f docker-compose.prod.yml config`: OK
- `docker compose -p updmon -f docker-compose.prod.yml config --services`: OK, normal services are `db`, `web`
- `docker compose -p updmon -f docker-compose.prod.yml --profile mail config --services`: OK, adds `mail_worker`
- full test suite: OK

## Security Notes

- SMTP credentials are read only from environment settings.
- No SMTP password is stored in DB models.
- No SMTP password is exposed in Django admin fields.
- No SMTP password is written to `UserActionLog`.
- No external SMTP connection was made during tests; the SMTP client was mocked.
- `mail_worker` remains disabled by default and requires the `mail` Compose profile.
- Production Compose without the `mail` profile does not include the
  `mail_worker` service in the normal startup path.

## Open Notes Before Block E2

- Brevo credentials are not configured.
- No real SMTP acceptance message has been sent.
- Before real SMTP acceptance, production `.env` values and allowlist should be reviewed manually.
- E1 is kept as a separate local checkpoint. Tag and push are intentionally out of scope.
