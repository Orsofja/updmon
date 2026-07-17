# Generated for Phase 1 foundation.

import django.db.models.deletion
import django.utils.timezone
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    initial = True

    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="StatusThreshold",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("created_at", models.DateTimeField(auto_now_add=True, verbose_name="создано")),
                ("updated_at", models.DateTimeField(auto_now=True, verbose_name="обновлено")),
                ("green_max_days", models.PositiveIntegerField(default=31, verbose_name="зеленый до дней")),
                ("yellow_max_days", models.PositiveIntegerField(default=61, verbose_name="желтый до дней")),
                ("orange_max_days", models.PositiveIntegerField(default=75, verbose_name="оранжевый до дней")),
                ("archive_after_days", models.PositiveIntegerField(default=92, verbose_name="архивировать через дней")),
            ],
            options={
                "verbose_name": "настройки порогов",
                "verbose_name_plural": "настройки порогов",
            },
        ),
        migrations.CreateModel(
            name="ImportBatch",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("created_at", models.DateTimeField(auto_now_add=True, verbose_name="создано")),
                ("updated_at", models.DateTimeField(auto_now=True, verbose_name="обновлено")),
                ("import_type", models.CharField(choices=[("excel_full", "Полный Excel"), ("excel_partial", "Частичный Excel"), ("xml_single", "Один XML"), ("xml_multiple", "Несколько XML"), ("xml_folder", "Папка XML")], max_length=32, verbose_name="тип импорта")),
                ("status", models.CharField(choices=[("started", "Запущен"), ("completed", "Завершен"), ("completed_with_warnings", "Завершен с предупреждениями"), ("failed", "Ошибка")], default="started", max_length=32, verbose_name="статус")),
                ("source_name", models.CharField(blank=True, max_length=255, verbose_name="источник")),
                ("started_at", models.DateTimeField(default=django.utils.timezone.now, verbose_name="начат")),
                ("finished_at", models.DateTimeField(blank=True, null=True, verbose_name="завершен")),
                ("total_items", models.PositiveIntegerField(default=0, verbose_name="всего элементов")),
                ("success_items", models.PositiveIntegerField(default=0, verbose_name="успешно")),
                ("warning_items", models.PositiveIntegerField(default=0, verbose_name="предупреждения")),
                ("error_items", models.PositiveIntegerField(default=0, verbose_name="ошибки")),
                ("summary", models.JSONField(blank=True, default=dict, verbose_name="итог")),
                ("uploaded_by", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, to=settings.AUTH_USER_MODEL)),
            ],
            options={
                "verbose_name": "пакет импорта",
                "verbose_name_plural": "пакеты импорта",
                "ordering": ["-started_at"],
            },
        ),
        migrations.CreateModel(
            name="ClientDistribution",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("created_at", models.DateTimeField(auto_now_add=True, verbose_name="создано")),
                ("updated_at", models.DateTimeField(auto_now=True, verbose_name="обновлено")),
                ("distr_no", models.CharField(db_index=True, max_length=32, verbose_name="Distr no.")),
                ("client_title", models.CharField(blank=True, max_length=255, verbose_name="клиент")),
                ("phone", models.CharField(blank=True, max_length=128, verbose_name="телефон")),
                ("contact_name", models.CharField(blank=True, max_length=255, verbose_name="контакт")),
                ("special", models.CharField(blank=True, max_length=255, verbose_name="Special")),
                ("curator_code", models.CharField(blank=True, max_length=32, verbose_name="код куратора")),
                ("curator_name", models.CharField(blank=True, max_length=64, verbose_name="куратор")),
                ("email", models.EmailField(blank=True, max_length=254, verbose_name="e-mail")),
                ("installation_date", models.DateField(blank=True, null=True, verbose_name="дата установки")),
                ("payed_till", models.DateField(blank=True, null=True, verbose_name="оплачено до")),
                ("state", models.CharField(choices=[("active", "Активен"), ("missing", "Нет в актуальном списке"), ("archived", "Архив")], default="active", max_length=16, verbose_name="состояние")),
                ("disappeared_at", models.DateField(blank=True, null=True, verbose_name="дата исчезновения")),
                ("archived_at", models.DateTimeField(blank=True, null=True, verbose_name="дата архивирования")),
                ("restored_at", models.DateTimeField(blank=True, null=True, verbose_name="дата восстановления")),
                ("last_excel_row", models.PositiveIntegerField(blank=True, null=True, verbose_name="последняя строка Excel")),
                ("source_row_hash", models.CharField(blank=True, max_length=64, verbose_name="хэш строки")),
                ("last_seen_import", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="+", to="updates.importbatch")),
            ],
            options={
                "verbose_name": "дистрибутив клиента",
                "verbose_name_plural": "дистрибутивы клиентов",
                "ordering": ["client_title", "distr_no", "id"],
            },
        ),
        migrations.CreateModel(
            name="ImportIssue",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("created_at", models.DateTimeField(auto_now_add=True, verbose_name="создано")),
                ("updated_at", models.DateTimeField(auto_now=True, verbose_name="обновлено")),
                ("level", models.CharField(choices=[("info", "Информация"), ("warning", "Предупреждение"), ("error", "Ошибка")], max_length=16, verbose_name="уровень")),
                ("source", models.CharField(max_length=32, verbose_name="источник")),
                ("source_ref", models.CharField(blank=True, max_length=255, verbose_name="файл или строка")),
                ("issue_type", models.CharField(max_length=64, verbose_name="тип")),
                ("description", models.TextField(verbose_name="описание")),
                ("context", models.JSONField(blank=True, default=dict, verbose_name="контекст")),
                ("batch", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.CASCADE, related_name="issues", to="updates.importbatch")),
            ],
            options={
                "verbose_name": "замечание импорта",
                "verbose_name_plural": "замечания импорта",
                "ordering": ["-created_at"],
            },
        ),
        migrations.CreateModel(
            name="ClientPresenceHistory",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("created_at", models.DateTimeField(auto_now_add=True, verbose_name="создано")),
                ("updated_at", models.DateTimeField(auto_now=True, verbose_name="обновлено")),
                ("event_type", models.CharField(choices=[("seen", "Найден в Excel"), ("missing", "Отсутствует в полном Excel"), ("archived", "Переведен в архив"), ("restored", "Восстановлен")], max_length=16, verbose_name="событие")),
                ("event_date", models.DateField(default=django.utils.timezone.localdate, verbose_name="дата события")),
                ("note", models.TextField(blank=True, verbose_name="примечание")),
                ("batch", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, to="updates.importbatch")),
                ("distribution", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="presence_history", to="updates.clientdistribution")),
            ],
            options={
                "verbose_name": "история присутствия",
                "verbose_name_plural": "история присутствия",
                "ordering": ["-event_date", "-created_at"],
            },
        ),
        migrations.CreateModel(
            name="XmlImport",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("created_at", models.DateTimeField(auto_now_add=True, verbose_name="создано")),
                ("updated_at", models.DateTimeField(auto_now=True, verbose_name="обновлено")),
                ("source_filename", models.CharField(max_length=255, verbose_name="имя файла")),
                ("file_distr_no", models.CharField(blank=True, db_index=True, max_length=32, verbose_name="номер из файла")),
                ("xml_distr_no", models.CharField(blank=True, db_index=True, max_length=32, verbose_name="номер из XML")),
                ("match_status", models.CharField(choices=[("matched", "Совпадает"), ("file_xml_mismatch", "Файл и XML не совпадают"), ("client_not_found", "Клиент не найден"), ("ambiguous_client", "Несколько клиентов"), ("parse_error", "Ошибка чтения")], max_length=32, verbose_name="статус сопоставления")),
                ("imported_at", models.DateTimeField(default=django.utils.timezone.now, verbose_name="дата импорта")),
                ("raw_xml_json", models.JSONField(blank=True, default=dict, verbose_name="полный XML")),
                ("parser_version", models.CharField(default="mvp-1", max_length=32, verbose_name="версия парсера")),
                ("batch", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="xml_imports", to="updates.importbatch")),
                ("distribution", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="xml_imports", to="updates.clientdistribution")),
            ],
            options={
                "verbose_name": "импорт XML",
                "verbose_name_plural": "импорты XML",
                "ordering": ["-imported_at"],
            },
        ),
        migrations.CreateModel(
            name="BankSnapshot",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("created_at", models.DateTimeField(auto_now_add=True, verbose_name="создано")),
                ("updated_at", models.DateTimeField(auto_now=True, verbose_name="обновлено")),
                ("distr_no", models.CharField(db_index=True, max_length=32, verbose_name="Distr no.")),
                ("directory", models.CharField(blank=True, max_length=128, verbose_name="directory")),
                ("name", models.CharField(blank=True, max_length=255, verbose_name="name")),
                ("n_cat", models.IntegerField(blank=True, null=True, verbose_name="nCat")),
                ("n_texts", models.IntegerField(blank=True, null=True, verbose_name="nTexts")),
                ("n3", models.IntegerField(blank=True, null=True, verbose_name="n3")),
                ("n4", models.IntegerField(blank=True, null=True, verbose_name="n4")),
                ("n5", models.IntegerField(blank=True, null=True, verbose_name="n5")),
                ("n6", models.IntegerField(blank=True, null=True, verbose_name="n6")),
                ("compliance", models.CharField(blank=True, max_length=32, verbose_name="compliance")),
                ("integrity_status", models.CharField(choices=[("ok", "Норма"), ("warning", "Есть нарушения"), ("no_data", "Нет данных")], max_length=16, verbose_name="статус проверки")),
                ("violations", models.JSONField(blank=True, default=list, verbose_name="нарушения")),
                ("xml_import", models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, related_name="bank_snapshot", to="updates.xmlimport")),
            ],
            options={
                "verbose_name": "снимок ИБ",
                "verbose_name_plural": "снимки ИБ",
                "ordering": ["-created_at"],
            },
        ),
        migrations.CreateModel(
            name="UpdateEvent",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("created_at", models.DateTimeField(auto_now_add=True, verbose_name="создано")),
                ("updated_at", models.DateTimeField(auto_now=True, verbose_name="обновлено")),
                ("distr_no", models.CharField(db_index=True, max_length=32, verbose_name="Distr no.")),
                ("source_slot", models.CharField(max_length=4, verbose_name="исходный номер")),
                ("event_date", models.DateField(verbose_name="дата")),
                ("event_time", models.TimeField(verbose_name="время")),
                ("sysdate", models.DateField(blank=True, null=True, verbose_name="sysdate")),
                ("docs", models.IntegerField(verbose_name="docs")),
                ("kind", models.CharField(max_length=1, verbose_name="kind")),
                ("complect", models.CharField(blank=True, max_length=64, verbose_name="complect")),
                ("xml_import", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="update_events", to="updates.xmlimport")),
            ],
            options={
                "verbose_name": "событие обновления",
                "verbose_name_plural": "события обновлений",
                "ordering": ["-event_date", "-event_time", "-id"],
            },
        ),
        migrations.AddIndex(
            model_name="clientdistribution",
            index=models.Index(fields=["distr_no", "state"], name="updates_cli_distr__54df7a_idx"),
        ),
        migrations.AddIndex(
            model_name="clientdistribution",
            index=models.Index(fields=["curator_code"], name="updates_cli_curator_539ca5_idx"),
        ),
        migrations.AddIndex(
            model_name="clientdistribution",
            index=models.Index(fields=["payed_till"], name="updates_cli_payed_t_12e14a_idx"),
        ),
        migrations.AddIndex(
            model_name="clientdistribution",
            index=models.Index(fields=["state", "disappeared_at"], name="updates_cli_state_381b29_idx"),
        ),
        migrations.AddIndex(
            model_name="importissue",
            index=models.Index(fields=["level", "source", "issue_type"], name="updates_imp_level_31e693_idx"),
        ),
        migrations.AddIndex(
            model_name="importissue",
            index=models.Index(fields=["source_ref"], name="updates_imp_source__73fa31_idx"),
        ),
        migrations.AddIndex(
            model_name="xmlimport",
            index=models.Index(fields=["xml_distr_no", "imported_at"], name="updates_xml_xml_dis_55e672_idx"),
        ),
        migrations.AddIndex(
            model_name="xmlimport",
            index=models.Index(fields=["match_status"], name="updates_xml_match_s_d10a6a_idx"),
        ),
        migrations.AddIndex(
            model_name="banksnapshot",
            index=models.Index(fields=["distr_no", "created_at"], name="updates_ban_distr__a3f7cd_idx"),
        ),
        migrations.AddIndex(
            model_name="banksnapshot",
            index=models.Index(fields=["integrity_status"], name="updates_ban_integri_7fdfc5_idx"),
        ),
        migrations.AddIndex(
            model_name="banksnapshot",
            index=models.Index(fields=["compliance"], name="updates_ban_complia_1fedb9_idx"),
        ),
        migrations.AddIndex(
            model_name="updateevent",
            index=models.Index(fields=["distr_no", "event_date", "event_time"], name="updates_upd_distr__195ed0_idx"),
        ),
        migrations.AddIndex(
            model_name="updateevent",
            index=models.Index(fields=["kind"], name="updates_upd_kind_41ba9a_idx"),
        ),
        migrations.AddConstraint(
            model_name="updateevent",
            constraint=models.UniqueConstraint(fields=("distr_no", "event_date", "event_time", "docs", "kind", "complect"), name="uniq_update_event_by_business_key"),
        ),
    ]
