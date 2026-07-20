from django.test import TestCase

from updates.importers import import_xml_content
from updates.models import BankSnapshot, ClientDistribution, IgnoredDistributionNumber, ImportIssue, UpdateEvent, XmlImport
from updates.xml_parser import extract_distr_no_from_filename, parse_xml_bytes


def xml_bytes(
    *,
    distr_no="2445",
    n_cat="14387",
    n_texts="14387",
    n3="14387",
    n4="14387",
    n5="14387",
    n6="0",
    compliance="=HOST",
    updates=None,
    net_count="0",
    technol_type="",
    include_tech_info=False,
    processor="Pentium CPU",
    ram="3017",
    windows="Windows 7 Professional Edition 64-bit Service Pack 1",
    office="MS Office 2019",
    browser="Google Chrome 109",
    mail_agent="Outlook",
    base_path=r"C:\Baltikon\\",
    receive_dir=r"C:\Baltikon\RECEIVE\\",
    temp_dir=r"C:\Users\HP\AppData\Local\Temp\\",
):
    if updates is None:
        updates = """
            <u1 date="16.07.2026" time="13.37" sysdate="16.07.2026" docs="14387" kind="I" complect="mono" />
            <u2 date="07.11.2025" time="11.18" sysdate="07.11.2025" docs="14040" kind="P" complect="mono" />
            <u3 date="07.11.2025" time="11.14" sysdate="07.11.2025" docs="13986" kind="R" complect="mono" />
        """
    tech_xml = ""
    if include_tech_info:
        tech_xml = f"""
    <tech_info>
        <Processors><Name>{processor}</Name></Processors>
        <RAM>{ram}</RAM>
        <OS><Name>{windows}</Name></OS>
        <ConsTmpDir><Path>{temp_dir}</Path></ConsTmpDir>
        <ReceiveDir><Path>{receive_dir}</Path></ReceiveDir>
        <BaseDir><Path>{base_path}</Path></BaseDir>
        <Office>{office}</Office>
        <Browser>{browser}</Browser>
        <MailAgent>{mail_agent}</MailAgent>
    </tech_info>
    <package>
        <RLAW398_7 distr="{distr_no}" comp="1" ric="398" netCount="{net_count}" technolType="{technol_type}" />
    </package>
        """
    xml = f"""<?xml version="1.0" encoding="windows-1251"?>
<user_info>
    {tech_xml}
    <ib>
        <RLAW398 nDistr="{distr_no}" nComp="1" directory="RLAW398" name="Латвийская Республика" nCat="{n_cat}" nTexts="{n_texts}" n3="{n3}" n4="{n4}" n5="{n5}" n6="{n6}" compliance="{compliance}">
            <updates>{updates}</updates>
        </RLAW398>
    </ib>
</user_info>
"""
    return xml.encode("cp1251")


def overlapping_updates(labels):
    event_data = {
        "A": ("01.07.2026", "10.00", "1001", "I"),
        "B": ("02.07.2026", "10.01", "1002", "I"),
        "C": ("03.07.2026", "10.02", "1003", "P"),
        "D": ("04.07.2026", "10.03", "1004", "I"),
        "E": ("05.07.2026", "10.04", "1005", "R"),
        "F": ("06.07.2026", "10.05", "1006", "I"),
        "G": ("07.07.2026", "10.06", "1007", "P"),
        "H": ("08.07.2026", "10.07", "1008", "I"),
        "I": ("09.07.2026", "10.08", "1009", "R"),
        "J": ("10.07.2026", "10.09", "1010", "I"),
        "K": ("11.07.2026", "10.10", "1011", "I"),
        "L": ("12.07.2026", "10.11", "1012", "P"),
        "M": ("13.07.2026", "10.12", "1013", "I"),
        "N": ("14.07.2026", "10.13", "1014", "R"),
        "O": ("15.07.2026", "10.14", "1015", "I"),
    }
    rows = []
    for index, label in enumerate(labels, start=1):
        event_date, event_time, docs, kind = event_data[label]
        rows.append(
            f'<u{index} date="{event_date}" time="{event_time}" sysdate="{event_date}" docs="{docs}" kind="{kind}" complect="mono" />'
        )
    return "\n".join(rows)


class XmlParserTests(TestCase):
    def test_extracts_distribution_number_from_filename(self):
        self.assertEqual(extract_distr_no_from_filename("CONS#7_002445.XML"), "2445")

    def test_reads_windows_1251_and_preserves_raw_json(self):
        parsed = parse_xml_bytes(xml_bytes(), "CONS#7_002445.XML")

        self.assertEqual(parsed.xml_distr_no, "2445")
        self.assertEqual(parsed.bank_snapshot.name, "Латвийская Республика")
        self.assertEqual(parsed.raw_json["tag"], "user_info")

    def test_skips_technical_empty_update_records(self):
        parsed = parse_xml_bytes(
            xml_bytes(
                updates="""
                <u1 date="0" time="00.00" sysdate="0" docs="0" kind="-" complect="mono" />
                <u2 date="16.07.2026" time="13.37" sysdate="16.07.2026" docs="14387" kind="I" complect="mono" />
                """
            ),
            "CONS#7_002445.XML",
        )

        self.assertEqual(len(parsed.update_events), 1)
        self.assertEqual(parsed.update_events[0].source_slot, "u2")

    def test_host_mismatch_is_bank_violation(self):
        parsed = parse_xml_bytes(xml_bytes(compliance="#HOST"), "CONS#7_002445.XML")

        self.assertEqual(parsed.bank_snapshot.integrity_status, "warning")
        self.assertIn('compliance="#HOST"', parsed.bank_snapshot.violations[0])

    def test_control_value_mismatch_is_bank_violation(self):
        parsed = parse_xml_bytes(xml_bytes(n_texts="14300", n6="2"), "CONS#7_002445.XML")

        self.assertEqual(parsed.bank_snapshot.integrity_status, "warning")
        self.assertIn("nCat не равно nTexts", parsed.bank_snapshot.violations)
        self.assertIn("n6 не равно 0", parsed.bank_snapshot.violations)

    def test_parses_technical_info_and_distribution_version(self):
        parsed = parse_xml_bytes(xml_bytes(include_tech_info=True, net_count="5"), "CONS#7_002445.XML")

        self.assertEqual(parsed.technical_info.processor, "Pentium CPU")
        self.assertEqual(parsed.technical_info.memory, "3017 МБ")
        self.assertEqual(parsed.technical_info.windows, "Windows 7 Professional Edition 64-bit Service Pack 1")
        self.assertEqual(parsed.technical_info.base_path, r"C:\Baltikon\\")
        self.assertEqual(parsed.technical_info.receive_dir, r"C:\Baltikon\RECEIVE\\")
        self.assertEqual(parsed.technical_info.temp_dir, r"C:\Users\HP\AppData\Local\Temp\\")
        self.assertEqual(parsed.technical_info.distribution_version, "Сетевой (5)")

    def test_flash_technology_overrides_net_count_version(self):
        parsed = parse_xml_bytes(xml_bytes(include_tech_info=True, net_count="0", technol_type="FLS"), "CONS#7_002445.XML")

        self.assertEqual(parsed.technical_info.distribution_version, "Флэш-версия")


class XmlImportTests(TestCase):
    def setUp(self):
        self.distribution = ClientDistribution.objects.create(
            distr_no="2445",
            client_title="Test Client",
        )

    def test_import_creates_xml_snapshot_and_events(self):
        xml_import = import_xml_content(xml_bytes(), "CONS#7_002445.XML")

        self.assertEqual(xml_import.match_status, XmlImport.MatchStatus.MATCHED)
        self.assertEqual(BankSnapshot.objects.count(), 1)
        self.assertEqual(UpdateEvent.objects.count(), 3)

    def test_import_updates_distribution_technical_info(self):
        import_xml_content(xml_bytes(include_tech_info=True, net_count="1"), "CONS#7_002445.XML")

        self.distribution.refresh_from_db()
        self.assertEqual(self.distribution.distribution_version, "1-п сетевой")
        self.assertEqual(self.distribution.package_net_count, "1")
        self.assertEqual(self.distribution.tech_processor, "Pentium CPU")
        self.assertEqual(self.distribution.tech_memory, "3017 МБ")
        self.assertEqual(self.distribution.tech_windows, "Windows 7 Professional Edition 64-bit Service Pack 1")
        self.assertEqual(self.distribution.tech_ms_office, "MS Office 2019")
        self.assertEqual(self.distribution.tech_browser, "Google Chrome 109")
        self.assertEqual(self.distribution.tech_email_client, "Outlook")
        self.assertEqual(self.distribution.tech_base_path, r"C:\Baltikon\\")
        self.assertEqual(self.distribution.tech_receive_dir, r"C:\Baltikon\RECEIVE\\")
        self.assertEqual(self.distribution.tech_temp_dir, r"C:\Users\HP\AppData\Local\Temp\\")

    def test_older_xml_does_not_overwrite_newer_technical_info(self):
        newer = xml_bytes(
            include_tech_info=True,
            processor="New CPU",
            updates='<u1 date="16.07.2026" time="13.37" sysdate="16.07.2026" docs="14387" kind="I" complect="mono" />',
        )
        older = xml_bytes(
            include_tech_info=True,
            processor="Old CPU",
            updates='<u1 date="01.01.2026" time="10.00" sysdate="01.01.2026" docs="100" kind="I" complect="mono" />',
        )

        import_xml_content(newer, "CONS#7_002445.XML")
        import_xml_content(older, "CONS#7_002445.XML")

        self.distribution.refresh_from_db()
        self.assertEqual(self.distribution.tech_processor, "New CPU")

    def test_repeated_import_does_not_duplicate_events(self):
        import_xml_content(xml_bytes(), "CONS#7_002445.XML")
        import_xml_content(xml_bytes(), "CONS#7_002445.XML")

        self.assertEqual(XmlImport.objects.count(), 2)
        self.assertEqual(BankSnapshot.objects.count(), 2)
        self.assertEqual(UpdateEvent.objects.count(), 3)

    def test_overlapping_xml_history_adds_only_new_events_and_keeps_old_events(self):
        first_xml = xml_bytes(updates=overlapping_updates("ABCDEFGHIJ"))
        second_xml = xml_bytes(updates=overlapping_updates("KLABCDEFGH"))

        import_xml_content(first_xml, "CONS#7_002445.XML")

        self.assertEqual(XmlImport.objects.count(), 1)
        self.assertEqual(BankSnapshot.objects.count(), 1)
        self.assertEqual(UpdateEvent.objects.count(), 10)

        import_xml_content(second_xml, "CONS#7_002445.XML")

        self.assertEqual(XmlImport.objects.count(), 2)
        self.assertEqual(BankSnapshot.objects.count(), 2)
        self.assertEqual(UpdateEvent.objects.count(), 12)
        self.assertTrue(UpdateEvent.objects.filter(docs=1009).exists())
        self.assertTrue(UpdateEvent.objects.filter(docs=1010).exists())

        import_xml_content(second_xml, "CONS#7_002445.XML")

        self.assertEqual(XmlImport.objects.count(), 3)
        self.assertEqual(BankSnapshot.objects.count(), 3)
        self.assertEqual(UpdateEvent.objects.count(), 12)

    def test_overlapping_xml_history_with_one_new_and_nine_repeated_events(self):
        import_xml_content(xml_bytes(updates=overlapping_updates("ABCDEFGHIJ")), "CONS#7_002445.XML")
        import_xml_content(xml_bytes(updates=overlapping_updates("KABCDEFGHI")), "CONS#7_002445.XML")

        self.assertEqual(UpdateEvent.objects.count(), 11)
        self.assertTrue(UpdateEvent.objects.filter(docs=1010).exists())

    def test_multiple_overlapping_xml_imports_accumulate_without_duplicates(self):
        import_xml_content(xml_bytes(updates=overlapping_updates("ABCDEFGHIJ")), "CONS#7_002445.XML")
        import_xml_content(xml_bytes(updates=overlapping_updates("KLABCDEFGH")), "CONS#7_002445.XML")
        import_xml_content(xml_bytes(updates=overlapping_updates("MNKLABCDEF")), "CONS#7_002445.XML")
        import_xml_content(xml_bytes(updates=overlapping_updates("OMNKLABCDE")), "CONS#7_002445.XML")
        import_xml_content(xml_bytes(updates=overlapping_updates("OMNKLABCDE")), "CONS#7_002445.XML")

        self.assertEqual(XmlImport.objects.count(), 5)
        self.assertEqual(BankSnapshot.objects.count(), 5)
        self.assertEqual(UpdateEvent.objects.count(), 15)
        for docs in range(1001, 1016):
            self.assertTrue(UpdateEvent.objects.filter(docs=docs).exists())

    def test_filename_and_xml_number_mismatch_is_recorded(self):
        xml_import = import_xml_content(xml_bytes(distr_no="1986"), "CONS#7_002445.XML")

        self.assertEqual(xml_import.match_status, XmlImport.MatchStatus.FILE_XML_MISMATCH)
        self.assertEqual(xml_import.batch.error_items, 1)
        self.assertTrue(ImportIssue.objects.filter(issue_type="file_xml_distr_mismatch").exists())

    def test_bank_integrity_violation_is_added_to_import_issues(self):
        xml_import = import_xml_content(xml_bytes(compliance="#HOST"), "CONS#7_002445.XML")

        self.assertEqual(xml_import.batch.warning_items, 1)
        self.assertTrue(ImportIssue.objects.filter(issue_type="bank_integrity_violation").exists())

    def test_xml_without_client_is_not_blocking(self):
        xml_import = import_xml_content(xml_bytes(distr_no="9999"), "CONS#7_009999.XML")

        self.assertEqual(xml_import.match_status, XmlImport.MatchStatus.CLIENT_NOT_FOUND)
        self.assertEqual(UpdateEvent.objects.filter(distr_no="9999").count(), 3)
        placeholder = ClientDistribution.objects.get(distr_no="9999")
        self.assertTrue(placeholder.is_placeholder)
        self.assertEqual(placeholder.state, ClientDistribution.RecordState.ACTIVE)
        self.assertEqual(xml_import.distribution, placeholder)
        self.assertTrue(ImportIssue.objects.filter(issue_type="client_not_found").exists())

    def test_stale_xml_without_client_is_ignored_without_placeholder(self):
        xml_import = import_xml_content(
            xml_bytes(
                distr_no="9999",
                updates="""
                <u1 date="01.01.2026" time="10.00" sysdate="01.01.2026" docs="100" kind="I" complect="mono" />
                """
            ),
            "CONS#7_009999.XML",
        )

        xml_import.refresh_from_db()
        self.assertEqual(xml_import.match_status, XmlImport.MatchStatus.CLIENT_NOT_FOUND)
        self.assertIsNone(xml_import.distribution)
        self.assertFalse(ClientDistribution.objects.filter(distr_no="9999").exists())
        self.assertEqual(BankSnapshot.objects.filter(distr_no="9999").count(), 0)
        self.assertEqual(UpdateEvent.objects.filter(distr_no="9999").count(), 0)
        self.assertTrue(ImportIssue.objects.filter(issue_type="stale_xml_without_client_ignored").exists())

    def test_recent_xml_without_client_creates_active_placeholder(self):
        xml_import = import_xml_content(
            xml_bytes(
                distr_no="9999",
                updates="""
                <u1 date="01.07.2026" time="10.00" sysdate="01.07.2026" docs="100" kind="I" complect="mono" />
                """
            ),
            "CONS#7_009999.XML",
        )

        distribution = ClientDistribution.objects.get(distr_no="9999")
        self.assertEqual(distribution.state, ClientDistribution.RecordState.ACTIVE)
        self.assertTrue(distribution.is_placeholder)
        self.assertEqual(xml_import.distribution, distribution)
        self.assertTrue(ImportIssue.objects.filter(issue_type="xml_without_client_placeholder").exists())

    def test_deleted_unmatched_distribution_is_ignored_without_recreated_placeholder(self):
        IgnoredDistributionNumber.objects.create(
            distr_no="9999",
            reason="Удален неопознанный дистрибутив без клиента",
        )

        xml_import = import_xml_content(
            xml_bytes(
                distr_no="9999",
                updates="""
                <u1 date="01.07.2026" time="10.00" sysdate="01.07.2026" docs="100" kind="I" complect="mono" />
                """,
            ),
            "CONS#7_009999.XML",
        )

        xml_import.refresh_from_db()
        self.assertEqual(xml_import.match_status, XmlImport.MatchStatus.CLIENT_NOT_FOUND)
        self.assertIsNone(xml_import.distribution)
        self.assertFalse(ClientDistribution.objects.filter(distr_no="9999").exists())
        self.assertEqual(BankSnapshot.objects.filter(distr_no="9999").count(), 0)
        self.assertEqual(UpdateEvent.objects.filter(distr_no="9999").count(), 0)
        self.assertTrue(ImportIssue.objects.filter(issue_type="deleted_xml_without_client_ignored").exists())

    def test_xml_without_valid_update_date_creates_active_placeholder_for_review(self):
        xml_import = import_xml_content(
            xml_bytes(
                distr_no="9999",
                updates="""
                <u1 date="0" time="00.00" sysdate="0" docs="0" kind="-" complect="mono" />
                """
            ),
            "CONS#7_009999.XML",
        )

        distribution = ClientDistribution.objects.get(distr_no="9999")
        self.assertEqual(distribution.state, ClientDistribution.RecordState.ACTIVE)
        self.assertTrue(distribution.is_placeholder)
        self.assertEqual(xml_import.distribution, distribution)
        self.assertTrue(ImportIssue.objects.filter(issue_type="xml_without_client_no_valid_update_date").exists())

    def test_ambiguous_client_is_recorded(self):
        ClientDistribution.objects.create(distr_no="2445", client_title="Duplicate Client")

        xml_import = import_xml_content(xml_bytes(), "CONS#7_002445.XML")

        self.assertEqual(xml_import.match_status, XmlImport.MatchStatus.AMBIGUOUS_CLIENT)
        self.assertTrue(ImportIssue.objects.filter(issue_type="ambiguous_client").exists())
