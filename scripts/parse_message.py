"""Extract attendance identity without canonicalizing source names."""

import re
from dataclasses import dataclass
from datetime import date, datetime, time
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
    start_time: Optional[time] = None
    end_time: Optional[time] = None
    substitute_start_time: Optional[time] = None
    substitute_end_time: Optional[time] = None


HEADING_RE = re.compile(r"^\*(?P<heading>[^\n*]+)\*\s*$", re.MULTILINE)
FIELD_RE = re.compile(r"^>\s*(?P<name>[^:\n]+?)\s*:\s*(?P<value>.*?)\s*$", re.MULTILINE)
DATE_RANGE_RE = re.compile(
    r"^\s*(?P<start_month>\d{1,2})월\s*(?P<start_day>\d{1,2})일"
    r"(?:\s*\([월화수목금토일]\))?"
    r"(?:\s*(?:-|~)\s*(?:(?P<end_month>\d{1,2})월\s*)?"
    r"(?P<end_day>\d{1,2})일(?:\s*\([월화수목금토일]\))?)?"
    r"(?:\s*(?P<segment>오전|오후))?\s*$"
)
NUMBER_RE = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)$")
IDENTITY_FIELDS = {"신청인", "일정", "휴일대체 일정", "시작시간", "종료시간", "휴일대체 시작시간", "휴일대체 종료시간"}


def normalize_applicant(display: str) -> Tuple[str, str]:
    """Return the canonical display and lookup key for a mapping title."""
    if not isinstance(display, str):
        raise ParseError("applicant must be text")
    match = re.fullmatch(
        r"\s*(?P<name>[가-힣]+)\s*\(\s*(?P<alias>[A-Za-z]+)\s*\)\s*",
        display,
    )
    if match is None:
        raise ParseError("invalid applicant")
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
        return None
    return float(raw)



def _parse_clock(raw):
    if not isinstance(raw, str) or re.fullmatch(r"[0-9]{2}:[0-9]{2}(?::[0-9]{2})?", raw) is None:
        raise ParseError("clock must use HH:MM or HH:MM:SS")
    try:
        return time.fromisoformat(raw)
    except ValueError as exc:
        raise ParseError("invalid clock") from exc


def _parse_clock_pair(fields, start_key, end_key, start_date, end_date):
    if start_key not in fields and end_key not in fields:
        return None, None
    if start_key not in fields or end_key not in fields:
        raise ParseError("incomplete clock pair: {} / {}".format(start_key, end_key))
    if start_date is None or end_date is None:
        raise ParseError("clock pair requires its schedule dates")
    if start_date != end_date:
        raise ParseError("clock ranges require a single schedule date")
    start, end = _parse_clock(fields[start_key]), _parse_clock(fields[end_key])
    if datetime.combine(end_date, end) <= datetime.combine(start_date, start):
        raise ParseError("clock range must end after its start")
    return start, end


def _parse_heading(raw: str) -> Tuple[str, Optional[str], str]:
    status = "취소" if re.search(r"\s*\(취소\)\s*$", raw) else "신청"
    core = re.sub(r"\s*\(취소\)\s*$", "", raw).strip()
    marker = re.search(r"\s+신청$", core)
    if marker is None:
        raise ParseError("missing attendance application marker")
    core = core[:marker.start()].strip()
    segment = None
    segment_match = re.search(r"\s*\((오전|오후)\)\s*$", core)
    if segment_match:
        segment = segment_match.group(1)
        core = core[:segment_match.start()].strip()
    if not core:
        raise ParseError("missing attendance name")
    return core, segment, status


def _message_parts(text):
    if not isinstance(text, str):
        raise ParseError("message text must be text")
    normalized = unescape(text).replace("\r\n", "\n").replace("\r", "\n")
    headings = list(HEADING_RE.finditer(normalized))
    if len(headings) != 1:
        raise ParseError("missing or duplicate attendance heading")
    heading = _parse_heading(headings[0].group("heading").strip())
    return heading, list(FIELD_RE.finditer(normalized))


def inspect_message(text):
    """Read the source name and replacement-field presence before schedule validation."""
    (name, _, _), fields = _message_parts(text)
    return name, any(match.group("name").strip() in {"휴일대체 일정", "휴일대체 시작시간", "휴일대체 종료시간"} for match in fields)


def parse_message(
    text: str,
    posted_at: datetime,
    channel_id: str,
    message_ts: str,
    parser_config: dict,
    *,
    allow_work_duration: bool = False,
) -> ParsedAttendance:
    """Parse one bot message; parser_config remains accepted for compatibility."""
    (attendance_type, heading_segment, status), field_matches = _message_parts(text)

    fields = {}
    for match in field_matches:
        name = match.group("name").strip()
        if name in IDENTITY_FIELDS and name in fields:
            raise ParseError("duplicate field: {}".format(name))
        fields[name] = match.group("value").strip()

    applicant_raw = fields.get("신청인")
    if applicant_raw is None:
        raise ParseError("missing applicant")
    applicant_display, applicant_key = normalize_applicant(applicant_raw)

    if "일정" not in fields:
        raise ParseError("missing or invalid schedule")
    start, end, schedule_segment = _parse_date_range(fields["일정"], posted_at)
    if heading_segment and schedule_segment and heading_segment != schedule_segment:
        raise ParseError("heading and schedule time segment disagree")
    time_segment = heading_segment or schedule_segment or "종일"

    leave_days = _parse_number(fields, "연차사용")
    if leave_days is None:
        leave_days = _parse_number(fields, "사용 일수")

    substitute_start = substitute_end = substitute_segment = None
    if "휴일대체 일정" in fields:
        substitute_start, substitute_end, substitute_segment = _parse_date_range(
            fields["휴일대체 일정"], posted_at
        )

    start_time, end_time = _parse_clock_pair(fields, "시작시간", "종료시간", start, end)
    substitute_start_time, substitute_end_time = _parse_clock_pair(
        fields, "휴일대체 시작시간", "휴일대체 종료시간", substitute_start, substitute_end
    )
    effective_start_time = substitute_start_time if allow_work_duration else start_time
    if effective_start_time is None and re.search(
        r"\(\s*(?:(?:오전|오후)\s*)?(?:"
        r"(?:\d+(?:\.\d+)?\s*)?(?:시간|분)(?:\s*\d+\s*분)?"
        r"|\d{1,2}:\d{2}(?:\s*[-~]\s*\d{1,2}:\d{2})?)\s*\)$", attendance_type
    ):
        raise ParseError("unsupported heading time syntax")


    alternative_leave_days = _parse_number(fields, "대체휴가 발생")
    compensatory_leave_days = _parse_number(fields, "보상휴가 발생")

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
        start_time=start_time,
        end_time=end_time,
        substitute_start_time=substitute_start_time,
        substitute_end_time=substitute_end_time,
    )
