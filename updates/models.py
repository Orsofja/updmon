from __future__ import annotations

from datetime import timedelta

from django.conf import settings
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
