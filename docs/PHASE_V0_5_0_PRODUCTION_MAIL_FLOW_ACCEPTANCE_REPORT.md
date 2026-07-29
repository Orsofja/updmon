# Phase v0.5.0 Production Mail Flow Acceptance

Date: 2026-07-29

## Scope

This report confirms the production acceptance of the completed mail flow UX, persistent mail worker and Brevo delivery webhook path.

The accepted production path is:

1. prepare email drafts;
2. review recipients and message content;
3. confirm selected emails;
4. put confirmed emails for sending;
5. persistent `mail_worker` processes the queue;
6. Brevo SMTP accepts the message as `submitted`;
7. Brevo transactional webhook matches the delivery event;
8. the email log changes delivery status to `delivered`.

## Deployed Version

- Production was updated from commit `80978c5238f3ef83a6b929d2308cb9c6920fe116`.
- Production was fast-forwarded to commit `ae6ba27d397e8765b0edeef35d9dab972aac2c1b`.
- Docker images for `web` and `mail_worker` were rebuilt successfully.
- Migration `updates.0024_alter_outgoingemail_options_outgoingemail_held_at_and_more` was applied successfully.

## Backup

Before deployment, production backups were created:

- database dump: `/opt/updmon/backups/mail-flow-ux/updmon_db_20260729_184342.dump`;
- protected `.env` backup: `/opt/updmon/backups/mail-flow-ux/env_20260729_184342.backup`.

The database dump was verified as readable. The `.env` contents were not printed.

## Post-Deploy Health

Production services after deployment:

- `db`: healthy;
- `web`: healthy;
- `mail_worker`: healthy.

Mail safety state before controlled send:

- `EMAIL_SENDING_ENABLED=False`;
- `MAIL_EMERGENCY_STOP=True`;
- `EMAIL_BACKEND_MODE=smtp`;
- queued emails: `0`;
- sending emails: `0`;
- unfinished attempts: `0`.

An accidental UI attempt to put emails for sending while emergency stop was enabled was blocked correctly with the user-facing message:

`Аварийная остановка почты включена. Новые письма не ставятся на отправку.`

No email was queued or sent by that blocked attempt.

## Controlled Send Acceptance

The controlled send was explicitly authorized for exactly two confirmed emails.

Target emails:

- email `10`, masked recipient `or***@g***.com`;
- email `11`, masked recipient `ge***@i***.lv`.

Before queueing:

- both target emails were `confirmed`;
- queued emails: `0`;
- sending emails: `0`;
- unfinished attempts: `0`;
- sending was disabled;
- emergency stop was enabled.

For the controlled operation only:

- `EMAIL_SENDING_ENABLED` was temporarily set to `true`;
- `MAIL_EMERGENCY_STOP` was temporarily set to `false`;
- only emails `10` and `11` were put for sending;
- persistent `mail_worker` processed the queue;
- safety switches were immediately restored.

Result:

- email `10`: `submitted`, delivery `delivered`;
- email `11`: `submitted`, delivery `delivered`;
- SMTP attempts: one attempt per email;
- SMTP response code: `250` for both attempts;
- delivery events:
  - event `20`: matched to email `10`, `delivered`;
  - event `21`: matched to email `11`, `delivered`;
- delivery review flag: `False` for both emails;
- queued emails after operation: `0`;
- sending emails after operation: `0`;
- unfinished attempts after operation: `0`;
- `EMAIL_SENDING_ENABLED=False` after operation;
- `MAIL_EMERGENCY_STOP=True` after operation.

Manual receipt was confirmed for both recipient mailboxes. Full recipient addresses, Message-ID values, SMTP credentials, webhook credentials, IP addresses and full email headers are intentionally not recorded in this report.

## Acceptance Result

Production acceptance is successful.

The following behavior is confirmed end to end:

- confirmed emails are not sent until explicitly put for sending;
- emergency stop blocks queueing before any SMTP attempt;
- persistent `mail_worker` processes queued emails when sending is enabled and emergency stop is off;
- SMTP `submitted` means Brevo accepted the message, not final delivery;
- webhook delivery events are matched to the correct emails;
- delivery status changes automatically from `pending` to `delivered`;
- safety switches can be restored immediately after a controlled operation;
- no queued, sending or unfinished attempt state remained after the test.

## Not Changed

This acceptance did not create a release tag.

This acceptance did not change:

- Brevo account configuration;
- DNS;
- Cloudflare;
- VPS firewall rules;
- production SMTP credentials;
- webhook credentials;
- client data.

## Follow-Up

The next work should focus on smaller UI polish only:

- further compacting the preparation and review pages where useful;
- improving the visible user path text after real usage feedback;
- documenting the operator runbook for routine controlled sends.
