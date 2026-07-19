from datetime import date, time
from io import BytesIO

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse
from openpyxl import load_workbook

from updates.models import ClientChangeLog, ClientDistribution, CuratorAccount, ImportBatch, UpdateEvent, XmlImport
from updates.tests.test_xml_import import xml_bytes


class InterfaceTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="tester", password="password")

    def test_dashboard_requires_login(self):
        response = self.client.get(reverse("dashboard"))

        self.assertEqual(response.status_code, 302)
        self.assertIn("/accounts/login/", response["Location"])

    def test_login_page_uses_standalone_layout(self):
        response = self.client.get(reverse("login"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "bc-owl-logo.jpg")
        self.assertContains(response, 'name="username"')
        self.assertContains(response, 'name="password"')
        self.assertNotContains(response, "app-shell")
        self.assertNotContains(response, "Дистрибутивы")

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

    def test_sidebar_uses_consistent_work_group_order_and_icons(self):
        self.client.login(username="tester", password="password")

        response = self.client.get(reverse("dashboard"))

        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        self.assertLess(html.index('<p class="nav-title">Обзор</p>'), html.index('<p class="nav-title">Контроль</p>'))
        self.assertLess(html.index('<p class="nav-title">Контроль</p>'), html.index('<p class="nav-title">Данные</p>'))
        self.assertLess(html.index('<p class="nav-title">Данные</p>'), html.index('<p class="nav-title">Настройки</p>'))
        self.assertEqual(html.count('class="nav-icon"'), 5)
        archive_link = html[html.index('href="/archive/"') : html.index('href="/archive/"') + 260]
        self.assertIn('class="nav-icon"', archive_link)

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
        headers = [cell.value for cell in sheet[1]]
        self.assertIn("Статус ИБ", headers)
        self.assertNotIn("compliance", headers)
        self.assertNotIn("Соответствие эталону", headers)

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
                "docs_anomaly_large_increase": 100,
            },
        )

        self.assertEqual(response.status_code, 302)

    def test_xml_import_many_files_uses_short_batch_source_name(self):
        self.client.login(username="tester", password="password")
        ClientDistribution.objects.create(distr_no="2445", client_title="Client")
        uploads = [
            SimpleUploadedFile(
                f"CONS#7_002445_long_uploaded_filename_{index:02d}_for_batch_import.XML",
                xml_bytes(),
                content_type="text/xml",
            )
            for index in range(26)
        ]

        response = self.client.post(reverse("xml_import"), {"files": uploads})

        self.assertEqual(response.status_code, 302)
        batch = ImportBatch.objects.latest("id")
        self.assertLessEqual(len(batch.source_name), 255)
        self.assertTrue(batch.source_name.startswith("26 XML files"))

    def test_staff_can_create_user(self):
        staff_user = get_user_model().objects.create_user(username="admin", password="password", is_staff=True)
        self.client.force_login(staff_user)

        response = self.client.post(
            reverse("user_create"),
            {
                "username": "operator",
                "first_name": "Operator",
                "last_name": "User",
                "email": "operator@example.test",
                "password1": "StrongPass12345",
                "password2": "StrongPass12345",
                "is_active": "on",
                "is_staff": "",
            },
        )

        self.assertEqual(response.status_code, 302)
        created_user = get_user_model().objects.get(username="operator")
        self.assertTrue(created_user.is_active)
        self.assertFalse(created_user.is_staff)
        self.assertEqual(created_user.email, "operator@example.test")

    def test_staff_can_create_user_with_curator_code(self):
        staff_user = get_user_model().objects.create_user(username="admin", password="password", is_staff=True)
        curator, _ = CuratorAccount.objects.get_or_create(code="16", defaults={"display_name": "Inna"})
        self.client.force_login(staff_user)

        response = self.client.post(
            reverse("user_create"),
            {
                "username": "inna",
                "first_name": "Inna",
                "last_name": "",
                "email": "inna@example.test",
                "password1": "StrongPass12345",
                "password2": "StrongPass12345",
                "is_active": "on",
                "is_staff": "",
                "curator_code": "16",
            },
        )

        self.assertEqual(response.status_code, 302)
        created_user = get_user_model().objects.get(username="inna")
        curator.refresh_from_db()
        self.assertEqual(curator.user_id, created_user.pk)

    def test_staff_cannot_create_user_with_already_assigned_curator_code(self):
        staff_user = get_user_model().objects.create_user(username="admin", password="password", is_staff=True)
        existing_curator_user = get_user_model().objects.create_user(username="existing_inna", password="password")
        curator, _ = CuratorAccount.objects.get_or_create(code="16", defaults={"display_name": "Inna"})
        curator.user = existing_curator_user
        curator.save(update_fields=["user", "updated_at"])
        self.client.force_login(staff_user)

        response = self.client.post(
            reverse("user_create"),
            {
                "username": "new_inna",
                "first_name": "Inna",
                "last_name": "",
                "email": "new-inna@example.test",
                "password1": "StrongPass12345",
                "password2": "StrongPass12345",
                "is_active": "on",
                "is_staff": "",
                "curator_code": "16",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertFalse(get_user_model().objects.filter(username="new_inna").exists())
        self.assertContains(response, "уже привязан")

    def test_non_staff_cannot_open_user_management(self):
        self.client.login(username="tester", password="password")

        response = self.client.get(reverse("user_list"))

        self.assertEqual(response.status_code, 302)

    def test_staff_can_change_user_password(self):
        staff_user = get_user_model().objects.create_user(username="admin", password="password", is_staff=True)
        target_user = get_user_model().objects.create_user(username="operator", password="OldPass12345")
        self.client.force_login(staff_user)

        response = self.client.post(
            reverse("user_password_change", args=[target_user.pk]),
            {
                "new_password1": "NewStrongPass12345",
                "new_password2": "NewStrongPass12345",
            },
        )

        self.assertEqual(response.status_code, 302)
        target_user.refresh_from_db()
        self.assertFalse(target_user.check_password("OldPass12345"))
        self.assertTrue(target_user.check_password("NewStrongPass12345"))

    def test_non_staff_cannot_change_user_password(self):
        target_user = get_user_model().objects.create_user(username="operator", password="OldPass12345")
        self.client.login(username="tester", password="password")

        response = self.client.get(reverse("user_password_change", args=[target_user.pk]))

        self.assertEqual(response.status_code, 302)

    def test_staff_can_assign_curator_to_user_account(self):
        staff_user = get_user_model().objects.create_user(username="admin", password="password", is_staff=True)
        operator = get_user_model().objects.create_user(username="inna", password="password")
        curator, _ = CuratorAccount.objects.get_or_create(code="16", defaults={"display_name": "Inna"})
        self.client.force_login(staff_user)

        response = self.client.post(reverse("curator_account_edit", args=[curator.code]), {"user": operator.pk})

        self.assertEqual(response.status_code, 302)
        curator.refresh_from_db()
        self.assertEqual(curator.user_id, operator.pk)

    def test_distribution_table_headers_have_sort_links(self):
        self.client.login(username="tester", password="password")
        ClientDistribution.objects.create(distr_no="2445", client_title="Client")

        response = self.client.get(reverse("distribution_list"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "sort=client")
        self.assertContains(response, "sort=distr")
        self.assertNotContains(response, "Соответствие эталону")
        self.assertNotContains(response, "sort=compliance")

    def test_dashboard_operational_headers_have_sort_links(self):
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
        for event_date in [date(2026, 1, 1), date(2026, 3, 5), date(2026, 5, 10)]:
            UpdateEvent.objects.create(
                distr_no="2445",
                xml_import=xml_import,
                source_slot="u1",
                event_date=event_date,
                event_time=time(10, 0),
                docs=1000,
                kind="I",
                complect="mono",
            )

        response = self.client.get(reverse("dashboard"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "attention_sort=client")
        self.assertContains(response, "irregular_sort=client")

    def test_analytics_page_shows_operational_sections_without_kind_chart(self):
        self.user.is_staff = True
        self.user.save(update_fields=["is_staff"])
        self.client.login(username="tester", password="password")

        response = self.client.get(reverse("analytics"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Состав портфеля по текущему статусу обновления")
        self.assertContains(response, "Самые срочные клиенты")
        self.assertContains(response, "Матрица")
        self.assertNotContains(response, "kindChart")
        self.assertNotContains(response, "Статистика по I/P/R")
