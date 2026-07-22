from datetime import date, time, timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from updates.forms import StatusThresholdForm
from updates.models import ClientDistribution, ImportBatch, StatusThreshold, UpdateEvent, XmlImport
from updates.regularity import calculate_regularity
from updates.views import build_attention_queue


class OperationalFocusTests(TestCase):
    def setUp(self):
        self.today = timezone.localdate()
        self.batch = ImportBatch.objects.create(import_type=ImportBatch.ImportType.XML_SINGLE)
        self.xml_import = XmlImport.objects.create(
            batch=self.batch,
            source_filename="test.xml",
            file_distr_no="1",
            xml_distr_no="1",
            match_status=XmlImport.MatchStatus.MATCHED,
        )

    def distribution(self, distr_no: str, title: str, *, curator_code: str = "16", curator_name: str = "Inna", state: str = ClientDistribution.RecordState.ACTIVE):
        return ClientDistribution.objects.create(
            distr_no=distr_no,
            client_title=title,
            curator_code=curator_code,
            curator_name=curator_name,
            state=state,
        )

    def event(self, distr_no: str, days_ago: int, *, event_time: time = time(12, 0), docs: int = 100, kind: str = "I"):
        event_date = self.today - timedelta(days=days_ago)
        return UpdateEvent.objects.create(
            distr_no=distr_no,
            xml_import=self.xml_import,
            source_slot="u1",
            event_date=event_date,
            event_time=event_time,
            sysdate=event_date,
            docs=docs,
            kind=kind,
            complect="mono",
        )

    def test_attention_queue_orders_red_before_orange_and_by_days(self):
        red_older = self.distribution("1001", "Red Older")
        red_newer = self.distribution("1002", "Red Newer")
        orange = self.distribution("1003", "Orange")
        self.event(red_older.distr_no, 100)
        self.event(red_newer.distr_no, 80)
        self.event(orange.distr_no, 70)

        rows = build_attention_queue([orange, red_newer, red_older], today=self.today)

        self.assertEqual([row["distribution"].client_title for row in rows], ["Red Older", "Red Newer", "Orange"])

    def test_attention_queue_filters_by_curator(self):
        inna = self.distribution("1101", "Inna Red", curator_code="16", curator_name="Inna")
        tatjana = self.distribution("1102", "Tatjana Red", curator_code="10", curator_name="Tatjana")
        self.event(inna.distr_no, 90)
        self.event(tatjana.distr_no, 90)

        rows = build_attention_queue([inna, tatjana], today=self.today, curator_code="10")

        self.assertEqual([row["distribution"].client_title for row in rows], ["Tatjana Red"])

    def test_attention_queue_excludes_green_yellow_and_archived(self):
        green = self.distribution("1201", "Green")
        yellow = self.distribution("1202", "Yellow")
        archived = self.distribution("1203", "Archived Red", state=ClientDistribution.RecordState.ARCHIVED)
        red = self.distribution("1204", "Active Red")
        self.event(green.distr_no, 20)
        self.event(yellow.distr_no, 40)
        self.event(archived.distr_no, 90)
        self.event(red.distr_no, 90)

        rows = build_attention_queue(ClientDistribution.objects.exclude(state=ClientDistribution.RecordState.ARCHIVED), today=self.today)

        self.assertEqual([row["distribution"].client_title for row in rows], ["Active Red"])


class RegularityCalculationTests(TestCase):
    def setUp(self):
        self.today = date(2026, 7, 17)
        self.batch = ImportBatch.objects.create(import_type=ImportBatch.ImportType.XML_SINGLE)
        self.xml_import = XmlImport.objects.create(
            batch=self.batch,
            source_filename="test.xml",
            file_distr_no="1",
            xml_distr_no="1",
            match_status=XmlImport.MatchStatus.MATCHED,
        )
        self.distribution = ClientDistribution.objects.create(distr_no="2001", client_title="Regularity Client")

    def event_on(self, event_date: date, *, event_time: time = time(12, 0), docs: int = 100):
        return UpdateEvent.objects.create(
            distr_no=self.distribution.distr_no,
            xml_import=self.xml_import,
            source_slot="u1",
            event_date=event_date,
            event_time=event_time,
            sysdate=event_date,
            docs=docs,
            kind="I",
            complect="mono",
        )

    def test_multiple_events_on_same_day_count_as_one_date(self):
        self.event_on(date(2026, 7, 1), event_time=time(9, 0), docs=100)
        self.event_on(date(2026, 7, 1), event_time=time(18, 0), docs=101)
        self.event_on(date(2026, 6, 1), docs=102)
        self.event_on(date(2026, 5, 1), docs=103)

        result = calculate_regularity(self.distribution, today=self.today)

        self.assertEqual(result.unique_update_dates, 3)
        self.assertEqual(result.max_interval_days, 31)

    def test_less_than_three_dates_is_insufficient_history(self):
        self.event_on(date(2026, 7, 1))
        self.event_on(date(2026, 6, 1), docs=101)

        result = calculate_regularity(self.distribution, today=self.today)

        self.assertEqual(result.classification, "insufficient_history")
        self.assertEqual(result.label, "Недостаточно истории для оценки")

    def test_one_exceedance_is_not_irregular(self):
        for index, event_date in enumerate([date(2026, 1, 1), date(2026, 2, 10), date(2026, 3, 1)]):
            self.event_on(event_date, docs=100 + index)

        result = calculate_regularity(self.distribution, today=self.today)

        self.assertEqual(result.exceedance_count, 1)
        self.assertEqual(result.classification, "regular")

    def test_two_exceedances_are_irregular(self):
        for index, event_date in enumerate([date(2026, 1, 1), date(2026, 2, 10), date(2026, 3, 20)]):
            self.event_on(event_date, docs=100 + index)

        result = calculate_regularity(self.distribution, today=self.today)

        self.assertEqual(result.exceedance_count, 2)
        self.assertEqual(result.classification, "irregular")
        self.assertEqual(result.label, "Обновляется нерегулярно")

    def test_settings_change_result(self):
        for index, event_date in enumerate([date(2026, 1, 1), date(2026, 1, 20), date(2026, 2, 10)]):
            self.event_on(event_date, docs=100 + index)

        strict = StatusThreshold(green_max_days=31, regularity_allowed_gap_days=18, regularity_exceedance_limit=2)
        relaxed = StatusThreshold(green_max_days=31, regularity_allowed_gap_days=31, regularity_exceedance_limit=2)

        self.assertEqual(calculate_regularity(self.distribution, today=self.today, thresholds=strict).classification, "irregular")
        self.assertEqual(calculate_regularity(self.distribution, today=self.today, thresholds=relaxed).classification, "regular")

    def test_average_interval_display_uses_russian_decimal_comma(self):
        for index, event_date in enumerate([date(2026, 1, 1), date(2026, 2, 5), date(2026, 3, 15)]):
            self.event_on(event_date, docs=100 + index)

        result = calculate_regularity(self.distribution, today=self.today)

        self.assertEqual(result.average_interval_display, "36,5 дня")


class RegularityInterfaceTests(TestCase):
    def setUp(self):
        self.today = timezone.localdate()
        self.user = get_user_model().objects.create_user(username="tester", password="password")
        self.batch = ImportBatch.objects.create(import_type=ImportBatch.ImportType.XML_SINGLE)
        self.xml_import = XmlImport.objects.create(
            batch=self.batch,
            source_filename="test.xml",
            file_distr_no="1",
            xml_distr_no="1",
            match_status=XmlImport.MatchStatus.MATCHED,
        )

    def distribution_with_dates(self, distr_no: str, title: str, days_ago: list[int]):
        distribution = ClientDistribution.objects.create(distr_no=distr_no, client_title=title)
        for index, days in enumerate(days_ago):
            event_date = self.today - timedelta(days=days)
            UpdateEvent.objects.create(
                distr_no=distr_no,
                xml_import=self.xml_import,
                source_slot=f"u{index + 1}",
                event_date=event_date,
                event_time=time(12, 0),
                sysdate=event_date,
                docs=100 + index,
                kind="I",
                complect="mono",
            )
        return distribution

    def test_distribution_list_regularity_filter(self):
        self.user.is_staff = True
        self.user.save(update_fields=["is_staff"])
        self.client.login(username="tester", password="password")
        self.distribution_with_dates("3001", "Irregular Client", [120, 80, 40])
        self.distribution_with_dates("3002", "Regular Client", [60, 40, 20])

        response = self.client.get(reverse("distribution_list"), {"regularity": "irregular"})

        self.assertContains(response, "Irregular Client")
        self.assertNotContains(response, "Regular Client")
        self.assertContains(response, "Обновляется нерегулярно")

    def test_distribution_detail_shows_regularity_metrics(self):
        self.client.login(username="tester", password="password")
        distribution = self.distribution_with_dates("3101", "Detail Irregular", [120, 80, 40])

        response = self.client.get(reverse("distribution_detail", args=[distribution.pk]))

        self.assertContains(response, "Регулярность обновлений")
        self.assertContains(response, "Обновляется нерегулярно")
        self.assertContains(response, "Максимальный перерыв")
        self.assertContains(response, "Превышений нормы")

    def test_dashboard_irregular_table_shows_contact_columns(self):
        self.user.is_staff = True
        self.user.save(update_fields=["is_staff"])
        self.client.login(username="tester", password="password")
        distribution = self.distribution_with_dates("3151", "Contact Irregular", [120, 80, 40])
        distribution.contact_name = "Contact Person"
        distribution.phone = "+371 12345678"
        distribution.email = "first@example.com; second@example.lv"
        distribution.save(update_fields=["contact_name", "phone", "email"])

        response = self.client.get(reverse("dashboard"))

        self.assertContains(response, "Контакт")
        self.assertContains(response, "Телефон")
        self.assertContains(response, "E-mail")
        self.assertContains(response, "Contact Person")
        self.assertContains(response, "+371 12345678")
        self.assertContains(response, "first@example.com; second@example.lv")

    def test_dashboard_attention_empty_state_is_compact_and_clear(self):
        self.client.login(username="tester", password="password")
        self.distribution_with_dates("3201", "Green Client", [20, 10, 1])

        response = self.client.get(reverse("dashboard"))

        self.assertContains(response, "empty-state compact")
        self.assertContains(response, "Сейчас нет клиентов с красным или оранжевым статусом.")
        self.assertNotContains(response, "критически просроченным обновлением")

    def test_distribution_detail_shows_regular_irregular_and_insufficient_labels(self):
        self.client.login(username="tester", password="password")
        irregular = self.distribution_with_dates("3301", "Irregular Detail", [120, 80, 40])
        regular = self.distribution_with_dates("3302", "Regular Detail", [60, 40, 20])
        insufficient = self.distribution_with_dates("3303", "Insufficient Detail", [20, 10])

        irregular_response = self.client.get(reverse("distribution_detail", args=[irregular.pk]))
        regular_response = self.client.get(reverse("distribution_detail", args=[regular.pk]))
        insufficient_response = self.client.get(reverse("distribution_detail", args=[insufficient.pk]))

        self.assertContains(irregular_response, "Обновляется нерегулярно")
        self.assertContains(irregular_response, "regularity-badge irregular")
        self.assertContains(regular_response, "Обновляется регулярно")
        self.assertContains(regular_response, "regularity-badge regular")
        self.assertContains(insufficient_response, "Недостаточно истории для оценки")
        self.assertContains(insufficient_response, "regularity-badge insufficient_history")

    def test_regularity_explanation_uses_current_settings(self):
        self.client.login(username="tester", password="password")
        StatusThreshold.objects.update_or_create(
            pk=1,
            defaults={
                "green_max_days": 31,
                "yellow_max_days": 61,
                "orange_max_days": 75,
                "archive_after_days": 92,
                "regularity_analysis_days": 365,
                "regularity_allowed_gap_days": 18,
                "regularity_exceedance_limit": 3,
            },
        )
        distribution = self.distribution_with_dates("3401", "Dynamic Explanation", [90, 65, 40, 10])

        response = self.client.get(reverse("distribution_detail", args=[distribution.pk]))

        self.assertContains(response, "больше 18 дня")
        self.assertContains(response, "Порог нерегулярности — 3 превышения")

    def test_threshold_form_inherits_allows_override_and_can_clear_allowed_gap(self):
        form = StatusThresholdForm(
            data={
                "green_max_days": 31,
                "yellow_max_days": 61,
                "orange_max_days": 75,
                "archive_after_days": 92,
                "regularity_analysis_days": 365,
                "regularity_allowed_gap_days": "",
                "regularity_exceedance_limit": 2,
                "docs_anomaly_large_increase": 100,
            }
        )
        self.assertTrue(form.is_valid(), form.errors)
        threshold = form.save()
        self.assertIsNone(threshold.regularity_allowed_gap_days)
        self.assertEqual(threshold.effective_regularity_allowed_gap_days, 31)

        form = StatusThresholdForm(
            data={
                "green_max_days": 31,
                "yellow_max_days": 61,
                "orange_max_days": 75,
                "archive_after_days": 92,
                "regularity_analysis_days": 365,
                "regularity_allowed_gap_days": 21,
                "regularity_exceedance_limit": 2,
                "docs_anomaly_large_increase": 100,
            },
            instance=threshold,
        )
        self.assertTrue(form.is_valid(), form.errors)
        threshold = form.save()
        self.assertEqual(threshold.effective_regularity_allowed_gap_days, 21)

        form = StatusThresholdForm(
            data={
                "green_max_days": 31,
                "yellow_max_days": 61,
                "orange_max_days": 75,
                "archive_after_days": 92,
                "regularity_analysis_days": 365,
                "regularity_allowed_gap_days": "",
                "regularity_exceedance_limit": 2,
                "docs_anomaly_large_increase": 100,
            },
            instance=threshold,
        )
        self.assertTrue(form.is_valid(), form.errors)
        threshold = form.save()
        self.assertIsNone(threshold.regularity_allowed_gap_days)
        self.assertEqual(threshold.effective_regularity_allowed_gap_days, 31)

    def test_threshold_form_validates_numeric_settings(self):
        form = StatusThresholdForm(
            data={
                "green_max_days": 61,
                "yellow_max_days": 31,
                "orange_max_days": 31,
                "archive_after_days": 0,
                "regularity_analysis_days": 0,
                "regularity_allowed_gap_days": 0,
                "regularity_exceedance_limit": 0,
                "docs_anomaly_large_increase": 0,
            }
        )

        self.assertFalse(form.is_valid())
        self.assertIn("green_max_days", form.errors)
        self.assertIn("yellow_max_days", form.errors)
        self.assertIn("orange_max_days", form.errors)
        self.assertIn("archive_after_days", form.errors)
        self.assertIn("regularity_analysis_days", form.errors)
        self.assertIn("regularity_allowed_gap_days", form.errors)
        self.assertIn("regularity_exceedance_limit", form.errors)
        self.assertIn("docs_anomaly_large_increase", form.errors)

    def test_distribution_detail_splits_multiple_emails_into_mailto_links(self):
        self.client.login(username="tester", password="password")
        distribution = self.distribution_with_dates("3501", "Email Client", [60, 40, 20])
        distribution.email = "first@example.com; second@example.lv"
        distribution.phone = "+371 12345678; +371 87654321"
        distribution.save(update_fields=["email", "phone"])

        response = self.client.get(reverse("distribution_detail", args=[distribution.pk]))

        self.assertContains(response, 'href="mailto:first@example.com"')
        self.assertContains(response, 'href="mailto:second@example.lv"')
        self.assertContains(response, "contact-list")
