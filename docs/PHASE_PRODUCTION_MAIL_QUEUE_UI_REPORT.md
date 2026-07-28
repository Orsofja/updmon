# Production Mail Queue UI

## Scope

This checkpoint adds the first user-facing queue control layer after enabling the permanent production `mail_worker`.

Implemented:

- queue status panel on the email journal page;
- visible SMTP/backend, queue and delivery counters;
- warning when `EMAIL_SENDING_ENABLED=false` or `MAIL_EMERGENCY_STOP=true`;
- explicit explanation when the current page has no confirmed emails available for queue selection;
- bulk selection of confirmed emails on the current journal page;
- bulk "Поставить в очередь" action;
- single-email queue action for confirmed emails;
- single-email cancel action for queued emails before worker claim;
- retry actions remain permission-protected;
- direct POST to batch queueing now requires `updates.queue_test_email`;
- curator queueing is still limited to the curator portfolio;
- preview page wording now separates confirmation, queueing, SMTP submission and delivery.

## Safety Model

The UI does not edit `.env`, start or stop containers, or change SMTP credentials.

The interface can place confirmed emails into the database queue only when the existing server-side queue validation allows it. Actual sending still depends on:

- `EMAIL_SENDING_ENABLED=true`;
- `MAIL_EMERGENCY_STOP=false`;
- active channel;
- backend configuration;
- allowlist;
- limits;
- immutable snapshots and attachment checks;
- running `mail_worker`.

## Not Included

Still separate:

- changing production mail switches from the UI;
- worker process management from Django;
- full queue dashboard with historical throughput charts;
- manual retry of `submission_unknown` beyond the existing risk acknowledgement flow;
- production deployment report.

## Verification

- `python manage.py check`: OK.
- `python manage.py makemigrations --check --dry-run`: no changes detected.
- production Compose validation with `--no-interpolate`: OK.
- targeted communication queue/UI tests: 71 tests OK after the final spacing refinement.
- full test suite: 349 tests OK after the final selection-clarity refinement.
- browser smoke-check at 1366 px: queue dashboard visible, table view active, no global horizontal overflow.
- browser smoke-check at 430 px: mobile card list active, table hidden, no global horizontal overflow.
- manual local acceptance: status filter works; individual checkboxes work; "Выбрать доступные" bulk selection works; queue button is understandable after the empty-state clarification.
- final spacing refinement: the bulk selection label and its selected-count suffix are non-wrapping, and the queue action panel stacks earlier on narrow screens to keep a clear gap before the queue button.
- manual local acceptance: with `MAIL_EMERGENCY_STOP=true`, queueing is blocked with a clear safety message.
- `git diff --check`: OK.
- diff scan: no `.env`, credentials, real recipient addresses, message IDs, dumps, exports, `.eml`, ZIP/ANS or private storage artifacts added.
