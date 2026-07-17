from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("updates", "0004_excel_data_manual_overrides"),
    ]

    operations = [
        migrations.AddField(
            model_name="statusthreshold",
            name="regularity_analysis_days",
            field=models.PositiveIntegerField(default=365, verbose_name="период анализа регулярности"),
        ),
        migrations.AddField(
            model_name="statusthreshold",
            name="regularity_allowed_gap_days",
            field=models.PositiveIntegerField(blank=True, null=True, verbose_name="допустимый перерыв в обновлениях"),
        ),
        migrations.AddField(
            model_name="statusthreshold",
            name="regularity_exceedance_limit",
            field=models.PositiveIntegerField(default=2, verbose_name="превышений для нерегулярности"),
        ),
    ]
