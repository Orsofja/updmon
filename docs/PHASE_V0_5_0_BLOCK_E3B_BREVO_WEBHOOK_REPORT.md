# v0.5.0 Block E3B - Brevo Transactional Webhook Endpoint

## Scope

Block E3B adds a local, publicly routable HTTP endpoint for future Brevo
transactional webhook delivery events.

This block does not include:

- Brevo webhook registration;
- production `.env` changes with real credentials;
- VPS, Cloudflare, DNS or Nginx changes;
- real webhook requests;
- real e-mail sending;
- mail worker startup;
- push, tag or release commit.

## Endpoint

Route:

- `/webhooks/brevo/transactional/`

Behavior:

- no Django login or session is required;
- only this view is `csrf_exempt`;
- only `POST` is accepted when enabled;
- endpoint is hidden from the application menu;
- when `BREVO_WEBHOOK_ENABLED=false`, it responds with `404`;
- no network requests are made by the handler.

The documented URL intentionally includes the trailing slash. Production setup
must use this exact URL to avoid POST redirects.

Future production exposure must be HTTPS-only. This block does not add a TLS
application component; HTTPS remains the responsibility of the approved
production reverse-proxy/Cloudflare setup.

## Configuration

Added empty/safe environment variables to examples:

- `BREVO_WEBHOOK_ENABLED=false`;
- `BREVO_WEBHOOK_USERNAME=`;
- `BREVO_WEBHOOK_PASSWORD=`;
- `BREVO_WEBHOOK_MAX_BODY_BYTES=65536`.

Webhook username/password are read only from environment settings. They are not
stored in the database, admin UI, user UI, reports or logs.

## Authentication

The endpoint uses an HTTP credential check compatible with Brevo protected
webhooks.

Security properties:

- when the endpoint is enabled but username or password is empty, requests are
  still rejected;
- empty Basic Auth credentials cannot match an empty webhook configuration;
- webhook usernames containing `:` are rejected because Basic Auth uses
  `username:password`;
- missing, malformed and invalid credentials return `401`;
- Basic Auth base64 is decoded strictly, and unsupported schemes, extra header
  parts and invalid UTF-8 return `401`;
- unknown username and wrong password produce the same safe response;
- credentials are compared with a constant-time helper;
- the `Authorization` header is not persisted by application code;
- secret values and lengths are not shown in UI/admin.

## Request Validation

Validation order when endpoint is enabled:

- wrong method: `405`;
- missing or invalid Basic Auth: `401`;
- declared Content-Length above the configured limit: `413`, before body JSON
  parsing;
- empty body: `400`;
- wrong Content-Type: `415`;
- `application/json; charset=utf-8` is accepted;
- body actually larger than `BREVO_WEBHOOK_MAX_BODY_BYTES`: `413`;
- invalid JSON or non-object JSON: `400`;
- missing event field: `400`.

Only normalized fields needed by the E3A delivery-event service are used.
Additional payload fields are ignored. Raw payload, provider IP address and full
headers are not stored.

`X-Mailin-custom` is accepted only as a limited JSON string in the expected
format containing an opaque `correlation_token`. Dict/array values, malformed
JSON, empty tokens and overlong values are rejected. Top-level
`correlation_token` and other alternative payload fields are not forwarded to
the matcher.

## Event Mapping

Accepted delivery events:

- `delivered`;
- `soft_bounce`;
- `deferred`;
- `hard_bounce`;
- `invalid_email`;
- `blocked`;
- `spam`;
- `error`.

Ignored marketing or unrelated events return `200` and do not create delivery
history:

- `opened`;
- `unique_opened`;
- `click`;
- `clicked`;
- `unsubscribed`;
- unsupported event names.

The endpoint delegates accepted events to the existing provider-neutral E3A
service. Primary matching remains only by opaque correlation token from
`X-Mailin-custom`; no matching by e-mail, subject, client, time or message-id is
performed.

## Responses

Safe response behavior:

- new event: `200`;
- duplicate event: `200`;
- ignored marketing event: `200`;
- unknown correlation token: `200`, stored as unmatched diagnostic event;
- internal temporary error: `500`.

Responses do not reveal whether a token, message or client exists.

## Local Acceptance

Synthetic local HTTP tests covered:

- `delivered`;
- `deferred`;
- `deferred -> delivered`;
- `hard_bounce`;
- repeated `delivered`;
- unknown correlation token;
- marketing event;
- invalid authorization.
- oversized body;
- artificial internal error.

No real test e-mail was sent and no external network connection was used.

## Tests

Targeted communication tests:

- `120 passed`.

Full test suite:

- `263 passed`.

Covered scenarios:

- endpoint disabled by default;
- Basic Auth success path;
- endpoint remains closed when enabled with empty credentials;
- empty Basic Auth cannot match empty config;
- username with colon is rejected;
- missing, malformed, invalid, unsupported-scheme, extra-part and invalid-UTF-8
  Basic Auth;
- constant-time comparison helper;
- `POST` and `GET` behavior;
- Content-Type validation, including `application/json; charset=utf-8`;
- empty, oversized and invalid body;
- declared and actual body-size limits;
- oversized body rejected before JSON parsing;
- JSON array instead of object;
- each supported delivery event;
- duplicate event;
- replay without duplicate side effects through E3A idempotency;
- unknown token;
- ignored marketing events;
- extra fields ignored;
- strict limited `X-Mailin-custom` format;
- too long values sanitized by E3A service;
- no matching by e-mail, subject, message-id or alternative token fields;
- old messages without correlation token are not matched by message-id;
- safe `500` on internal processing error;
- no secrets, raw payload or full headers in stored delivery data;
- safe small responses that do not reveal whether a token/message/client exists;
- no network calls from endpoint code.

## Checks

- `python manage.py check`: OK
- `python manage.py makemigrations --check --dry-run`: OK, no changes detected
- production Compose validation with project `updmon` and `--no-interpolate`: OK
- targeted communication tests: OK
- full test suite: OK
- `git diff --check`: OK
- secret/artifact scan: OK

## Open Notes Before E3C

- Public endpoint exists locally but remains disabled by default.
- Brevo is not configured to call it.
- Production `.env` must not receive real webhook credentials until the
  deployment plan is separately approved.
- Future endpoint exposure through VPS/Cloudflare/Nginx requires a separate
  controlled step.
