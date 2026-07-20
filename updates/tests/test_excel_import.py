from datetime import date
from io import BytesIO

import openpyxl
from django.test import TestCase
from django.utils import timezone

from updates.excel_importer import import_excel_content
from updates.models import ClientChangeLog, ClientDistribution, ClientPresenceHistory, IgnoredDistributionNumber, ImportBatch, ImportIssue, XmlImport


HEADERS = [
    "Distr no.",
    "Client title",
    "Phone",
    "Name Surname",
    "Special",
    "client_curator",
    "E-mail",
    "Installation date",
    "Payed till",
]


def workbook_bytes(rows):
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.append(HEADERS)
    for row in rows:
        sheet.append(row)
    output = BytesIO()
    workbook.save(output)
    return output.getvalue()


class ExcelImportTests(TestCase):
    def test_partial_import_creates_distribution_and_maps_curator(self):
        batch = import_excel_content(
            workbook_bytes(
                [
                    ["002445", "Client A", "123", "Anna", "VIP", "16", "a@example.com", "01.01.2024", "31.12.2026"],
                ]
            ),
            "clients.xlsx",
            mode="partial",
            today=date(2026, 7, 16),
        )

        distribution = ClientDistribution.objects.get(distr_no="2445")
        self.assertEqual(batch.status, ImportBatch.Status.COMPLETED)
        self.assertEqual(distribution.curator_name, "Inna")
        self.assertEqual(distribution.installation_date.isoformat(), "2024-01-01")
        self.assertEqual(distribution.payed_till.isoformat(), "2026-12-31")

    def test_unknown_curator_does_not_block_import(self):
        import_excel_content(
            workbook_bytes([["1986", "Client B", "", "", "", "99", "", "", ""]]),
            "clients.xlsx",
            mode="partial",
        )

        distribution = ClientDistribution.objects.get(distr_no="1986")
        self.assertEqual(distribution.curator_code, "99")
        self.assertEqual(distribution.curator_name, "")

    def test_row_without_distribution_number_is_reported_and_saved_for_review(self):
        batch = import_excel_content(
            workbook_bytes(
                [
                    ["", "Client Without No", "", "", "", "10", "", "", ""],
                    ["2240", "Client C", "", "", "", "10", "", "", ""],
                ]
            ),
            "clients.xlsx",
            mode="partial",
        )

        self.assertEqual(batch.success_items, 2)
        self.assertEqual(batch.warning_items, 1)
        self.assertEqual(ClientDistribution.objects.count(), 2)
        review_row = ClientDistribution.objects.get(distr_no="")
        self.assertEqual(review_row.client_title, "Client Without No")
        self.assertEqual(review_row.raw_distr_no, "")
        self.assertTrue(ImportIssue.objects.filter(issue_type="missing_distr_no").exists())

    def test_invalid_text_distribution_number_is_reported_separately(self):
        batch = import_excel_content(
            workbook_bytes(
                [
                    ["XXX", "Client Invalid", "", "", "", "10", "", "", ""],
                    ["2240", "Client C", "", "", "", "10", "", "", ""],
                ]
            ),
            "clients.xlsx",
            mode="partial",
        )

        self.assertEqual(batch.success_items, 2)
        self.assertEqual(batch.warning_items, 1)
        self.assertEqual(batch.summary["rows_without_distr_no"], 0)
        self.assertEqual(batch.summary["rows_with_invalid_distr_no"], 1)
        self.assertEqual(ClientDistribution.objects.count(), 2)
        review_row = ClientDistribution.objects.get(distr_no="")
        self.assertEqual(review_row.client_title, "Client Invalid")
        self.assertEqual(review_row.raw_distr_no, "XXX")
        self.assertTrue(ImportIssue.objects.filter(issue_type="invalid_distr_no", context__raw_distr_no="XXX").exists())

    def test_repeated_import_does_not_duplicate_rows_without_valid_distribution_number(self):
        content = workbook_bytes(
            [
                ["", "Client Without No", "123", "Contact", "Note", "10", "no@example.com", "", ""],
                ["XXX", "Client Invalid", "456", "Bad", "Note", "16", "bad@example.com", "", ""],
            ]
        )

        import_excel_content(content, "clients.xlsx", mode="full")
        import_excel_content(content, "clients.xlsx", mode="full")

        self.assertEqual(ClientDistribution.objects.count(), 2)
        self.assertEqual(ClientDistribution.objects.filter(distr_no="").count(), 2)
        self.assertEqual(ClientDistribution.objects.filter(raw_distr_no="XXX").count(), 1)

    def test_duplicate_distribution_numbers_are_saved_and_reported(self):
        batch = import_excel_content(
            workbook_bytes(
                [
                    ["002445", "Client A", "", "", "", "16", "", "", ""],
                    ["02445", "Client A Second Row", "", "", "", "10", "", "", ""],
                ]
            ),
            "clients.xlsx",
            mode="partial",
        )

        self.assertEqual(batch.warning_items, 1)
        self.assertEqual(ClientDistribution.objects.filter(distr_no="2445").count(), 2)
        self.assertTrue(ImportIssue.objects.filter(issue_type="duplicate_distr_no").exists())

    def test_excel_row_with_multiple_distribution_numbers_creates_separate_distributions(self):
        batch = import_excel_content(
            workbook_bytes(
                [
                    ["30097;30465", "Multi Distr Client", "123", "Contact", "Note", "16", "multi@example.com", "", ""],
                ]
            ),
            "clients.xlsx",
            mode="partial",
        )

        self.assertEqual(batch.success_items, 2)
        self.assertEqual(batch.summary["rows_read"], 1)
        self.assertEqual(batch.summary["rows_imported"], 2)
        self.assertEqual(set(ClientDistribution.objects.values_list("distr_no", flat=True)), {"30097", "30465"})
        for distribution in ClientDistribution.objects.order_by("distr_no"):
            self.assertEqual(distribution.raw_distr_no, "30097;30465")
            self.assertEqual(distribution.client_title, "Multi Distr Client")
            self.assertEqual(distribution.phone, "123")
            self.assertEqual(distribution.contact_name, "Contact")
            self.assertEqual(distribution.email, "multi@example.com")
        self.assertTrue(ImportIssue.objects.filter(issue_type="multiple_distr_no").exists())

    def test_repeated_duplicate_import_does_not_create_extra_duplicate_copies(self):
        content = workbook_bytes(
            [
                ["002445", "Client A", "", "", "", "16", "", "", ""],
                ["02445", "Client A Second Row", "", "", "", "10", "", "", ""],
            ]
        )

        import_excel_content(content, "clients.xlsx", mode="partial")
        import_excel_content(content, "clients.xlsx", mode="partial")

        self.assertEqual(ClientDistribution.objects.filter(distr_no="2445").count(), 2)

    def test_partial_import_does_not_mark_absent_clients_missing(self):
        ClientDistribution.objects.create(distr_no="1656", client_title="Existing")

        import_excel_content(
            workbook_bytes([["2445", "New", "", "", "", "16", "", "", ""]]),
            "clients.xlsx",
            mode="partial",
            today=date(2026, 7, 16),
        )

        existing = ClientDistribution.objects.get(distr_no="1656")
        self.assertEqual(existing.state, ClientDistribution.RecordState.ACTIVE)
        self.assertIsNone(existing.disappeared_at)

    def test_full_import_marks_absent_clients_missing_without_deleting_history(self):
        existing = ClientDistribution.objects.create(distr_no="1656", client_title="Existing")

        import_excel_content(
            workbook_bytes([["2445", "New", "", "", "", "16", "", "", ""]]),
            "clients.xlsx",
            mode="full",
            today=date(2026, 7, 16),
        )

        existing.refresh_from_db()
        self.assertEqual(existing.state, ClientDistribution.RecordState.MISSING)
        self.assertEqual(existing.disappeared_at, date(2026, 7, 16))
        self.assertTrue(
            ClientPresenceHistory.objects.filter(
                distribution=existing,
                event_type=ClientPresenceHistory.EventType.MISSING,
            ).exists()
        )

    def test_full_import_updates_existing_distribution(self):
        ClientDistribution.objects.create(distr_no="2445", client_title="Old", state=ClientDistribution.RecordState.MISSING)

        import_excel_content(
            workbook_bytes([["002445", "Updated", "555", "", "", "10", "", "", ""]]),
            "clients.xlsx",
            mode="full",
            today=date(2026, 7, 16),
        )

        distribution = ClientDistribution.objects.get(distr_no="2445")
        self.assertEqual(distribution.client_title, "Updated")
        self.assertEqual(distribution.phone, "555")
        self.assertEqual(distribution.state, ClientDistribution.RecordState.ACTIVE)
        self.assertIsNone(distribution.disappeared_at)

    def test_excel_import_does_not_overwrite_manual_distribution_number(self):
        existing = ClientDistribution.objects.create(
            distr_no="2229",
            excel_distr_no="2445",
            manual_distr_no="2229",
            raw_distr_no="002445",
            client_title="Manual",
        )

        import_excel_content(
            workbook_bytes([["002445", "Excel Updated", "555", "", "", "10", "", "", ""]]),
            "clients.xlsx",
            mode="partial",
            today=date(2026, 7, 16),
        )

        existing.refresh_from_db()
        self.assertEqual(existing.distr_no, "2229")
        self.assertEqual(existing.excel_distr_no, "2445")
        self.assertEqual(existing.manual_distr_no, "2229")
        self.assertEqual(existing.client_title, "Excel Updated")

    def test_full_excel_import_keeps_manual_distribution_number_active(self):
        existing = ClientDistribution.objects.create(
            distr_no="2229",
            excel_distr_no="2445",
            manual_distr_no="2229",
            raw_distr_no="002445",
            client_title="Manual",
            state=ClientDistribution.RecordState.ACTIVE,
        )

        import_excel_content(
            workbook_bytes([["002445", "Excel Updated", "555", "", "", "10", "", "", ""]]),
            "clients.xlsx",
            mode="full",
            today=date(2026, 7, 16),
        )

        existing.refresh_from_db()
        self.assertEqual(existing.distr_no, "2229")
        self.assertEqual(existing.excel_distr_no, "2445")
        self.assertEqual(existing.state, ClientDistribution.RecordState.ACTIVE)
        self.assertIsNone(existing.disappeared_at)

    def test_excel_import_does_not_overwrite_manual_client_fields(self):
        existing = ClientDistribution.objects.create(
            distr_no="2445",
            excel_distr_no="2445",
            raw_distr_no="002445",
            client_title="Manual title",
            phone="Manual phone",
            contact_name="Manual contact",
            email="manual@example.com",
            curator_code="16",
            curator_name="Manual curator",
            special="Manual note",
            manual_overrides={
                "client_title": "Manual title",
                "phone": "Manual phone",
                "contact_name": "Manual contact",
                "email": "manual@example.com",
                "curator_name": "Manual curator",
                "special": "Manual note",
            },
        )

        import_excel_content(
            workbook_bytes([["2445", "Excel title", "Excel phone", "Excel contact", "Excel note", "10", "excel@example.com", "", ""]]),
            "clients.xlsx",
            mode="full",
            today=date(2026, 7, 16),
        )

        existing.refresh_from_db()
        self.assertEqual(existing.client_title, "Manual title")
        self.assertEqual(existing.phone, "Manual phone")
        self.assertEqual(existing.contact_name, "Manual contact")
        self.assertEqual(existing.email, "manual@example.com")
        self.assertEqual(existing.curator_name, "Manual curator")
        self.assertEqual(existing.special, "Manual note")
        self.assertEqual(existing.curator_code, "10")
        self.assertEqual(existing.excel_data["client_title"], "Excel title")

    def test_excel_import_reuses_archived_placeholder_and_preserves_xml_history(self):
        batch = ImportBatch.objects.create(import_type=ImportBatch.ImportType.XML_SINGLE)
        placeholder = ClientDistribution.objects.create(
            distr_no="9999",
            raw_distr_no="9999",
            client_title="Дистрибутив без клиента 9999",
            is_placeholder=True,
            state=ClientDistribution.RecordState.ARCHIVED,
            archived_at=timezone.now(),
        )
        xml_import = XmlImport.objects.create(
            batch=batch,
            distribution=placeholder,
            source_filename="CONS#7_009999.XML",
            file_distr_no="9999",
            xml_distr_no="9999",
            match_status=XmlImport.MatchStatus.CLIENT_NOT_FOUND,
        )

        import_excel_content(
            workbook_bytes([["9999", "Real Client", "123", "Contact", "Note", "16", "real@example.com", "", ""]]),
            "clients.xlsx",
            mode="full",
            today=date(2026, 7, 16),
        )

        self.assertEqual(ClientDistribution.objects.filter(distr_no="9999").count(), 1)
        placeholder.refresh_from_db()
        xml_import.refresh_from_db()
        self.assertEqual(placeholder.client_title, "Real Client")
        self.assertFalse(placeholder.is_placeholder)
        self.assertEqual(placeholder.state, ClientDistribution.RecordState.ACTIVE)
        self.assertIsNone(placeholder.archived_at)
        self.assertEqual(xml_import.distribution, placeholder)
        self.assertEqual(xml_import.match_status, XmlImport.MatchStatus.MATCHED)
        self.assertTrue(ClientChangeLog.objects.filter(distribution=placeholder, field_name="excel_placeholder_linked").exists())

    def test_excel_import_clears_ignored_unmatched_distribution_number(self):
        IgnoredDistributionNumber.objects.create(
            distr_no="9999",
            reason="Удален неопознанный дистрибутив без клиента",
        )

        import_excel_content(
            workbook_bytes([["9999", "Real Client", "123", "Contact", "Note", "16", "real@example.com", "", ""]]),
            "clients.xlsx",
            mode="full",
            today=date(2026, 7, 16),
        )

        self.assertFalse(IgnoredDistributionNumber.objects.filter(distr_no="9999").exists())
        self.assertTrue(ClientDistribution.objects.filter(distr_no="9999", client_title="Real Client").exists())
