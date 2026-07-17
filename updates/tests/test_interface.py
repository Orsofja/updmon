from datetime import date, time
from io import BytesIO

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from openpyxl import load_workbook

from updates.models import ClientChangeLog, ClientDistribution, ImportBatch, UpdateEvent, XmlImport


class InterfaceTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="tester", password="password")

    def test_dashboard_requires_login(self):
        response = self.client.get(reverse("dashboard"))

        self.assertEqual(response.status_code, 302)
        self.assertIn("/accounts/login/", response["Location"])

    def test_core_pages_render_for_authenticated_user(self):
        self.client.login(username="tester", password="password")
        distribution = ClientDistribution.objects.create(distr_no="2445", client_title="Client")
        urls = [
            reverse("dashboard"),
            reverse("distribution_list"),
            reverse("distribution_create"),
            reverse("distribution_detail", args=[distribution.pk]),
            reverse("distribution_edit", args=[distribution.pk]),
            reverse("excel_import"),
            reverse("xml_import"),
            reverse("import_log"),
            reverse("review_issues"),
            reverse("archive"),
            reverse("analytics"),
            reverse("threshold_settings"),
        ]

        for url in urls:
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 200)

    def test_restore_archived_distribution_from_archive_page(self):
        self.client.login(username="tester", password="password")
        distribution = ClientDistribution.objects.create(
            distr_no="1656",
            client_title="Archived",
            state=ClientDistribution.RecordState.ARCHIVED,
            disappeared_at=date(2026, 4, 1),
        )

        response = self.client.post(reverse("restore_archived", args=[distribution.pk]))

        self.assertEqual(response.status_code, 302)
        distribution.refresh_from_db()
        self.assertEqual(distribution.state, ClientDistribution.RecordState.ACTIVE)

    def test_distribution_export_returns_xlsx(self):
        self.client.login(username="tester", password="password")
        distribution = ClientDistribution.objects.create(distr_no="2445", client_title="Client")
        batch = ImportBatch.objects.create(import_type=ImportBatch.ImportType.XML_SINGLE)
        xml_import = XmlImport.objects.create(
            batch=batch,
            distribution=distribution,
            source_filename="CONS#7_002445.XML",
            file_distr_no="2445",
            xml_distr_no="2445",
            match_status=XmlImport.MatchStatus.MATCHED,
        )
        UpdateEvent.objects.create(
            distr_no="2445",
            xml_import=xml_import,
            source_slot="u1",
            event_date=date(2026, 7, 16),
            event_time=time(13, 37),
            docs=14387,
            kind="I",
            complect="mono",
        )

        response = self.client.get(reverse("export_distributions"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        workbook = load_workbook(BytesIO(response.content))
        sheet = workbook.active
        self.assertEqual(sheet.max_row, 2)

    def test_distribution_edit_normalizes_distribution_number(self):
        self.client.login(username="tester", password="password")
        distribution = ClientDistribution.objects.create(distr_no="2445", client_title="Client")

        response = self.client.post(
            reverse("distribution_edit", args=[distribution.pk]),
            {
                "distr_no": "002229",
                "client_title": "Updated Client",
                "phone": "123",
                "contact_name": "Contact",
                "special": "",
                "curator_code": "16",
                "curator_name": "Inna",
                "email": "",
                "installation_date": "",
                "payed_till": "",
                "state": ClientDistribution.RecordState.ACTIVE,
            },
        )

        self.assertEqual(response.status_code, 302)
        distribution.refresh_from_db()
        self.assertEqual(distribution.distr_no, "2229")
        self.assertEqual(distribution.raw_distr_no, "002229")
        self.assertEqual(distribution.manual_distr_no, "2229")
        self.assertEqual(distribution.client_title, "Updated Client")
        self.assertTrue(ClientChangeLog.objects.filter(distribution=distribution, field_name="distr_no").exists())

    def test_distribution_edit_rejects_non_numeric_distribution_number(self):
        self.client.login(username="tester", password="password")
        distribution = ClientDistribution.objects.create(distr_no="2445", client_title="Client")

        response = self.client.post(
            reverse("distribution_edit", args=[distribution.pk]),
            {
                "distr_no": "XXX",
                "client_title": "Client",
                "phone": "",
                "contact_name": "",
                "special": "",
                "curator_code": "",
                "curator_name": "",
                "email": "",
                "installation_date": "",
                "payed_till": "",
                "state": ClientDistribution.RecordState.ACTIVE,
            },
        )

        self.assertEqual(response.status_code, 200)
        distribution.refresh_from_db()
        self.assertEqual(distribution.distr_no, "2445")

    def test_distribution_edit_rejects_conflicting_distribution_number(self):
        self.client.login(username="tester", password="password")
        distribution = ClientDistribution.objects.create(distr_no="2445", client_title="Client")
        ClientDistribution.objects.create(distr_no="2229", client_title="Other")

        response = self.client.post(
            reverse("distribution_edit", args=[distribution.pk]),
            {
                "distr_no": "2229",
                "client_title": "Client",
                "phone": "",
                "contact_name": "",
                "special": "",
                "curator_code": "",
                "curator_name": "",
                "email": "",
                "installation_date": "",
                "payed_till": "",
                "state": ClientDistribution.RecordState.ACTIVE,
            },
        )

        self.assertEqual(response.status_code, 200)
        distribution.refresh_from_db()
        self.assertEqual(distribution.distr_no, "2445")

    def test_distribution_create_adds_new_distribution(self):
        self.client.login(username="tester", password="password")

        response = self.client.post(
            reverse("distribution_create"),
            {
                "distr_no": "001656",
                "client_title": "Manual Client",
                "phone": "",
                "contact_name": "",
                "special": "",
                "curator_code": "10",
                "curator_name": "Tatjana",
                "email": "",
                "installation_date": "",
                "payed_till": "",
                "state": ClientDistribution.RecordState.ACTIVE,
            },
        )

        self.assertEqual(response.status_code, 302)
        distribution = ClientDistribution.objects.get(client_title="Manual Client")
        self.assertEqual(distribution.distr_no, "1656")
        self.assertEqual(distribution.raw_distr_no, "001656")

    def test_distribution_edit_links_previously_unknown_xml(self):
        self.client.login(username="tester", password="password")
        distribution = ClientDistribution.objects.create(distr_no="2445", client_title="Client")
        xml_import = XmlImport.objects.create(
            batch=ImportBatch.objects.create(import_type=ImportBatch.ImportType.XML_SINGLE),
            source_filename="CONS#7_002229.XML",
            file_distr_no="2229",
            xml_distr_no="2229",
            match_status=XmlImport.MatchStatus.CLIENT_NOT_FOUND,
        )

        response = self.client.post(
            reverse("distribution_edit", args=[distribution.pk]),
            {
                "distr_no": "2229",
                "client_title": "Client",
                "phone": "",
                "contact_name": "",
                "special": "",
                "curator_code": "",
                "curator_name": "",
                "email": "",
                "installation_date": "",
                "payed_till": "",
                "state": ClientDistribution.RecordState.ACTIVE,
            },
        )

        self.assertEqual(response.status_code, 302)
        xml_import.refresh_from_db()
        self.assertEqual(xml_import.distribution_id, distribution.id)
        self.assertEqual(xml_import.match_status, XmlImport.MatchStatus.MATCHED)

    def test_threshold_settings_post(self):
        self.client.login(username="tester", password="password")

        response = self.client.post(
            reverse("threshold_settings"),
            {
                "green_max_days": 30,
                "yellow_max_days": 60,
                "orange_max_days": 75,
                "archive_after_days": 92,
                "regularity_analysis_days": 365,
                "regularity_allowed_gap_days": "",
                "regularity_exceedance_limit": 2,
            },
        )

        self.assertEqual(response.status_code, 302)
