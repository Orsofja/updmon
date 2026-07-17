from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("updates", "0001_initial"),
    ]

    operations = [
        migrations.AddField(
            model_name="clientdistribution",
            name="raw_distr_no",
            field=models.CharField(blank=True, max_length=64, verbose_name="исходный Distr no."),
        ),
    ]
