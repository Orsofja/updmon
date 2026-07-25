# Phase v0.5.0 Block E4C — End-to-End Local Email Composer Acceptance

Date: 2026-07-25

## Scope

Block E4C implemented and verified the local end-to-end preparation flow:

1. select client and unique e-mail address;
2. select published active e-mail template;
3. select published active update digest;
4. optionally select an update package only for a manual-update template;
5. create one personal draft per client/e-mail pair;
6. preview each generated letter;
7. edit an individual letter;
8. confirm immutable letter snapshots;
9. stop before queueing and sending.

SMTP, Brevo, webhook registration, production `.env`, VPS, Nginx, DNS, Cloudflare, tag and push were not touched.

## Code Changes

Added `updates.prepare_email` as a separate permission for local e-mail preparation. It is independent from queue/send permissions.

Added preview freshness validation:

- confirmation now uses a preview fingerprint;
- the fingerprint includes the immutable current letter content plus current client record, published template/digest/package/server sender context;
- changing the published template, digest, package ZIP metadata, recipient, client record or server sender settings after preview blocks confirmation until a fresh preview is opened;
- changing a working template or digest draft without publishing a new immutable version does not invalidate preview;
- the confirmed immutable fingerprint used by queue validation remains unchanged.

Added preparation idempotency:

- repeated POST/double click with the same preparation token opens the already created batch;
- duplicate personal drafts are not created.

Package rules:

- a ZIP package can be selected only for `MANUAL_UPDATE` templates;
- ordinary reminders do not auto-attach an active package;
- package status, e-mail usability, age and SHA-256 are rechecked when confirming;
- confirmed `OutgoingEmailAttachment` snapshots are immutable and preserve ZIP metadata.

Access rules:

- admin/staff or users with `updates.prepare_email` can prepare, preview, edit and confirm;
- users without this permission receive 403 for prepare/edit/confirm;
- curators cannot access another user’s prepared batch or e-mail by direct URL/POST parameter;
- queueing remains a separate action guarded by the existing queue permission.

UI updates:

- preparation form now stores an idempotency token;
- template/digest/package selectors show clearer version labels;
- queue controls are hidden for users without queue permission;
- preview backend text now depends on the configured backend and does not call preview/confirmation a send action.

## Migration

New migration:

- `updates.0021_alter_outgoingemail_options`

Purpose:

- adds `prepare_email` model permission for `OutgoingEmail`.

No data migration is included.

## Automated Tests

Targeted E4C tests:

- `updates.tests.test_communications.CommunicationPreparationTests`
- Result: 25 tests OK.

Full Django test suite:

- Result: 317 tests OK.

Additional covered scenarios include:

- one draft per selected unique e-mail;
- invalid e-mail fragments excluded from preparation;
- user without preparation permission cannot prepare/edit/confirm;
- ordinary reminder rejects ZIP package and does not auto-attach one;
- manual-update template creates a ZIP attachment snapshot on confirmation;
- cancelled e-mail does not block confirmation of remaining previewed e-mails;
- stale preview after changed template version, digest version, package checksum, recipient, client record, From or Reply-To blocks confirmation;
- working draft changes without publishing a new version do not invalidate preview;
- confirmed snapshots preserve subject, HTML, plain text, recipient, From/Reply-To, template version, digest version and ZIP attachment metadata;
- repeated confirmation does not create a second attachment snapshot;
- two addresses of one client create two separate letters with separate individual snapshots;
- repeated POST with the same token reuses the existing batch;
- confirmed letters are not queued or submitted by E4C.

## Visual Acceptance

Temporary local synthetic records were created only for UI screenshots:

- synthetic client;
- two `example.test` addresses;
- synthetic published template;
- synthetic published update digest;
- synthetic local user with preparation permission.

After screenshots, all synthetic DB records were deleted. Real local package ID 6 and controlled SMTP history were not deleted or changed.

Additional cleanup confirmation:

- synthetic `UpdatePackage` and `UpdatePackageFile`: 0;
- synthetic ZIP packages: 0;
- E4C `OutgoingEmailRecipient`, `OutgoingEmailAttachment`, `EmailSendAttempt`, `EmailDeliveryEvent`, `CommunicationPreparationBatch` and `UserActionLog`: 0;
- E4C synthetic user: 0;
- project `var/update_packages` contains no E4C/synthetic ZIP artifacts.

Screenshots:

- `docs/screenshots/phase_v0_5_0_e4c/e4c_prepare_desktop_1366.png`
- `docs/screenshots/phase_v0_5_0_e4c/e4c_preview_desktop_1366.png`
- `docs/screenshots/phase_v0_5_0_e4c/e4c_preview_mobile_430.png`
- `docs/screenshots/phase_v0_5_0_e4c/e4c_individual_edit_desktop_1366.png`
- `docs/screenshots/phase_v0_5_0_e4c/e4c_preview_after_edit_desktop_1366.png`
- `docs/screenshots/phase_v0_5_0_e4c/e4c_confirmed_preview_desktop_1366.png`
- `docs/screenshots/phase_v0_5_0_e4c/e4c_confirmed_preview_mobile_430.png`

Visual checks:

- PNG files are non-empty and readable;
- Russian synthetic text is readable;
- desktop 1366 px has no global horizontal overflow;
- mobile 430 px has no global horizontal overflow;
- preview screens show template version, digest version and attachment state;
- queue action is hidden for the synthetic curator;
- confirmed preview shows `confirmed` state but no queued/submitted/sent state;
- screenshots do not expose SHA-256, preview fingerprint or other low-level technical identifiers on the main user screen.

## Safety Checks

Completed:

- Django check: OK;
- `makemigrations --check --dry-run`: OK, no changes detected;
- production Compose validation with project name `updmon` and profile `mail`: OK;
- `git diff --check`: OK;
- forbidden artifact path scan: OK.

Permission confirmation:

- migration `updates.0021_alter_outgoingemail_options` adds `updates.prepare_email`;
- superuser access works through standard Django privileges;
- staff users do not receive preparation rights automatically;
- curator preparation access must be assigned explicitly;
- `prepare_email` does not grant queue/send permission;
- direct URL/POST tampering with foreign client, batch or e-mail is blocked by server-side checks.

Production note:

- after production migration, assign `updates.prepare_email` explicitly to the curator accounts that should prepare letters.

Local mail safety state after E4C:

- `EMAIL_SENDING_ENABLED=False`;
- `MAIL_EMERGENCY_STOP=True`;
- local backend mode may be `smtp`, but E4C did not queue or send and did not open an SMTP connection.
- E4C queued/sending e-mails: 0;
- E4C send attempts: 0;
- persistent `mail_worker` was not launched.

Scan notes:

- no `.env`, dumps, real XLS/XLSX/XML, `.eml`, ZIP/ANS package files, private storage or production credentials are included;
- matched e-mail strings are test/example addresses or approved sender constants in code/tests;
- SMTP/webhook secret names and test markers appear only as non-secret variable names or synthetic test markers.

## Open Notes

E4C deliberately stops before:

- real queueing;
- real sending;
- permanent `mail_worker`;
- Brevo webhook registration;
- production environment changes.

Next block can start from a confirmed local composer flow and focus on the next agreed communication step.
