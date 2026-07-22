from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ("updates", "0010_ignoreddistributionnumber"),
    ]

    operations = [
        migrations.AddField(
            model_name="clientdistribution",
            name="warning_acknowledged_at",
            field=models.DateTimeField(blank=True, null=True, verbose_name="предупрежден"),
        ),
        migrations.AddField(
            model_name="clientdistribution",
            name="warning_acknowledged_by",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="+",
                to=settings.AUTH_USER_MODEL,
            ),
        ),
        migrations.AddField(
            model_name="clientdistribution",
            name="warning_acknowledged_from_status",
            field=models.CharField(blank=True, max_length=16, verbose_name="исходный статус предупреждения"),
        ),
    ]
