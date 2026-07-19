from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


def create_default_curators(apps, schema_editor):
    CuratorAccount = apps.get_model("updates", "CuratorAccount")
    for code, display_name in [("10", "Tatjana"), ("16", "Inna")]:
        CuratorAccount.objects.get_or_create(code=code, defaults={"display_name": display_name})


def remove_default_curators(apps, schema_editor):
    CuratorAccount = apps.get_model("updates", "CuratorAccount")
    CuratorAccount.objects.filter(code__in=["10", "16"], user__isnull=True).delete()


class Migration(migrations.Migration):

    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ("updates", "0005_regularity_threshold_settings"),
    ]

    operations = [
        migrations.CreateModel(
            name="CuratorAccount",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("created_at", models.DateTimeField(auto_now_add=True, verbose_name="создано")),
                ("updated_at", models.DateTimeField(auto_now=True, verbose_name="обновлено")),
                ("code", models.CharField(max_length=32, unique=True, verbose_name="код куратора")),
                ("display_name", models.CharField(max_length=64, verbose_name="имя куратора")),
                (
                    "user",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="curator_accounts",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={
                "verbose_name": "учетка куратора",
                "verbose_name_plural": "учетки кураторов",
                "ordering": ["code"],
            },
        ),
        migrations.RunPython(create_default_curators, remove_default_curators),
    ]
