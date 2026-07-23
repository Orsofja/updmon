# v0.5.0 Block D - Update Packages And ZIP Attachments

## Scope

Block D adds safe handling for four `.ANS` refill files and immutable ZIP attachment snapshots for prepared emails.

This block does not include:

- real SMTP sending;
- Brevo integration;
- automatic production worker startup;
- VPS, Cloudflare or production `.env` changes;
- release tag or push.

## Data Model

New migrations:

- `updates.0017_alter_updatepackage_options_and_more`
- `updates.0018_updatepackage_uniq_active_update_package`

Main changes:

- `UpdatePackage` stores validation status, lifecycle status, date token, canonical package fingerprint, source/ZIP/MIME limits, ZIP path, ZIP SHA-256, e-mail usability and validation messages.
- `UpdatePackageFile` stores canonical file names separately from original upload names.
- `OutgoingEmailAttachment` stores immutable ZIP snapshot metadata, package fingerprint, private ZIP path and file manifest.
- Database constraint `uniq_active_update_package` enforces at most one active package.

## Package Rules

Accepted package files:

- `CONS#DD{MMDD}#0000.ANS`
- `RLAW398#DD{MMDD}#0000.ANS`
- `RLAW398#DD{MMDD}#0001.ANS`
- `RLAW398#DD{MMDD}#0002.ANS`

The literal `DD` prefix is required. The `{MMDD}` token is interpreted as month and day, so `0706` means `06.07`.

Validation checks include:

- exactly four files;
- `.ANS` extension, case-insensitive;
- no duplicate names;
- no nested paths or path traversal;
- no empty files;
- one common `MMDD` token;
- selected full date matches the token;
- no future package date;
- source size limit;
- ZIP attachment size limit;
- MIME size limit during file-backend generation.

Identical package detection uses a canonical fingerprint from package date, canonical names, file sizes and file SHA-256 hashes. ZIP metadata does not affect duplicate detection.

## Lifecycle

UI rules confirmed:

- `draft`: can be activated if current and e-mail-usable;
- `active`: shows `Текущий активный комплект`, without repeated activation button;
- `stale`: can be reactivated only if still current and e-mail-usable;
- `expired`: activation is blocked;
- `revoked`: activation is blocked.

The administrative override reason is shown only for packages aged 83-89 days. A 17-day package does not show the override field.

Revocation has a separate reason field near the revoke action, requires server-side reason validation and uses browser confirmation.

## ZIP

ZIP files are created as regular `ZIP_DEFLATED` archives:

- no password;
- no encryption;
- no SFX/EXE;
- exactly four `.ANS` files in the archive root;
- canonical safe names are used inside ZIP.

ZIP and source package files are stored in private storage configured by `UPDATE_PACKAGE_STORAGE_DIR`.

## E-mail Integration

The email preparation form can select an active e-mail-usable package.

At confirmation time, each email receives an immutable attachment snapshot:

- package id and version;
- package date;
- ZIP filename, size and SHA-256;
- private ZIP path;
- canonical file manifest.

The file backend attaches the ZIP as `application/zip`. The generated `.eml` remains local/test-only and is not sent externally.

Queue protection was confirmed for:

- revoked package before queue;
- expired package before queue;
- package that became older than 89 days before queue;
- changed ZIP SHA-256 before queue.

## Permissions

Package management is controlled by explicit permissions:

- `manage_update_packages`
- `download_update_package`

Regular `staff` users do not receive package management rights automatically. A curator without `download_update_package` receives HTTP 403 when trying to download ZIP. There is no source-file download route in the user interface.

## Production Configuration

New non-secret settings:

- `UPDATE_PACKAGE_STORAGE_DIR`
- `UPDATE_PACKAGE_SOURCE_MAX_SIZE_MB`
- `UPDATE_PACKAGE_ZIP_ATTACHMENT_MAX_SIZE_MB`
- `EMAIL_MIME_MAX_SIZE_MB`

Production Compose includes persistent `update_packages` volume shared by `web` and read-only by `mail_worker`. The `mail_worker` service remains behind the `mail` profile and is not part of the normal production startup unless explicitly enabled.

## Boundary Tests Confirmed

- age 82, 83, 89 and 90 days;
- February 29 in leap and non-leap year;
- December package date with explicitly selected year;
- source size limit exact boundary and over-limit;
- ZIP attachment and MIME limits are inclusive at 6 MB and 10 MB;
- identical duplicate upload is deduplicated;
- same date with different content creates a new package version;
- active package uniqueness is preserved when activating another package;
- failed activation does not disable the previous active package;
- revoked, expired and age-blocked packages are blocked before queue;
- changed ZIP SHA-256 is blocked before queue;
- ZIP extracted from generated MIME matches the package ZIP SHA-256;
- ZIP contains exactly four files in the archive root;
- curator cannot download ZIP without permission;
- ordinary staff does not get package permissions automatically.

## Real Package Local Acceptance

Acceptance was performed locally on the four real `.ANS` files from the private local artifact folder. Files were not copied to Git, docs, fixtures or the Docker image. SMTP was not used and no network sending occurred.

Safe measured results:

| Check | Result |
| --- | --- |
| Files recognized | 4 |
| Date token | `0706` -> `06.07.2026` |
| Source total size | 5,395,952 bytes |
| ZIP size | 5,064,667 bytes |
| MIME size | 6,842,720 bytes |
| Source limit | Passed |
| ZIP 6 MB limit | Passed |
| MIME 10 MB limit | Passed |
| ZIP root file count | 4 |
| ZIP extracted SHA check | Passed |
| `.eml` ZIP check | Passed |
| Network/SMTP send | Not performed |

Temporary acceptance email/client/channel/template records were removed after measurement.

The real accepted package remains in the local development database and private local package storage as package ID 6. It is a real local working package for later acceptance checks only:

- it is not included in Git;
- it is not included in the release package;
- it is not transferred to production automatically;
- its presence is not permission to perform real e-mail sending;
- SMTP/Brevo/network sending is still outside Block D.

## Visual Check

New screenshots were created in `docs/v0_5_0_block_d_screenshots/`:

- `block_d_active_package.png`
- `block_d_normal_package_no_override.png`
- `block_d_borderline_override.png`
- `block_d_expired_disabled.png`
- `block_d_mobile_upload_form.png`

Visual checks confirmed:

- active package has no repeated activation button;
- normal 17-day package does not show administrative override field;
- 83-89 day package shows administrative override field;
- expired package blocks activation;
- mobile upload form shows the `DD{MMDD}` explanation clearly.

Temporary synthetic packages and their private storage directories were removed after screenshots. Local synthetic package count is 0. The only remaining package in local private storage is the real working package ID 6, intentionally left for later local acceptance checks.

## Final Checks

- Targeted communication/package tests: 76 passed.
- Full test suite: 219 passed.
- `python manage.py check`: OK.
- `python manage.py makemigrations --check --dry-run`: OK.
- `docker compose --profile mail -p updmon -f docker-compose.prod.yml config`: OK.
- `git diff --check`: OK, only line-ending normalization warnings.
- Changed/untracked file scan: no `.ANS`, `.zip`, `.eml`, `.dump`, `.xls`, `.xlsx`, `.xml`, private storage directories, acceptance/demo data or backup/export directories are included.

## Open Notes Before Checkpoint

- Real local package ID 6 intentionally remains in the local development database and private local storage for later acceptance checks. It is not part of Git or release artifacts.
- No checkpoint commit, tag or push has been created for Block D yet.
