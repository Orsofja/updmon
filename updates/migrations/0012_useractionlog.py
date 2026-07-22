from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ("updates", "0011_clientdistribution_warning_acknowledgement"),
    ]

    operations = [
        migrations.CreateModel(
            name="UserActionLog",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("created_at", models.DateTimeField(auto_now_add=True, verbose_name="создано")),
                ("updated_at", models.DateTimeField(auto_now=True, verbose_name="обновлено")),
                (
                    "action_type",
                    models.CharField(
                        choices=[
                            ("client_created", "Создан клиент"),
                            ("client_updated", "Изменены данные клиента"),
                            ("client_archived", "Клиент перенесен в архив"),
                            ("client_restored", "Клиент восстановлен"),
                            ("client_deleted", "Клиент удален"),
                            ("placeholder_linked", "Дистрибутив связан с клиентом"),
                            ("distribution_split", "Distr no. разделен"),
                            ("xml_linked", "XML связан с клиентом"),
                            ("warning_acknowledged", "Напоминание о необходимости сделать обновление"),
                            ("warning_cleared", "Отметка предупреждения снята"),
                            ("excel_imported", "Импортирован Excel"),
                            ("xml_imported", "Импортирован XML"),
                            ("settings_changed", "Изменены настройки"),
                            ("user_created", "Создан пользователь"),
                            ("user_password_changed", "Изменен пароль пользователя"),
                            ("curator_linked", "Куратор привязан к пользователю"),
                        ],
                        max_length=64,
                        verbose_name="тип действия",
                    ),
                ),
                ("title", models.CharField(max_length=255, verbose_name="действие")),
                ("description", models.TextField(blank=True, verbose_name="описание")),
                ("distribution_distr_no", models.CharField(blank=True, db_index=True, max_length=32, verbose_name="Distr no.")),
                ("distribution_title", models.CharField(blank=True, max_length=255, verbose_name="клиент")),
                ("metadata", models.JSONField(blank=True, default=dict, verbose_name="детали")),
                (
                    "actor",
                    models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="action_logs", to=settings.AUTH_USER_MODEL),
                ),
                (
                    "distribution",
                    models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="action_logs", to="updates.clientdistribution"),
                ),
            ],
            options={
                "verbose_name": "действие пользователя",
                "verbose_name_plural": "действия пользователей",
                "ordering": ["-created_at"],
                "indexes": [
                    models.Index(fields=["actor", "created_at"], name="updates_act_actor_944e8d_idx"),
                    models.Index(fields=["distribution", "created_at"], name="updates_act_dist_72fdb1_idx"),
                    models.Index(fields=["action_type", "created_at"], name="updates_act_type_6b5095_idx"),
                ],
            },
        ),
    ]
