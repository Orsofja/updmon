from django.core.management.base import BaseCommand

from updates.status_engine import archive_missing_distributions


class Command(BaseCommand):
    help = "Переводит в архив клиентов, отсутствующих в актуальном списке дольше настроенного порога."

    def handle(self, *args, **options):
        archived_count = archive_missing_distributions()
        self.stdout.write(self.style.SUCCESS(f"Архивировано записей: {archived_count}"))
