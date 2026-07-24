# v0.5.0 Block E3A - Delivery Model and Local Event Processing

## Scope

Block E3A implements the local delivery-state model, correlation token,
provider-neutral delivery event processing and address suppression rules.

This block does not include:

- public webhook endpoint;
- Brevo webhook configuration;
- Basic Auth;
- external network requests;
- real e-mail sending;
- production configuration changes;
- VPS, Cloudflare or DNS changes;
- persistent mail worker startup;
- tag, push or release commit.

## SMTP Status vs Delivery Status

The existing `OutgoingEmail.status` semantics remain unchanged:

- `submitted` means SMTP accepted the message;
- `submission_unknown` means SMTP submission outcome is unknown.

Recipient delivery is tracked separately on `OutgoingEmail.delivery_status`:

- `pending`;
- `delivered`;
- `delayed`;
- `hard_bounced`;
- `invalid`;
- `blocked`;
- `complained`.

Delivery events after successful SMTP submission do not use
`temporary_failed`.

## Correlation Token

Each `OutgoingEmail` now has a cryptographically random
`correlation_token`.

Properties:

- unique;
- opaque;
- generated independently from client id, Distr no. and recipient address;
- included in MIME as `X-Mailin-custom`;
- stored in the database;
- protected by the immutable confirmed-email snapshot;
- not shown in ordinary UI or user action logs.

Closing acceptance confirmed that the database unique constraint is active and
that existing local messages received a non-empty unique token during migration.

## Local Delivery Event Service

Implemented provider-neutral local processing in `updates.email_delivery`.

Supported Brevo event types:

- `delivered`;
- `soft_bounce`;
- `deferred`;
- `hard_bounce`;
- `invalid_email`;
- `blocked`;
- `spam`;
- `error`.

Ignored marketing events:

- `opened`;
- `unique_opened`;
- `click`;
- `clicked`;
- `unsubscribed`.

Ignored events are not saved as communication analytics.

## Idempotency and Ordering

Each processed event receives a stable `event_fingerprint`.

Behavior:

- repeated event is ignored without duplicate side effects;
- events may arrive out of order;
- `deferred -> delivered` upgrades status to delivered;
- late `deferred` after delivered is stored but does not downgrade delivery;
- conflicting failure after delivered is stored and marked for review;
- unknown token is stored as unmatched diagnostic event and does not modify any
  unrelated message.

## Suppression

`EmailSuppression` stores active address blocks.

Automatic suppression is created after:

- `hard_bounce`;
- `invalid_email`;
- `spam`.

`blocked` does not create permanent suppression automatically. It is kept as a
warning/review signal.

Suppression is checked before queueing a confirmed e-mail.
E-mail addresses are normalized for suppression lookup, so case differences do
not bypass an active block.

Lifting suppression requires:

- superuser or `updates.lift_email_suppression`;
- mandatory reason;
- `UserActionLog` entry.

## Stored Delivery Data

Stored event fields:

- normalized event type;
- event time;
- provider event id;
- stable event fingerprint;
- provider message id;
- hashed correlation token;
- match status;
- sanitized reason;
- received-at timestamp;
- review flag;
- minimal metadata.

Raw provider payload is not stored. Secrets, authorization data, SMTP
credentials, sender IP addresses and complete mail headers are not stored by
the local event processor.

Provider reasons are sanitized before storage: known SMTP secrets, e-mail
addresses and IP-like values are masked, line breaks are collapsed, and the
stored text is length-limited.

## UI

The mail journal now shows separately:

- SMTP submission state;
- recipient delivery state;
- latest delivery event time;
- safe delivery/problem reason.

Recipient address is masked in the general mail journal.

Visual acceptance was performed against the local development UI:

- desktop 1366 px: mail journal renders without global horizontal overflow;
- mobile 430 px: journal uses readable card-style entries without global
  horizontal overflow;
- delivery states checked visually: delivered, delayed, hard bounce with
  suppressed address note;
- recipient addresses were masked;
- temporary synthetic visual records and temporary screenshots were removed
  after the check.

## Migration

New migration:

- `updates.0020_emailsuppression_alter_outgoingemail_options_and_more`

Applied to the local development database only.

## Tests

Targeted communication tests:

- `104 passed`.

Full test suite:

- `247 passed`.

Covered scenarios:

- unique opaque correlation token;
- database-level token uniqueness;
- existing messages receive unique tokens after migration;
- no personal data in token;
- token immutable after confirmation;
- `X-Mailin-custom` in MIME;
- no e-mail, client id or Distr no. in `X-Mailin-custom`;
- all supported Brevo event types;
- repeated event idempotency;
- database-level duplicate-event protection;
- out-of-order events;
- `deferred -> delivered`;
- late `deferred` after delivered;
- conflicting failure after delivered;
- unknown token;
- unknown token does not match messages by address or subject;
- suppression for hard bounce, invalid address and spam complaint;
- case-insensitive suppression lookup;
- no permanent suppression for provider `blocked`;
- suppressed address cannot be queued;
- suppressed address blocks before SMTP client creation;
- suppression lift requires permission and reason;
- ignored marketing events are not stored;
- ignored marketing events do not change delivery status;
- sanitized and length-limited provider reason;
- no raw payload, secrets, authorization data or full headers in delivery logs.

## Checks

- `python manage.py check`: OK
- `python manage.py makemigrations --check --dry-run`: OK
- production Compose config validation with project `updmon` and
  `--no-interpolate`: OK
- targeted communication tests: OK
- full test suite: OK
- `git diff --check`: OK
- staged secret/artifact scan: OK

## Open Notes Before E3B

- Public webhook endpoint is intentionally absent.
- Brevo webhook is not configured.
- Authentication for a future webhook is not implemented in this block.
- Real provider events should be accepted only after endpoint design and
  security review.
