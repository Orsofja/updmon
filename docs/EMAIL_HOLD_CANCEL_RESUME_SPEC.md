# Email Hold, Cancel and Resume Spec

This document defines the implemented local "Trash", "Hold" and "Resume" controls for prepared emails.

The feature is implemented locally with explicit workflow changes, a database migration, permissions, audit events and tests.

## Goals

- Let a curator/admin remove an email from the active sending path without deleting history.
- Let a curator/admin postpone an email until a conscious manual resume.
- Make the action available from the email list and batch status view.
- Keep the sending process from picking up held emails.

## Proposed User Actions

### Trash

Label:

- icon: trash;
- text/title: "Cancel email";
- Russian UI: "Отменить".

Meaning:

- the email must not be sent;
- history remains visible;
- snapshots are not deleted;
- action is audited.

Existing mapping:

- use existing `cancelled` status where allowed.

### Hold

Label:

- icon: clock;
- text/title: "Hold sending";
- Russian UI: "Отложить".

Meaning:

- the email is removed from active sending;
- it is visible in a "Held" filter/view;
- it is not processed by the sending process;
- it can be resumed manually later.

Likely new status:

- `held`, label "Отложено".

### Resume Sending

Label:

- icon: play/arrow-up;
- text/title: "Resume sending";
- Russian UI: "Возобновить отправку".

Meaning:

- returns a held email to the valid next active state;
- re-checks safety rules before it can be processed;
- action is audited.

## Proposed State Rules

Allowed to cancel:

- `draft`;
- `previewed`;
- `confirmed`;
- `queued`;
- `temporary_failed`;

Not allowed to cancel automatically:

- `sending`;
- `submitted`;
- `delivered`;
- `permanent_failed`;
- `submission_unknown`, because the earlier transfer result is unknown;
- `suppressed`.

Allowed to hold:

- `previewed`;
- `confirmed`;
- `queued`;
- `temporary_failed`;
- `submission_unknown` only with an explicit warning.

Not useful to hold:

- `draft`, because it is already not active;
- `cancelled`;
- `delivered`;
- `permanent_failed`;
- `suppressed`.

Not allowed to hold:

- `sending`, because the transfer may already be in progress.

Resume target:

- from held after `previewed`: return to `previewed`;
- from held after `confirmed`: return to `confirmed`;
- from held after `queued`: return to `confirmed` first, then require explicit "put for sending" again;
- from held after `temporary_failed`: return to `confirmed`, then require explicit "put for sending" again.
- from held after `submission_unknown`: return to `confirmed`, then require explicit "put for sending" again; normal retry of `submission_unknown` remains a separate permission-protected action.

Implemented storage:

- store `held_from_status`;
- resume uses `held_from_status` to decide the safe return path;
- if `held_from_status` was `queued`, do not resume directly to `queued`; require explicit sending action again.
- when holding `temporary_failed`, active automatic retry markers are disabled so the sending process cannot silently requeue the email.

## Permission Proposal

Reuse:

- `prepare_email` can cancel/hold own prepared emails before sending.

Separate permissions are available for stricter assignment later:

- `hold_email_sending`: can hold emails;
- `resume_held_email`: can resume held emails;

Current risk boundary:

- normal resume from held never resumes directly to `queued`;
- separate explicit retry of `submission_unknown` remains permission-protected because of duplicate risk.

## Audit Events

Implemented `UserActionLog` records:

- email held;
- held email resumed;
- email cancelled;
- resume blocked by suppression/package/snapshot/safety checks.

Metadata:

- `email_id`;
- `batch_id`;
- previous status;
- new status;
- actor ID;
- short reason if supplied.

Do not store:

- full email body;
- raw recipient list;
- SMTP credentials;
- webhook payloads.

## UI Placement

Email list / batch status table:

- row action: "Отменить" for cancel;
- row action: "Отложить" for hold;
- held row action: "Возобновить";
- tooltip/title for every icon.

Filters:

- "Отложено";
- "Отменено";
- "Требует действия" may combine temporary failures, unknown result, held and review-required delivery events.

Batch preview:

- before confirmation: cancel can remain visible;
- after confirmation: the status link opens the batch-specific email log where hold/cancel/resume controls are available;
- avoid making the page visually heavy with many text buttons.

Mobile:

- use text+icon buttons in the card action area;
- keep every action reachable without horizontal scrolling.

## Safety Checks Before Resume

Before an email can become active again:

- user still has portfolio access;
- email is not suppressed;
- immutable snapshot is intact;
- package exists and SHA-256 matches;
- package is not revoked or expired;
- channel is active;
- if putting for sending immediately, mail safety switches and allowlist are checked by existing queue logic.

## Acceptance Criteria

- Held emails are never picked by the sending process.
- Holding a queued email removes it from active processing before it can be claimed.
- Resuming a held queued email does not silently start sending; it requires explicit "put for sending".
- Cancelled emails cannot be sent or resumed.
- Every hold/cancel/resume action is permission-protected and audited.
- Curators cannot affect emails outside their portfolio.
- UI clearly distinguishes cancel, hold and resume.
