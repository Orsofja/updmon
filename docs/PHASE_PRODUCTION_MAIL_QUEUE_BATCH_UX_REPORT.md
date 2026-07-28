# Mail Preparation Batch UX

## Scope

This local checkpoint improves the user path after email drafts are created:

- prepared drafts open as a named batch page;
- the page shows a four-step workflow: drafts, review, confirmation, queue;
- a compact batch summary shows active emails, recipients and attachments;
- the next expected action is described from the current batch state;
- a compact email table appears before the full HTML/plain-text previews;
- uniform batches show one detailed email sample instead of repeating every full email body;
- all email fingerprints remain present as hidden confirmation fields, so compact display does not weaken stale-preview protection;
- confirmed emails can be selected for queueing from the batch page;
- the confirm button is disabled when there is nothing left to confirm;
- the primary batch actions are available near the top of the page as well as in the sticky bottom action bar;
- the next-step callout is visually highlighted;
- the queue action is labelled in user-facing terms as "put for sending" and warns that it is the last UI step before automatic processing when mail safety switches allow it;
- queueing remains a separate action from confirmation and still requires permission.

## Safety

The change is UI and view-context only. It does not:

- change SMTP/Brevo settings;
- start or stop `mail_worker`;
- send emails;
- change queue semantics;
- create migrations or new models;
- store full email content in logs.

## Acceptance

- After draft preparation, the user sees where they are in the process and can confirm reviewed emails.
- For a batch with many emails from the same template, the curator reviews the recipient table and one representative message sample instead of scrolling through many repeated full bodies.
- After confirmation, the user sees that the next step is putting messages for sending, not another confirmation, and that this can let the system start SMTP transfer when safety switches allow it.
- Queue controls appear only for users with the existing queue permission.
- The UI avoids internal worker terminology for curators and managers, while the underlying queue still uses the existing server-side validation and `mail_worker` safeguards.
- The page remains usable on narrow screens through the existing table scroll and responsive workflow grid.

## Follow-up: Email Log Sending Actions

The closing UI pass also aligned the email log with the same user-facing flow:

- single-row and bulk actions now use the same email-log path;
- row actions no longer send the user back to the batch page;
- queue/sending copy uses "put for sending" wording instead of making the action look like confirmed delivery;
- emergency stop errors say that new emails are not put for sending;
- the email log avoids visible `Worker` wording in curator-facing labels;
- the bulk action shows a selected-count hint and keeps the submit button disabled until at least one email is selected.

## Verification

- `python manage.py check`: OK.
- `python manage.py makemigrations --check --dry-run`: no changes detected.
- production Compose config validation with `--no-interpolate`: OK.
- targeted communication queue/UI tests: 77 tests OK for `CommunicationQueueTests` after the email-log follow-up.
- targeted communication queue/UI tests: 85 tests OK before the email-log follow-up.
- full test suite: 355 tests OK.
- `git diff --check`: OK.
- diff scan: no secrets, `.env`, real addresses, message IDs, local artifacts, dumps or exported files added. The only ZIP-related match is the safe template field name `zip_filename`.
