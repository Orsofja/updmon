# Email Preparation and Sending User Path

This working checklist describes the intended curator/admin path for preparing and sending reminder emails.

## 1. Select Recipients

Entry points:

- dashboard urgent/update attention lists;
- distributions table with filters and email selection;
- distribution detail page for one client.

User goal:

- choose one or more recipient addresses;
- optionally copy addresses without preparing emails;
- explicitly start email preparation when ready.

Interface expectations:

- selection controls only select recipients;
- preparation is a separate visible action;
- selected recipients are scoped by current portfolio permissions.

## 2. Prepare Drafts

Page:

- `communications/prepare/`

User goal:

- choose template, update digest, update package and channel;
- review recipients before creating drafts;
- create one email per recipient address.

Interface expectations:

- only active published templates/digests are selectable;
- attachment/package choice is explicit;
- draft creation does not send email and does not put anything for sending.

## 3. Review Preparation Batch

Page:

- `communications/batches/<batch_id>/preview/`

User goal:

- understand this is preparation `#N`;
- review recipients and one representative message sample;
- confirm reviewed emails.

Interface expectations:

- visible step path: drafts -> review -> confirmation -> put for sending -> status;
- next action is visually prominent;
- confirmation freezes immutable snapshots;
- confirmation is clearly separate from putting emails for sending;
- batch-specific sending status is a secondary link before emails are put for sending.

## 4. Confirm Emails

Server behavior:

- each email must have a fresh preview fingerprint;
- confirmed emails receive immutable subject/body/recipient/from/reply-to/template/digest/package snapshots;
- attachment snapshot is created once and remains stable.

Interface expectations:

- the user sees how many emails are confirmed;
- the next step becomes "put for sending";
- if something changed after preview, confirmation is blocked with a clear message.

## 5. Put Emails for Sending

Possible pages:

- batch preview page;
- email log / sending status page.

User goal:

- choose confirmed emails;
- put selected emails for sending;
- understand this is not delivery confirmation.

Interface expectations:

- wording uses "put for sending", not "send now" or internal worker terminology;
- submit button is disabled until at least one eligible email is selected;
- emergency stop and disabled sending show clear safety messages;
- user is redirected to a useful status view after the action.

## 6. Track Sending Status

Page:

- `communications/emails/?batch=<batch_id>`

User goal:

- see status for this preparation only;
- distinguish SMTP acceptance from actual delivery;
- see attempts, backend, error and delivery event status.

Interface expectations:

- page title is "Sending status for preparation #N";
- links allow returning to preparation `#N` or the full email log;
- status filters preserve the batch context;
- inaccessible batch IDs do not reveal other portfolios.

## 7. Delivery Events

Source:

- Brevo transactional webhook.

User goal:

- see delivered/deferred/bounced/blocked/spam/unsubscribed outcomes without manual database edits.

Interface expectations:

- `submitted` means SMTP accepted the message;
- `delivered` appears only from delivery event processing;
- problematic delivery events show safe reasons and review markers;
- historical pre-webhook emails are not manually rewritten.

## 8. Hold/Cancel/Resume Controls

Available controls:

- Trash: cancel a prepared email that should not be sent;
- Hold: remove an email from active sending until later;
- Held folder/filter: show postponed emails;
- Resume: return a held email to its valid next step.

Implementation notes:

- `held` is a separate email status;
- cancellation uses existing `cancelled`;
- permissions and audit events are defined;
- held emails must not be picked up by the sending process;
- resuming from `queued`, `temporary_failed` or `submission_unknown` returns to `confirmed`, not directly to active sending;
- putting the email for sending remains a separate explicit action and reuses the existing queue safety checks.

## Acceptance Checklist

- Recipient selection does not auto-start preparation.
- Draft preparation does not send email.
- Batch preview explains the next action.
- Confirmation freezes snapshots and does not queue emails.
- Putting for sending is explicit and permission-protected.
- Safety switches block putting/sending with user-facing wording.
- Batch-specific status page shows only that batch.
- Hold/cancel/resume actions are visible in the batch-specific status page and preserve the current view after POST.
- Held emails are not sent automatically and resume does not skip the "put for sending" step.
- SMTP acceptance and delivery are visibly separate.
- Full delivery status updates through webhook events.
- No interface text exposes internal worker details to curators/managers.
