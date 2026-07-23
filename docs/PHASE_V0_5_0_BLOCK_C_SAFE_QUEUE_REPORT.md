# Phase v0.5.0 Block C - Safe Queue and Test Backend

## Scope

Block C implements a safe test queue for already confirmed outgoing emails.

Implemented:

- separate confirmed -> queued action: "Поставить в тестовую очередь";
- server-side queue validation;
- safe backend mode validation: only `locmem` and `file` are accepted;
- no SMTP/Brevo code and no external network send path;
- file backend that creates a real UTF-8 multipart MIME `.eml`;
- SHA-256 for generated MIME;
- immutable file artifact path stored on the send attempt;
- one send attempt row per processing attempt;
- management command `process_mail_queue`;
- idempotent queueing of already queued emails;
- PostgreSQL row locking with `select_for_update(skip_locked=True)` for worker claims;
- retry support for temporary failures;
- emergency stop and limit checks;
- communication journal page;
- backend-aware user status labels:
  - file: "Сохранено в тестовый файл";
  - locmem: "Обработано тестовым backend";
  - future smtp: "Передано SMTP";
- authorized `.eml` download endpoint for file backend;
- user action log events for queue, worker claim, submitted, failed and retry events;
- production compose `mail_worker` service under the `mail` profile.

Not implemented in Block C:

- Brevo connection;
- SMTP backend;
- DNS checks;
- real client sending;
- ZIP/file package attachment;
- any change to client "Предупрежден" status;
- VPS, Cloudflare or production `.env` changes;
- release tag or push.

## Configuration

Safe defaults:

- `EMAIL_SENDING_ENABLED=false`
- `EMAIL_BACKEND_MODE=file`
- `MAIL_EMERGENCY_STOP=false`
- `MAIL_FILE_OUTBOX_DIR=` empty by default

Queueing and worker processing require explicit safe configuration:

- `EMAIL_SENDING_ENABLED=true`
- `EMAIL_BACKEND_MODE=file` or `locmem`
- `MAIL_EMERGENCY_STOP=false`
- for file backend: private `MAIL_FILE_OUTBOX_DIR`

Blocked modes:

- `smtp`
- `brevo`
- unknown values

The file backend refuses public locations under `MEDIA_ROOT` or `STATIC_ROOT`.

## Data Model Changes

Migration:

- `updates.0015_alter_outgoingemail_options_and_more`

New/changed fields:

- `OutgoingEmail.confirmed_fingerprint`
- `EmailSendAttempt.backend`
- `EmailSendAttempt.started_at`
- `EmailSendAttempt.finished_at`
- `EmailSendAttempt.worker_id`
- `EmailSendAttempt.result`
- `EmailSendAttempt.mime_sha256`
- `EmailSendAttempt.artifact_path`
- `EmailSendAttempt.can_retry`
- `EmailSendAttempt.next_retry_at`

New permissions:

- `updates.queue_test_email`
- `updates.retry_test_email`
- `updates.download_test_email_file`

## Lifecycle

The file/locmem lifecycle in Block C is:

`confirmed -> queued -> sending -> submitted`

Internal state `submitted` is intentionally preserved. User-facing labels depend
on backend. For file backend, `submitted` is displayed as:

MIME email was successfully generated and saved by the test/file backend.
It does not mean real SMTP submission, delivery, or client contact.

Failure paths:

- `sending -> temporary_failed`
- `sending -> permanent_failed`

Automatic retry is allowed only for temporary failures and respects configured
attempt limits and delay settings.

## Queue Safety

Queueing is allowed only when:

- email is `confirmed`;
- confirmed fingerprint still matches the current snapshot;
- recipient address validates;
- channel is active;
- backend mode is safe;
- sending is explicitly enabled;
- emergency stop is off;
- actor has access to the distribution;
- the email is not already being processed.

Double POST queueing is idempotent for already queued emails.

## Worker

Management command:

```bash
python manage.py process_mail_queue --once
```

Production compose includes `mail_worker` under profile `mail`. It uses the same
image as `web`, waits for healthy PostgreSQL, has `restart: unless-stopped`, and
uses the same Docker log rotation policy as `web`.

## Visual Verification

Synthetic local records were created for visual verification and removed after
the screenshots were captured. Generated `.eml` files were also removed.

Screenshots:

- `docs/v0_5_0_block_c_screenshots/block_c_confirmed_queue_action_desktop.png`
- `docs/v0_5_0_block_c_screenshots/block_c_email_journal_desktop.png`
- `docs/v0_5_0_block_c_screenshots/block_c_temporary_error_desktop.png`
- `docs/v0_5_0_block_c_screenshots/block_c_email_journal_mobile_430.png`

Browser verification confirmed:

- the email journal page opens without server error;
- the desktop journal displays "Сохранено в тестовый файл" for file backend;
- the desktop journal does not display "Передано SMTP" for file backend;
- the mobile journal uses card layout and exposes client, address, status,
  template, time, attempts, backend, error and actions;
- mobile width 430 px has no page-level horizontal overflow;
- confirmed emails expose a separate test queue action;
- submitted file-backend records show the test backend result;
- temporary errors are visible in the journal.

## Tests

Targeted communication tests cover:

- confirmed -> queued;
- draft/previewed queue rejection;
- changed fingerprint rejection;
- double POST/idempotent queueing;
- repeated `--once` without duplicate `.eml`;
- MIME multipart alternative;
- UTF-8 subject/body;
- From, Reply-To and To snapshots;
- absence of CC/BCC;
- sanitized HTML preserved in MIME;
- file backend `.eml` and SHA-256;
- temporary file error and retry;
- submitted retry rejection;
- emergency stop;
- disabled mode;
- smtp backend blocked;
- unknown backend blocked;
- batch limit;
- hourly limit;
- daily limit;
- retry limit ending in `permanent_failed`;
- two worker claims do not create duplicate attempts or duplicate `.eml`;
- emergency stop does not take existing queued mail and resume does not
  duplicate attempts;
- curator permission scope;
- public/path traversal style file path rejection.

Final local verification:

- Django check: OK;
- migration dry-run check: OK;
- production compose config: OK;
- production compose config with `mail` profile: OK;
- full test suite: 194 passed;
- `git diff --check`: OK, with line-ending warnings only;
- synthetic Block C database records removed: OK;
- generated test `.eml` files removed: OK;
- secret scan: no real SMTP/Brevo/password/token/private key values found.

## Open Questions Before Block D

1. Should Block D add template/channel management screens first, or should it
   focus on package file upload and ZIP snapshot preparation?
2. Should queue/retry permissions be granted to curators by default through a
   group, or assigned manually by administrator?
3. Should the production `mail_worker` profile remain manually started until
   SMTP integration is fully accepted?
