from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ("updates", "0020_emailsuppression_alter_outgoingemail_options_and_more"),
    ]

    operations = [
        migrations.AlterModelOptions(
            name="outgoingemail",
            options={
                "ordering": ["-created_at"],
                "permissions": [
                    ("prepare_email", "Can prepare email previews"),
                    ("queue_test_email", "Can put confirmed email into test queue"),
                    ("retry_test_email", "Can retry test email"),
                    ("download_test_email_file", "Can download test email file"),
                    ("lift_email_suppression", "Can lift suppressed email address"),
                ],
                "verbose_name": "исходящее письмо",
                "verbose_name_plural": "исходящие письма",
            },
        ),
    ]
