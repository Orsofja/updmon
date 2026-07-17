from datetime import date, time

from django.test import TestCase

from updates.models import ClientDistribution, ClientPresenceHistory, ImportBatch, StatusThreshold, UpdateEvent, XmlImport
from updates.status_engine import archive_missing_distributions, get_update_status, restore_distribution, status_interval_labels


class StatusEngineTests(TestCase):
    def setUp(self):
        self.distribution = ClientDistribution.objects.create(distr_no="2445", client_title="Client")
        self.batch = ImportBatch.objects.create(import_type=ImportBatch.ImportType.XML_SINGLE)
        self.xml_import = XmlImport.objects.create(
            batch=self.batch,
            source_filename="CONS#7_002445.XML",
            file_distr_no="2445",
            xml_distr_no="2445",
            match_status=XmlImport.MatchStatus.MATCHED,
        )

    def add_event(self, event_date: date, event_time: time = time(12, 0), kind: str = "I"):
        return UpdateEvent.objects.create(
            distr_no="2445",
            xml_import=self.xml_import,
            source_slot="u1",
            event_date=event_date,
            event_time=event_time,
            sysdate=event_date,
            docs=100,
            kind=kind,
            complect="mono",
        )

    def assert_color_for_age(self, days: int, color: str, label: str):
        self.add_event(date.fromordinal(date(2026, 7, 16).toordinal() - days))

        status = get_update_status(self.distribution, today=date(2026, 7, 16))

        self.assertEqual(status.color, color)
        self.assertEqual(status.label, label)
        self.assertEqual(status.days_without_update, days)
        UpdateEvent.objects.all().delete()

    def test_color_boundaries(self):
        cases = [
            (0, "green", "Актуально"),
            (31, "green", "Актуально"),
            (32, "yellow", "Внимание"),
            (61, "yellow", "Внимание"),
            (62, "orange", "Требуется связаться"),
            (75, "orange", "Требуется связаться"),
            (76, "red", "SOS"),
        ]
        for days, color, label in cases:
            with self.subTest(days=days):
                self.assert_color_for_age(days, color, label)

    def test_no_update_events_is_gray(self):
        status = get_update_status(self.distribution, today=date(2026, 7, 16))

        self.assertEqual(status.color, "gray")
        self.assertEqual(status.label, "Нет данных")
        self.assertIsNone(status.days_without_update)

    def test_latest_update_uses_max_date_and_time(self):
        self.add_event(date(2026, 7, 1), time(9, 0), kind="P")
        self.add_event(date(2026, 7, 1), time(18, 0), kind="R")
        self.add_event(date(2026, 6, 30), time(23, 0), kind="I")

        status = get_update_status(self.distribution, today=date(2026, 7, 16))

        self.assertEqual(status.last_update_at.time(), time(18, 0))
        self.assertEqual(status.last_kind, "R")

    def test_thresholds_are_read_from_settings_model(self):
        thresholds = StatusThreshold.objects.create(green_max_days=10, yellow_max_days=20, orange_max_days=30)
        self.add_event(date(2026, 7, 5))

        status = get_update_status(self.distribution, today=date(2026, 7, 16), thresholds=thresholds)

        self.assertEqual(status.color, "yellow")

    def test_interval_labels_use_default_thresholds(self):
        thresholds = StatusThreshold(green_max_days=31, yellow_max_days=61, orange_max_days=75)

        labels = status_interval_labels(thresholds)

        self.assertEqual(labels["green"], "0-31 дней")
        self.assertEqual(labels["yellow"], "32-61 дней")
        self.assertEqual(labels["orange"], "62-75 дней")
        self.assertEqual(labels["red"], "76 дней и более")
        self.assertEqual(labels["gray"], "Нет корректной даты")

    def test_interval_labels_use_custom_thresholds(self):
        thresholds = StatusThreshold(green_max_days=10, yellow_max_days=20, orange_max_days=40)

        labels = status_interval_labels(thresholds)

        self.assertEqual(labels["green"], "0-10 дней")
        self.assertEqual(labels["yellow"], "11-20 дней")
        self.assertEqual(labels["orange"], "21-40 дней")
        self.assertEqual(labels["red"], "41 дней и более")


class ArchiveEngineTests(TestCase):
    def test_archives_missing_distributions_after_threshold(self):
        distribution = ClientDistribution.objects.create(
            distr_no="1656",
            client_title="Old Missing",
            state=ClientDistribution.RecordState.MISSING,
            disappeared_at=date(2026, 4, 15),
        )

        archived_count = archive_missing_distributions(today=date(2026, 7, 16))

        distribution.refresh_from_db()
        self.assertEqual(archived_count, 1)
        self.assertEqual(distribution.state, ClientDistribution.RecordState.ARCHIVED)
        self.assertTrue(
            ClientPresenceHistory.objects.filter(
                distribution=distribution,
                event_type=ClientPresenceHistory.EventType.ARCHIVED,
            ).exists()
        )

    def test_does_not_archive_recently_missing_distributions(self):
        distribution = ClientDistribution.objects.create(
            distr_no="1986",
            client_title="Recent Missing",
            state=ClientDistribution.RecordState.MISSING,
            disappeared_at=date(2026, 6, 1),
        )

        archived_count = archive_missing_distributions(today=date(2026, 7, 16))

        distribution.refresh_from_db()
        self.assertEqual(archived_count, 0)
        self.assertEqual(distribution.state, ClientDistribution.RecordState.MISSING)

    def test_restore_distribution_from_archive(self):
        distribution = ClientDistribution.objects.create(
            distr_no="2229",
            client_title="Archived",
            state=ClientDistribution.RecordState.ARCHIVED,
            disappeared_at=date(2026, 4, 1),
        )

        restore_distribution(distribution, today=date(2026, 7, 16))

        distribution.refresh_from_db()
        self.assertEqual(distribution.state, ClientDistribution.RecordState.ACTIVE)
        self.assertIsNone(distribution.disappeared_at)
        self.assertIsNone(distribution.archived_at)
        self.assertTrue(
            ClientPresenceHistory.objects.filter(
                distribution=distribution,
                event_type=ClientPresenceHistory.EventType.RESTORED,
            ).exists()
        )
