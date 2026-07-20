from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from xml.etree import ElementTree

from .utils import normalize_distribution_no, parse_consultant_date, parse_consultant_time


FILENAME_DISTR_RE = re.compile(r"(\d{5})(?=\.xml$)", re.IGNORECASE)
TECHNICAL_EMPTY_VALUES = {"0", "00.00.0000", "-", ""}


@dataclass(frozen=True)
class ParsedUpdateEvent:
    source_slot: str
    date: object
    time: object
    sysdate: object
    docs: int
    kind: str
    complect: str


@dataclass(frozen=True)
class ParsedBankSnapshot:
    distr_no: str
    directory: str
    name: str
    n_cat: int | None
    n_texts: int | None
    n3: int | None
    n4: int | None
    n5: int | None
    n6: int | None
    compliance: str
    violations: list[str]

    @property
    def integrity_status(self) -> str:
        return "ok" if not self.violations else "warning"


@dataclass(frozen=True)
class ParsedTechnicalInfo:
    processor: str = ""
    memory: str = ""
    windows: str = ""
    ms_office: str = ""
    browser: str = ""
    email_client: str = ""
    base_path: str = ""
    receive_dir: str = ""
    temp_dir: str = ""
    net_count: str = ""
    technol_type: str = ""
    distribution_version: str = ""


@dataclass(frozen=True)
class ParsedXml:
    file_distr_no: str
    xml_distr_no: str
    raw_json: dict
    bank_snapshot: ParsedBankSnapshot | None
    update_events: list[ParsedUpdateEvent]
    technical_info: ParsedTechnicalInfo


class XmlParseError(ValueError):
    pass


def extract_distr_no_from_filename(filename: str) -> str:
    match = FILENAME_DISTR_RE.search(Path(filename).name)
    if not match:
        return ""
    return normalize_distribution_no(match.group(1))


def parse_xml_bytes(content: bytes, filename: str) -> ParsedXml:
    try:
        root = ElementTree.fromstring(content)
    except ElementTree.ParseError as exc:
        raise XmlParseError(str(exc)) from exc

    raw_json = element_to_dict(root)
    rlaw = root.find("./ib/RLAW398")
    if rlaw is None:
        return ParsedXml(
            file_distr_no=extract_distr_no_from_filename(filename),
            xml_distr_no="",
            raw_json=raw_json,
            bank_snapshot=None,
            update_events=[],
            technical_info=parse_technical_info(root),
        )

    xml_distr_no = normalize_distribution_no(rlaw.attrib.get("nDistr"))
    bank_snapshot = parse_bank_snapshot(rlaw, xml_distr_no)
    update_events = parse_update_events(rlaw, xml_distr_no)
    technical_info = parse_technical_info(root)

    return ParsedXml(
        file_distr_no=extract_distr_no_from_filename(filename),
        xml_distr_no=xml_distr_no,
        raw_json=raw_json,
        bank_snapshot=bank_snapshot,
        update_events=update_events,
        technical_info=technical_info,
    )


def element_to_dict(element: ElementTree.Element) -> dict:
    data: dict[str, object] = {"tag": element.tag}
    if element.attrib:
        data["attributes"] = dict(element.attrib)

    text = (element.text or "").strip()
    if text:
        data["text"] = text

    children = [element_to_dict(child) for child in list(element)]
    if children:
        data["children"] = children

    return data


def parse_bank_snapshot(rlaw: ElementTree.Element, distr_no: str) -> ParsedBankSnapshot:
    n_cat = parse_int(rlaw.attrib.get("nCat"))
    n_texts = parse_int(rlaw.attrib.get("nTexts"))
    n3 = parse_int(rlaw.attrib.get("n3"))
    n4 = parse_int(rlaw.attrib.get("n4"))
    n5 = parse_int(rlaw.attrib.get("n5"))
    n6 = parse_int(rlaw.attrib.get("n6"))
    compliance = rlaw.attrib.get("compliance", "")

    checks = [
        ("nTexts", n_texts),
        ("n3", n3),
        ("n4", n4),
        ("n5", n5),
    ]
    violations: list[str] = []
    for field_name, value in checks:
        if n_cat is None or value is None or n_cat != value:
            violations.append(f"nCat не равно {field_name}")

    if n6 != 0:
        violations.append("n6 не равно 0")

    if compliance != "=HOST":
        if compliance == "#HOST":
            violations.append('compliance="#HOST": информационный банк не совпадает с эталонным')
        else:
            violations.append('compliance не равно "=HOST"')

    return ParsedBankSnapshot(
        distr_no=distr_no,
        directory=rlaw.attrib.get("directory", ""),
        name=rlaw.attrib.get("name", ""),
        n_cat=n_cat,
        n_texts=n_texts,
        n3=n3,
        n4=n4,
        n5=n5,
        n6=n6,
        compliance=compliance,
        violations=violations,
    )


def parse_update_events(rlaw: ElementTree.Element, distr_no: str) -> list[ParsedUpdateEvent]:
    updates = rlaw.find("./updates")
    if updates is None:
        return []

    events: list[ParsedUpdateEvent] = []
    for child in list(updates):
        if not re.fullmatch(r"u(?:[1-9]|10)", child.tag):
            continue

        raw_date = child.attrib.get("date", "")
        raw_sysdate = child.attrib.get("sysdate", "")
        raw_docs = child.attrib.get("docs", "")
        raw_kind = child.attrib.get("kind", "")

        if raw_date in TECHNICAL_EMPTY_VALUES or raw_sysdate in TECHNICAL_EMPTY_VALUES or raw_docs == "0" or raw_kind == "-":
            continue

        event_date = parse_consultant_date(raw_date)
        event_time = parse_consultant_time(child.attrib.get("time"))
        docs = parse_int(raw_docs)
        if event_date is None or event_time is None or docs is None:
            continue

        events.append(
            ParsedUpdateEvent(
                source_slot=child.tag,
                date=event_date,
                time=event_time,
                sysdate=parse_consultant_date(raw_sysdate),
                docs=docs,
                kind=raw_kind,
                complect=child.attrib.get("complect", ""),
            )
        )

    return events


def parse_technical_info(root: ElementTree.Element) -> ParsedTechnicalInfo:
    tech_info = root.find("./tech_info")
    package_item = next(iter(root.findall("./package/*")), None)
    net_count = (package_item.attrib.get("netCount", "") if package_item is not None else "").strip()
    technol_type = (package_item.attrib.get("technolType", "") if package_item is not None else "").strip()
    return ParsedTechnicalInfo(
        processor=child_text(tech_info, "./Processors/Name"),
        memory=format_memory(child_text(tech_info, "./RAM")),
        windows=child_text(tech_info, "./OS/Name"),
        ms_office=child_text(tech_info, "./Office"),
        browser=child_text(tech_info, "./Browser"),
        email_client=child_text(tech_info, "./MailAgent"),
        base_path=child_text(tech_info, "./BaseDir/Path"),
        receive_dir=child_text(tech_info, "./ReceiveDir/Path"),
        temp_dir=child_text(tech_info, "./ConsTmpDir/Path"),
        net_count=net_count,
        technol_type=technol_type,
        distribution_version=distribution_version_label(net_count, technol_type),
    )


def child_text(parent: ElementTree.Element | None, path: str) -> str:
    if parent is None:
        return ""
    child = parent.find(path)
    return (child.text or "").strip() if child is not None else ""


def format_memory(value: str) -> str:
    raw = (value or "").strip()
    parsed = parse_int(raw)
    if parsed is None:
        return raw
    return f"{parsed} МБ"


def distribution_version_label(net_count: str, technol_type: str) -> str:
    if technol_type == "FLS":
        return "Флэш-версия"
    if net_count == "0":
        return "Несетевой"
    if net_count == "1":
        return "1-п сетевой"
    if net_count:
        return f"Сетевой ({net_count})"
    return ""


def parse_int(value: str | None) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except ValueError:
        return None
