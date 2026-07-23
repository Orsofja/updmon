# UpdMon v0.5.0 — Block A Communications Data Layer Report

Date: 2026-07-23

## Scope

Implemented the structural communications layer only:

- data models for email channels, templates, digest versions, queued emails, recipients, send attempts, delivery events, packages and attachment snapshots;
- explicit email lifecycle with `confirmed`;
- centralized status transition validator;
- immutable confirmed email snapshots;
- one `OutgoingEmail` per one client distribution and one recipient e-mail;
- curator contact fields for future signatures;
- Django admin registrations;
- communication-related `UserActionLog` action types;
- model, database constraint, permission and lifecycle tests.

Not implemented in Block A:

- real SMTP sending;
- Brevo integration;
- mail worker;
- real update package upload;
- ZIP generation;
- webhook endpoint;
- VPS, Cloudflare or production `.env` changes;
- release commit, tag or push.

## Migration

New migration:

- `updates.0013_emailchannel_curatoraccount_email_signature_and_more`

Local dev database status:

- migration applied locally;
- production not touched.

## New And Changed Models

Changed:

- `CuratorAccount`
  - `work_email`
  - `work_phone`
  - `position`
  - `email_signature`
- `UserActionLog.ActionType`
  - communication/template/channel/package/digest action types added.

New:

- `EmailChannel`
- `EmailTemplate`
- `EmailTemplateVersion`
- `UpdateDigest`
- `UpdateDigestVersion`
- `UpdatePackage`
- `UpdatePackageFile`
- `EmailPreparationBatch`
- `OutgoingEmail`
- `OutgoingEmailRecipient`
- `EmailSendAttempt`
- `EmailDeliveryEvent`
- `OutgoingEmailAttachment`

## Lifecycle

Central validator: `updates/email_workflow.py`.

Allowed path:

```text
draft -> previewed -> confirmed -> queued -> sending -> submitted -> delivered
```

Additional controlled paths:

- cancellation/suppression before or during queue;
- temporary failure can return to queue;
- permanent failure and delivered are terminal.

Rules covered by tests:

- `queued` is impossible without `confirmed`;
- `delivered` is impossible before `submitted`;
- changing confirmed content or delivery parameters is blocked;
- direct invalid status jumps are rejected.

## Immutable Snapshots

After `confirmed`, the following are locked:

- recipient address;
- subject, HTML body, text body;
- From and Reply-To snapshots;
- curator signature/contact snapshots;
- template version;
- digest version;
- channel;
- package.

To change any of these, the future UI must create a new draft/confirmation flow rather than silently editing the confirmed email.

## Permissions

Custom permissions:

- `updates.manage_email_channels`
- `updates.manage_email_templates`
- `updates.manage_update_digests`
- `updates.manage_update_packages`

Confirmed by test:

- `manage_update_packages` is not automatically granted to any `staff` user;
- it must be assigned explicitly.

## Database Constraints

Important constraints:

- unique `EmailChannel.env_prefix`;
- unique email template version per template;
- unique update digest version per digest;
- one recipient per outgoing email via `OneToOneField`;
- unique recipient e-mail inside one `EmailPreparationBatch`;
- unique send attempt number per email;
- one attachment snapshot per outgoing email;
- update package file index must be 1-4;
- update package file index is unique inside a package.

## Secret Handling

No SMTP password or secret value is stored in models, migrations, admin or tests.

`EmailChannel` stores only an environment prefix. The real SMTP password remains a server `.env` value and is not entered or displayed through the UI.

## Verification

Completed:

- Django check: OK;
- migration dry-run check: OK;
- migration plan: OK;
- migration applied to local dev database: OK;
- targeted communication tests: 16 passed;
- full test suite: 159 passed;
- `git diff --check`: OK;
- Docker Compose config with local project name `updatescontrol`: OK;
- scan of new/changed Block A files for real secrets: OK.

## Open Questions Before Block B

1. Exact names and extensions of the four update package files must be provided before implementing upload.
2. Whether the first UI should allow curator text editing immediately or start with template-only preview.
3. Whether marking a client as "Предупреждён" after `submitted` should be a per-send checkbox, a global setting, or postponed.
4. Whether webhook support should include only delivery/bounce first or also open/click events in the first pass.
5. Which users receive explicit `manage_update_packages`, `manage_email_templates`, `manage_email_channels` and `manage_update_digests` permissions on production.
