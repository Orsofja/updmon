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

## Follow-up: Batch Status Page Naming

The batch-specific email log is intentionally framed as a delivery/status view, not as another copy of the preparation table:

- the preparation page links to it as "Sending status";
- `?batch=N` opens "Sending status for preparation #N";
- this view is primarily useful after emails are confirmed and put for sending;
- the preparation page remains the primary place to review recipients, content and snapshots before confirmation.

## Hold, Cancel and Resume UX

The closing workflow pass adds explicit per-email controls in the email log and batch-specific status view:

- "Отменить" cancels an email that should not be sent;
- "Отложить" moves an eligible email out of the active sending flow until manual resume;
- held emails use the explicit `held` status and appear in the "Отложено" filter;
- "Возобновить" returns a held email to the safe next user step;
- resuming from `queued`, `temporary_failed` or `submission_unknown` returns to `confirmed`, not directly to active sending;
- holding a `temporary_failed` email disables pending automatic retry markers;
- every hold/resume action is audited in `UserActionLog`;
- actions preserve the current batch/status view after POST.

This keeps the operator in control: after any pause, the email must be explicitly put for sending again before automatic processing can start.

## Follow-up: Preparation and Review Layout Polish

The preparation and review pages were aligned with the polished four-step user path:

- the preparation page now groups recipients and shared email parameters into a two-column layout;
- recipient selection is shown directly in the recipient table instead of a separate long checkbox list;
- the bottom action bar states that "prepare and review" only creates drafts and does not start sending;
- the review page shows a compact recipient table plus one representative email sample for uniform batches;
- the primary confirmation and queue actions stay in a sticky bottom action bar;
- the highlighted next-step panel explains the current action in non-technical terms;
- the queue wording remains "put for sending" and explicitly reminds that putting for sending is not confirmed delivery;
- the responsive layout was smoke-checked at desktop width and at 430 px without global horizontal page overflow.

## Follow-up: Safe Visual Tightening

The next small UX pass tightened the same pages without changing email lifecycle or queue semantics:

- "select all" on the preparation page moved to the recipient card header as `Выбрать все · N`;
- client name and distribution number are combined into one compact recipient-table cell;
- shared email parameters use a denser two-column layout on desktop and a single column on mobile;
- preparation and review tables switch to card-like rows on phone width instead of relying only on horizontal scrolling;
- review table labels now reflect the current stage more clearly, while confirmed-email queue selection still uses the existing server-side flow;
- the email preview iframe has an explicit title for accessibility.

Intentionally deferred to the next interactive UX step:

- selecting only a subset of previewed emails for confirmation;
- deeper per-row preview highlighting and keyboard interaction.

## Follow-up: Review Preview Interaction

The review page now lets the user inspect the representative sample without leaving the batch:

- clicking a row in the preparation table switches the sample metadata, plain text and HTML iframe preview;
- the active row is visually highlighted and marked with `aria-current`;
- row activation also supports keyboard Enter/Space;
- clicking links, buttons, labels or queue checkboxes inside a row does not switch the preview accidentally;
- this is client-side preview switching only: it does not save data, confirm emails, put emails for sending or change statuses.

Still intentionally deferred:

- richer per-recipient comparison tools.

## Follow-up: Partial Confirmation Selection

The review stage now separates preview selection from confirmation action:

- previewed emails have explicit checkboxes for confirmation;
- the bottom action counter updates from the selected previewed emails;
- the confirmation button disables itself when no previewed emails are selected;
- the server confirms only selected previewed emails and leaves unselected previewed emails unchanged;
- unselected previewed emails do not need to submit or pass fingerprint validation during partial confirmation;
- existing full-batch confirmation remains the fallback when an older/simple POST does not include selected confirmation IDs;
- confirmed-email queue selection continues to use the existing `email_ids` flow and is not mixed with preview confirmation.

## Follow-up: Batch Status Clarity

The batch-specific status page now acts as a readable continuation of the same path instead of looking like a generic email log:

- `?batch=N` shows a four-step "preparation -> review -> confirmation -> sending" path;
- the page highlights the current next step in plain language;
- batch counters separate confirmed emails, emails put for sending, SMTP-accepted emails and delivered emails;
- the page explicitly explains that SMTP acceptance is not delivery confirmation;
- warnings about disabled sending or emergency stop stay visible without using technical worker terminology;
- the detailed email table remains available below the summary for filtering, hold/cancel/resume, retry and diagnostics.

## Verification

- migration `updates.0024_alter_outgoingemail_options_outgoingemail_held_at_and_more` created and applied to the local dev database.
- `python manage.py check`: OK.
- `python manage.py makemigrations --check --dry-run`: no changes detected.
- production Compose config validation with `--no-interpolate`: OK.
- targeted communication queue/UI tests after hold/resume implementation: 84 tests OK for `CommunicationQueueTests`.
- targeted communication queue/UI tests after preparation/review layout polish: 84 tests OK for `CommunicationQueueTests`.
- targeted communication queue/UI tests after safe visual tightening: 84 tests OK for `CommunicationQueueTests`.
- browser smoke after safe visual tightening: preparation and batch preview checked at 1366 px and 430 px; no global horizontal overflow, mobile card rows active.
- targeted communication queue/UI tests after row preview interaction: 84 tests OK for `CommunicationQueueTests`.
- browser smoke after row preview interaction: row click changes the displayed sample, keeps queue checkboxes intact, and mobile remains without global horizontal overflow.
- targeted communication queue/UI tests after partial confirmation selection: 87 tests OK, including selected-only confirmation and existing queue UI tests.
- browser smoke after partial confirmation selection: previewed batch checked at 1366 px and 430 px; selected counter, disabled state and mobile card label work as expected.
- targeted communication queue/UI tests after batch status clarity: 86 tests OK for `CommunicationQueueTests`.
- browser smoke after batch status clarity: batch-specific status page checked at 1366 px; four-step path, next-step callout, batch counters and no global overflow confirmed. Mobile layout is covered by responsive CSS and remains for user visual review in the local browser.
- full test suite after batch status clarity: 365 tests OK.
- `git diff --check`: OK, with only CRLF-normalization warnings for edited templates.
- diff/new-file scan: no secrets, `.env`, real addresses, message IDs, local artifacts, dumps or exported files added.
