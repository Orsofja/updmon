from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("updates", "0003_manual_distribution_number_and_audit"),
    ]

    operations = [
        migrations.AddField(
            model_name="clientdistribution",
            name="excel_data",
            field=models.JSONField(blank=True, default=dict, verbose_name="данные из Excel"),
        ),
        migrations.AddField(
            model_name="clientdistribution",
            name="manual_overrides",
            field=models.JSONField(blank=True, default=dict, verbose_name="ручные переопределения"),
        ),
    ]
