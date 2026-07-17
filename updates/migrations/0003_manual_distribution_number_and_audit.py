from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


def populate_excel_distr_no(apps, schema_editor):
    ClientDistribution = apps.get_model("updates", "ClientDistribution")
    for distribution in ClientDistribution.objects.all():
        distribution.excel_distr_no = distribution.distr_no
        distribution.save(update_fields=["excel_distr_no"])


class Migration(migrations.Migration):
    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ("updates", "0002_clientdistribution_raw_distr_no"),
    ]

    operations = [
        migrations.AddField(
            model_name="clientdistribution",
            name="excel_distr_no",
            field=models.CharField(blank=True, db_index=True, max_length=32, verbose_name="Distr no. из Excel"),
        ),
        migrations.AddField(
            model_name="clientdistribution",
            name="manual_distr_no",
            field=models.CharField(blank=True, db_index=True, max_length=32, verbose_name="ручной Distr no."),
        ),
        migrations.AddField(
            model_name="clientdistribution",
            name="is_placeholder",
            field=models.BooleanField(default=False, verbose_name="дистрибутив без клиента"),
        ),
        migrations.AddField(
            model_name="importissue",
            name="resolved_at",
            field=models.DateTimeField(blank=True, null=True, verbose_name="устранено"),
        ),
        migrations.AddField(
            model_name="importissue",
            name="resolved_by",
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, to=settings.AUTH_USER_MODEL),
        ),
        migrations.AddField(
            model_name="importissue",
            name="resolution_note",
            field=models.TextField(blank=True, verbose_name="решение"),
        ),
        migrations.CreateModel(
            name="ClientChangeLog",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("created_at", models.DateTimeField(auto_now_add=True, verbose_name="создано")),
                ("updated_at", models.DateTimeField(auto_now=True, verbose_name="обновлено")),
                ("field_name", models.CharField(max_length=64, verbose_name="поле")),
                ("old_value", models.TextField(blank=True, verbose_name="старое значение")),
                ("new_value", models.TextField(blank=True, verbose_name="новое значение")),
                ("changed_by", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, to=settings.AUTH_USER_MODEL)),
                ("distribution", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="change_log", to="updates.clientdistribution")),
            ],
            options={
                "verbose_name": "изменение клиента",
                "verbose_name_plural": "изменения клиентов",
                "ordering": ["-created_at"],
            },
        ),
        migrations.RunPython(populate_excel_distr_no, migrations.RunPython.noop),
    ]
