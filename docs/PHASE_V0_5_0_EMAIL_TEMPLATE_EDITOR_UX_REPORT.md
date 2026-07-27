# Phase v0.5.0: Email Template Editor UX

## Scope

Implemented a compact editor layout for email templates, focused on the real preparation workflow:

- main template settings are grouped in one top settings panel;
- Save, Cancel and Publish are always available in the sticky top action bar;
- variables are shown as compact insert buttons with search and an expandable full list;
- HTML and plain text editing are separated into tabs;
- a live preview is shown next to the editor and updates from unsaved draft changes;
- the preview uses synthetic data and does not save a draft, publish a version, create an email, queue mail or send anything;
- desktop/mobile preview modes are available in the preview pane;
- version differences and recent versions are kept compact below the main workspace.

Follow-up visual tuning aligned the top settings grid and its checkboxes, moved the save-state indicator next to the template title, moved the source HTML toggle into the editor toolbar, widened the preview column slightly, and gave the preview pane a header rhythm matching the editor tabs.

## Data And Safety

No model, migration, queue, SMTP, Brevo, webhook, production or VPS changes were made in this UX step.

The published-version lifecycle remains unchanged:

- saving changes only the working draft;
- publishing creates an immutable `EmailTemplateVersion`;
- already prepared `OutgoingEmail` records keep their own snapshots.

The live preview is client-side and uses the existing synthetic preview context. It does not write to the database and does not create communication records.

## UI Notes

The editor follows the current UpdMon visual system: restrained panels, compact controls, Arial/Helvetica typography and no heavy decorative styling. On narrow screens the editor and preview stack vertically.

## Verification

- Targeted template-management tests passed.
- Browser smoke-check on localhost confirmed the editor opens, renders the compact two-column workspace, has no horizontal overflow at the tested desktop width, and the desktop/mobile preview switch changes the preview frame width.

Full project checks are run separately before checkpoint.
