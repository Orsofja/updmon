# Communication Sending Dashboard UI

## Scope

This local UX step adds a dedicated "Управление отправкой" screen for operators.

The screen is read-only by itself. It does not send emails, change mail safety switches, start SMTP, modify Brevo settings or change production configuration.

## User Goal

The operator should be able to understand the sending state without reading a technical queue table first:

- what is ready to put for sending;
- what is already waiting or being processed;
- what has been accepted by SMTP;
- what is delivered;
- what is held, cancelled or needs attention;
- whether safety switches currently block sending.

## Implemented UI

- New route: `/communications/sending/`.
- New navigation item: "Управление отправкой".
- Top state panel with sending enabled/disabled, emergency stop and backend mode.
- Summary cards for:
  - ready confirmed emails;
  - queued emails;
  - currently sending emails;
  - SMTP-accepted emails;
  - held emails;
  - emails requiring attention.
- Recommended next action based on the current queue state.
- Compact "Что требует действия" block for preparations that need review, queueing, resume or problem handling.
- Recent preparation batches with counts and links to:
  - the preparation/review page;
  - the batch-specific sending status page.
- Navigation links now connect the preparation preview, the batch sending status page, the general mail log and the sending dashboard.
- New admin-only technical mail log: `/communications/technical-log/`.
  It shows recent SMTP attempts and webhook delivery events for diagnostics, while the regular action log stays business-focused.

## Safety

- The screen reuses existing queryset scoping, so curators only see emails from their own portfolio.
- It does not expose full recipient addresses.
- It does not introduce new POST actions.
- Existing queue, hold, resume, cancel and retry permissions remain unchanged.
- Existing emergency stop and sending-enabled checks remain server-side protections.
- The client card action log stays business-focused: email preparation, confirmation, queueing, hold/resume and other technical steps are hidden there. Only a delivered email contact summary is shown for client history, with masked recipient and template kind in the action title.
- The technical mail log is available only to staff/superusers and still uses masked recipient addresses.

## Verification

- Targeted communication queue/UI tests passed, including the dashboard action block and navigation links:
  `updates.tests.test_communications.CommunicationQueueTests` - 88 tests OK.
- Full Django test suite passed: 367 tests OK.
- `python manage.py check` passed with no issues.
- `python manage.py makemigrations --check --dry-run` reported no model changes.
- `git diff --check` passed.
- Local browser smoke-check of `/communications/sending/` confirmed that the screen renders, shows the expected sending state cards and has no document-level horizontal overflow at a desktop viewport.
- Delivery event regression passed: the client action log shows the delivered email summary and excludes technical email workflow entries.
- Technical mail log regression passed: staff can inspect SMTP attempts and delivery events, while a regular curator receives 403.
