from django.core.management.base import BaseCommand

from updates.excel_importer import import_excel_path


class Command(BaseCommand):
    help = "Импортирует клиентский Excel-файл в полном или частичном режиме."

    def add_arguments(self, parser):
        parser.add_argument("path")
        parser.add_argument("--mode", choices=["full", "partial"], default="partial")

    def handle(self, *args, **options):
        batch = import_excel_path(options["path"], mode=options["mode"])
        self.stdout.write(
            self.style.SUCCESS(
                f"Импорт завершен: {batch.get_status_display()}, строк: {batch.success_items}, предупреждений: {batch.warning_items}, ошибок: {batch.error_items}"
            )
        )
