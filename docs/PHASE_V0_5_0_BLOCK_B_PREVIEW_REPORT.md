# UpdMon v0.5.0 — Block B Preparation And Preview Report

Date: 2026-07-23

## Scope

Implemented preparation and preview only. No SMTP sending is possible in this block.

Delivered:

- preparation entry from client card;
- group preparation entry from the distribution table;
- preparation links from dashboard operational rows;
- server-side access recheck for every selected distribution;
- e-mail parsing service with normalization, deduplication and invalid fragments;
- one `OutgoingEmail` per selected unique recipient address;
- active template and active channel selection;
- staff-only template protection;
- optional active update digest selection;
- safe template variable allowlist;
- HTML sanitization;
- plain-text rendering;
- per-email immutable snapshot preview;
- stale preview fingerprint protection;
- individual draft editing;
- confirmation to `confirmed` only, without queueing;
- cancellation/exclusion from preparation;
- communication action records in `UserActionLog`;
- synthetic-only test coverage.

Not implemented:

- SMTP sending;
- Brevo connection;
- mail worker;
- real queue processing;
- real update package upload;
- ZIP generation;
- webhooks;
- automatic client status changes;
- VPS, Cloudflare or production `.env` changes;
- push, release commit or tag.

## New Files

- `updates/email_preparation.py`
- `updates/migrations/0014_emailtemplate_staff_only.py`
- `templates/updates/communication_prepare.html`
- `templates/updates/communication_preview.html`
- `templates/updates/communication_edit_email.html`

## Changed Areas

- `config/settings.py`
  - safe sender config defaults only:
    - `EMAIL_FROM_NAME`
    - `EMAIL_FROM_ADDRESS`
    - `EMAIL_REPLY_TO`
- `.env.production.example`
  - same non-secret sender variables added.
- `updates/forms.py`
  - preparation and draft editing forms.
- `updates/views.py`
  - prepare, preview, edit, confirm and cancel views.
- `updates/urls.py`
  - communications routes.
- `updates/models.py`
  - `EmailTemplate.staff_only`.
- `updates/admin.py`
  - template staff-only visibility in admin.
- templates for dashboard, distribution list and detail.
- `updates/tests/test_communications.py`
  - Block B model/service/view tests.

## Safety Rules

Implemented and tested:

- unknown template variables fail before preview;
- Django tags, comments, attribute access and filters are rejected;
- active HTML elements and dangerous links are removed;
- client values are escaped;
- missing optional values render as empty text, not `None` or raw placeholders;
- stale preview cannot be confirmed;
- `confirmed` does not imply `queued`;
- `queued` is not used in Block B;
- curator cannot prepare letters for a foreign portfolio by POST/query tampering;
- staff-only templates are invisible/unusable for curators;
- no SMTP password field or stored secret was introduced.

## Verification

Completed:

- Django check: OK;
- migration dry-run check: OK;
- migration `0014_emailtemplate_staff_only` applied locally: OK;
- Docker Compose config with local project name `updatescontrol`: OK;
- targeted communication tests: 27 passed;
- full test suite: 170 passed;
- `git diff --check`: OK;
- scan of new/changed Block B files for real secrets: OK.

Secret scan notes:

- only existing example placeholders were found in `.env.production.example`;
- no real SMTP, Brevo, password, token or private key value was found.

## Screenshots

Temporary synthetic records were created in the local dev database, used for browser verification and then removed.

The first screenshot pass used full-page capture from a hidden browser state and
produced near-empty images. Those files are superseded by the viewport captures
below.

Current screenshots saved:

- `docs/v0_5_0_block_b_screenshots/block_b_prepare_desktop_v2.png`
- `docs/v0_5_0_block_b_screenshots/block_b_preview_desktop_v2.png`
- `docs/v0_5_0_block_b_screenshots/block_b_prepare_mobile_430_v2.png`
- `docs/v0_5_0_block_b_screenshots/block_b_preview_mobile_430_v2.png`
- `docs/v0_5_0_block_b_screenshots/block_b_confirmed_desktop_v2.png`

Browser verification results:

- preparation page opens on 1366 px and 430 px;
- valid addresses are shown separately;
- invalid fragments are visible to the user;
- preview page opens on 1366 px and 430 px;
- mobile preview has no page-level horizontal overflow at 430 px;
- HTML preview is rendered in sandboxed iframes;
- sanitized preview does not include `script` or `javascript:` content;
- confirmation changes two synthetic emails to `confirmed`;
- no synthetic email is moved to `queued`.
- screenshot files were checked for non-empty dimensions and non-blank sampled
  pixels.

## Open Questions Before Block C

1. Should template editing screens be built before channel testing, or can Block C focus on drafts list and confirmation UX first?
2. Should "Предупреждён" after `submitted` be a per-email checkbox or a global communication setting?
3. Which templates should be `staff_only` by default?
4. Should curators be allowed to create their own personal draft templates, or only edit individual outgoing emails?
5. Should preview pages show the sanitized HTML source for administrators for troubleshooting?
