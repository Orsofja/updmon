from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ("updates", "0006_curatoraccount"),
    ]

    operations = [
        migrations.AddField(
            model_name="statusthreshold",
            name="docs_anomaly_large_increase",
            field=models.PositiveIntegerField(default=100, verbose_name="крупный прирост документов"),
        ),
        migrations.CreateModel(
            name="StatusSnapshot",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("created_at", models.DateTimeField(auto_now_add=True, verbose_name="создано")),
                ("updated_at", models.DateTimeField(auto_now=True, verbose_name="обновлено")),
                ("snapshot_date", models.DateField(verbose_name="дата снимка")),
                ("curator_code", models.CharField(blank=True, max_length=32, verbose_name="код куратора")),
                ("total", models.PositiveIntegerField(default=0, verbose_name="всего")),
                ("green", models.PositiveIntegerField(default=0, verbose_name="актуально")),
                ("yellow", models.PositiveIntegerField(default=0, verbose_name="внимание")),
                ("orange", models.PositiveIntegerField(default=0, verbose_name="требуется связаться")),
                ("red", models.PositiveIntegerField(default=0, verbose_name="SOS")),
                ("gray", models.PositiveIntegerField(default=0, verbose_name="нет данных")),
            ],
            options={
                "verbose_name": "снимок статусов",
                "verbose_name_plural": "снимки статусов",
                "ordering": ["-snapshot_date", "curator_code"],
            },
        ),
        migrations.AddConstraint(
            model_name="statussnapshot",
            constraint=models.UniqueConstraint(fields=("snapshot_date", "curator_code"), name="uniq_status_snapshot_by_day_curator"),
        ),
        migrations.AddIndex(
            model_name="statussnapshot",
            index=models.Index(fields=["snapshot_date"], name="updates_sta_snapsho_14f0d0_idx"),
        ),
        migrations.AddIndex(
            model_name="statussnapshot",
            index=models.Index(fields=["curator_code"], name="updates_sta_curator_94e5a1_idx"),
        ),
        migrations.CreateModel(
            name="DistributionStatusSnapshot",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("created_at", models.DateTimeField(auto_now_add=True, verbose_name="создано")),
                ("updated_at", models.DateTimeField(auto_now=True, verbose_name="обновлено")),
                ("snapshot_date", models.DateField(verbose_name="дата снимка")),
                ("distr_no", models.CharField(db_index=True, max_length=32, verbose_name="Distr no.")),
                ("curator_code", models.CharField(blank=True, db_index=True, max_length=32, verbose_name="код куратора")),
                ("color", models.CharField(max_length=16, verbose_name="цветовой статус")),
                ("regularity", models.CharField(max_length=32, verbose_name="регулярность")),
                ("days_without_update", models.IntegerField(blank=True, null=True, verbose_name="дней без обновления")),
                (
                    "distribution",
                    models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="status_snapshots", to="updates.clientdistribution"),
                ),
            ],
            options={
                "verbose_name": "снимок статуса дистрибутива",
                "verbose_name_plural": "снимки статусов дистрибутивов",
                "ordering": ["-snapshot_date", "distr_no"],
            },
        ),
        migrations.AddConstraint(
            model_name="distributionstatussnapshot",
            constraint=models.UniqueConstraint(fields=("snapshot_date", "distribution"), name="uniq_distribution_status_snapshot_day"),
        ),
        migrations.AddIndex(
            model_name="distributionstatussnapshot",
            index=models.Index(fields=["snapshot_date", "color"], name="upd_dss_date_color_idx"),
        ),
        migrations.AddIndex(
            model_name="distributionstatussnapshot",
            index=models.Index(fields=["curator_code", "snapshot_date"], name="upd_dss_cur_date_idx"),
        ),
    ]
