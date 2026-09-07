"""Parse the deterministic WantedSpace attendance message formats.

The parser deliberately accepts only the eight attendance families observed in
the verified history.  Unknown headings fail closed so a new bot format cannot
silently corrupt the Notion database.
"""

import re
from dataclasses import dataclass
from datetime import date, datetime
from html import unescape
from typing import Optional, Tuple


class ParseError(ValueError):
    """Raised when a WantedSpace message cannot be parsed safely."""


@dataclass(frozen=True)
class ParsedAttendance:
    source_key: str
    source_message_id: str
    action: str
    status: str
    applicant_key: str
    applicant_display: str
    attendance_type: str
    time_segment: str
    start_date: date
    end_date: date
    leave_days: Optional[float] = None
    substitute_start_date: Optional[date] = None
    substitute_end_date: Optional[date] = None
    substitute_time_segment: Optional[str] = None
    alternative_leave_days: Optional[float] = None
    compensatory_leave_days: Optional[float] = None


HEADING_RE = re.compile(r"^\*(?P<heading>[^\n*]+)\*\s*$", re.MULTILINE)
APPLICANT_RE = re.compile(
    r"^>\s*신청인\s*:\s*(?P<name>[가-힣]+)\s*"
    r"\(\s*(?P<alias>[A-Za-z]+)\s*\)\s*$",
    re.MULTILINE,
)
FIELD_RE = re.compile(r"^>\s*(?P<name>[^:\n]+?)\s*:\s*(?P<value>.*?)\s*$", re.MULTILINE)
DATE_RANGE_RE = re.compile(
    r"^\s*(?P<start_month>\d{1,2})월\s*(?P<start_day>\d{1,2})일"
    r"(?:\s*\([월화수목금토일]\))?"
    r"(?:\s*(?:-|~)\s*(?:(?P<end_month>\d{1,2})월\s*)?"
    r"(?P<end_day>\d{1,2})일(?:\s*\([월화수목금토일]\))?)?"
    r"(?:\s*(?P<segment>오전|오후))?\s*$"
)
NUMBER_RE = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)$")
ALLOWED_FIELDS = {
    "신청인",
    "일정",
    "사유",
    "연차사용",
    "사용 일수",
    "장소",
    "휴일대체 일정",
    "대체휴가 발생",
    "보상휴가 발생",
}


def normalize_applicant(display: str) -> Tuple[str, str]:
    """Return the canonical display and lookup key for a mapping title."""
    if not isinstance(display, str):
        raise ParseError("applicant must be text")
    match = re.fullmatch(
        r"\s*(?P<name>[가-힣]+)\s*\(\s*(?P<alias>[A-Za-z]+)\s*\)\s*",
        display,
    )
    if match is None:
        raise ParseError("invalid applicant: {}".format(display))
    name = match.group("name")
    alias = match.group("alias")
    return "{}({})".format(name, alias), "{}|{}".format(name, alias.lower())


def _infer_date(month: int, day: int, posted_at: datetime) -> date:
    candidates = []
    for year in (posted_at.year - 1, posted_at.year, posted_at.year + 1):
        try:
            candidates.append(date(year, month, day))
        except ValueError:
            continue
    if not candidates:
        raise ParseError("invalid schedule date: {}월 {}일".format(month, day))
    return min(candidates, key=lambda value: abs((value - posted_at.date()).days))


def _parse_date_range(raw: str, posted_at: datetime) -> Tuple[date, date, Optional[str]]:
    match = DATE_RANGE_RE.fullmatch(raw or "")
    if match is None:
        raise ParseError("missing or invalid schedule")
    start_month = int(match.group("start_month"))
    start_day = int(match.group("start_day"))
    start = _infer_date(start_month, start_day, posted_at)
    if match.group("end_day") is None:
        return start, start, match.group("segment")

    end_month = int(match.group("end_month") or start_month)
    end_day = int(match.group("end_day"))
    end_year = start.year
    if (end_month, end_day) < (start_month, start_day):
        if start_month in (11, 12) and end_month in (1, 2):
            end_year += 1
    try:
        end = date(end_year, end_month, end_day)
    except ValueError as exc:
        raise ParseError("invalid schedule date") from exc
    if end < start:
        raise ParseError("schedule end date precedes start date")
    return start, end, match.group("segment")


def _parse_number(fields: dict, name: str) -> Optional[float]:
    raw = fields.get(name)
    if raw is None:
        return None
    raw = raw.strip()
    if NUMBER_RE.fullmatch(raw) is None:
        raise ParseError("invalid number in {}".format(name))
    return float(raw)


def _parse_heading(raw: str, allowed_types: set) -> Tuple[str, str, str]:
    status = "취소" if re.search(r"\s*\(취소\)\s*$", raw) else "신청"
    core = re.sub(r"\s*\(취소\)\s*$", "", raw).strip()
    if not core.endswith(" 신청"):
        raise ParseError("unknown attendance heading")
    core = core[: -len(" 신청")].strip()
    if core.startswith("[공가] "):
        core = core[len("[공가] ") :]

    segment = "종일"
    segment_match = re.search(r"\s*\((오전|오후)\)\s*$", core)
    if segment_match:
        segment = segment_match.group(1)
        core = core[: segment_match.start()].strip()
    attendance_type = core
    if attendance_type not in allowed_types:
        raise ParseError("unknown attendance heading")
    return attendance_type, segment, status


def parse_message(
    text: str,
    posted_at: datetime,
    channel_id: str,
    message_ts: str,
    parser_config: dict,
) -> ParsedAttendance:
    """Parse one WantedSpace bot message into a canonical attendance record."""
    if not isinstance(text, str):
        raise ParseError("message text must be text")
    normalized = unescape(text).replace("\r\n", "\n").replace("\r", "\n")

    heading_match = HEADING_RE.search(normalized)
    if heading_match is None:
        raise ParseError("unknown attendance heading")
    allowed_types = set(parser_config.get("attendance_types", ()))
    heading = heading_match.group("heading").strip()
    aliases = parser_config.get("heading_aliases", {})
    if isinstance(aliases, dict):
        heading_core = re.sub(r"\s*\(취소\)\s*$", "", heading).strip()
        heading_core = re.sub(r"\s+신청\s*$", "", heading_core).strip()
        heading = "{} 신청".format(aliases.get(heading_core, heading_core))
        if "(취소)" in heading_match.group("heading"):
            heading += " (취소)"
    attendance_type, heading_segment, status = _parse_heading(heading, allowed_types)

    fields = {}
    for match in FIELD_RE.finditer(normalized):
        name = match.group("name").strip()
        if name not in ALLOWED_FIELDS:
            raise ParseError("unknown field: {}".format(name))
        if name in fields:
            raise ParseError("duplicate field: {}".format(name))
        fields[name] = match.group("value").strip()

    applicant_raw = fields.get("신청인")
    if applicant_raw is None:
        raise ParseError("missing applicant")
    applicant_display, applicant_key = normalize_applicant(applicant_raw)

    if "일정" not in fields:
        raise ParseError("missing or invalid schedule")
    start, end, schedule_segment = _parse_date_range(fields["일정"], posted_at)
    time_segment = heading_segment
    if heading_segment == "종일" and schedule_segment:
        time_segment = schedule_segment

    leave_days = _parse_number(fields, "연차사용")
    if leave_days is None:
        leave_days = _parse_number(fields, "사용 일수")
    if attendance_type == "연차" and leave_days is None:
        raise ParseError("연차 requires 연차사용")

    substitute_start = substitute_end = substitute_segment = None
    if "휴일대체 일정" in fields:
        substitute_start, substitute_end, substitute_segment = _parse_date_range(
            fields["휴일대체 일정"], posted_at
        )

    alternative_leave_days = _parse_number(fields, "대체휴가 발생")
    compensatory_leave_days = _parse_number(fields, "보상휴가 발생")
    if attendance_type == "휴일근로" and substitute_start is None:
        if alternative_leave_days is None or compensatory_leave_days is None:
            raise ParseError(
                "휴일근로 requires 휴일대체 일정 or 대체휴가 and 보상휴가"
            )

    return ParsedAttendance(
        source_key="{}:{}".format(channel_id, message_ts),
        source_message_id=message_ts,
        action="cancel" if status == "취소" else "apply",
        status=status,
        applicant_key=applicant_key,
        applicant_display=applicant_display,
        attendance_type=attendance_type,
        time_segment=time_segment,
        start_date=start,
        end_date=end,
        leave_days=leave_days,
        substitute_start_date=substitute_start,
        substitute_end_date=substitute_end,
        substitute_time_segment=substitute_segment,
        alternative_leave_days=alternative_leave_days,
        compensatory_leave_days=compensatory_leave_days,
    )
