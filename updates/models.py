from __future__ import annotations

from datetime import timedelta
import secrets
from uuid import uuid4

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.utils import timezone


class TimeStampedModel(models.Model):
    created_at = models.DateTimeField("создано", auto_now_add=True)
    updated_at = models.DateTimeField("обновлено", auto_now=True)

    class Meta:
        abstract = True


class ImportBatch(TimeStampedModel):
    class ImportType(models.TextChoices):
        EXCEL_FULL = "excel_full", "Полный Excel"
        EXCEL_PARTIAL = "excel_partial", "Частичный Excel"
        XML_SINGLE = "xml_single", "Один XML"
        XML_MULTIPLE = "xml_multiple", "Несколько XML"
        XML_FOLDER = "xml_folder", "Папка XML"

    class Status(models.TextChoices):
        STARTED = "started", "Запущен"
        COMPLETED = "completed", "Завершен"
        COMPLETED_WITH_WARNINGS = "completed_with_warnings", "Завершен с предупреждениями"
        FAILED = "failed", "Ошибка"

    import_type = models.CharField("тип импорта", max_length=32, choices=ImportType.choices)
    status = models.CharField("статус", max_length=32, choices=Status.choices, default=Status.STARTED)
    source_name = models.CharField("источник", max_length=255, blank=True)
    uploaded_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)
    started_at = models.DateTimeField("начат", default=timezone.now)
    finished_at = models.DateTimeField("завершен", null=True, blank=True)
    total_items = models.PositiveIntegerField("всего элементов", default=0)
    success_items = models.PositiveIntegerField("успешно", default=0)
    warning_items = models.PositiveIntegerField("предупреждения", default=0)
    error_items = models.PositiveIntegerField("ошибки", default=0)
    summary = models.JSONField("итог", default=dict, blank=True)

    class Meta:
        verbose_name = "пакет импорта"
        verbose_name_plural = "пакеты импорта"
        ordering = ["-started_at"]

    def __str__(self) -> str:
        return f"{self.get_import_type_display()} {self.started_at:%Y-%m-%d %H:%M}"


class ImportIssue(TimeStampedModel):
    class Level(models.TextChoices):
        INFO = "info", "Информация"
        WARNING = "warning", "Предупреждение"
        ERROR = "error", "Ошибка"

    batch = models.ForeignKey(ImportBatch, null=True, blank=True, related_name="issues", on_delete=models.CASCADE)
    level = models.CharField("уровень", max_length=16, choices=Level.choices)
    source = models.CharField("источник", max_length=32)
    source_ref = models.CharField("файл или строка", max_length=255, blank=True)
    issue_type = models.CharField("тип", max_length=64)
    description = models.TextField("описание")
    context = models.JSONField("контекст", default=dict, blank=True)
    resolved_at = models.DateTimeField("устранено", null=True, blank=True)
    resolved_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)
    resolution_note = models.TextField("решение", blank=True)

    class Meta:
        verbose_name = "замечание импорта"
        verbose_name_plural = "замечания импорта"
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["level", "source", "issue_type"], name="updates_imp_level_31e693_idx"),
            models.Index(fields=["source_ref"], name="updates_imp_source__73fa31_idx"),
        ]

    def __str__(self) -> str:
        return f"{self.get_level_display()}: {self.description[:80]}"


class ClientDistribution(TimeStampedModel):
    class RecordState(models.TextChoices):
        ACTIVE = "active", "Активен"
        MISSING = "missing", "Нет в актуальном списке"
        ARCHIVED = "archived", "Архив"

    distr_no = models.CharField("Distr no.", max_length=32, db_index=True)
    raw_distr_no = models.CharField("исходный Distr no.", max_length=64, blank=True)
    excel_distr_no = models.CharField("Distr no. из Excel", max_length=32, blank=True, db_index=True)
    manual_distr_no = models.CharField("ручной Distr no.", max_length=32, blank=True, db_index=True)
    excel_data = models.JSONField("данные из Excel", default=dict, blank=True)
    manual_overrides = models.JSONField("ручные переопределения", default=dict, blank=True)
    is_placeholder = models.BooleanField("дистрибутив без клиента", default=False)
    client_title = models.CharField("клиент", max_length=255, blank=True)
    phone = models.CharField("телефон", max_length=128, blank=True)
    contact_name = models.CharField("контакт", max_length=255, blank=True)
    special = models.CharField("Special", max_length=255, blank=True)
    curator_code = models.CharField("код куратора", max_length=32, blank=True)
    curator_name = models.CharField("куратор", max_length=64, blank=True)
    email = models.CharField("e-mail", max_length=512, blank=True)
    installation_date = models.DateField("дата установки", null=True, blank=True)
    payed_till = models.DateField("оплачено до", null=True, blank=True)
    state = models.CharField("состояние", max_length=16, choices=RecordState.choices, default=RecordState.ACTIVE)
    disappeared_at = models.DateField("дата исчезновения", null=True, blank=True)
    archived_at = models.DateTimeField("дата архивирования", null=True, blank=True)
    restored_at = models.DateTimeField("дата восстановления", null=True, blank=True)
    last_seen_import = models.ForeignKey(ImportBatch, null=True, blank=True, related_name="+", on_delete=models.SET_NULL)
    last_excel_row = models.PositiveIntegerField("последняя строка Excel", null=True, blank=True)
    source_row_hash = models.CharField("хэш строки", max_length=64, blank=True)
    distribution_version = models.CharField("версия дистрибутива", max_length=64, blank=True)
    package_net_count = models.CharField("netCount", max_length=16, blank=True)
    package_technol_type = models.CharField("technolType", max_length=32, blank=True)
    tech_processor = models.CharField("процессор", max_length=255, blank=True)
    tech_memory = models.CharField("память", max_length=64, blank=True)
    tech_windows = models.CharField("версия Windows", max_length=255, blank=True)
    tech_ms_office = models.CharField("MS Office", max_length=255, blank=True)
    tech_browser = models.CharField("основной браузер", max_length=255, blank=True)
    tech_email_client = models.CharField("email клиент", max_length=255, blank=True)
    tech_base_path = models.CharField("путь к базе", max_length=512, blank=True)
    tech_receive_dir = models.CharField("директория Receive", max_length=512, blank=True)
    tech_temp_dir = models.CharField("директория временных файлов", max_length=512, blank=True)
    installation_path = models.CharField("подтвержденный путь установки", max_length=512, blank=True)
    installation_path_source = models.CharField("источник пути установки", max_length=32, blank=True)
    installation_path_confirmed = models.BooleanField("путь установки подтвержден", default=False)
    installation_path_confirmed_at = models.DateTimeField("путь установки подтвержден", null=True, blank=True)
    tech_info_source_filename = models.CharField("файл технических данных", max_length=255, blank=True)
    tech_info_updated_at = models.DateTimeField("технические данные обновлены", null=True, blank=True)
    warning_acknowledged_at = models.DateTimeField("предупрежден", null=True, blank=True)
    warning_acknowledged_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, related_name="+", on_delete=models.SET_NULL)
    warning_acknowledged_from_status = models.CharField("исходный статус предупреждения", max_length=16, blank=True)

    class Meta:
        verbose_name = "дистрибутив клиента"
        verbose_name_plural = "дистрибутивы клиентов"
        ordering = ["client_title", "distr_no", "id"]
        indexes = [
            models.Index(fields=["distr_no", "state"], name="updates_cli_distr__54df7a_idx"),
            models.Index(fields=["curator_code"], name="updates_cli_curator_539ca5_idx"),
            models.Index(fields=["payed_till"], name="updates_cli_payed_t_12e14a_idx"),
            models.Index(fields=["state", "disappeared_at"], name="updates_cli_state_381b29_idx"),
        ]

    def __str__(self) -> str:
        return f"{self.client_title or 'Без названия'} ({self.distr_no})"

    @property
    def missing_note(self) -> str:
        if self.state == self.RecordState.MISSING and self.disappeared_at:
            return f"С {self.disappeared_at:%d.%m.%Y} нет в списке клиентов"
        return ""


class IgnoredDistributionNumber(TimeStampedModel):
    distr_no = models.CharField("Distr no.", max_length=32, unique=True, db_index=True)
    reason = models.CharField("причина", max_length=255, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)

    class Meta:
        verbose_name = "исключенный неопознанный Distr no."
        verbose_name_plural = "исключенные неопознанные Distr no."
        ordering = ["distr_no"]

    def __str__(self) -> str:
        return self.distr_no


class CuratorAccount(TimeStampedModel):
    code = models.CharField("код куратора", max_length=32, unique=True)
    display_name = models.CharField("имя куратора", max_length=64)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, related_name="curator_accounts", on_delete=models.SET_NULL)
    work_email = models.EmailField("рабочий e-mail", blank=True)
    work_phone = models.CharField("рабочий телефон", max_length=64, blank=True)
    position = models.CharField("должность", max_length=128, blank=True)
    email_signature = models.TextField("подпись для писем", blank=True)
    warning_acknowledgement_reset_days = models.PositiveSmallIntegerField(
        "снимать отметку Предупреждён через дней",
        default=7,
        validators=[MinValueValidator(1), MaxValueValidator(365)],
    )

    class Meta:
        verbose_name = "учетка куратора"
        verbose_name_plural = "учетки кураторов"
        ordering = ["code"]

    def __str__(self) -> str:
        return f"{self.display_name} ({self.code})"


class ClientPresenceHistory(TimeStampedModel):
    class EventType(models.TextChoices):
        SEEN = "seen", "Найден в Excel"
        MISSING = "missing", "Отсутствует в полном Excel"
        ARCHIVED = "archived", "Переведен в архив"
        RESTORED = "restored", "Восстановлен"

    distribution = models.ForeignKey(ClientDistribution, related_name="presence_history", on_delete=models.CASCADE)
    batch = models.ForeignKey(ImportBatch, null=True, blank=True, on_delete=models.SET_NULL)
    event_type = models.CharField("событие", max_length=16, choices=EventType.choices)
    event_date = models.DateField("дата события", default=timezone.localdate)
    note = models.TextField("примечание", blank=True)

    class Meta:
        verbose_name = "история присутствия"
        verbose_name_plural = "история присутствия"
        ordering = ["-event_date", "-created_at"]


class ClientChangeLog(TimeStampedModel):
    distribution = models.ForeignKey(ClientDistribution, related_name="change_log", on_delete=models.CASCADE)
    changed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)
    field_name = models.CharField("поле", max_length=64)
    old_value = models.TextField("старое значение", blank=True)
    new_value = models.TextField("новое значение", blank=True)

    class Meta:
        verbose_name = "изменение клиента"
        verbose_name_plural = "изменения клиентов"
        ordering = ["-created_at"]


class UserActionLog(TimeStampedModel):
    class ActionType(models.TextChoices):
        CLIENT_CREATED = "client_created", "Создан клиент"
        CLIENT_UPDATED = "client_updated", "Изменены данные клиента"
        CLIENT_ARCHIVED = "client_archived", "Клиент перенесен в архив"
        CLIENT_RESTORED = "client_restored", "Клиент восстановлен"
        CLIENT_DELETED = "client_deleted", "Клиент удален"
        PLACEHOLDER_LINKED = "placeholder_linked", "Дистрибутив связан с клиентом"
        DISTRIBUTION_SPLIT = "distribution_split", "Distr no. разделен"
        XML_LINKED = "xml_linked", "XML связан с клиентом"
        WARNING_ACKNOWLEDGED = "warning_acknowledged", "Напоминание о необходимости сделать обновление"
        WARNING_CLEARED = "warning_cleared", "Отметка предупреждения снята"
        EXCEL_IMPORTED = "excel_imported", "Импортирован Excel"
        XML_IMPORTED = "xml_imported", "Импортирован XML"
        SETTINGS_CHANGED = "settings_changed", "Изменены настройки"
        USER_CREATED = "user_created", "Создан пользователь"
        USER_PASSWORD_CHANGED = "user_password_changed", "Изменен пароль пользователя"
        CURATOR_LINKED = "curator_linked", "Куратор привязан к пользователю"
        EMAIL_DRAFT_CREATED = "email_draft_created", "Подготовлен черновик письма"
        EMAIL_PREVIEWED = "email_previewed", "Письмо просмотрено"
        EMAIL_CONFIRMED = "email_confirmed", "Письмо подтверждено"
        EMAIL_QUEUED = "email_queued", "Письмо поставлено в очередь"
        EMAIL_WORKER_CLAIMED = "email_worker_claimed", "Письмо взято обработчиком"
        EMAIL_SUBMITTED = "email_submitted", "Письмо обработано backend"
        EMAIL_FAILED = "email_failed", "Ошибка письма"
        EMAIL_RETRIED = "email_retried", "Повтор письма"
        EMAIL_HELD = "email_held", "Письмо отложено"
        EMAIL_RESUMED = "email_resumed", "Отложенное письмо возобновлено"
        EMAIL_SENDING_CONTROL = "email_sending_control", "Изменен режим отправки"
        EMAIL_LIMIT_BLOCKED = "email_limit_blocked", "Письмо заблокировано лимитом"
        EMAIL_EMERGENCY_STOP = "email_emergency_stop", "Аварийная остановка почты"
        EMAIL_DELIVERY_EVENT = "email_delivery_event", "Событие доставки письма"
        EMAIL_SUPPRESSION_CHANGED = "email_suppression_changed", "Изменена блокировка адреса"
        TEMPLATE_CHANGED = "template_changed", "Изменен шаблон письма"
        CHANNEL_CHANGED = "channel_changed", "Изменен канал отправки"
        PACKAGE_CHANGED = "package_changed", "Изменен комплект пополнения"
        PACKAGE_UPLOAD_FAILED = "package_upload_failed", "Ошибка загрузки комплекта"
        PACKAGE_ACTIVATED = "package_activated", "Комплект активирован"
        PACKAGE_REVOKED = "package_revoked", "Комплект отозван"
        PACKAGE_ATTACHED = "package_attached", "Комплект привязан к письму"
        DIGEST_CHANGED = "digest_changed", "Изменен обзор обновления"

    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, related_name="action_logs", on_delete=models.SET_NULL)
    distribution = models.ForeignKey(ClientDistribution, null=True, blank=True, related_name="action_logs", on_delete=models.SET_NULL)
    action_type = models.CharField("тип действия", max_length=64, choices=ActionType.choices)
    title = models.CharField("действие", max_length=255)
    description = models.TextField("описание", blank=True)
    distribution_distr_no = models.CharField("Distr no.", max_length=32, blank=True, db_index=True)
    distribution_title = models.CharField("клиент", max_length=255, blank=True)
    metadata = models.JSONField("детали", default=dict, blank=True)

    class Meta:
        verbose_name = "действие пользователя"
        verbose_name_plural = "действия пользователей"
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["actor", "created_at"], name="updates_act_actor_944e8d_idx"),
            models.Index(fields=["distribution", "created_at"], name="updates_act_dist_72fdb1_idx"),
            models.Index(fields=["action_type", "created_at"], name="updates_act_type_6b5095_idx"),
        ]

    def __str__(self) -> str:
        actor = self.actor.username if self.actor else "system"
        return f"{self.created_at:%Y-%m-%d %H:%M} {actor}: {self.title}"


class MailSendingControl(TimeStampedModel):
    class RecipientPolicy(models.TextChoices):
        TEST_ONLY = "test_only", "Test allowlist only"
        REAL_RECIPIENTS = "real_recipients", "Approved real recipients"

    sending_enabled = models.BooleanField("отправка разрешена", default=False)
    emergency_stop = models.BooleanField("аварийная остановка", default=True)
    recipient_policy = models.CharField("режим получателей", max_length=32, choices=RecipientPolicy.choices, default=RecipientPolicy.TEST_ONLY)
    enabled_until = models.DateTimeField("разрешено до", null=True, blank=True)
    reason = models.CharField("причина", max_length=255, blank=True)
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, related_name="mail_sending_controls", on_delete=models.SET_NULL)

    class Meta:
        verbose_name = "режим отправки писем"
        verbose_name_plural = "режим отправки писем"

    def __str__(self) -> str:
        if self.sending_enabled and not self.emergency_stop:
            return "Отправка временно разрешена"
        return "Отправка остановлена"


class EmailChannel(TimeStampedModel):
    class ChannelType(models.TextChoices):
        SMTP = "smtp", "SMTP"

    name = models.CharField("название", max_length=128, unique=True)
    channel_type = models.CharField("тип канала", max_length=16, choices=ChannelType.choices, default=ChannelType.SMTP)
    env_prefix = models.CharField("префикс .env", max_length=64, unique=True)
    is_active = models.BooleanField("активен", default=False)
    from_name = models.CharField("From name", max_length=128, blank=True)
    from_email = models.EmailField("From e-mail", blank=True)
    reply_to_email = models.EmailField("Reply-To", blank=True)
    description = models.TextField("описание", blank=True)

    class Meta:
        verbose_name = "канал отправки"
        verbose_name_plural = "каналы отправки"
        permissions = [
            ("manage_email_channels", "Can manage email channels"),
        ]

    def __str__(self) -> str:
        return self.name

    def clean(self) -> None:
        super().clean()
        if any(token in self.env_prefix.lower() for token in ["password", "secret", "token"]):
            raise ValidationError({"env_prefix": "Префикс не должен содержать название секрета."})

    @property
    def env_keys(self) -> dict[str, str]:
        prefix = self.env_prefix.upper()
        return {
            "host": f"{prefix}_SMTP_HOST",
            "port": f"{prefix}_SMTP_PORT",
            "username": f"{prefix}_SMTP_USERNAME",
            "secret": f"{prefix}_SMTP_PASSWORD",
        }


class EmailTemplate(TimeStampedModel):
    class TemplateKind(models.TextChoices):
        SOFT_REMINDER = "soft_reminder", "Мягкое напоминание"
        FIRM_REMINDER = "firm_reminder", "Настойчивое напоминание"
        MANUAL_UPDATE = "manual_update", "Ручное пополнение"

    name = models.CharField("название", max_length=128)
    kind = models.CharField("тип", max_length=32, choices=TemplateKind.choices)
    subject = models.CharField("тема", max_length=255)
    html_body = models.TextField("HTML текст")
    text_body = models.TextField("текст")
    is_active = models.BooleanField("активен", default=True)
    staff_only = models.BooleanField("только для администраторов", default=False)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, related_name="+", on_delete=models.SET_NULL)

    class Meta:
        verbose_name = "шаблон письма"
        verbose_name_plural = "шаблоны писем"
        permissions = [
            ("manage_email_templates", "Can manage email templates"),
        ]
        indexes = [
            models.Index(fields=["kind", "is_active"], name="upd_tmpl_kind_active_idx"),
        ]

    def __str__(self) -> str:
        return self.name

    def create_version(self, *, created_by=None) -> "EmailTemplateVersion":
        latest = self.versions.order_by("-version_number").first()
        version_number = 1 if latest is None else latest.version_number + 1
        return EmailTemplateVersion.objects.create(
            template=self,
            version_number=version_number,
            subject=self.subject,
            html_body=self.html_body,
            text_body=self.text_body,
            created_by=created_by,
        )


class EmailTemplateVersion(TimeStampedModel):
    template = models.ForeignKey(EmailTemplate, related_name="versions", on_delete=models.CASCADE)
    version_number = models.PositiveIntegerField("версия")
    subject = models.CharField("тема", max_length=255)
    html_body = models.TextField("HTML текст")
    text_body = models.TextField("текст")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, related_name="+", on_delete=models.SET_NULL)

    class Meta:
        verbose_name = "версия шаблона"
        verbose_name_plural = "версии шаблонов"
        ordering = ["template", "-version_number"]
        constraints = [
            models.UniqueConstraint(fields=["template", "version_number"], name="uniq_email_template_version"),
        ]

    def __str__(self) -> str:
        return f"{self.template} v{self.version_number}"


class UpdateDigest(TimeStampedModel):
    class DigestStatus(models.TextChoices):
        DRAFT = "draft", "Черновик"
        ACTIVE = "active", "Активен"
        ARCHIVED = "archived", "Архив"

    title = models.CharField("заголовок", max_length=255)
    update_period = models.CharField("период", max_length=128, blank=True)
    html_body = models.TextField("HTML обзор")
    text_body = models.TextField("текстовый обзор")
    status = models.CharField("статус", max_length=16, choices=DigestStatus.choices, default=DigestStatus.DRAFT)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, related_name="+", on_delete=models.SET_NULL)

    class Meta:
        verbose_name = "обзор обновления"
        verbose_name_plural = "обзоры обновлений"
        permissions = [
            ("manage_update_digests", "Can manage update digests"),
        ]

    def __str__(self) -> str:
        return self.title

    def create_version(self, *, created_by=None) -> "UpdateDigestVersion":
        latest = self.versions.order_by("-version_number").first()
        version_number = 1 if latest is None else latest.version_number + 1
        return UpdateDigestVersion.objects.create(
            digest=self,
            version_number=version_number,
            title=self.title,
            update_period=self.update_period,
            html_body=self.html_body,
            text_body=self.text_body,
            created_by=created_by,
        )


class UpdateDigestVersion(TimeStampedModel):
    digest = models.ForeignKey(UpdateDigest, related_name="versions", on_delete=models.CASCADE)
    version_number = models.PositiveIntegerField("версия")
    title = models.CharField("заголовок", max_length=255)
    update_period = models.CharField("период", max_length=128, blank=True)
    html_body = models.TextField("HTML обзор")
    text_body = models.TextField("текстовый обзор")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, related_name="+", on_delete=models.SET_NULL)

    class Meta:
        verbose_name = "версия обзора"
        verbose_name_plural = "версии обзоров"
        ordering = ["digest", "-version_number"]
        constraints = [
            models.UniqueConstraint(fields=["digest", "version_number"], name="uniq_update_digest_version"),
        ]

    def __str__(self) -> str:
        return f"{self.title} v{self.version_number}"


class UpdatePackage(TimeStampedModel):
    class PackageStatus(models.TextChoices):
        DRAFT = "draft", "Черновик"
        ACTIVE = "active", "Активен"
        STALE = "stale", "Заменен"
        EXPIRED = "expired", "Просрочен"
        REVOKED = "revoked", "Отозван"

    class ValidationStatus(models.TextChoices):
        VALID = "valid", "Комплект корректен"
        VALID_TOO_LARGE_FOR_EMAIL = "valid_too_large_for_email", "Корректен, но слишком велик для e-mail"
        INVALID = "invalid", "Комплект некорректен"

    title = models.CharField("название", max_length=255)
    version_number = models.PositiveIntegerField("версия", default=1)
    valid_from = models.DateField("дата комплекта")
    status = models.CharField("статус", max_length=16, choices=PackageStatus.choices, default=PackageStatus.DRAFT)
    validation_status = models.CharField("результат проверки", max_length=32, choices=ValidationStatus.choices, default=ValidationStatus.INVALID)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, related_name="+", on_delete=models.SET_NULL)
    activated_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, related_name="+", on_delete=models.SET_NULL)
    activated_at = models.DateTimeField("активирован", null=True, blank=True)
    revoked_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, related_name="+", on_delete=models.SET_NULL)
    revoked_at = models.DateTimeField("отозван", null=True, blank=True)
    revoke_reason = models.TextField("причина отзыва", blank=True)
    date_token = models.CharField("MMDD", max_length=4, db_index=True, blank=True)
    package_fingerprint = models.CharField("fingerprint комплекта", max_length=64, unique=True, null=True, blank=True)
    source_total_size = models.PositiveBigIntegerField("размер исходных файлов", default=0)
    source_size_limit_mb = models.PositiveIntegerField("лимит исходных файлов MB", default=25)
    zip_attachment_limit_mb = models.PositiveIntegerField("лимит ZIP для e-mail MB", default=6)
    mime_size_limit_mb = models.PositiveIntegerField("лимит MIME MB", default=10)
    zip_filename = models.CharField("имя ZIP", max_length=255, blank=True)
    zip_storage_path = models.CharField("путь ZIP", max_length=512, blank=True)
    zip_size = models.PositiveBigIntegerField("размер ZIP", null=True, blank=True)
    zip_sha256 = models.CharField("SHA-256 ZIP", max_length=64, blank=True)
    zip_created_at = models.DateTimeField("ZIP сформирован", null=True, blank=True)
    email_usable = models.BooleanField("можно использовать в e-mail", default=False)
    validation_messages = models.JSONField("сообщения проверки", default=list, blank=True)
    admin_override_reason = models.TextField("причина override", blank=True)

    class Meta:
        verbose_name = "комплект пополнения"
        verbose_name_plural = "комплекты пополнения"
        indexes = [
            models.Index(fields=["status", "valid_from"], name="upd_pkg_status_date_idx"),
            models.Index(fields=["validation_status"], name="upd_pkg_validation_idx"),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["status"],
                condition=models.Q(status="active"),
                name="uniq_active_update_package",
            ),
        ]
        permissions = [
            ("manage_update_packages", "Can manage update packages"),
            ("download_update_package", "Can download update package files"),
        ]

    def __str__(self) -> str:
        return self.title

    def age_days(self, on_date=None) -> int:
        on_date = on_date or timezone.localdate()
        return (on_date - self.valid_from).days

    def sendability(self, on_date=None) -> str:
        age = self.age_days(on_date)
        days_left = 89 - age
        if age < 0:
            return "future"
        if age >= 90:
            return "blocked"
        if days_left < 7:
            return "admin_confirmation_required"
        return "normal"

    @property
    def age_bucket(self) -> str:
        return self.sendability()


class UpdatePackageFile(TimeStampedModel):
    package = models.ForeignKey(UpdatePackage, related_name="files", on_delete=models.CASCADE)
    file_index = models.PositiveSmallIntegerField("номер файла")
    canonical_filename = models.CharField("каноническое имя", max_length=255, blank=True)
    original_filename = models.CharField("имя файла", max_length=255)
    storage_path = models.CharField("приватный путь", max_length=512, blank=True)
    size = models.PositiveBigIntegerField("размер", default=0)
    sha256 = models.CharField("SHA-256", max_length=64, blank=True)
    mime_type = models.CharField("MIME type", max_length=128, blank=True)

    class Meta:
        verbose_name = "файл комплекта"
        verbose_name_plural = "файлы комплекта"
        ordering = ["package", "file_index"]
        constraints = [
            models.UniqueConstraint(fields=["package", "file_index"], name="uniq_update_package_file_index"),
            models.CheckConstraint(check=models.Q(file_index__gte=1) & models.Q(file_index__lte=4), name="chk_update_package_file_index_1_4"),
        ]

    def __str__(self) -> str:
        return self.original_filename


class EmailPreparationBatch(TimeStampedModel):
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, related_name="+", on_delete=models.SET_NULL)
    note = models.CharField("примечание", max_length=255, blank=True)

    class Meta:
        verbose_name = "подготовка писем"
        verbose_name_plural = "подготовки писем"

    def __str__(self) -> str:
        return f"Email batch {self.pk or 'new'}"


def generate_email_correlation_token() -> str:
    return secrets.token_urlsafe(32)


class OutgoingEmail(TimeStampedModel):
    class Status(models.TextChoices):
        DRAFT = "draft", "Черновик"
        PREVIEWED = "previewed", "Просмотрено"
        CONFIRMED = "confirmed", "Подтверждено"
        QUEUED = "queued", "В очереди"
        SENDING = "sending", "Отправляется"
        SUBMITTED = "submitted", "Обработано backend"
        SUBMISSION_UNKNOWN = "submission_unknown", "Результат отправки неизвестен"
        DELIVERED = "delivered", "Доставлено"
        TEMPORARY_FAILED = "temporary_failed", "Временная ошибка"
        PERMANENT_FAILED = "permanent_failed", "Постоянная ошибка"
        HELD = "held", "Отложено"
        CANCELLED = "cancelled", "Отменено"
        SUPPRESSED = "suppressed", "Заблокировано"

    class DeliveryStatus(models.TextChoices):
        PENDING = "pending", "Ожидается"
        DELIVERED = "delivered", "Доставлено"
        DELAYED = "delayed", "Задерживается"
        HARD_BOUNCED = "hard_bounced", "Жесткий возврат"
        INVALID = "invalid", "Некорректный адрес"
        BLOCKED = "blocked", "Заблокировано провайдером"
        COMPLAINED = "complained", "Жалоба на письмо"

    SNAPSHOT_FIELDS = {
        "correlation_token",
        "recipient_email",
        "subject_snapshot",
        "html_body_snapshot",
        "text_body_snapshot",
        "from_name_snapshot",
        "from_email_snapshot",
        "reply_to_email_snapshot",
        "curator_display_name_snapshot",
        "curator_work_email_snapshot",
        "curator_work_phone_snapshot",
        "curator_position_snapshot",
        "curator_signature_snapshot",
        "template_version_id",
        "digest_version_id",
        "channel_id",
        "package_id",
    }
    LOCKED_STATUSES = {
        Status.CONFIRMED,
        Status.QUEUED,
        Status.SENDING,
        Status.SUBMITTED,
        Status.SUBMISSION_UNKNOWN,
        Status.DELIVERED,
        Status.TEMPORARY_FAILED,
        Status.PERMANENT_FAILED,
        Status.HELD,
        Status.CANCELLED,
        Status.SUPPRESSED,
    }

    preparation_batch = models.ForeignKey(EmailPreparationBatch, null=True, blank=True, related_name="emails", on_delete=models.CASCADE)
    distribution = models.ForeignKey(ClientDistribution, related_name="outgoing_emails", on_delete=models.PROTECT)
    idempotency_key = models.UUIDField("idempotency key", default=uuid4, unique=True, editable=False)
    correlation_token = models.CharField("correlation token", max_length=96, default=generate_email_correlation_token, unique=True, editable=False)
    recipient_email = models.EmailField("получатель")
    status = models.CharField("статус", max_length=32, choices=Status.choices, default=Status.DRAFT)
    delivery_status = models.CharField("статус доставки", max_length=32, choices=DeliveryStatus.choices, default=DeliveryStatus.PENDING)
    delivery_updated_at = models.DateTimeField("последнее событие доставки", null=True, blank=True)
    delivery_last_reason = models.TextField("причина доставки", blank=True)
    delivery_requires_review = models.BooleanField("требует проверки доставки", default=False)
    template_version = models.ForeignKey(EmailTemplateVersion, null=True, blank=True, related_name="emails", on_delete=models.PROTECT)
    digest_version = models.ForeignKey(UpdateDigestVersion, null=True, blank=True, related_name="emails", on_delete=models.PROTECT)
    channel = models.ForeignKey(EmailChannel, null=True, blank=True, related_name="emails", on_delete=models.PROTECT)
    package = models.ForeignKey(UpdatePackage, null=True, blank=True, related_name="emails", on_delete=models.PROTECT)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, related_name="prepared_emails", on_delete=models.SET_NULL)
    confirmed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, related_name="+", on_delete=models.SET_NULL)
    subject_snapshot = models.CharField("тема", max_length=255)
    html_body_snapshot = models.TextField("HTML снимок")
    text_body_snapshot = models.TextField("текстовый снимок")
    from_name_snapshot = models.CharField("From name", max_length=128)
    from_email_snapshot = models.EmailField("From e-mail")
    reply_to_email_snapshot = models.EmailField("Reply-To")
    curator_display_name_snapshot = models.CharField("куратор", max_length=128, blank=True)
    curator_work_email_snapshot = models.EmailField("e-mail куратора", blank=True)
    curator_work_phone_snapshot = models.CharField("телефон куратора", max_length=64, blank=True)
    curator_position_snapshot = models.CharField("должность куратора", max_length=128, blank=True)
    curator_signature_snapshot = models.TextField("подпись", blank=True)
    previewed_at = models.DateTimeField("просмотрено", null=True, blank=True)
    confirmed_at = models.DateTimeField("подтверждено", null=True, blank=True)
    confirmed_fingerprint = models.CharField("fingerprint подтверждения", max_length=64, blank=True)
    queued_at = models.DateTimeField("поставлено в очередь", null=True, blank=True)
    held_from_status = models.CharField("статус до отложения", max_length=32, blank=True)
    held_at = models.DateTimeField("отложено", null=True, blank=True)
    held_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, related_name="+", on_delete=models.SET_NULL)
    submitted_at = models.DateTimeField("передано SMTP", null=True, blank=True)
    last_error = models.TextField("последняя ошибка", blank=True)

    class Meta:
        verbose_name = "исходящее письмо"
        verbose_name_plural = "исходящие письма"
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(fields=["preparation_batch", "recipient_email"], name="uniq_email_recipient_in_batch"),
        ]
        indexes = [
            models.Index(fields=["status", "created_at"], name="upd_email_status_created_idx"),
            models.Index(fields=["status", "queued_at"], name="upd_email_status_queued_idx"),
            models.Index(fields=["delivery_status", "delivery_updated_at"], name="upd_email_delivery_status_idx"),
            models.Index(fields=["recipient_email"], name="upd_email_recipient_idx"),
        ]
        permissions = [
            ("prepare_email", "Can prepare email previews"),
            ("queue_test_email", "Can put confirmed email into test queue"),
            ("retry_test_email", "Can retry test email"),
            ("hold_email_sending", "Can hold email sending"),
            ("resume_held_email", "Can resume held email sending"),
            ("download_test_email_file", "Can download test email file"),
            ("lift_email_suppression", "Can lift suppressed email address"),
        ]

    def __str__(self) -> str:
        return f"{self.recipient_email} {self.user_status_label}"

    @staticmethod
    def submitted_label_for_backend(backend: str) -> str:
        backend = (backend or "").lower()
        if backend == "file":
            return "Сохранено в тестовый файл"
        if backend == "locmem":
            return "Обработано тестовым backend"
        if backend == "smtp":
            return "Передано SMTP"
        return "Обработано backend"

    @property
    def latest_attempt(self):
        prefetched = getattr(self, "_prefetched_objects_cache", {}).get("send_attempts")
        if prefetched is not None:
            return max(prefetched, key=lambda item: item.attempt_number, default=None)
        return self.send_attempts.order_by("-attempt_number").first()

    @property
    def latest_delivery_event(self):
        prefetched = getattr(self, "_prefetched_objects_cache", {}).get("delivery_events")
        if prefetched is not None:
            return max(prefetched, key=lambda item: item.occurred_at, default=None)
        return self.delivery_events.order_by("-occurred_at").first()

    @property
    def masked_recipient_email(self) -> str:
        address = self.recipient_email or ""
        if "@" not in address:
            return "-"
        local, domain = address.split("@", 1)
        if "." in domain:
            domain_name, suffix = domain.rsplit(".", 1)
            masked_domain = f"{domain_name[:1]}***.{suffix}"
        else:
            masked_domain = "***"
        masked_local = f"{local[:2]}***" if len(local) > 2 else f"{local[:1]}***"
        return f"{masked_local}@{masked_domain}"

    @property
    def is_recipient_suppressed(self) -> bool:
        return EmailSuppression.objects.filter(recipient_email=(self.recipient_email or "").strip().lower(), is_active=True).exists()

    @property
    def can_be_held(self) -> bool:
        return self.status in {
            self.Status.PREVIEWED,
            self.Status.CONFIRMED,
            self.Status.QUEUED,
            self.Status.TEMPORARY_FAILED,
            self.Status.SUBMISSION_UNKNOWN,
        }

    @property
    def can_be_resumed(self) -> bool:
        return self.status == self.Status.HELD

    @property
    def can_be_cancelled(self) -> bool:
        return self.status in {
            self.Status.DRAFT,
            self.Status.PREVIEWED,
            self.Status.CONFIRMED,
            self.Status.QUEUED,
            self.Status.TEMPORARY_FAILED,
            self.Status.HELD,
        }

    @property
    def delivery_status_label(self) -> str:
        return self.get_delivery_status_display()

    @property
    def user_status_label(self) -> str:
        if self.status == self.Status.SUBMITTED:
            attempt = self.latest_attempt
            return self.submitted_label_for_backend(attempt.backend if attempt else "")
        if self.status == self.Status.SUBMISSION_UNKNOWN:
            return "Результат отправки неизвестен"
        if self.status == self.Status.DELIVERED:
            return "Доставлено"
        return self.get_status_display()

    def clean(self) -> None:
        super().clean()
        self.recipient_email = (self.recipient_email or "").strip().lower()
        if self.pk:
            old = type(self).objects.get(pk=self.pk)
            self._validate_transition(old.status, self.status)
            if old.status in self.LOCKED_STATUSES:
                changed = [
                    field
                    for field in self.SNAPSHOT_FIELDS
                    if getattr(old, field) != getattr(self, field)
                ]
                if changed:
                    raise ValidationError("После подтверждения снимок письма неизменяем. Создайте новое подтверждение.")
        elif self.status != self.Status.DRAFT:
            raise ValidationError("Новое письмо должно создаваться в статусе черновика.")

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)

    def _validate_transition(self, old_status: str, new_status: str) -> None:
        if old_status == new_status:
            return
        from .email_workflow import validate_email_status_transition

        validate_email_status_transition(old_status, new_status)

    def transition_to(self, new_status: str, *, actor=None) -> None:
        now = timezone.now()
        if new_status == self.Status.PREVIEWED:
            self.previewed_at = now
        elif new_status == self.Status.CONFIRMED:
            from .email_preparation import snapshot_fingerprint

            self.confirmed_at = now
            self.confirmed_by = actor
            self.confirmed_fingerprint = snapshot_fingerprint(self)
        elif new_status == self.Status.QUEUED:
            self.queued_at = now
        elif new_status == self.Status.HELD:
            self.held_at = self.held_at or now
            self.queued_at = None
        elif new_status == self.Status.SUBMITTED:
            self.submitted_at = now
        if self.status == self.Status.HELD and new_status != self.Status.HELD:
            self.held_from_status = ""
            self.held_at = None
            self.held_by = None
        self.status = new_status
        self.save()


class OutgoingEmailRecipient(TimeStampedModel):
    class RecipientType(models.TextChoices):
        TO = "to", "To"

    email = models.OneToOneField(OutgoingEmail, related_name="recipient", on_delete=models.CASCADE)
    recipient_type = models.CharField("тип", max_length=8, choices=RecipientType.choices, default=RecipientType.TO)
    address = models.EmailField("адрес")

    class Meta:
        verbose_name = "получатель письма"
        verbose_name_plural = "получатели писем"

    def clean(self) -> None:
        super().clean()
        self.address = (self.address or "").strip().lower()
        if self.email_id and self.address != self.email.recipient_email:
            raise ValidationError({"address": "Адрес получателя должен совпадать со снимком письма."})

    def save(self, *args, **kwargs):
        self.address = (self.address or "").strip().lower()
        self.clean()
        return super().save(*args, **kwargs)


class EmailSendAttempt(TimeStampedModel):
    class AttemptResult(models.TextChoices):
        STARTED = "started", "Начата"
        SUBMITTED = "submitted", "Сохранено file backend"
        TEMPORARY_FAILED = "temporary_failed", "Временная ошибка"
        PERMANENT_FAILED = "permanent_failed", "Постоянная ошибка"
        SUBMISSION_UNKNOWN = "submission_unknown", "Результат неизвестен"

    email = models.ForeignKey(OutgoingEmail, related_name="send_attempts", on_delete=models.CASCADE)
    attempt_number = models.PositiveIntegerField("попытка")
    backend = models.CharField("backend", max_length=32, default="file")
    started_at = models.DateTimeField("начало", default=timezone.now)
    finished_at = models.DateTimeField("окончание", null=True, blank=True)
    worker_id = models.CharField("worker id", max_length=128, blank=True)
    result = models.CharField("результат", max_length=32, choices=AttemptResult.choices, default=AttemptResult.STARTED)
    status_before = models.CharField("статус до", max_length=32)
    status_after = models.CharField("статус после", max_length=32)
    smtp_message_id = models.CharField("SMTP message id", max_length=255, blank=True)
    smtp_response_code = models.PositiveSmallIntegerField("SMTP response code", null=True, blank=True)
    smtp_response = models.TextField("SMTP response", blank=True)
    sanitized_error = models.TextField("очищенная ошибка", blank=True)
    mime_sha256 = models.CharField("MIME SHA-256", max_length=64, blank=True)
    artifact_path = models.CharField("file artifact", max_length=512, blank=True)
    can_retry = models.BooleanField("можно повторить", default=False)
    next_retry_at = models.DateTimeField("следующий повтор", null=True, blank=True)

    class Meta:
        verbose_name = "попытка отправки"
        verbose_name_plural = "попытки отправки"
        ordering = ["email", "attempt_number"]
        constraints = [
            models.UniqueConstraint(fields=["email", "attempt_number"], name="uniq_email_send_attempt_number"),
        ]
        indexes = [
            models.Index(fields=["result", "created_at"], name="upd_attempt_result_idx"),
            models.Index(fields=["backend", "created_at"], name="upd_attempt_backend_idx"),
        ]


class EmailDeliveryEvent(TimeStampedModel):
    class EventType(models.TextChoices):
        DELIVERED = "delivered", "Доставлено"
        SOFT_BOUNCE = "soft_bounce", "Временный возврат"
        DEFERRED = "deferred", "Отложено"
        HARD_BOUNCE = "hard_bounce", "Жесткий возврат"
        INVALID_EMAIL = "invalid_email", "Некорректный адрес"
        BLOCKED = "blocked", "Заблокировано провайдером"
        SPAM = "spam", "Жалоба на письмо"
        ERROR = "error", "Ошибка доставки"
        UNSUBSCRIBED = "unsubscribed", "Отписка"

    class MatchStatus(models.TextChoices):
        MATCHED = "matched", "Сопоставлено"
        UNMATCHED = "unmatched", "Не сопоставлено"
        IGNORED = "ignored", "Не обрабатывается"

    email = models.ForeignKey(OutgoingEmail, null=True, blank=True, related_name="delivery_events", on_delete=models.CASCADE)
    event_type = models.CharField("событие", max_length=32, choices=EventType.choices)
    delivery_status = models.CharField("статус доставки", max_length=32, choices=OutgoingEmail.DeliveryStatus.choices, default=OutgoingEmail.DeliveryStatus.PENDING)
    provider_event_id = models.CharField("provider event id", max_length=255, blank=True)
    event_fingerprint = models.CharField("fingerprint события", max_length=64, unique=True, null=True, blank=True)
    provider_message_id = models.CharField("provider message id", max_length=255, blank=True)
    correlation_token_hash = models.CharField("token hash", max_length=64, blank=True, db_index=True)
    match_status = models.CharField("статус сопоставления", max_length=32, choices=MatchStatus.choices, default=MatchStatus.MATCHED)
    reason = models.TextField("очищенная причина", blank=True)
    requires_review = models.BooleanField("требует проверки", default=False)
    occurred_at = models.DateTimeField("время события", default=timezone.now)
    received_at = models.DateTimeField("принято системой", default=timezone.now)
    metadata = models.JSONField("детали", default=dict, blank=True)

    class Meta:
        verbose_name = "событие доставки"
        verbose_name_plural = "события доставки"
        ordering = ["-occurred_at"]
        indexes = [
            models.Index(fields=["event_type", "occurred_at"], name="upd_delivery_event_idx"),
            models.Index(fields=["match_status", "received_at"], name="upd_delivery_match_idx"),
            models.Index(fields=["delivery_status", "occurred_at"], name="upd_delivery_status_idx"),
        ]


class EmailSuppression(TimeStampedModel):
    class Reason(models.TextChoices):
        HARD_BOUNCE = "hard_bounce", "Жесткий возврат"
        INVALID_EMAIL = "invalid_email", "Некорректный адрес"
        SPAM = "spam", "Жалоба на письмо"

    recipient_email = models.EmailField("адрес")
    reason = models.CharField("причина", max_length=32, choices=Reason.choices)
    source_event = models.ForeignKey(EmailDeliveryEvent, null=True, blank=True, related_name="suppressions", on_delete=models.SET_NULL)
    is_active = models.BooleanField("активно", default=True)
    details = models.TextField("детали", blank=True)
    lifted_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, related_name="+", on_delete=models.SET_NULL)
    lifted_at = models.DateTimeField("снято", null=True, blank=True)
    lift_reason = models.TextField("причина снятия", blank=True)

    class Meta:
        verbose_name = "блокировка адреса"
        verbose_name_plural = "блокировки адресов"
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(fields=["recipient_email"], condition=models.Q(is_active=True), name="uniq_active_email_suppression"),
        ]
        indexes = [
            models.Index(fields=["recipient_email", "is_active"], name="upd_suppression_email_idx"),
        ]

    def save(self, *args, **kwargs):
        self.recipient_email = (self.recipient_email or "").strip().lower()
        return super().save(*args, **kwargs)


class OutgoingEmailAttachment(TimeStampedModel):
    SNAPSHOT_FIELDS = {
        "package_id",
        "filename",
        "size",
        "sha256",
        "mime_type",
        "package_version",
        "package_valid_from",
        "package_fingerprint",
        "zip_storage_path",
        "file_manifest",
    }

    email = models.OneToOneField(OutgoingEmail, related_name="attachment_snapshot", on_delete=models.CASCADE)
    package = models.ForeignKey(UpdatePackage, related_name="email_attachments", on_delete=models.PROTECT)
    filename = models.CharField("имя ZIP", max_length=255)
    size = models.PositiveBigIntegerField("размер", default=0)
    sha256 = models.CharField("SHA-256", max_length=64)
    mime_type = models.CharField("MIME type", max_length=128, default="application/zip")
    generated_at = models.DateTimeField("сформирован", default=timezone.now)
    package_version = models.PositiveIntegerField("версия комплекта")
    package_valid_from = models.DateField("дата комплекта")
    package_fingerprint = models.CharField("fingerprint комплекта", max_length=64, blank=True)
    zip_storage_path = models.CharField("путь ZIP", max_length=512, blank=True)
    file_manifest = models.JSONField("файлы", default=list, blank=True)

    class Meta:
        verbose_name = "снимок вложения"
        verbose_name_plural = "снимки вложений"

    def clean(self) -> None:
        super().clean()
        if self.pk:
            old = type(self).objects.select_related("email").get(pk=self.pk)
            if old.email.status in OutgoingEmail.LOCKED_STATUSES:
                changed = [
                    field
                    for field in self.SNAPSHOT_FIELDS
                    if getattr(old, field) != getattr(self, field)
                ]
                if changed:
                    raise ValidationError("Снимок вложения подтвержденного письма неизменяем.")

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)


class XmlImport(TimeStampedModel):
    class MatchStatus(models.TextChoices):
        MATCHED = "matched", "Совпадает"
        FILE_XML_MISMATCH = "file_xml_mismatch", "Файл и XML не совпадают"
        CLIENT_NOT_FOUND = "client_not_found", "Клиент не найден"
        AMBIGUOUS_CLIENT = "ambiguous_client", "Несколько клиентов"
        PARSE_ERROR = "parse_error", "Ошибка чтения"

    batch = models.ForeignKey(ImportBatch, related_name="xml_imports", on_delete=models.CASCADE)
    distribution = models.ForeignKey(ClientDistribution, null=True, blank=True, related_name="xml_imports", on_delete=models.SET_NULL)
    source_filename = models.CharField("имя файла", max_length=255)
    file_distr_no = models.CharField("номер из файла", max_length=32, blank=True, db_index=True)
    xml_distr_no = models.CharField("номер из XML", max_length=32, blank=True, db_index=True)
    match_status = models.CharField("статус сопоставления", max_length=32, choices=MatchStatus.choices)
    imported_at = models.DateTimeField("дата импорта", default=timezone.now)
    raw_xml_json = models.JSONField("полный XML", default=dict, blank=True)
    parser_version = models.CharField("версия парсера", max_length=32, default="mvp-1")

    class Meta:
        verbose_name = "импорт XML"
        verbose_name_plural = "импорты XML"
        ordering = ["-imported_at"]
        indexes = [
            models.Index(fields=["xml_distr_no", "imported_at"], name="updates_xml_xml_dis_55e672_idx"),
            models.Index(fields=["match_status"], name="updates_xml_match_s_d10a6a_idx"),
        ]

    def __str__(self) -> str:
        return f"{self.source_filename} ({self.xml_distr_no or self.file_distr_no})"


class BankSnapshot(TimeStampedModel):
    class IntegrityStatus(models.TextChoices):
        OK = "ok", "Норма"
        WARNING = "warning", "Есть нарушения"
        NO_DATA = "no_data", "Нет данных"

    xml_import = models.OneToOneField(XmlImport, related_name="bank_snapshot", on_delete=models.CASCADE)
    distr_no = models.CharField("Distr no.", max_length=32, db_index=True)
    directory = models.CharField("directory", max_length=128, blank=True)
    name = models.CharField("name", max_length=255, blank=True)
    n_cat = models.IntegerField("nCat", null=True, blank=True)
    n_texts = models.IntegerField("nTexts", null=True, blank=True)
    n3 = models.IntegerField("n3", null=True, blank=True)
    n4 = models.IntegerField("n4", null=True, blank=True)
    n5 = models.IntegerField("n5", null=True, blank=True)
    n6 = models.IntegerField("n6", null=True, blank=True)
    compliance = models.CharField("compliance", max_length=32, blank=True)
    integrity_status = models.CharField("статус проверки", max_length=16, choices=IntegrityStatus.choices)
    violations = models.JSONField("нарушения", default=list, blank=True)

    class Meta:
        verbose_name = "снимок ИБ"
        verbose_name_plural = "снимки ИБ"
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["distr_no", "created_at"], name="updates_ban_distr__a3f7cd_idx"),
            models.Index(fields=["integrity_status"], name="updates_ban_integri_7fdfc5_idx"),
            models.Index(fields=["compliance"], name="updates_ban_complia_1fedb9_idx"),
        ]


class UpdateEvent(TimeStampedModel):
    distr_no = models.CharField("Distr no.", max_length=32, db_index=True)
    xml_import = models.ForeignKey(XmlImport, related_name="update_events", on_delete=models.CASCADE)
    source_slot = models.CharField("исходный номер", max_length=4)
    event_date = models.DateField("дата")
    event_time = models.TimeField("время")
    sysdate = models.DateField("sysdate", null=True, blank=True)
    docs = models.IntegerField("docs")
    kind = models.CharField("kind", max_length=1)
    complect = models.CharField("complect", max_length=64, blank=True)

    class Meta:
        verbose_name = "событие обновления"
        verbose_name_plural = "события обновлений"
        ordering = ["-event_date", "-event_time", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["distr_no", "event_date", "event_time", "docs", "kind", "complect"],
                name="uniq_update_event_by_business_key",
            )
        ]
        indexes = [
            models.Index(fields=["distr_no", "event_date", "event_time"], name="updates_upd_distr__195ed0_idx"),
            models.Index(fields=["kind"], name="updates_upd_kind_41ba9a_idx"),
        ]

    def __str__(self) -> str:
        return f"{self.distr_no} {self.event_date} {self.kind}"


class StatusThreshold(TimeStampedModel):
    green_max_days = models.PositiveIntegerField("зеленый до дней", default=31)
    yellow_max_days = models.PositiveIntegerField("желтый до дней", default=61)
    orange_max_days = models.PositiveIntegerField("оранжевый до дней", default=75)
    archive_after_days = models.PositiveIntegerField("архивировать через дней", default=92)
    regularity_analysis_days = models.PositiveIntegerField("период анализа регулярности", default=365)
    regularity_allowed_gap_days = models.PositiveIntegerField("допустимый перерыв в обновлениях", null=True, blank=True)
    regularity_exceedance_limit = models.PositiveIntegerField("превышений для нерегулярности", default=2)
    docs_anomaly_large_increase = models.PositiveIntegerField("крупный прирост документов", default=100)

    class Meta:
        verbose_name = "настройки порогов"
        verbose_name_plural = "настройки порогов"

    def __str__(self) -> str:
        return "Пороги статусов"

    @classmethod
    def current(cls) -> "StatusThreshold":
        obj, _created = cls.objects.get_or_create(pk=1)
        return obj

    @property
    def archive_after_delta(self) -> timedelta:
        return timedelta(days=self.archive_after_days)

    @property
    def effective_regularity_allowed_gap_days(self) -> int:
        return self.regularity_allowed_gap_days or self.green_max_days


class StatusSnapshot(TimeStampedModel):
    snapshot_date = models.DateField("дата снимка")
    curator_code = models.CharField("код куратора", max_length=32, blank=True)
    total = models.PositiveIntegerField("всего", default=0)
    green = models.PositiveIntegerField("актуально", default=0)
    yellow = models.PositiveIntegerField("внимание", default=0)
    orange = models.PositiveIntegerField("требуется связаться", default=0)
    red = models.PositiveIntegerField("SOS", default=0)
    gray = models.PositiveIntegerField("нет данных", default=0)

    class Meta:
        verbose_name = "снимок статусов"
        verbose_name_plural = "снимки статусов"
        ordering = ["-snapshot_date", "curator_code"]
        constraints = [
            models.UniqueConstraint(fields=["snapshot_date", "curator_code"], name="uniq_status_snapshot_by_day_curator")
        ]
        indexes = [
            models.Index(fields=["snapshot_date"], name="updates_sta_snapsho_14f0d0_idx"),
            models.Index(fields=["curator_code"], name="updates_sta_curator_94e5a1_idx"),
        ]

    def __str__(self) -> str:
        return f"{self.snapshot_date} {self.curator_code or 'all'}"


class DistributionStatusSnapshot(TimeStampedModel):
    snapshot_date = models.DateField("дата снимка")
    distribution = models.ForeignKey(ClientDistribution, related_name="status_snapshots", on_delete=models.CASCADE)
    distr_no = models.CharField("Distr no.", max_length=32, db_index=True)
    curator_code = models.CharField("код куратора", max_length=32, blank=True, db_index=True)
    color = models.CharField("цветовой статус", max_length=16)
    regularity = models.CharField("регулярность", max_length=32)
    days_without_update = models.IntegerField("дней без обновления", null=True, blank=True)

    class Meta:
        verbose_name = "снимок статуса дистрибутива"
        verbose_name_plural = "снимки статусов дистрибутивов"
        ordering = ["-snapshot_date", "distr_no"]
        constraints = [
            models.UniqueConstraint(fields=["snapshot_date", "distribution"], name="uniq_distribution_status_snapshot_day")
        ]
        indexes = [
            models.Index(fields=["snapshot_date", "color"], name="upd_dss_date_color_idx"),
            models.Index(fields=["curator_code", "snapshot_date"], name="upd_dss_cur_date_idx"),
        ]

    def __str__(self) -> str:
        return f"{self.snapshot_date} {self.distr_no} {self.color}"
