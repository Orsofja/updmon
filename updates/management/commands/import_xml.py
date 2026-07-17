from django.core.management.base import BaseCommand

from updates.importers import import_xml_path
from updates.models import ImportBatch


class Command(BaseCommand):
    help = "Импортирует один или несколько XML-файлов дистрибутивов."

    def add_arguments(self, parser):
        parser.add_argument("paths", nargs="+")

    def handle(self, *args, **options):
        paths = options["paths"]
        batch = ImportBatch.objects.create(
            import_type=ImportBatch.ImportType.XML_MULTIPLE if len(paths) > 1 else ImportBatch.ImportType.XML_SINGLE,
            source_name=", ".join(paths),
        )

        for path in paths:
            xml_import = import_xml_path(path, batch=batch)
            self.stdout.write(f"{xml_import.source_filename}: {xml_import.get_match_status_display()}")

        if batch.error_items:
            batch.status = ImportBatch.Status.COMPLETED_WITH_WARNINGS if batch.success_items else ImportBatch.Status.FAILED
        elif batch.warning_items:
            batch.status = ImportBatch.Status.COMPLETED_WITH_WARNINGS
        else:
            batch.status = ImportBatch.Status.COMPLETED
        batch.save(update_fields=["status", "total_items", "success_items", "warning_items", "error_items", "summary", "updated_at"])
