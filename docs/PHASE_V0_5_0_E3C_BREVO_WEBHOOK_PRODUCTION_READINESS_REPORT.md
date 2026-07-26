# Phase v0.5.0 E3C.1 — Brevo Webhook Production Readiness

## Scope

E3C.1 prepares the already implemented Brevo transactional webhook for a later
production connection. This checkpoint remains local-only:

- no Brevo webhook registration;
- no VPS, Nginx, DNS, Cloudflare or production `.env` changes;
- no real SMTP send;
- no permanent mail worker start;
- no manual correction of previous pending delivery records.

The three earlier controlled-send messages remain a truthful historical check
from the period before webhook delivery events were connected.

## Existing Foundation

The project already had:

- endpoint `/webhooks/brevo/transactional/`;
- `BREVO_WEBHOOK_ENABLED` feature flag;
- HTTP Basic Auth backed only by environment variables;
- JSON request validation and body-size limits;
- correlation by opaque `X-Mailin-custom` token only;
- delivery event history and idempotent fingerprints;
- recipient suppression for hard bounce, invalid address and spam complaint;
- journal display of SMTP state, delivery state and latest delivery event.

## Changes In E3C.1

Added `unsubscribed` as a supported Brevo transactional event.

Business rule:

- `unsubscribed` is stored as a delivery/communication event;
- it is visible in the mail journal through the existing delivery event history;
- it marks the email as requiring review;
- it does not mean the message was delivered;
- it does not create permanent suppression;
- it does not automatically block future queueing;
- it does not change the SMTP submission state;
- it does not downgrade an already delivered message.

The model choices now include `unsubscribed` for `EmailDeliveryEvent.event_type`.
The generated migration only updates field choices and does not add, remove or
rewrite stored business data.

## Supported Events

Local processing now covers:

- `delivered` -> delivered;
- `deferred` -> delayed;
- `soft_bounce` -> delayed;
- `hard_bounce` -> hard bounced plus suppression;
- `invalid_email` -> invalid plus suppression;
- `spam` -> complaint plus suppression;
- `blocked` -> blocked by provider, no suppression;
- `error` -> delayed diagnostic state;
- `unsubscribed` -> review-required event, no suppression.

Marketing events such as `opened`, `unique_opened`, `click` and `clicked`
remain ignored for communication analytics.

## Security

E3C.1 keeps the previously agreed protections:

- webhook secrets remain environment-only;
- Basic Auth credentials are not stored in the database;
- raw payload, IP, full headers and secrets are not stored;
- matching does not use recipient e-mail, subject, client, time or message-id;
- unknown tokens create safe unmatched events only;
- repeated events reuse the existing fingerprint and do not repeat side effects.

## Local Acceptance Focus

The updated tests cover:

- `unsubscribed` is processed as a supported event;
- `unsubscribed` requires review;
- `unsubscribed` does not create suppression;
- future queueing is not blocked by `unsubscribed`;
- `unsubscribed` after `delivered` does not downgrade delivery;
- webhook local acceptance includes `unsubscribed`;
- marketing events are still ignored.

## Production Follow-Up

Production connection remains a separate controlled step:

1. set production webhook credentials in server `.env`;
2. enable `BREVO_WEBHOOK_ENABLED=true`;
3. expose the HTTPS URL with trailing slash:
   `/webhooks/brevo/transactional/`;
4. register the URL in Brevo transactional webhook settings;
5. send a new allowlisted test message;
6. verify automatic transition from `Ожидается` to `Доставлено`;
7. verify one negative synthetic event without real clients;
8. confirm no duplicate events on replay.

No old pending messages should be edited manually.
