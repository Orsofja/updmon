# v0.5.0 Block E2 - Brevo SMTP Controlled Send

## Scope

Block E2 performed a local, controlled SMTP acceptance check for one test
message through the provider-neutral SMTP backend.

No VPS, Cloudflare, DNS, webhook, production configuration, attachment package,
client address list, Git tag, Git push or release commit was changed.

## Safe Diagnostics Before Send

- Local environment file exists.
- Mistyped environment filename is absent.
- Required SMTP variables are present.
- SMTP secret was checked only by presence and length.
- SMTP login was checked only by presence and length.
- `SMTP_USE_TLS=true`.
- `SMTP_USE_SSL=false`.
- SMTP host is present.
- SMTP port is numeric and set to `587`.
- `EMAIL_FROM_NAME=Baltikons-Centrs`.
- `EMAIL_FROM_ADDRESS=baltikon@baltikon.lv`.
- `EMAIL_REPLY_TO=baltikon@baltikon.lv`.
- `EMAIL_SMTP_RECIPIENT_ALLOWLIST` contains exactly one syntactically valid
  e-mail address.
- Address outside allowlist is blocked before SMTP client creation by an
  automated test.
- Before controlled send, the mail queue contained no `queued` or `sending`
  messages.
- Persistent `mail_worker` was not running.

## Controlled Send

Temporary one-process overrides were used only for the controlled operation:

- `EMAIL_SENDING_ENABLED=true`
- `MAIL_EMERGENCY_STOP=false`

The stored local environment configuration remained in the safe state:

- `EMAIL_SENDING_ENABLED=false`
- `MAIL_EMERGENCY_STOP=true`

Prepared message:

- recipient: masked allowlist address only;
- subject: `Тестовая проверка SMTP Brevo`;
- From: `Baltikons-Centrs <baltikon@baltikon.lv>`;
- Reply-To: `baltikon@baltikon.lv`;
- backend: `smtp`;
- attachments: `0`.

Queue processing:

- command type: `process_mail_queue --once`;
- limit: `1`;
- persistent worker: not started.

## Result

- processed messages: `1`;
- final status: `submitted`;
- user-facing status: `Передано SMTP`;
- backend: `smtp`;
- SMTP response code: `250`;
- SMTP response stored: present and sanitized;
- queued/sending messages after attempt: `0`;
- attachments: `0`.

`submitted` means the SMTP server accepted the message for processing. It is
not a delivery confirmation. Delivery can be confirmed only by actual receipt
or by a future provider webhook.

## Manual Acceptance

Manual mailbox acceptance was completed by the recipient.

- actual receipt: confirmed;
- approximate delivery time: about 1 second;
- sender/from address: correct;
- recipient: masked allowlist address only;
- subject: correct;
- message body: correct;
- Gmail SPF: PASS;
- Gmail DKIM: PASS for `baltikon.lv`;
- Gmail DMARC: PASS.

The full recipient address, provider message identifier, IP addresses and
complete mail headers were intentionally not saved in this report.

Application status remains `submitted`. Without a provider webhook, actual
delivery is not manually substituted into the database.

## Security

- SMTP password was not printed.
- SMTP username was not printed.
- Full recipient address was not printed.
- No secret was written to this report.
- No saved mail artifact or package attachment was created for this send.

## Next Step

Block E2 is ready for a local checkpoint commit after final checks.
