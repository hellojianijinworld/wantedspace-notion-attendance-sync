from datetime import datetime
import unittest

import scripts.parse_message as parser


POSTED_AT = datetime.fromisoformat("2026-07-19T10:00:00+09:00")
CHANNEL_ID = "CTEST"
PARSER_CONFIG = {
    "attendance_types": [
        "연차",
        "재택근무",
        "외근",
        "외근-간주",
        "휴일근로",
        "예비군 공가",
        "건강검진",
        "특별휴가",
        "경조사",
    ],
    "heading_aliases": {
        "본인 및 배우자의 조부모 / 외조부모 상": "경조사",
    },
    "time_segments": ["종일", "오전", "오후"],
    "statuses": ["신청", "취소"],
}


def parse(text, ts="1784422800.000001", posted_at=POSTED_AT):
    return parser.parse_message(text, posted_at, CHANNEL_ID, ts, PARSER_CONFIG)


def message(heading, schedule="7월 21일(화)", extra=""):
    required = []
    if heading.startswith("연차") and "연차사용:" not in extra:
        required.append("&gt;연차사용: 1.0")
    if heading.startswith("휴일근로") and not any(
        field in extra
        for field in ("휴일대체 일정:", "대체휴가 발생:", "보상휴가 발생:")
    ):
        required.append("&gt;휴일대체 일정: 7월 22일(수)")
    all_extra = "\n".join(required + ([extra] if extra else []))
    suffix = "\n" + all_extra if all_extra else ""
    return (
        "*{}*\n&gt;신청인: 김동근(Lucas)\n&gt;일정: {}"
        "\n&gt;사유: 테스트{}"
    ).format(heading, schedule, suffix)


# Every heading observed during the verified 180-day history window.  This is
# intentionally a table-driven contract: adding a new observed heading should
# add one row here before parser code changes.
OBSERVED_HEADINGS = (
    ("연차(오전) 신청 (취소)", "연차", "오전", "취소"),
    ("재택근무 신청", "재택근무", "종일", "신청"),
    ("연차(오후) 신청", "연차", "오후", "신청"),
    ("연차 신청", "연차", "종일", "신청"),
    ("연차(오전) 신청", "연차", "오전", "신청"),
    ("외근-간주(오전) 신청", "외근-간주", "오전", "신청"),
    ("재택근무(오전) 신청", "재택근무", "오전", "신청"),
    ("외근-간주 신청", "외근-간주", "종일", "신청"),
    ("재택근무(오후) 신청", "재택근무", "오후", "신청"),
    ("휴일근로 신청", "휴일근로", "종일", "신청"),
    ("휴일근로 신청 (취소)", "휴일근로", "종일", "취소"),
    ("연차 신청 (취소)", "연차", "종일", "취소"),
    ("외근-간주(오후) 신청", "외근-간주", "오후", "신청"),
    ("외근-간주(오후) 신청 (취소)", "외근-간주", "오후", "취소"),
    ("연차(오후) 신청 (취소)", "연차", "오후", "취소"),
    ("휴일근로(오후) 신청", "휴일근로", "오후", "신청"),
    ("외근-간주 신청 (취소)", "외근-간주", "종일", "취소"),
    ("외근 신청", "외근", "종일", "신청"),
    ("외근(오후) 신청", "외근", "오후", "신청"),
    ("재택근무(오전) 신청 (취소)", "재택근무", "오전", "취소"),
    ("외근(오전) 신청", "외근", "오전", "신청"),
    ("[공가] 예비군 공가 신청", "[공가] 예비군 공가", "종일", "신청"),
    ("외근 신청 (취소)", "외근", "종일", "취소"),
    ("휴일근로(오후) 신청 (취소)", "휴일근로", "오후", "취소"),
    ("건강검진(오전) 신청", "건강검진", "오전", "신청"),
    ("건강검진(오전) 신청 (취소)", "건강검진", "오전", "취소"),
    ("재택근무 신청 (취소)", "재택근무", "종일", "취소"),
    ("휴일근로(오전) 신청 (취소)", "휴일근로", "오전", "취소"),
    ("휴일근로(오전) 신청", "휴일근로", "오전", "신청"),
    ("특별휴가 신청", "특별휴가", "종일", "신청"),
    ("재택근무(오후) 신청 (취소)", "재택근무", "오후", "취소"),
)


class HeadingParsingTests(unittest.TestCase):
    def test_original_bereavement_name_ignores_legacy_alias(self):
        parsed = parse(
            "*본인 및 배우자의 조부모 / 외조부모 상 신청*\n"
            ">신청인: 홍길동(Hong)\n"
            ">일정: 8월 25일(화) - 27일(목)\n"
            ">사유: 조모상\n"
            ">사용 일수: 3.0"
        )
        self.assertEqual(parsed.attendance_type, "본인 및 배우자의 조부모 / 외조부모 상")
        self.assertEqual(parsed.leave_days, 3.0)
        self.assertEqual(parsed.start_date.isoformat(), "2026-08-25")
        self.assertEqual(parsed.end_date.isoformat(), "2026-08-27")

    def test_all_31_observed_headings_map_to_eight_canonical_types(self):
        self.assertEqual(len(OBSERVED_HEADINGS), 31)
        self.assertEqual(len({row[1] for row in OBSERVED_HEADINGS}), 8)

        for heading, attendance_type, time_segment, status in OBSERVED_HEADINGS:
            with self.subTest(heading=heading):
                parsed = parse(message(heading))
                self.assertEqual(parsed.attendance_type, attendance_type)
                self.assertEqual(parsed.time_segment, time_segment)
                self.assertEqual(parsed.status, status)

    def test_schedule_time_segment_is_used_when_heading_is_full_day(self):
        parsed = parse(message("재택근무 신청", "7월 21일(화) 오후"))
        self.assertEqual(parsed.time_segment, "오후")

    def test_explicit_heading_schedule_disagreement_is_rejected(self):
        with self.assertRaisesRegex(parser.ParseError, "segment"):
            parse(message("연차(오전) 신청", "7월 21일(화) 오후"))


class FieldAndDateParsingTests(unittest.TestCase):
    def test_html_blockquotes_and_applicant_are_normalized(self):
        parsed = parse(
            "*외근 신청*\n&gt; 신청인:   김동근  (  LUCAS  )"
            "\n&gt; 일정: 7월 21일(화)"
        )
        self.assertEqual(parsed.applicant_display, "김동근(LUCAS)")
        self.assertEqual(parsed.applicant_key, "김동근|lucas")
        self.assertEqual(parsed.source_message_id, "1784422800.000001")

    def test_single_day_and_omitted_end_month_range(self):
        parsed = parse(message("연차 신청", "7월 20일(월) - 23일(목)"))
        self.assertEqual(parsed.start_date.isoformat(), "2026-07-20")
        self.assertEqual(parsed.end_date.isoformat(), "2026-07-23")

    def test_explicit_cross_month_range(self):
        parsed = parse(
            message("[공가] 예비군 공가 신청", "3월 30일(월) - 4월 2일(목)")
        )
        self.assertEqual(parsed.start_date.isoformat(), "2026-03-30")
        self.assertEqual(parsed.end_date.isoformat(), "2026-04-02")

    def test_cross_year_range_infers_next_year_for_end(self):
        parsed = parse(
            message("연차 신청", "12월 31일(목) - 1월 2일(토)"),
            posted_at=datetime.fromisoformat("2026-12-20T10:00:00+09:00"),
        )
        self.assertEqual(parsed.start_date.isoformat(), "2026-12-31")
        self.assertEqual(parsed.end_date.isoformat(), "2027-01-02")

    def test_holiday_substitute_schedule_and_leave_amounts_are_parsed(self):
        parsed = parse(
            message(
                "휴일근로(오후) 신청",
                "6월 20일(토) 오후",
                "&gt;대체휴가 발생: 0.5\n&gt;보상휴가 발생: 0.75",
            )
        )
        self.assertIsNone(parsed.substitute_start_date)
        self.assertIsNone(parsed.substitute_end_date)
        self.assertEqual(parsed.alternative_leave_days, 0.5)
        self.assertEqual(parsed.compensatory_leave_days, 0.75)

    def test_holiday_substitute_schedule_is_a_valid_alternative_to_leave_pair(self):
        parsed = parse(
            message(
                "휴일근로 신청",
                "6월 20일(토)",
                "&gt;휴일대체 일정: 6월 25일(목) 오후",
            )
        )
        self.assertEqual(parsed.substitute_start_date.isoformat(), "2026-06-25")
        self.assertEqual(parsed.substitute_end_date.isoformat(), "2026-06-25")
        self.assertEqual(parsed.substitute_time_segment, "오후")
        self.assertIsNone(parsed.alternative_leave_days)
        self.assertIsNone(parsed.compensatory_leave_days)

    def test_annual_leave_usage_is_parsed_as_leave_days(self):
        parsed = parse(
            message("연차(오전) 신청", extra="&gt;연차사용: 0.5")
        )
        self.assertEqual(parsed.leave_days, 0.5)

    def test_absent_optional_holiday_fields_are_none_for_non_holiday_work(self):
        parsed = parse(message("외근 신청"))
        self.assertIsNone(parsed.substitute_start_date)
        self.assertIsNone(parsed.substitute_end_date)
        self.assertIsNone(parsed.leave_days)
        self.assertIsNone(parsed.alternative_leave_days)
        self.assertIsNone(parsed.compensatory_leave_days)

    def test_irrelevant_fields_and_optional_number_formats_are_ignored(self):
        parsed = parse(message("출산휴가(배우자) 신청", extra=(
            ">승인자: 팀장\n>승인자: 본부장\n>연차사용: 1일 (예정)\n"
            ">대체휴가 발생: 알 수 없음\n>장소: 외근 사무실"
        )))
        self.assertEqual(parsed.attendance_type, "출산휴가(배우자)")
        self.assertIsNone(parsed.leave_days)

    def test_duplicate_identity_fields_are_rejected(self):
        for extra in (">신청인: 김동근(Lucas)", ">일정: 7월 22일(수)",
                      ">휴일대체 일정: 7월 22일(수)\n>휴일대체 일정: 7월 23일(목)"):
            with self.subTest(extra=extra), self.assertRaisesRegex(parser.ParseError, "duplicate field"):
                parse(message("새 휴가 신청", extra=extra))

    def test_leave_usage_and_holiday_accrual_are_not_required(self):
        for heading in ("연차 신청", "연차 신청 (취소)", "휴일근로 신청"):
            parsed = parse("*{}*\n>신청인: 김동근(Lucas)\n>일정: 7월 21일(화)".format(heading))
            self.assertEqual(parsed.start_date.isoformat(), "2026-07-21")

    def test_arbitrary_names_preserve_inner_spacing_and_spouse_marker(self):
        for name in ("출산휴가(배우자)", "연챠", "새  휴가", "[공가] 예비군 공가", "대체휴가", "보상휴가"):
            with self.subTest(name=name):
                parsed = parse(message(name + "(오후) 신청 (취소)"))
                self.assertEqual(parsed.attendance_type, name)
                self.assertEqual(parsed.time_segment, "오후")
                self.assertEqual(parsed.action, "cancel")

    def test_unsupported_duration_suffix_is_rejected_but_descriptive_suffix_is_preserved(self):
        for suffix in ("1시간", "2시간", "시간", "30분", "1시간 30분", "09:00-11:00"):
            with self.subTest(suffix=suffix), self.assertRaisesRegex(parser.ParseError, "time"):
                parse(message("연차(" + suffix + ") 신청"))
        for name in ("출산휴가(배우자)", "연챠", "새휴가(임의설명)"):
            with self.subTest(name=name):
                self.assertEqual(parse(message(name + " 신청")).attendance_type, name)

    def test_default_parser_stays_strict_for_hourly_work_with_replacement(self):
        with self.assertRaisesRegex(parser.ParseError, "time"):
            parse(message("휴일근로(2시간) 신청", extra=">휴일대체 일정: 7월 25일"))

    def test_invalid_dates_and_explicit_unrecognized_time_are_rejected(self):
        for schedule in ("2월 30일", "7월 21일 저녁", "7월 21일 09:00-18:00"):
            with self.subTest(schedule=schedule), self.assertRaises(parser.ParseError):
                parse(message("새 휴가 신청", schedule))

    def test_unknown_heading_and_missing_required_fields_fail(self):
        bad_messages = (
            "*출장*\n&gt;신청인: 김동근(Lucas)\n&gt;일정: 7월 21일(화)",
            "*외근 신청*\n&gt;일정: 7월 21일(화)",
            "*외근 신청*\n&gt;신청인: 김동근(Lucas)",
        )
        for text in bad_messages:
            with self.subTest(text=text), self.assertRaises(parser.ParseError):
                parse(text)


if __name__ == "__main__":
    unittest.main()
