from datetime import date, time, timedelta
from io import BytesIO

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from openpyxl import load_workbook

from updates.models import BankSnapshot, ClientChangeLog, ClientDistribution, CuratorAccount, IgnoredDistributionNumber, ImportBatch, ImportIssue, OutgoingEmail, UpdateEvent, UserActionLog, XmlImport
from updates.tests.test_xml_import import xml_bytes


class InterfaceTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="tester", password="password")

    def test_dashboard_requires_login(self):
        response = self.client.get(reverse("dashboard"))

        self.assertEqual(response.status_code, 302)
        self.assertIn("/accounts/login/", response["Location"])

    def test_dashboard_shows_quick_distribution_search(self):
        self.client.login(username="tester", password="password")

        response = self.client.get(reverse("dashboard"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'data-client-search-input')
        self.assertContains(response, reverse("dashboard_search_suggestions"))
        self.assertContains(response, reverse("distribution_list"))
        self.assertContains(response, "dashboard-search-panel-prominent")

    def test_dashboard_curator_pills_filter_summary_counts(self):
        self.user.is_staff = True
        self.user.save(update_fields=["is_staff"])
        self.client.login(username="tester", password="password")
        ClientDistribution.objects.create(distr_no="7101", client_title="Inna Client", curator_code="16", curator_name="Inna")
        ClientDistribution.objects.create(distr_no="7102", client_title="Tatjana Client", curator_code="10", curator_name="Tatjana")

        all_response = self.client.get(reverse("dashboard"))
        filtered_response = self.client.get(reverse("dashboard"), {"attention_curator": "16"})

        self.assertEqual(all_response.status_code, 200)
        self.assertEqual(filtered_response.status_code, 200)
        self.assertEqual(all_response.context["dashboard"]["total_current"], 2)
        self.assertEqual(filtered_response.context["dashboard"]["total_current"], 1)
        self.assertContains(filtered_response, "dashboard-curator-pill is-active")
        self.assertContains(filtered_response, "curator=16")

    def test_dashboard_ignores_unavailable_curator_filter(self):
        self.user.is_staff = True
        self.user.save(update_fields=["is_staff"])
        self.client.login(username="tester", password="password")
        ClientDistribution.objects.create(distr_no="7101", client_title="Inna Client", curator_code="16", curator_name="Inna")
        ClientDistribution.objects.create(distr_no="7102", client_title="Tatjana Client", curator_code="10", curator_name="Tatjana")

        response = self.client.get(reverse("dashboard"), {"attention_curator": "999"})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["dashboard"]["total_current"], 2)
        self.assertEqual(response.context["dashboard"]["attention_curator"], "")

    def test_dashboard_search_suggestions_require_login(self):
        response = self.client.get(reverse("dashboard_search_suggestions"), {"q": "client"})

        self.assertEqual(response.status_code, 302)
        self.assertIn("/accounts/login/", response["Location"])

    def test_dashboard_search_suggestions_follow_curator_scope(self):
        curator_user = get_user_model().objects.create_user(username="curator", password="password")
        CuratorAccount.objects.update_or_create(code="16", defaults={"display_name": "Inna", "user": curator_user})
        own = ClientDistribution.objects.create(distr_no="7101", client_title="Alpha Baltic", contact_name="Anna Contact", curator_code="16")
        ClientDistribution.objects.create(distr_no="7102", client_title="Beta Baltic", contact_name="Anna Other", curator_code="10")
        self.client.login(username="curator", password="password")

        response = self.client.get(reverse("dashboard_search_suggestions"), {"q": "Anna"})

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(len(payload["results"]), 1)
        self.assertEqual(payload["results"][0]["label"], own.client_title)
        self.assertIn("7101", payload["results"][0]["detail"])
        self.assertIn(payload["results"][0]["status_color"], {"blue", "green", "yellow", "orange", "red", "gray"})
        self.assertTrue(payload["results"][0]["status_label"])
        self.assertEqual(payload["results"][0]["url"], reverse("distribution_detail", args=[own.pk]))

    def test_dashboard_search_suggestions_match_distr_no_and_limit_results(self):
        self.user.is_staff = True
        self.user.save(update_fields=["is_staff"])
        self.client.login(username="tester", password="password")
        for index in range(10):
            ClientDistribution.objects.create(distr_no=f"880{index}", client_title=f"Search Client {index}", contact_name=f"Contact {index}")

        response = self.client.get(reverse("dashboard_search_suggestions"), {"q": "880"})

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(len(payload["results"]), 8)
        self.assertTrue(all("880" in item["detail"] for item in payload["results"]))

    def test_client_search_suggestions_match_contact_phone_and_email(self):
        self.user.is_staff = True
        self.user.save(update_fields=["is_staff"])
        self.client.login(username="tester", password="password")
        distribution = ClientDistribution.objects.create(
            distr_no="9911",
            client_title="Gamma Search",
            contact_name="Elina Contact",
            phone="+371 29990000",
            email="client-search@example.com",
        )

        phone_response = self.client.get(reverse("dashboard_search_suggestions"), {"q": "29990000"})
        email_response = self.client.get(reverse("dashboard_search_suggestions"), {"q": "client-search"})

        self.assertEqual(phone_response.json()["results"][0]["url"], reverse("distribution_detail", args=[distribution.pk]))
        self.assertEqual(email_response.json()["results"][0]["url"], reverse("distribution_detail", args=[distribution.pk]))

    def test_client_search_suggestions_can_use_archive_scope(self):
        self.user.is_staff = True
        self.user.save(update_fields=["is_staff"])
        self.client.login(username="tester", password="password")
        current = ClientDistribution.objects.create(distr_no="9920", client_title="Archive Candidate")
        archived = ClientDistribution.objects.create(
            distr_no="9921",
            client_title="Archive Candidate",
            state=ClientDistribution.RecordState.ARCHIVED,
        )

        current_response = self.client.get(reverse("dashboard_search_suggestions"), {"q": "Archive"})
        archive_response = self.client.get(reverse("dashboard_search_suggestions"), {"q": "Archive", "scope": "archive"})

        self.assertEqual([item["url"] for item in current_response.json()["results"]], [reverse("distribution_detail", args=[current.pk])])
        self.assertEqual([item["url"] for item in archive_response.json()["results"]], [reverse("distribution_detail", args=[archived.pk])])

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
        distribution = ClientDistribution.objects.create(
            distr_no="2445",
            client_title="Client",
            email="client@example.com",
            phone="+371 20000000",
        )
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

        detail = self.client.get(reverse("distribution_detail", args=[distribution.pk]))
        self.assertContains(detail, "Найти в CRM")
        self.assertContains(detail, "product=2445")

    def create_distribution_with_update_status(self, *, distr_no, days=None):
        distribution = ClientDistribution.objects.create(distr_no=distr_no, client_title=f"Client {distr_no}")
        if days is not None:
            batch = ImportBatch.objects.create(import_type=ImportBatch.ImportType.XML_SINGLE)
            xml_import = XmlImport.objects.create(
                batch=batch,
                distribution=distribution,
                source_filename=f"CONS#7_{int(distr_no):05d}.XML",
                file_distr_no=distr_no,
                xml_distr_no=distr_no,
                match_status=XmlImport.MatchStatus.MATCHED,
            )
            event_date = timezone.localdate() - timedelta(days=days)
            UpdateEvent.objects.create(
                xml_import=xml_import,
                distr_no=distr_no,
                event_date=event_date,
                event_time=time(10, 0),
                sysdate=event_date,
                docs=100,
                kind="I",
                complect="mono",
                source_slot="u1",
            )
        return distribution

    def test_warning_acknowledgement_allowed_for_red_orange_and_no_data_only(self):
        self.user.is_staff = True
        self.user.save(update_fields=["is_staff"])
        self.client.login(username="tester", password="password")
        red = self.create_distribution_with_update_status(distr_no="9001", days=90)
        orange = self.create_distribution_with_update_status(distr_no="9002", days=70)
        gray = self.create_distribution_with_update_status(distr_no="9003")
        green = self.create_distribution_with_update_status(distr_no="9004", days=5)
        yellow = self.create_distribution_with_update_status(distr_no="9005", days=40)

        for distribution in [red, orange, gray]:
            response = self.client.post(reverse("acknowledge_distribution_warning", args=[distribution.pk]))
            self.assertEqual(response.status_code, 302)
            distribution.refresh_from_db()
            self.assertIsNotNone(distribution.warning_acknowledged_at)
            self.assertEqual(distribution.warning_acknowledged_by, self.user)

        for distribution in [green, yellow]:
            response = self.client.post(reverse("acknowledge_distribution_warning", args=[distribution.pk]))
            self.assertEqual(response.status_code, 302)
            distribution.refresh_from_db()
            self.assertIsNone(distribution.warning_acknowledged_at)

    def test_warning_acknowledgement_is_displayed_and_kept_in_attention_queue(self):
        self.user.is_staff = True
        self.user.save(update_fields=["is_staff"])
        self.client.login(username="tester", password="password")
        red = self.create_distribution_with_update_status(distr_no="9011", days=90)

        self.client.post(reverse("acknowledge_distribution_warning", args=[red.pk]))

        list_response = self.client.get(reverse("distribution_list"), {"ack": "warned"})
        self.assertContains(list_response, "Предупреждён")
        self.assertContains(list_response, "Client 9011")

        dashboard_response = self.client.get(reverse("dashboard"))
        self.assertContains(dashboard_response, "Предупреждён")
        self.assertContains(dashboard_response, "Client 9011")

    def test_warning_acknowledgement_can_be_cleared_manually(self):
        self.user.is_staff = True
        self.user.save(update_fields=["is_staff"])
        self.client.login(username="tester", password="password")
        red = self.create_distribution_with_update_status(distr_no="9021", days=90)
        self.client.post(reverse("acknowledge_distribution_warning", args=[red.pk]))

        response = self.client.post(reverse("clear_distribution_warning", args=[red.pk]))

        self.assertEqual(response.status_code, 302)
        red.refresh_from_db()
        self.assertIsNone(red.warning_acknowledged_at)
        self.assertEqual(red.warning_acknowledged_from_status, "")

    def test_successful_xml_import_resets_recent_warning_acknowledgement_when_status_becomes_green(self):
        self.user.is_staff = True
        self.user.save(update_fields=["is_staff"])
        self.client.login(username="tester", password="password")
        red = self.create_distribution_with_update_status(distr_no="9031", days=90)
        self.client.post(reverse("acknowledge_distribution_warning", args=[red.pk]))

        today = timezone.localdate()
        upload = SimpleUploadedFile(
            "CONS#7_009031.XML",
            xml_bytes(
                distr_no="9031",
                updates=f'<u1 date="{today:%d.%m.%Y}" time="13.37" sysdate="{today:%d.%m.%Y}" docs="14387" kind="I" complect="mono" />',
            ),
            content_type="text/xml",
        )
        response = self.client.post(reverse("xml_import"), {"files": [upload]})

        self.assertEqual(response.status_code, 302)
        red.refresh_from_db()
        self.assertIsNone(red.warning_acknowledged_at)

    def test_successful_xml_import_resets_old_warning_acknowledgement_for_matching_distribution_only(self):
        self.user.is_staff = True
        self.user.save(update_fields=["is_staff"])
        self.client.login(username="tester", password="password")
        CuratorAccount.objects.create(code="77", display_name="Curator 77", warning_acknowledgement_reset_days=3)
        red = self.create_distribution_with_update_status(distr_no="9032", days=90)
        red.curator_code = "77"
        red.warning_acknowledged_at = timezone.now() - timedelta(days=4)
        red.warning_acknowledged_by = self.user
        red.warning_acknowledged_from_status = "red"
        red.save(update_fields=["curator_code", "warning_acknowledged_at", "warning_acknowledged_by", "warning_acknowledged_from_status", "updated_at"])
        other = self.create_distribution_with_update_status(distr_no="9033", days=90)
        other.warning_acknowledged_at = timezone.now() - timedelta(days=30)
        other.warning_acknowledged_by = self.user
        other.warning_acknowledged_from_status = "red"
        other.save(update_fields=["warning_acknowledged_at", "warning_acknowledged_by", "warning_acknowledged_from_status", "updated_at"])

        upload = SimpleUploadedFile("CONS#7_009032.XML", xml_bytes(distr_no="9032"), content_type="text/xml")
        response = self.client.post(reverse("xml_import"), {"files": [upload]})

        self.assertEqual(response.status_code, 302)
        red.refresh_from_db()
        other.refresh_from_db()
        self.assertIsNone(red.warning_acknowledged_at)
        self.assertIsNotNone(other.warning_acknowledged_at)

    def test_curator_can_update_own_warning_acknowledgement_reset_days(self):
        curator = CuratorAccount.objects.create(code="78", display_name="Curator 78", user=self.user)
        self.client.login(username="tester", password="password")

        response = self.client.post(reverse("curator_preferences"), {"warning_acknowledgement_reset_days": 14})

        self.assertEqual(response.status_code, 302)
        curator.refresh_from_db()
        self.assertEqual(curator.warning_acknowledgement_reset_days, 14)

    def test_curator_preferences_require_curator_account(self):
        self.client.login(username="tester", password="password")

        response = self.client.get(reverse("curator_preferences"))

        self.assertEqual(response.status_code, 403)

    def test_expired_warning_acknowledgement_is_not_displayed(self):
        self.user.is_staff = True
        self.user.save(update_fields=["is_staff"])
        self.client.login(username="tester", password="password")
        CuratorAccount.objects.create(code="79", display_name="Curator 79", warning_acknowledgement_reset_days=7)
        red = self.create_distribution_with_update_status(distr_no="9034", days=90)
        red.curator_code = "79"
        red.warning_acknowledged_at = timezone.now() - timedelta(days=8)
        red.warning_acknowledged_by = self.user
        red.warning_acknowledged_from_status = "red"
        red.save(update_fields=["curator_code", "warning_acknowledged_at", "warning_acknowledged_by", "warning_acknowledged_from_status", "updated_at"])

        warned_response = self.client.get(reverse("distribution_list"), {"ack": "warned"})
        normal_response = self.client.get(reverse("distribution_list"), {"q": "9034"})

        self.assertNotContains(warned_response, "Client 9034")
        self.assertContains(normal_response, "SOS")

    def test_action_log_page_shows_own_actions_for_regular_user(self):
        other_user = get_user_model().objects.create_user(username="other", password="password")
        distribution = ClientDistribution.objects.create(distr_no="9041", client_title="Action Client")
        UserActionLog.objects.create(
            actor=self.user,
            distribution=distribution,
            action_type=UserActionLog.ActionType.CLIENT_UPDATED,
            title="Own action",
            distribution_distr_no=distribution.distr_no,
            distribution_title=distribution.client_title,
        )
        UserActionLog.objects.create(
            actor=other_user,
            distribution=distribution,
            action_type=UserActionLog.ActionType.CLIENT_UPDATED,
            title="Other action",
            distribution_distr_no=distribution.distr_no,
            distribution_title=distribution.client_title,
        )

        self.client.login(username="tester", password="password")
        response = self.client.get(reverse("action_log"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Own action")
        self.assertNotContains(response, "Other action")

    def test_staff_action_log_page_can_show_all_users(self):
        self.user.is_staff = True
        self.user.save(update_fields=["is_staff"])
        other_user = get_user_model().objects.create_user(username="other", password="password")
        UserActionLog.objects.create(actor=self.user, action_type=UserActionLog.ActionType.CLIENT_UPDATED, title="Staff action")
        UserActionLog.objects.create(actor=other_user, action_type=UserActionLog.ActionType.CLIENT_UPDATED, title="Other action")

        self.client.login(username="tester", password="password")
        response = self.client.get(reverse("action_log"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Staff action")
        self.assertContains(response, "Other action")
        self.assertContains(response, "Пользователь")
        self.assertContains(response, "Журнал событий писем")

    def test_sidebar_names_operational_and_technical_mail_logs(self):
        self.user.is_staff = True
        self.user.save(update_fields=["is_staff"])
        self.client.login(username="tester", password="password")

        response = self.client.get(reverse("dashboard"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Журнал событий")
        self.assertContains(response, "Технический журнал писем")

    def test_sidebar_hides_technical_mail_log_for_regular_user(self):
        self.client.login(username="tester", password="password")

        response = self.client.get(reverse("dashboard"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Журнал событий")
        self.assertNotContains(response, "Технический журнал писем")

    def test_action_log_hides_technical_email_steps_but_shows_delivered_contact(self):
        self.user.is_staff = True
        self.user.save(update_fields=["is_staff"])
        distribution = ClientDistribution.objects.create(distr_no="9044", client_title="Mail Action Client")
        UserActionLog.objects.create(
            actor=self.user,
            distribution=distribution,
            action_type=UserActionLog.ActionType.EMAIL_CONFIRMED,
            title="Письмо подтверждено",
        )
        UserActionLog.objects.create(
            actor=self.user,
            distribution=distribution,
            action_type=UserActionLog.ActionType.EMAIL_DELIVERY_EVENT,
            title="Доставлено: ma***@*** · Мягкое напоминание",
            metadata={"event_type": "delivered", "delivery_status": OutgoingEmail.DeliveryStatus.DELIVERED},
        )
        UserActionLog.objects.create(
            actor=self.user,
            distribution=distribution,
            action_type=UserActionLog.ActionType.EMAIL_DELIVERY_EVENT,
            title="Получено событие доставки письма",
            metadata={"event_type": "deferred", "delivery_status": OutgoingEmail.DeliveryStatus.DELAYED},
        )
        UserActionLog.objects.create(
            actor=self.user,
            action_type=UserActionLog.ActionType.EMAIL_SENDING_CONTROL,
            title="Отправка временно включена",
        )

        self.client.login(username="tester", password="password")
        response = self.client.get(reverse("action_log"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Доставлено: ma***@*** · Мягкое напоминание")
        self.assertNotContains(response, "Письмо подтверждено")
        self.assertNotContains(response, "Получено событие доставки письма")
        self.assertNotContains(response, "Отправка временно включена")
        self.assertNotContains(response, "Письмо подтверждено</option>")

    def test_client_card_shows_distribution_action_log_for_all_users(self):
        other_user = get_user_model().objects.create_user(username="other", password="password")
        distribution = ClientDistribution.objects.create(distr_no="9042", client_title="Action Client")
        UserActionLog.objects.create(
            actor=other_user,
            distribution=distribution,
            action_type=UserActionLog.ActionType.WARNING_ACKNOWLEDGED,
            title="Напоминание о необходимости сделать обновление",
            description="Тестовое действие",
            distribution_distr_no=distribution.distr_no,
            distribution_title=distribution.client_title,
        )

        self.client.login(username="tester", password="password")
        response = self.client.get(reverse("distribution_detail", args=[distribution.pk]))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Журнал действий по клиенту")
        self.assertContains(response, "По письмам фиксируется только итоговый контакт")
        self.assertContains(response, "Напоминание о необходимости сделать обновление")
        self.assertContains(response, "other")

    def test_warning_acknowledgement_creates_action_log(self):
        self.user.is_staff = True
        self.user.save(update_fields=["is_staff"])
        self.client.login(username="tester", password="password")
        red = self.create_distribution_with_update_status(distr_no="9043", days=90)

        self.client.post(reverse("acknowledge_distribution_warning", args=[red.pk]))

        self.assertTrue(
            UserActionLog.objects.filter(
                actor=self.user,
                distribution=red,
                action_type=UserActionLog.ActionType.WARNING_ACKNOWLEDGED,
            ).exists()
        )

    def test_review_issues_flags_suspicious_merged_distribution_number(self):
        self.client.login(username="tester", password="password")
        ClientDistribution.objects.create(distr_no="3009730465", client_title="Merged Number Client")

        response = self.client.get(reverse("review_issues"), {"type": "suspicious_distr_no"})

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Подозрительный Distr no.")
        self.assertContains(response, "3009730465")
        self.assertContains(response, "30097 + 30465")
        self.assertContains(response, "Merged Number Client")

    def test_review_issues_shows_xml_without_client_placeholder(self):
        self.client.login(username="tester", password="password")
        ClientDistribution.objects.create(
            distr_no="9999",
            raw_distr_no="9999",
            client_title="Дистрибутив без клиента 9999",
            is_placeholder=True,
        )

        response = self.client.get(reverse("review_issues"), {"type": "xml_without_client"})

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "XML без клиента")
        self.assertContains(response, "9999")
        self.assertContains(response, "Удалить")

    def test_placeholder_distribution_can_be_deleted_without_deleting_xml_log(self):
        self.client.login(username="tester", password="password")
        batch = ImportBatch.objects.create(import_type=ImportBatch.ImportType.XML_SINGLE)
        distribution = ClientDistribution.objects.create(
            distr_no="9999",
            raw_distr_no="9999",
            client_title="Дистрибутив без клиента 9999",
            is_placeholder=True,
        )
        xml_import = XmlImport.objects.create(
            batch=batch,
            distribution=distribution,
            source_filename="CONS#7_009999.XML",
            file_distr_no="9999",
            xml_distr_no="9999",
            match_status=XmlImport.MatchStatus.CLIENT_NOT_FOUND,
        )

        response = self.client.post(reverse("delete_placeholder_distribution", args=[distribution.pk]))

        self.assertEqual(response.status_code, 302)
        self.assertFalse(ClientDistribution.objects.filter(pk=distribution.pk).exists())
        self.assertTrue(IgnoredDistributionNumber.objects.filter(distr_no="9999").exists())
        xml_import.refresh_from_db()
        self.assertIsNone(xml_import.distribution)

    def test_duplicate_placeholder_can_be_deleted_from_review_issue(self):
        self.client.login(username="tester", password="password")
        ClientDistribution.objects.create(distr_no="30465", client_title="Real Client")
        placeholder = ClientDistribution.objects.create(
            distr_no="30465",
            raw_distr_no="30465",
            client_title="Дистрибутив без клиента 30465",
            is_placeholder=True,
        )

        response = self.client.get(reverse("review_issues"), {"type": "duplicate_distr_no"})

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Дубликат Distr no.")
        self.assertContains(response, f'action="{reverse("delete_placeholder_distribution", args=[placeholder.pk])}"')
        self.assertContains(response, "Удалить")

    def test_duplicate_without_xml_history_can_be_deleted_from_review_issue_by_staff(self):
        staff_user = get_user_model().objects.create_user(username="admin", password="password", is_staff=True)
        keep = ClientDistribution.objects.create(distr_no="30283", client_title="Main Client")
        duplicate = ClientDistribution.objects.create(distr_no="30283", client_title="Wrong Duplicate")
        self.client.force_login(staff_user)

        response = self.client.get(reverse("review_issues"), {"type": "duplicate_distr_no"})

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f'action="{reverse("delete_erroneous_distribution", args=[duplicate.pk])}"')
        self.assertContains(response, "Удалить ошибочный дубль")
        self.assertContains(response, keep.client_title)

    def test_duplicate_with_xml_history_has_no_erroneous_delete_button_in_review_issue(self):
        staff_user = get_user_model().objects.create_user(username="admin", password="password", is_staff=True)
        keep = ClientDistribution.objects.create(distr_no="30283", client_title="Main Client")
        duplicate_with_xml = ClientDistribution.objects.create(distr_no="30283", client_title="Has XML")
        batch = ImportBatch.objects.create(import_type=ImportBatch.ImportType.XML_SINGLE)
        XmlImport.objects.create(
            batch=batch,
            distribution=duplicate_with_xml,
            source_filename="CONS#7_030283.XML",
            file_distr_no="30283",
            xml_distr_no="30283",
            match_status=XmlImport.MatchStatus.MATCHED,
        )
        self.client.force_login(staff_user)

        response = self.client.get(reverse("review_issues"), {"type": "duplicate_distr_no"})

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f'action="{reverse("delete_erroneous_distribution", args=[keep.pk])}"')
        self.assertNotContains(response, f'action="{reverse("delete_erroneous_distribution", args=[duplicate_with_xml.pk])}"')

    def test_staff_can_delete_erroneous_distribution_without_xml_history(self):
        staff_user = get_user_model().objects.create_user(username="admin", password="password", is_staff=True)
        distribution = ClientDistribution.objects.create(distr_no="2238", client_title="Erroneous Excel")
        self.client.force_login(staff_user)

        detail = self.client.get(reverse("distribution_detail", args=[distribution.pk]))
        self.assertContains(detail, "Удалить ошибочную запись")

        response = self.client.post(reverse("delete_erroneous_distribution", args=[distribution.pk]))

        self.assertEqual(response.status_code, 302)
        self.assertFalse(ClientDistribution.objects.filter(pk=distribution.pk).exists())
        self.assertTrue(
            ImportIssue.objects.filter(
                issue_type="erroneous_excel_distribution_deleted",
                source_ref="Distr no. 2238",
            ).exists()
        )

    def test_erroneous_distribution_delete_is_hidden_and_blocked_when_xml_history_exists(self):
        staff_user = get_user_model().objects.create_user(username="admin", password="password", is_staff=True)
        distribution = ClientDistribution.objects.create(distr_no="2238", client_title="Has XML")
        batch = ImportBatch.objects.create(import_type=ImportBatch.ImportType.XML_SINGLE)
        XmlImport.objects.create(
            batch=batch,
            distribution=distribution,
            source_filename="CONS#7_002238.XML",
            file_distr_no="2238",
            xml_distr_no="2238",
            match_status=XmlImport.MatchStatus.MATCHED,
        )
        self.client.force_login(staff_user)

        detail = self.client.get(reverse("distribution_detail", args=[distribution.pk]))
        self.assertNotContains(detail, "Удалить ошибочную запись")
        response = self.client.post(reverse("delete_erroneous_distribution", args=[distribution.pk]))

        self.assertEqual(response.status_code, 302)
        self.assertTrue(ClientDistribution.objects.filter(pk=distribution.pk).exists())

    def test_non_staff_cannot_delete_erroneous_distribution(self):
        self.client.login(username="tester", password="password")
        distribution = ClientDistribution.objects.create(distr_no="2238", client_title="Erroneous Excel")

        response = self.client.post(reverse("delete_erroneous_distribution", args=[distribution.pk]))

        self.assertEqual(response.status_code, 302)
        self.assertTrue(ClientDistribution.objects.filter(pk=distribution.pk).exists())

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

    def test_distribution_can_be_manually_archived_with_reason(self):
        self.client.login(username="tester", password="password")
        distribution = ClientDistribution.objects.create(distr_no="2445", client_title="Inactive Client")

        response = self.client.post(
            reverse("archive_distribution", args=[distribution.pk]),
            {"reason": "non_payment", "note": "Отключен после уведомления"},
        )

        self.assertEqual(response.status_code, 302)
        distribution.refresh_from_db()
        self.assertEqual(distribution.state, ClientDistribution.RecordState.ARCHIVED)
        self.assertIsNotNone(distribution.archived_at)
        self.assertEqual(distribution.disappeared_at, timezone.localdate())
        self.assertTrue(
            distribution.presence_history.filter(
                event_type="archived",
                note__contains="Отключён за неуплату",
            ).exists()
        )

    def test_archive_page_shows_manual_archive_reason(self):
        self.client.login(username="tester", password="password")
        distribution = ClientDistribution.objects.create(
            distr_no="2445",
            client_title="Inactive Client",
            state=ClientDistribution.RecordState.ARCHIVED,
        )
        distribution.presence_history.create(event_type="archived", event_date=timezone.localdate(), note="Клиент отказался от сопровождения")

        response = self.client.get(reverse("archive"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Клиент отказался от сопровождения")

    def test_distribution_export_returns_xlsx(self):
        self.user.is_staff = True
        self.user.save(update_fields=["is_staff"])
        self.client.login(username="tester", password="password")
        distribution = ClientDistribution.objects.create(
            distr_no="2445",
            client_title="Client",
            email="client@example.com",
            phone="+371 20000000",
        )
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

    @override_settings(DATA_UPLOAD_MAX_NUMBER_FILES=300)
    def test_xml_import_page_shows_configured_file_limit(self):
        self.client.login(username="tester", password="password")

        response = self.client.get(reverse("xml_import"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "до 300 XML-файлов")

    def test_distribution_edit_normalizes_distribution_number(self):
        self.client.login(username="tester", password="password")
        distribution = ClientDistribution.objects.create(
            distr_no="2445",
            client_title="Client",
            email="client@example.com",
            phone="+371 20000000",
        )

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

    def test_distribution_edit_splits_multiple_distribution_numbers(self):
        self.client.login(username="tester", password="password")
        distribution = ClientDistribution.objects.create(
            distr_no="3009730465",
            raw_distr_no="3009730465",
            client_title="Merged Client",
            phone="123",
            contact_name="Contact",
            email="merged@example.com",
        )
        batch = ImportBatch.objects.create(import_type=ImportBatch.ImportType.XML_SINGLE)
        xml_30097 = XmlImport.objects.create(
            batch=batch,
            source_filename="CONS#7_030097.XML",
            file_distr_no="30097",
            xml_distr_no="30097",
            match_status=XmlImport.MatchStatus.CLIENT_NOT_FOUND,
        )
        xml_30465 = XmlImport.objects.create(
            batch=batch,
            source_filename="CONS#7_030465.XML",
            file_distr_no="30465",
            xml_distr_no="30465",
            match_status=XmlImport.MatchStatus.CLIENT_NOT_FOUND,
        )

        response = self.client.post(
            reverse("distribution_edit", args=[distribution.pk]),
            {
                "distr_no": "30097;30465",
                "client_title": "Merged Client",
                "phone": "123",
                "contact_name": "Contact",
                "special": "",
                "curator_code": "",
                "curator_name": "",
                "email": "merged@example.com",
                "installation_date": "",
                "payed_till": "",
                "state": ClientDistribution.RecordState.ACTIVE,
            },
        )

        self.assertEqual(response.status_code, 302)
        distribution.refresh_from_db()
        self.assertEqual(distribution.distr_no, "30097")
        self.assertEqual(distribution.raw_distr_no, "30097;30465")
        extra = ClientDistribution.objects.get(distr_no="30465")
        self.assertEqual(extra.client_title, "Merged Client")
        self.assertEqual(extra.phone, "123")
        xml_30097.refresh_from_db()
        xml_30465.refresh_from_db()
        self.assertEqual(xml_30097.distribution, distribution)
        self.assertEqual(xml_30465.distribution, extra)
        self.assertEqual(xml_30097.match_status, XmlImport.MatchStatus.MATCHED)
        self.assertEqual(xml_30465.match_status, XmlImport.MatchStatus.MATCHED)

    def test_distribution_edit_reuses_placeholder_when_splitting_second_number(self):
        self.client.login(username="tester", password="password")
        source = ClientDistribution.objects.create(distr_no="30097", client_title="Real Client", phone="123")
        placeholder = ClientDistribution.objects.create(
            distr_no="30465",
            raw_distr_no="30465",
            client_title="Дистрибутив без клиента 30465",
            is_placeholder=True,
        )
        batch = ImportBatch.objects.create(import_type=ImportBatch.ImportType.XML_SINGLE)
        xml_import = XmlImport.objects.create(
            batch=batch,
            distribution=placeholder,
            source_filename="CONS#7_030465.XML",
            file_distr_no="30465",
            xml_distr_no="30465",
            match_status=XmlImport.MatchStatus.CLIENT_NOT_FOUND,
        )

        response = self.client.post(
            reverse("distribution_edit", args=[source.pk]),
            {
                "distr_no": "30097;30465",
                "client_title": "Real Client",
                "phone": "123",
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
        self.assertEqual(ClientDistribution.objects.filter(distr_no="30465").count(), 1)
        placeholder.refresh_from_db()
        xml_import.refresh_from_db()
        self.assertFalse(placeholder.is_placeholder)
        self.assertEqual(placeholder.client_title, "Real Client")
        self.assertEqual(placeholder.phone, "123")
        self.assertEqual(xml_import.distribution, placeholder)
        self.assertEqual(xml_import.match_status, XmlImport.MatchStatus.MATCHED)

    def test_distribution_edit_reuses_primary_placeholder_when_splitting_merged_number(self):
        self.client.login(username="tester", password="password")
        merged = ClientDistribution.objects.create(
            distr_no="3009730465",
            raw_distr_no="3009730465",
            client_title="PAS SIA",
            phone="27082878",
            contact_name="Žans Krotovs",
            curator_code="10",
            curator_name="Tatjana",
            email="info@pas.lv",
        )
        first_placeholder = ClientDistribution.objects.create(
            distr_no="30097",
            raw_distr_no="30097",
            client_title="Дистрибутив без клиента 30097",
            is_placeholder=True,
        )
        second_placeholder = ClientDistribution.objects.create(
            distr_no="30465",
            raw_distr_no="30465",
            client_title="Дистрибутив без клиента 30465",
            is_placeholder=True,
        )
        batch = ImportBatch.objects.create(import_type=ImportBatch.ImportType.XML_SINGLE)
        xml_30097 = XmlImport.objects.create(
            batch=batch,
            distribution=first_placeholder,
            source_filename="CONS#7_030097.XML",
            file_distr_no="30097",
            xml_distr_no="30097",
            match_status=XmlImport.MatchStatus.CLIENT_NOT_FOUND,
        )
        xml_30465 = XmlImport.objects.create(
            batch=batch,
            distribution=second_placeholder,
            source_filename="CONS#7_030465.XML",
            file_distr_no="30465",
            xml_distr_no="30465",
            match_status=XmlImport.MatchStatus.CLIENT_NOT_FOUND,
        )

        response = self.client.post(
            reverse("distribution_edit", args=[merged.pk]),
            {
                "distr_no": "30097;30465",
                "client_title": "PAS SIA",
                "phone": "27082878",
                "contact_name": "Žans Krotovs",
                "special": "",
                "curator_code": "10",
                "curator_name": "Tatjana",
                "email": "info@pas.lv",
                "installation_date": "",
                "payed_till": "",
                "state": ClientDistribution.RecordState.ACTIVE,
            },
        )

        self.assertEqual(response.status_code, 302)
        self.assertFalse(ClientDistribution.objects.filter(pk=merged.pk).exists())
        first_placeholder.refresh_from_db()
        second_placeholder.refresh_from_db()
        xml_30097.refresh_from_db()
        xml_30465.refresh_from_db()
        self.assertFalse(first_placeholder.is_placeholder)
        self.assertFalse(second_placeholder.is_placeholder)
        self.assertEqual(first_placeholder.client_title, "PAS SIA")
        self.assertEqual(second_placeholder.client_title, "PAS SIA")
        self.assertEqual(first_placeholder.raw_distr_no, "30097;30465")
        self.assertEqual(xml_30097.distribution, first_placeholder)
        self.assertEqual(xml_30465.distribution, second_placeholder)
        self.assertEqual(ClientDistribution.objects.filter(distr_no="30097").count(), 1)
        self.assertEqual(ClientDistribution.objects.filter(distr_no="30465").count(), 1)

    def test_placeholder_can_pull_data_from_existing_client(self):
        self.client.login(username="tester", password="password")
        source = ClientDistribution.objects.create(
            distr_no="30097",
            client_title="Real Client",
            phone="123",
            email="real@example.com",
            distribution_version="Сетевой (5)",
            package_net_count="5",
            package_technol_type="REG",
            tech_processor="Source CPU",
            tech_memory="Source RAM",
            tech_windows="Source Windows",
            tech_info_source_filename="CONS#7_030097.XML",
        )
        placeholder = ClientDistribution.objects.create(
            distr_no="30465",
            raw_distr_no="30465",
            client_title="Дистрибутив без клиента 30465",
            is_placeholder=True,
            distribution_version="Сетевой (50)",
            package_net_count="50",
            package_technol_type="FLS",
            tech_processor="Placeholder CPU",
            tech_memory="Placeholder RAM",
            tech_windows="Placeholder Windows",
            tech_info_source_filename="CONS#7_030465.XML",
        )
        batch = ImportBatch.objects.create(import_type=ImportBatch.ImportType.XML_SINGLE)
        xml_import = XmlImport.objects.create(
            batch=batch,
            distribution=placeholder,
            source_filename="CONS#7_030465.XML",
            file_distr_no="30465",
            xml_distr_no="30465",
            match_status=XmlImport.MatchStatus.CLIENT_NOT_FOUND,
        )

        response = self.client.post(reverse("link_placeholder_distribution", args=[placeholder.pk]), {"source_distribution": source.pk})

        self.assertEqual(response.status_code, 302)
        placeholder.refresh_from_db()
        xml_import.refresh_from_db()
        self.assertFalse(placeholder.is_placeholder)
        self.assertEqual(placeholder.client_title, "Real Client")
        self.assertEqual(placeholder.phone, "123")
        self.assertEqual(placeholder.email, "real@example.com")
        self.assertEqual(placeholder.distribution_version, "Сетевой (50)")
        self.assertEqual(placeholder.package_net_count, "50")
        self.assertEqual(placeholder.package_technol_type, "FLS")
        self.assertEqual(placeholder.tech_processor, "Placeholder CPU")
        self.assertEqual(placeholder.tech_memory, "Placeholder RAM")
        self.assertEqual(placeholder.tech_windows, "Placeholder Windows")
        self.assertEqual(placeholder.tech_info_source_filename, "CONS#7_030465.XML")
        self.assertEqual(xml_import.distribution, placeholder)
        self.assertEqual(xml_import.match_status, XmlImport.MatchStatus.MATCHED)

    def test_linked_placeholder_offers_and_applies_merged_number_cleanup(self):
        self.client.login(username="tester", password="password")
        merged = ClientDistribution.objects.create(distr_no="3009730465", client_title="PAS SIA", phone="27082878")
        source = ClientDistribution.objects.create(distr_no="30465", client_title="PAS SIA", phone="27082878")
        placeholder = ClientDistribution.objects.create(distr_no="30097", client_title="Дистрибутив без клиента 30097", is_placeholder=True)
        batch = ImportBatch.objects.create(import_type=ImportBatch.ImportType.XML_SINGLE)
        xml_import = XmlImport.objects.create(
            batch=batch,
            distribution=placeholder,
            source_filename="CONS#7_030097.XML",
            file_distr_no="30097",
            xml_distr_no="30097",
            match_status=XmlImport.MatchStatus.CLIENT_NOT_FOUND,
        )

        self.client.post(reverse("link_placeholder_distribution", args=[placeholder.pk]), {"source_distribution": source.pk})
        detail = self.client.get(reverse("distribution_detail", args=[placeholder.pk]))

        self.assertContains(detail, "Возможная склейка Distr no.")
        self.assertContains(detail, "3009730465 → 30097 + 30465")

        response = self.client.post(reverse("split_merged_distribution", args=[placeholder.pk, merged.pk]))

        self.assertEqual(response.status_code, 302)
        self.assertFalse(ClientDistribution.objects.filter(pk=merged.pk).exists())
        self.assertEqual(ClientDistribution.objects.filter(distr_no="30097").count(), 1)
        self.assertEqual(ClientDistribution.objects.filter(distr_no="30465").count(), 1)
        xml_import.refresh_from_db()
        self.assertEqual(xml_import.distribution_id, placeholder.pk)

    def test_placeholder_edit_page_has_link_to_existing_client_action(self):
        self.client.login(username="tester", password="password")
        placeholder = ClientDistribution.objects.create(distr_no="30097", client_title="Дистрибутив без клиента 30097", is_placeholder=True)

        response = self.client.get(reverse("distribution_edit", args=[placeholder.pk]))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Связать с клиентом")

    def test_distribution_edit_accepts_multiple_email_addresses(self):
        self.client.login(username="tester", password="password")
        distribution = ClientDistribution.objects.create(distr_no="2445", client_title="Client")

        response = self.client.post(
            reverse("distribution_edit", args=[distribution.pk]),
            {
                "distr_no": "2445",
                "client_title": "Client",
                "phone": "+371 12345678; +371 87654321",
                "contact_name": "Contact",
                "special": "",
                "curator_code": "16",
                "curator_name": "Inna",
                "email": "first@example.com; second@example.lv",
                "installation_date": "",
                "payed_till": "",
                "state": ClientDistribution.RecordState.ACTIVE,
            },
        )

        self.assertEqual(response.status_code, 302)
        distribution.refresh_from_db()
        self.assertEqual(distribution.email, "first@example.com; second@example.lv")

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

    def test_staff_can_view_and_update_curator_warning_acknowledgement_reset_days(self):
        staff_user = get_user_model().objects.create_user(username="admin", password="password", is_staff=True)
        curator = CuratorAccount.objects.create(code="17", display_name="Tatjana", warning_acknowledgement_reset_days=9)
        self.client.force_login(staff_user)

        list_response = self.client.get(reverse("user_list"))
        self.assertContains(list_response, "9 дн.")
        self.assertContains(list_response, "Настроить")

        response = self.client.post(reverse("curator_account_edit", args=[curator.code]), {"user": "", "warning_acknowledgement_reset_days": 21})

        self.assertEqual(response.status_code, 302)
        curator.refresh_from_db()
        self.assertEqual(curator.warning_acknowledgement_reset_days, 21)

    def test_distribution_table_headers_have_sort_links(self):
        self.user.is_staff = True
        self.user.save(update_fields=["is_staff"])
        self.client.login(username="tester", password="password")
        ClientDistribution.objects.create(
            distr_no="2445",
            client_title="Client",
            email="first@example.com; second@example.lv",
        )

        response = self.client.get(reverse("distribution_list"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Копировать e-mail")
        self.assertContains(response, "Отметить всю отобранную выборку")
        self.assertContains(response, 'data-select-page-status="red"')
        self.assertContains(response, 'data-select-page-status="orange"')
        self.assertContains(response, 'data-select-filtered-distributions')
        self.assertContains(response, 'name="selection_mode"')
        self.assertContains(response, 'data-select-page-distributions')
        self.assertNotContains(response, "<span>Письмо</span>", html=False)
        self.assertNotContains(response, "Последний способ")
        self.assertContains(response, 'data-email-source="first@example.com; second@example.lv"')
        self.assertContains(response, 'data-email-status="gray"')
        self.assertContains(response, 'name="distribution_ids"')
        self.assertContains(response, "product=2445")
        self.assertContains(response, "sort=client")
        self.assertContains(response, "sort=distr")
        self.assertContains(response, "sort=contact")
        self.assertContains(response, "sort=phone")
        self.assertContains(response, "sort=email")
        self.assertNotContains(response, "Соответствие эталону")
        self.assertNotContains(response, "sort=compliance")
        self.assertNotContains(response, "Макс. перерыв")
        self.assertNotContains(response, "Превышений")

    def test_distribution_pagination_preserves_filters_view_and_sort(self):
        self.user.is_staff = True
        self.user.save(update_fields=["is_staff"])
        self.client.login(username="tester", password="password")
        for index in range(30):
            ClientDistribution.objects.create(
                distr_no=str(5000 + index),
                client_title=f"Paged Client {index:02d}",
                curator_code="16",
                curator_name="Inna",
            )

        response = self.client.get(
            reverse("distribution_list"),
            {
                "q": "Paged",
                "view": "without_xml",
                "color": "gray",
                "curator": "16",
                "xml": "no",
                "regularity": "insufficient_history",
                "sort": "-client",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "page=2")
        self.assertContains(response, "q=Paged")
        self.assertContains(response, "view=without_xml")
        self.assertContains(response, "color=gray")
        self.assertContains(response, "curator=16")
        self.assertContains(response, "xml=no")
        self.assertContains(response, "regularity=insufficient_history")
        self.assertContains(response, "sort=-client")

    def test_distribution_list_and_detail_show_distribution_version_and_technical_info(self):
        self.user.is_staff = True
        self.user.save(update_fields=["is_staff"])
        self.client.login(username="tester", password="password")
        distribution = ClientDistribution.objects.create(
            distr_no="2445",
            client_title="Client",
            distribution_version="Сетевой (5)",
            tech_processor="Pentium CPU",
            tech_memory="3017 МБ",
            tech_windows="Windows 7",
            tech_ms_office="MS Office 2019",
            tech_browser="Google Chrome",
            tech_email_client="Outlook",
            tech_base_path=r"C:\Baltikon\\",
            tech_receive_dir=r"C:\Baltikon\RECEIVE\\",
            tech_temp_dir=r"C:\Users\HP\AppData\Local\Temp\\",
            installation_path=r"C:\Baltikon",
            installation_path_source="manual check",
            installation_path_confirmed=True,
            installation_path_confirmed_at=timezone.now(),
        )

        list_response = self.client.get(reverse("distribution_list"))
        detail_response = self.client.get(reverse("distribution_detail", args=[distribution.pk]))

        self.assertContains(list_response, "Сетевой (5)")
        self.assertContains(detail_response, "Версия дистрибутива")
        self.assertContains(detail_response, "Pentium CPU")
        self.assertContains(detail_response, "3017 МБ")
        self.assertContains(detail_response, "Windows 7")
        self.assertContains(detail_response, "MS Office 2019")
        self.assertContains(detail_response, "Google Chrome")
        self.assertContains(detail_response, "Outlook")
        self.assertContains(detail_response, r"C:\Baltikon\\")
        self.assertContains(detail_response, "Подтвержденный путь установки")
        self.assertContains(detail_response, "manual check")

    def test_distribution_documents_count_uses_latest_update_event(self):
        self.user.is_staff = True
        self.user.save(update_fields=["is_staff"])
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
        BankSnapshot.objects.create(
            xml_import=xml_import,
            distr_no="2445",
            directory="RLAW398",
            n_cat=14323,
            compliance="=HOST",
            integrity_status=BankSnapshot.IntegrityStatus.OK,
        )
        UpdateEvent.objects.create(
            distr_no="2445",
            xml_import=xml_import,
            source_slot="u1",
            event_date=date(2026, 7, 13),
            event_time=time(8, 27),
            docs=14387,
            kind="I",
            complect="mono",
        )

        detail_response = self.client.get(reverse("distribution_detail", args=[distribution.pk]))
        list_response = self.client.get(reverse("distribution_list"), {"sort": "-docs"})

        self.assertEqual(detail_response.context["bank_documents_count"], 14387)
        self.assertEqual(list_response.context["page"].object_list[0]["n_cat"], 14387)

    def test_distribution_tables_show_only_network_versions(self):
        self.user.is_staff = True
        self.user.save(update_fields=["is_staff"])
        self.client.login(username="tester", password="password")
        ClientDistribution.objects.create(distr_no="2445", client_title="Network", distribution_version="Сетевой (5)")
        ClientDistribution.objects.create(distr_no="2446", client_title="Local", distribution_version="Несетевой")

        response = self.client.get(reverse("distribution_list"))

        self.assertContains(response, "Сетевой (5)")
        self.assertNotContains(response, "Несетевой")

    def test_distribution_table_builds_rows_with_bounded_query_count(self):
        self.user.is_staff = True
        self.user.save(update_fields=["is_staff"])
        self.client.login(username="tester", password="password")
        batch = ImportBatch.objects.create(import_type=ImportBatch.ImportType.XML_SINGLE)
        for index in range(12):
            distr_no = str(3000 + index)
            distribution = ClientDistribution.objects.create(distr_no=distr_no, client_title=f"Client {index}")
            xml_import = XmlImport.objects.create(
                batch=batch,
                distribution=distribution,
                source_filename=f"CONS#7_{distr_no.zfill(6)}.XML",
                file_distr_no=distr_no,
                xml_distr_no=distr_no,
                match_status=XmlImport.MatchStatus.MATCHED,
            )
            for offset, event_date in enumerate([date(2026, 1, 1), date(2026, 3, 1), date(2026, 5, 1)]):
                UpdateEvent.objects.create(
                    distr_no=distr_no,
                    xml_import=xml_import,
                    source_slot=f"u{offset + 1}",
                    event_date=event_date,
                    event_time=time(10, 0),
                    docs=1000 + offset,
                    kind="I",
                    complect="mono",
                )

        with CaptureQueriesContext(connection) as captured:
            response = self.client.get(reverse("distribution_list"), {"regularity": "regular"})

        self.assertEqual(response.status_code, 200)
        self.assertLessEqual(len(captured), 16)

    def test_dashboard_operational_headers_have_sort_links(self):
        self.user.is_staff = True
        self.user.save(update_fields=["is_staff"])
        self.client.login(username="tester", password="password")
        distribution = ClientDistribution.objects.create(
            distr_no="2445",
            client_title="Client",
            email="client@example.com",
            phone="+371 20000000",
        )
        batch = ImportBatch.objects.create(import_type=ImportBatch.ImportType.XML_SINGLE)
        xml_import = XmlImport.objects.create(
            batch=batch,
            distribution=distribution,
            source_filename="CONS#7_002445.XML",
            file_distr_no="2445",
            xml_distr_no="2445",
            match_status=XmlImport.MatchStatus.MATCHED,
        )
        latest_orange_date = timezone.localdate() - timedelta(days=70)
        for event_date in [latest_orange_date - timedelta(days=130), latest_orange_date - timedelta(days=60), latest_orange_date]:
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
        self.assertContains(response, "status-summary-strip")
        self.assertContains(response, "?color=orange")
        self.assertContains(response, "attention_sort=client")
        self.assertContains(response, "attention_sort=email")
        self.assertContains(response, "attention_sort=phone")
        self.assertContains(response, "product=2445")
        self.assertContains(response, 'data-email-source="client@example.com"')
        self.assertContains(response, 'data-email-status="orange"')
        self.assertContains(response, "Сбросить выбор")
        self.assertContains(response, "Выбрать все")
        self.assertContains(response, "+371 20000000")
        self.assertContains(response, "irregular_sort=client")

    def test_analytics_page_shows_operational_sections_without_kind_chart(self):
        self.user.is_staff = True
        self.user.save(update_fields=["is_staff"])
        self.client.login(username="tester", password="password")

        response = self.client.get(reverse("analytics"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Состав портфеля по текущему статусу обновления")
        self.assertNotContains(response, "Распределение по длительности перерыва")
        self.assertNotContains(response, "Самые срочные клиенты")
        self.assertContains(response, "Матрица")
        self.assertContains(response, "Срок оплаты как контекст")
        self.assertNotContains(response, "Аномалии количества документов")
        self.assertNotContains(response, "kindChart")
        self.assertNotContains(response, "Статистика по I/P/R")
