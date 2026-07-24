# v0.5.0 Block E4A — Email Template UI

Date: 2026-07-25

## Scope

Implemented locally:

- Communications navigation group.
- Email template list.
- Email template draft editor.
- Minimal local visual editor without CDN dependencies.
- Variable helper panel.
- Synthetic preview.
- Explicit "Опубликовать версию" lifecycle.
- Immutable version history.
- "Use version as draft" action.
- Permission checks for template management operations.
- Tests for draft/published separation, sanitizer, permissions, and email preparation behavior.
- Closing acceptance tests for CSRF, direct URLs, inactive templates, `staff_only`, old/new version snapshots, plain-text behavior, and editor accessibility attributes.

Not implemented in E4A:

- Update digest editor UI.
- SMTP, Brevo, webhook, queue, delivery, ZIP, VPS, production `.env`, mail worker, tag, push.

## Lifecycle

`EmailTemplate` is treated as a working draft.

`EmailTemplateVersion` is treated as immutable published content.

Saving a draft changes only `EmailTemplate`. It does not change already published versions and does not affect already created `OutgoingEmail` rows.

Publishing validates the current draft and creates a new immutable `EmailTemplateVersion`.

Duplicate publication of unchanged content is blocked with a clear user message.

New email preparation now uses only active templates that have at least one published version. Active draft-only templates are not available to curators.

Inactive templates with published versions are also unavailable for new emails.

When a new version is published, later prepared emails use that new version. Already created `OutgoingEmail` records keep their previous immutable snapshots.

## Permissions

Template UI access is guarded by `updates.manage_email_templates`.

Covered operations:

- list;
- create;
- edit draft;
- preview;
- publish;
- version history;
- use published version as a new draft.

A curator without this permission receives 403 on direct editor URLs.

Changing operations require POST and CSRF protection. GET does not publish content or replace drafts from a version.

## Editor And Sanitizer

The main editing surface is a safe local rich-text editor:

- regular text;
- heading;
- bold;
- italic;
- bulleted list;
- numbered list;
- link;
- clear formatting.

The source HTML panel is secondary.

Toolbar buttons have `title`/`aria-label`; bold and italic expose `aria-pressed`. Variable insertion preserves the editor selection when possible.

Before saving, HTML is passed through the existing sanitizer. Tests confirm removal of unsafe pasted content such as script, iframe, classes, event handlers, tracking image tags, and javascript links.

Plain text can be generated automatically from sanitized HTML or adjusted manually.

Tests also confirm:

- `form` and tracking images are removed;
- `style` and `data-*` attributes do not pass through;
- allowed formatting, safe links, and lists are preserved;
- variable values are escaped when rendered and cannot inject HTML.

## Variables

The UI shows a "Переменные письма" panel with:

- Russian display name;
- technical variable;
- short explanation;
- example;
- insert button.

Unknown variables block saving and publishing.

Preview uses synthetic data only and does not create:

- `OutgoingEmail`;
- communication rows;
- queue entries;
- client status changes;
- action log entries containing preview content.

## Preparation Compatibility

Changed email preparation selection rules:

- template queryset: active and has published version;
- digest queryset: active and has published version;
- helper functions no longer auto-create versions for templates or digests.

This prevents unpublished draft content from silently becoming available during email preparation.

## Visual Check

Temporary local synthetic template:

- created for screenshots only;
- deleted after visual check;
- did not enter Git;
- did not create emails or queue items.

Final local DB check after screenshots:

- `E4A visual synthetic template`: 0 records;
- other `E4A`/`synthetic`/`example.test` records created for this check: 0;
- controlled SMTP history and existing real local templates were not removed.

Screenshots:

- `docs/screenshots/phase_0_5_e4a/e4a_templates_desktop_1366_view.png`
- `docs/screenshots/phase_0_5_e4a/e4a_template_editor_desktop_1366_view.png`
- `docs/screenshots/phase_0_5_e4a/e4a_template_editor_mobile_430_view.png`

Verification:

- screenshots contain the actual interface;
- mobile editor is readable;
- mobile page did not create global horizontal overflow in the checked viewport.
- mobile toolbar wraps;
- variable panel is available below/after the editor in the mobile layout.

## Checks

- `python manage.py check`: OK.
- `python manage.py makemigrations --check --dry-run`: OK, no changes detected.
- Targeted communication/template tests: OK, 33 tests.
- Full test suite: OK, 288 tests.
- `docker compose ... config --no-interpolate`: OK, structure validated without printing secret values.
- `git diff --check`: OK, only existing line-ending warning for `templates/base.html`.
- Added-line secret scan: OK. Only synthetic/test credentials and example addresses appear in tests/UI examples.

## Open Notes

- E4B should implement the same editor lifecycle for update digests.
- E4C should run integrated acceptance for templates + digests + preparation.
- No checkpoint commit has been created yet.
