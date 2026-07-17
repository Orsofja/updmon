from django.test import SimpleTestCase

from updates.utils import normalize_distribution_no, parse_consultant_date, parse_consultant_time


class NormalizeDistributionNoTests(SimpleTestCase):
    def test_strips_leading_zeroes(self):
        self.assertEqual(normalize_distribution_no("002445"), "2445")
        self.assertEqual(normalize_distribution_no("02445"), "2445")
        self.assertEqual(normalize_distribution_no("2445"), "2445")

    def test_handles_excel_numeric_values(self):
        self.assertEqual(normalize_distribution_no(2445), "2445")
        self.assertEqual(normalize_distribution_no("2445.0"), "2445")

    def test_blank_values_return_blank_string(self):
        self.assertEqual(normalize_distribution_no(None), "")
        self.assertEqual(normalize_distribution_no(""), "")

    def test_non_numeric_text_identifier_is_not_valid_distribution_number(self):
        self.assertEqual(normalize_distribution_no("XXX"), "")


class ConsultantDateTimeParserTests(SimpleTestCase):
    def test_technical_empty_dates_are_ignored(self):
        self.assertIsNone(parse_consultant_date("0"))
        self.assertIsNone(parse_consultant_date("00.00.0000"))

    def test_valid_date_and_time(self):
        self.assertEqual(parse_consultant_date("16.07.2026").isoformat(), "2026-07-16")
        self.assertEqual(parse_consultant_time("13.37").strftime("%H:%M"), "13:37")
