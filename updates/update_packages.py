from __future__ import annotations

import hashlib
import json
import re
import shutil
import tempfile
import zipfile
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from uuid import uuid4

from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from .action_log import log_user_action
from .models import OutgoingEmail, OutgoingEmailAttachment, UpdatePackage, UpdatePackageFile, UserActionLog


EXPECTED_FILES = {
    "CONS#DD{token}#0000.ANS": re.compile(r"^CONS#DD(?P<month>\d{2})(?P<day>\d{2})#0000\.ANS$", re.I),
    "RLAW398#DD{token}#0000.ANS": re.compile(r"^RLAW398#DD(?P<month>\d{2})(?P<day>\d{2})#0000\.ANS$", re.I),
    "RLAW398#DD{token}#0001.ANS": re.compile(r"^RLAW398#DD(?P<month>\d{2})(?P<day>\d{2})#0001\.ANS$", re.I),
    "RLAW398#DD{token}#0002.ANS": re.compile(r"^RLAW398#DD(?P<month>\d{2})(?P<day>\d{2})#0002\.ANS$", re.I),
}


class PackageValidationError(ValidationError):
    pass


@dataclass(frozen=True)
class PreparedPackageFile:
    original_filename: str
    canonical_filename: str
    size: int
    sha256: str
    source_path: Path
    file_index: int


def mb_to_bytes(value: int) -> int:
    return int(value) * 1024 * 1024


def is_within_mb_limit(size_bytes: int, limit_mb: int) -> bool:
    return size_bytes <= mb_to_bytes(limit_mb)


def package_storage_root() -> Path:
    root = Path(settings.UPDATE_PACKAGE_STORAGE_DIR).resolve()
    media_root = Path(settings.MEDIA_ROOT).resolve()
    static_root = Path(settings.STATIC_ROOT).resolve()
    if root == media_root or root == static_root or media_root in root.parents or static_root in root.parents:
        raise PackageValidationError("Каталог комплектов не должен находиться внутри публичных media/static.")
    root.mkdir(parents=True, exist_ok=True)
    return root


def safe_upload_name(name: str) -> str:
    candidate = Path(name or "").name
    if not candidate or candidate != name.replace("\\", "/").split("/")[-1]:
        raise PackageValidationError("Имена файлов не должны содержать каталоги или пути.")
    if "/" in name or "\\" in name or ".." in name:
        raise PackageValidationError("Имена файлов не должны содержать вложенные каталоги или переходы.")
    return candidate


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def parse_package_filename(filename: str) -> tuple[str, str, int]:
    safe_name = safe_upload_name(filename)
    for order, (template, pattern) in enumerate(EXPECTED_FILES.items(), start=1):
        match = pattern.fullmatch(safe_name)
        if match:
            month = match.group("month")
            day = match.group("day")
            token = f"{month}{day}"
            return token, template.format(token=token), order
    raise PackageValidationError(f"Файл {safe_name} не соответствует ожидаемым именам комплекта.")


def package_date_from_token(token: str, year: int) -> date:
    if not re.fullmatch(r"\d{4}", token or ""):
        raise PackageValidationError("Токен даты должен иметь формат MMDD.")
    try:
        return date(int(year), int(token[:2]), int(token[2:]))
    except ValueError as exc:
        raise PackageValidationError("Дата комплекта из имени и выбранного года некорректна.") from exc


def canonical_fingerprint(package_date: date, files: list[PreparedPackageFile]) -> str:
    payload = {
        "package_date": package_date.isoformat(),
        "files": [
            {
                "name": item.canonical_filename,
                "size": item.size,
                "sha256": item.sha256,
            }
            for item in sorted(files, key=lambda item: item.canonical_filename)
        ],
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def validate_and_stage_upload(uploaded_files, *, package_date: date, temp_root: Path) -> tuple[str, list[PreparedPackageFile], list[str]]:
    warnings: list[str] = []
    files = list(uploaded_files or [])
    if len(files) != 4:
        raise PackageValidationError("Комплект должен состоять ровно из четырех файлов.")

    seen_original = set()
    parsed = []
    total_size = 0
    date_tokens = set()
    canonical_names = set()
    hashes = {}
    for uploaded in files:
        original = safe_upload_name(uploaded.name)
        original_key = original.lower()
        if original_key in seen_original:
            raise PackageValidationError("В комплекте есть повторяющиеся имена файлов.")
        seen_original.add(original_key)
        if Path(original).suffix.lower() != ".ans":
            raise PackageValidationError("Все файлы комплекта должны иметь расширение .ANS.")
        token, canonical_name, order = parse_package_filename(original)
        date_tokens.add(token)
        canonical_key = canonical_name.lower()
        if canonical_key in canonical_names:
            raise PackageValidationError("В комплекте есть повторяющиеся ожидаемые файлы.")
        canonical_names.add(canonical_key)
        target = temp_root / f"{order:02d}-{uuid4().hex}.ans"
        size = 0
        with open(target, "xb") as handle:
            for chunk in uploaded.chunks():
                size += len(chunk)
                handle.write(chunk)
        if size <= 0:
            raise PackageValidationError(f"Файл {original} пустой.")
        total_size += size
        sha256 = sha256_file(target)
        hashes.setdefault(sha256, []).append(original)
        parsed.append(
            PreparedPackageFile(
                original_filename=original,
                canonical_filename=canonical_name,
                size=size,
                sha256=sha256,
                source_path=target,
                file_index=order,
            )
        )

    missing = []
    token = next(iter(date_tokens)) if len(date_tokens) == 1 else ""
    if len(date_tokens) != 1:
        raise PackageValidationError("Все четыре файла должны иметь один одинаковый токен даты MMDD.")
    expected = {template.format(token=token).lower() for template in EXPECTED_FILES}
    actual = {item.canonical_filename.lower() for item in parsed}
    for name in sorted(expected - actual):
        missing.append(name)
    if missing:
        raise PackageValidationError("В комплекте отсутствуют ожидаемые файлы: " + ", ".join(missing))
    if package_date.month != int(token[:2]) or package_date.day != int(token[2:]):
        raise PackageValidationError("Выбранная дата не совпадает с датой в именах файлов.")
    if package_date > timezone.localdate():
        raise PackageValidationError("Дата комплекта не может быть в будущем.")
    if not is_within_mb_limit(total_size, settings.UPDATE_PACKAGE_SOURCE_MAX_SIZE_MB):
        raise PackageValidationError(f"Общий размер исходных файлов превышает {settings.UPDATE_PACKAGE_SOURCE_MAX_SIZE_MB} MB.")

    for sha256, names in hashes.items():
        if len(names) > 1:
            warnings.append("Несколько файлов имеют одинаковый SHA-256: " + ", ".join(sorted(names)))
    return token, sorted(parsed, key=lambda item: item.file_index), warnings


def build_zip(zip_path: Path, files: list[PreparedPackageFile]) -> None:
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for item in sorted(files, key=lambda item: item.file_index):
            archive.write(item.source_path, arcname=item.canonical_filename)
    with zipfile.ZipFile(zip_path, "r") as archive:
        names = archive.namelist()
        if len(names) != 4:
            raise PackageValidationError("ZIP должен содержать ровно четыре файла.")
        if any(Path(name).name != name or "/" in name or "\\" in name for name in names):
            raise PackageValidationError("ZIP не должен содержать вложенные каталоги.")
        expected = {item.canonical_filename for item in files}
        if set(names) != expected:
            raise PackageValidationError("Состав ZIP не совпадает с исходным комплектом.")


def create_update_package_from_uploads(*, uploaded_files, package_date: date, actor, activate: bool = False, override_reason: str = "") -> tuple[UpdatePackage, bool]:
    if not (actor.is_superuser or actor.has_perm("updates.manage_update_packages")):
        raise PermissionDenied("Нет права на управление комплектами пополнения.")
    root = package_storage_root()
    temp_root = Path(tempfile.mkdtemp(prefix="upd-package-", dir=root))
    final_dir: Path | None = None
    try:
        token, staged_files, warnings = validate_and_stage_upload(uploaded_files, package_date=package_date, temp_root=temp_root)
        fingerprint = canonical_fingerprint(package_date, staged_files)
        duplicate = UpdatePackage.objects.filter(package_fingerprint=fingerprint).first()
        if duplicate:
            log_user_action(
                actor=actor,
                action_type=UserActionLog.ActionType.PACKAGE_CHANGED,
                title="Повторная загрузка комплекта пропущена",
                metadata={"package_id": duplicate.pk, "fingerprint": fingerprint},
            )
            return duplicate, False

        version_number = (UpdatePackage.objects.order_by("-version_number").values_list("version_number", flat=True).first() or 0) + 1
        final_dir = (root / f"package-{version_number}-{uuid4().hex}").resolve()
        final_dir.mkdir(parents=False, exist_ok=False)
        zip_filename = f"BALTIKON_UPDATE_{package_date:%Y-%m-%d}.zip"
        zip_path = final_dir / zip_filename
        build_zip(zip_path, staged_files)
        zip_sha256 = sha256_file(zip_path)
        zip_size = zip_path.stat().st_size
        source_total_size = sum(item.size for item in staged_files)
        email_usable = is_within_mb_limit(zip_size, settings.UPDATE_PACKAGE_ZIP_ATTACHMENT_MAX_SIZE_MB)
        validation_status = (
            UpdatePackage.ValidationStatus.VALID
            if email_usable
            else UpdatePackage.ValidationStatus.VALID_TOO_LARGE_FOR_EMAIL
        )
        messages = list(warnings)
        if not email_usable:
            messages.append(f"ZIP превышает лимит вложения {settings.UPDATE_PACKAGE_ZIP_ATTACHMENT_MAX_SIZE_MB} MB.")
        with transaction.atomic():
            package = UpdatePackage.objects.create(
                title=f"Комплект пополнения от {package_date:%d.%m.%Y}",
                version_number=version_number,
                valid_from=package_date,
                date_token=token,
                package_fingerprint=fingerprint,
                status=UpdatePackage.PackageStatus.DRAFT,
                validation_status=validation_status,
                created_by=actor,
                source_total_size=source_total_size,
                source_size_limit_mb=settings.UPDATE_PACKAGE_SOURCE_MAX_SIZE_MB,
                zip_attachment_limit_mb=settings.UPDATE_PACKAGE_ZIP_ATTACHMENT_MAX_SIZE_MB,
                mime_size_limit_mb=settings.EMAIL_MIME_MAX_SIZE_MB,
                zip_filename=zip_filename,
                zip_storage_path=str(zip_path),
                zip_size=zip_size,
                zip_sha256=zip_sha256,
                zip_created_at=timezone.now(),
                email_usable=email_usable,
                validation_messages=messages,
                admin_override_reason=override_reason,
            )
            for item in staged_files:
                stored_path = final_dir / item.canonical_filename
                shutil.copy2(item.source_path, stored_path)
                UpdatePackageFile.objects.create(
                    package=package,
                    file_index=item.file_index,
                    canonical_filename=item.canonical_filename,
                    original_filename=item.original_filename,
                    storage_path=str(stored_path),
                    size=item.size,
                    sha256=item.sha256,
                    mime_type="application/octet-stream",
                )
            log_user_action(
                actor=actor,
                action_type=UserActionLog.ActionType.PACKAGE_CHANGED,
                title="Комплект пополнения загружен и проверен",
                metadata={"package_id": package.pk, "zip_sha256": zip_sha256, "email_usable": email_usable},
            )
            if activate:
                activate_package(package, actor=actor, override_reason=override_reason)
                package.refresh_from_db()
        return package, True
    except IntegrityError as exc:
        if final_dir is not None:
            shutil.rmtree(final_dir, ignore_errors=True)
        raise PackageValidationError("Такой комплект уже существует.") from exc
    except Exception:
        shutil.rmtree(temp_root, ignore_errors=True)
        if final_dir is not None:
            shutil.rmtree(final_dir, ignore_errors=True)
        raise
    finally:
        shutil.rmtree(temp_root, ignore_errors=True)


def activate_package(package: UpdatePackage, *, actor, override_reason: str = "") -> UpdatePackage:
    if not (actor.is_superuser or actor.has_perm("updates.manage_update_packages")):
        raise PermissionDenied("Нет права на активацию комплектов.")
    age_state = package.sendability()
    if package.validation_status == UpdatePackage.ValidationStatus.INVALID:
        raise PackageValidationError("Некорректный комплект нельзя активировать.")
    if package.status in {UpdatePackage.PackageStatus.REVOKED, UpdatePackage.PackageStatus.EXPIRED}:
        raise PackageValidationError("Отозванный или просроченный комплект нельзя активировать.")
    if not package.email_usable:
        raise PackageValidationError("Комплект слишком велик для e-mail.")
    if age_state == "future":
        raise PackageValidationError("Будущий комплект нельзя активировать.")
    if age_state == "blocked":
        package.status = UpdatePackage.PackageStatus.EXPIRED
        package.save(update_fields=["status", "updated_at"])
        raise PackageValidationError("Просроченный комплект нельзя активировать.")
    if age_state == "admin_confirmation_required" and not (override_reason or package.admin_override_reason):
        raise PackageValidationError("Для комплекта возрастом 83-89 дней укажите административную причину.")
    with transaction.atomic():
        package = UpdatePackage.objects.select_for_update().get(pk=package.pk)
        UpdatePackage.objects.select_for_update().filter(status=UpdatePackage.PackageStatus.ACTIVE).exclude(pk=package.pk).update(status=UpdatePackage.PackageStatus.STALE)
        package.status = UpdatePackage.PackageStatus.ACTIVE
        package.activated_by = actor
        package.activated_at = timezone.now()
        if override_reason:
            package.admin_override_reason = override_reason
        package.save()
        log_user_action(
            actor=actor,
            action_type=UserActionLog.ActionType.PACKAGE_ACTIVATED,
            title="Комплект пополнения активирован",
            metadata={"package_id": package.pk, "valid_from": package.valid_from.isoformat()},
        )
    return package


def revoke_package(package: UpdatePackage, *, actor, reason: str) -> UpdatePackage:
    if not (actor.is_superuser or actor.has_perm("updates.manage_update_packages")):
        raise PermissionDenied("Нет права на отзыв комплектов.")
    package.status = UpdatePackage.PackageStatus.REVOKED
    package.revoked_by = actor
    package.revoked_at = timezone.now()
    package.revoke_reason = reason
    package.save()
    log_user_action(
        actor=actor,
        action_type=UserActionLog.ActionType.PACKAGE_REVOKED,
        title="Комплект пополнения отозван",
        metadata={"package_id": package.pk, "reason": reason},
    )
    return package


def active_email_package() -> UpdatePackage | None:
    package = UpdatePackage.objects.filter(status=UpdatePackage.PackageStatus.ACTIVE, email_usable=True).order_by("-valid_from", "-id").first()
    if package and package.sendability() == "blocked":
        package.status = UpdatePackage.PackageStatus.EXPIRED
        package.email_usable = False
        package.save(update_fields=["status", "email_usable", "updated_at"])
        return None
    return package


def package_manifest(package: UpdatePackage) -> list[dict]:
    return [
        {
            "name": item.canonical_filename or item.original_filename,
            "original_name": item.original_filename,
            "size": item.size,
            "sha256": item.sha256,
        }
        for item in package.files.order_by("file_index")
    ]


def create_attachment_snapshot(email: OutgoingEmail, *, actor=None) -> OutgoingEmailAttachment | None:
    package = email.package
    if package is None:
        return None
    if package.status != UpdatePackage.PackageStatus.ACTIVE:
        raise PackageValidationError("К письму можно привязать только активный комплект.")
    sendability = package.sendability()
    if not package.email_usable or sendability not in {"normal", "admin_confirmation_required"}:
        raise PackageValidationError("Выбранный комплект сейчас нельзя использовать как e-mail вложение.")
    if sendability == "admin_confirmation_required" and not package.admin_override_reason:
        raise PackageValidationError("Для комплекта возрастом 83-89 дней нет административного подтверждения.")
    zip_path = Path(package.zip_storage_path)
    if not zip_path.exists() or sha256_file(zip_path) != package.zip_sha256:
        raise PackageValidationError("ZIP комплекта не найден или не совпадает с контрольной суммой.")
    attachment, _created = OutgoingEmailAttachment.objects.update_or_create(
        email=email,
        defaults={
            "package": package,
            "filename": package.zip_filename,
            "size": package.zip_size or 0,
            "sha256": package.zip_sha256,
            "mime_type": "application/zip",
            "package_version": package.version_number,
            "package_valid_from": package.valid_from,
            "package_fingerprint": package.package_fingerprint or "",
            "zip_storage_path": package.zip_storage_path,
            "file_manifest": package_manifest(package),
        },
    )
    log_user_action(
        actor=actor,
        action_type=UserActionLog.ActionType.PACKAGE_ATTACHED,
        title="Комплект пополнения привязан к письму",
        distribution=email.distribution,
        metadata={"email_id": email.pk, "package_id": package.pk, "zip_sha256": package.zip_sha256},
    )
    return attachment
