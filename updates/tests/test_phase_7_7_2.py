from datetime import date, time, timedelta
from io import BytesIO

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from openpyxl import load_workbook

from updates.analytics import build_analytics
from updates.models import (
    ClientDistribution,
    CuratorAccount,
    DistributionStatusSnapshot,
    ImportBatch,
    StatusSnapshot,
    StatusThreshold,
    UpdateEvent,
    XmlImport,
)


class Phase772AnalyticsTests(TestCase):
    def setUp(self):
        self.today = timezone.localdate()
        self.batch = ImportBatch.objects.create(import_type=ImportBatch.ImportType.XML_SINGLE)
        self.xml_import = XmlImport.objects.create(
            batch=self.batch,
            source_filename="demo.xml",
            file_distr_no="1",
            xml_distr_no="1",
            match_status=XmlImport.MatchStatus.MATCHED,
        )
        self.admin = get_user_model().objects.create_user(username="admin", password="password", is_staff=True)
        self.inna_user = get_user_model().objects.create_user(username="inna", password="password")
        self.unassigned_user = get_user_model().objects.create_user(username="operator", password="password")
        CuratorAccount.objects.update_or_create(code="16", defaults={"display_name": "Inna", "user": self.inna_user})
        CuratorAccount.objects.update_or_create(code="10", defaults={"display_name": "Tatjana", "user": None})

    def distribution(self, distr_no, title, *, curator_code="16", curator_name="Inna", payed_till=None, state=ClientDistribution.RecordState.ACTIVE):
        return ClientDistribution.objects.create(
            distr_no=distr_no,
            client_title=title,
            curator_code=curator_code,
            curator_name=curator_name,
            payed_till=payed_till,
            state=state,
        )

    def event(self, distr_no, days_ago, *, docs=100, event_time=time(12, 0)):
        event_date = self.today - timedelta(days=days_ago)
        return UpdateEvent.objects.create(
            distr_no=distr_no,
            xml_import=self.xml_import,
            source_slot="u1",
            event_date=event_date,
            event_time=event_time,
            sysdate=event_date,
            docs=docs,
            kind="I",
            complect="mono",
        )

    def make_irregular(self, distr_no, title, **kwargs):
        distribution = self.distribution(distr_no, title, **kwargs)
        for index, days in enumerate([180, 130, 80]):
            self.event(distr_no, days, docs=100 + index)
        return distribution

    def test_curator_cannot_view_other_portfolio_through_query_string(self):
        self.make_irregular("1001", "Inna Client", curator_code="16", curator_name="Inna")
        self.make_irregular("1002", "Tatjana Client", curator_code="10", curator_name="Tatjana")

        analytics = build_analytics(self.inna_user, requested_curator="10", today=self.today)

        self.assertTrue(analytics["scope"].has_access)
        self.assertEqual(analytics["scope"].curator_code, "16")
        self.assertEqual(analytics["total"], 1)
        self.assertEqual(analytics["scope"].curator_label, "Inna")

    def test_curator_dashboard_defaults_to_own_portfolio(self):
        self.distribution("1101", "Inna Own", curator_code="16", curator_name="Inna")
        self.distribution("1102", "Tatjana Other", curator_code="10", curator_name="Tatjana")
        self.client.force_login(self.inna_user)

        response = self.client.get(reverse("dashboard"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["dashboard"]["total_current"], 1)

    def test_curator_distribution_list_defaults_to_own_portfolio(self):
        self.distribution("1201", "Inna Own", curator_code="16", curator_name="Inna")
        self.distribution("1202", "Tatjana Other", curator_code="10", curator_name="Tatjana")
        self.client.force_login(self.inna_user)

        response = self.client.get(reverse("distribution_list"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Inna Own")
        self.assertNotContains(response, "Tatjana Other")

    def test_curator_export_defaults_to_own_portfolio(self):
        self.distribution("1301", "Inna Own", curator_code="16", curator_name="Inna")
        self.distribution("1302", "Tatjana Other", curator_code="10", curator_name="Tatjana")
        self.client.force_login(self.inna_user)

        response = self.client.get(reverse("export_distributions"))

        workbook = load_workbook(BytesIO(response.content))
        sheet = workbook.active
        values = [row[1].value for row in sheet.iter_rows(min_row=2)]
        self.assertEqual(values, ["Inna Own"])

    def test_unassigned_user_gets_no_portfolio_access(self):
        analytics = build_analytics(self.unassigned_user, today=self.today)

        self.assertFalse(analytics["scope"].has_access)
        self.assertEqual(analytics["total"], 0)
        self.assertIn("не назначен", analytics["scope"].denied_message)

    def test_admin_portfolio_percentages_are_calculated_inside_each_curator_portfolio(self):
        self.distribution("2001", "Inna Green", curator_code="16", curator_name="Inna")
        self.event("2001", 5)
        self.distribution("2002", "Inna No Data", curator_code="16", curator_name="Inna")
        self.distribution("2003", "Tatjana Green", curator_code="10", curator_name="Tatjana")
        self.event("2003", 5)

        analytics = build_analytics(self.admin, today=self.today)
        comparison = {row["code"]: row for row in analytics["curator_comparison"]}

        inna_green = next(item for item in comparison["16"]["portfolio"] if item["key"] == "green")
        tatjana_green = next(item for item in comparison["10"]["portfolio"] if item["key"] == "green")
        total_green = next(item for item in analytics["portfolio"] if item["key"] == "green")
        self.assertEqual(inna_green["percent"], "50%")
        self.assertEqual(inna_green["percent_width"], "50%")
        self.assertEqual(tatjana_green["percent"], "100%")
        self.assertEqual(tatjana_green["percent_width"], "100%")
        self.assertEqual(total_green["percent"], "66,7%")
        self.assertEqual(total_green["percent_width"], "66.7%")

    def test_average_interval_shows_count_of_clients_with_sufficient_history(self):
        self.make_irregular("2101", "History One")
        self.make_irregular("2102", "History Two")
        self.distribution("2103", "No History")

        analytics = build_analytics(self.admin, today=self.today)

        self.assertEqual(analytics["interval_distribution_count"], 2)
        self.assertEqual(analytics["average_interval_display"], "50")
        self.assertEqual(analytics["max_interval"], 50)

    def test_matrix_status_by_regularity_counts(self):
        self.make_irregular("3001", "Irregular Red")
        self.distribution("3002", "No Data")

        analytics = build_analytics(self.admin, today=self.today)
        red = next(row for row in analytics["matrix"] if row["key"] == "red")
        gray = next(row for row in analytics["matrix"] if row["key"] == "gray")

        self.assertEqual(next(cell for cell in red["cells"] if cell["key"] == "irregular")["count"], 1)
        self.assertEqual(next(cell for cell in gray["cells"] if cell["key"] == "insufficient_history")["count"], 1)

    def test_gap_buckets_use_dynamic_thresholds(self):
        StatusThreshold.objects.update_or_create(pk=1, defaults={"green_max_days": 10, "yellow_max_days": 20, "orange_max_days": 30})
        distribution = self.distribution("4001", "Dynamic Gap")
        self.event(distribution.distr_no, 15)

        analytics = build_analytics(self.admin, today=self.today)
        labels = [bucket["label"] for bucket in analytics["gap_buckets"]]

        self.assertIn("0–10 дней", labels)
        self.assertIn("11–20 дней", labels)
        self.assertIn("21–30 дней", labels)

    def test_docs_anomalies_detect_zero_decrease_and_large_increase(self):
        distribution = self.distribution("5001", "Docs Client")
        self.event(distribution.distr_no, 40, docs=100)
        self.event(distribution.distr_no, 30, docs=100)
        self.event(distribution.distr_no, 20, docs=90)
        self.event(distribution.distr_no, 10, docs=250)

        analytics = build_analytics(self.admin, today=self.today)
        deltas = {row["delta"] for row in analytics["docs_anomalies"]}

        self.assertIn(0, deltas)
        self.assertIn(-10, deltas)
        self.assertIn(160, deltas)

    def test_payed_till_does_not_change_color_status(self):
        expired = self.distribution("6001", "Expired Pay", payed_till=self.today - timedelta(days=1))
        active = self.distribution("6002", "Active Pay", payed_till=self.today + timedelta(days=30))
        self.event(expired.distr_no, 80)
        self.event(active.distr_no, 80)

        analytics = build_analytics(self.admin, today=self.today)

        self.assertEqual(analytics["payed_context"]["expired"]["count"], 1)
        self.assertEqual(analytics["payed_context"]["active"]["count"], 1)

    def test_new_risks_returned_to_green_and_repeated_failures_use_status_snapshots(self):
        risk = self.distribution("6101", "New Risk")
        returned = self.distribution("6102", "Returned")
        repeated = self.distribution("6103", "Repeated Failure")
        snapshot_rows = [
            (self.today - timedelta(days=3), repeated, "green"),
            (self.today - timedelta(days=2), repeated, "yellow"),
            (self.today - timedelta(days=1), risk, "green"),
            (self.today - timedelta(days=1), returned, "red"),
            (self.today - timedelta(days=1), repeated, "green"),
            (self.today, risk, "orange"),
            (self.today, returned, "green"),
            (self.today, repeated, "red"),
        ]
        for snapshot_date, distribution, color in snapshot_rows:
            DistributionStatusSnapshot.objects.create(
                snapshot_date=snapshot_date,
                distribution=distribution,
                distr_no=distribution.distr_no,
                curator_code=distribution.curator_code,
                color=color,
                regularity="insufficient_history",
                days_without_update=80 if color in {"red", "orange"} else 5,
            )

        analytics = build_analytics(self.admin, today=self.today)

        self.assertIn(risk, {row["distribution"] for row in analytics["new_risks"]["rows"]})
        self.assertEqual(analytics["returned_to_green"]["rows"][0]["distribution"], returned)
        self.assertEqual(analytics["repeated_failures"]["rows"][0]["distribution"], repeated)
        self.assertEqual(analytics["repeated_failures"]["rows"][0]["failures"], 2)

    def test_without_xml_curator_load_and_multi_distribution_groups(self):
        no_xml = self.distribution("6201", "Without XML")
        with_xml = self.distribution("6202", "With XML")
        self.distribution("6203", "Shared Client")
        self.distribution("6204", "Shared Client")
        XmlImport.objects.create(
            batch=self.batch,
            distribution=with_xml,
            source_filename="CONS#7_006202.XML",
            file_distr_no="6202",
            xml_distr_no="6202",
            match_status=XmlImport.MatchStatus.MATCHED,
        )
        self.event(no_xml.distr_no, 80)

        analytics = build_analytics(self.admin, today=self.today)

        self.assertGreaterEqual(analytics["without_xml"]["count"], 3)
        self.assertTrue(any(row["distribution"] == no_xml for row in analytics["without_xml"]["rows"]))
        self.assertTrue(any(row["client_title"] == "Shared Client" and row["count"] == 2 for row in analytics["multi_distribution_groups"]))
        inna_load = next(row for row in analytics["curator_load"] if row["label"] == "Inna")
        self.assertGreaterEqual(inna_load["without_xml"], 3)

    def test_distribution_working_views_and_filter_labels(self):
        self.client.force_login(self.admin)
        self.make_irregular("7001", "Irregular Attention")
        self.distribution("7002", "Without XML")

        attention = self.client.get(reverse("distribution_list"), {"view": "attention"})
        without_xml = self.client.get(reverse("distribution_list"), {"view": "without_xml"})

        self.assertContains(attention, "Irregular Attention")
        self.assertNotContains(attention, "Without XML")
        self.assertContains(without_xml, "Without XML")
        self.assertContains(without_xml, "Все фильтры")
        self.assertNotContains(without_xml, "Способ последнего обновления")

    def test_export_uses_current_view_filter_search_and_sort(self):
        self.client.force_login(self.admin)
        self.make_irregular("8001", "Beta Irregular")
        self.make_irregular("8002", "Alpha Irregular")
        self.distribution("8003", "Green Client")
        self.event("8003", 5)

        response = self.client.get(reverse("export_distributions"), {"view": "irregular", "q": "Irregular", "sort": "client"})

        workbook = load_workbook(BytesIO(response.content))
        sheet = workbook.active
        values = [row[1].value for row in sheet.iter_rows(min_row=2)]
        self.assertEqual(values, ["Alpha Irregular", "Beta Irregular"])

    def test_capture_status_snapshot_command_deduplicates_same_day_snapshots(self):
        self.distribution("9001", "Snapshot Client")
        self.event("9001", 5)

        call_command("capture_status_snapshot", verbosity=0)
        call_command("capture_status_snapshot", verbosity=0)

        self.assertEqual(StatusSnapshot.objects.filter(snapshot_date=self.today, curator_code="").count(), 1)
        self.assertEqual(DistributionStatusSnapshot.objects.filter(snapshot_date=self.today).count(), 1)

    def test_status_transitions_are_calculated_from_real_snapshots(self):
        distribution = self.distribution("9101", "Transition Client")
        DistributionStatusSnapshot.objects.create(
            snapshot_date=self.today - timedelta(days=1),
            distribution=distribution,
            distr_no=distribution.distr_no,
            curator_code="16",
            color="red",
            regularity="irregular",
            days_without_update=90,
        )
        DistributionStatusSnapshot.objects.create(
            snapshot_date=self.today,
            distribution=distribution,
            distr_no=distribution.distr_no,
            curator_code="16",
            color="green",
            regularity="regular",
            days_without_update=1,
        )

        analytics = build_analytics(self.admin, today=self.today)
        transition = next(row for row in analytics["transitions"]["rows"] if row["label"] == "SOS → актуально")

        self.assertEqual(transition["count"], 1)

    def test_analytics_page_denies_unassigned_user_without_showing_all_portfolios(self):
        self.client.force_login(self.unassigned_user)

        response = self.client.get(reverse("analytics"), {"curator": "10"})

        self.assertContains(response, "Портфель не назначен")
        self.assertNotContains(response, "Состав портфеля по текущему статусу обновления")
