"""Explicit source clock pairs, Notion projection, and cancellation safety."""
import json
import tempfile
import unittest
from datetime import date, datetime, time
from pathlib import Path
from unittest.mock import patch

import scripts.sync as sync
from scripts.parse_message import ParseError, parse_message
from test_api_clients import FakeHTTP, FakeResponse, notion_config
from test_forward_sync import HistorySlack, StoredNotion
from test_sync import NOW, attendance, make_config, mapping, slack_message, state


def timed_message(ts, *, heading="휴일근로(시간) 신청", schedule="11월 28일",
                  start="11:00:00", end="16:00:00", rest_date="12월 4일",
                  rest_start="10:00:00", rest_end="15:00:00"):
    fields = (
        ("시작시간", start), ("종료시간", end), ("휴일대체 일정", rest_date),
        ("휴일대체 시작시간", rest_start), ("휴일대체 종료시간", rest_end),
    )
    extra = "\n".join(">{}: {}".format(name, value) for name, value in fields if value is not None)
    return slack_message(ts, heading=heading, schedule=schedule, extra=extra)


class TimedParserTests(unittest.TestCase):
    def parse(self, message, **kwargs):
        return parse_message(message["text"], NOW, "CTEST", message["ts"], {}, **kwargs)

    def test_four_explicit_clocks_are_parsed_without_changing_source_name(self):
        parsed = self.parse(timed_message("100.000001"), allow_work_duration=True)
        self.assertEqual(parsed.attendance_type, "휴일근로(시간)")
        self.assertEqual((parsed.start_time, parsed.end_time), (time(11), time(16)))
        self.assertEqual((parsed.substitute_start_time, parsed.substitute_end_time), (time(10), time(15)))

    def test_explicit_ordinary_leave_clocks_are_supported_without_all_day_guessing(self):
        parsed = self.parse(timed_message("100.000001", heading="연차(시간) 신청", start="10:00", end="11:30",
                                          rest_date=None, rest_start=None, rest_end=None))
        self.assertEqual((parsed.start_time, parsed.end_time), (time(10), time(11, 30)))

    def test_duplicate_clock_field_is_rejected(self):
        message = timed_message("100.000001")
        message["text"] += "\n>휴일대체 시작시간: 12:00:00"
        with self.assertRaisesRegex(ParseError, "duplicate"):
            self.parse(message, allow_work_duration=True)


class TimedSyncTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.checkpoint = Path(self.temp.name) / "checkpoint.json"
        self.checkpoint.write_text(json.dumps(state("99.000000")))
        self.sidecar = self.checkpoint.with_name("checkpoint.json.sync-state.json")
        self.config = make_config()
        self.source_history = {}
        self.notion = StoredNotion(mappings=[mapping()])

    def run_sync(self, messages=(), *, sources=(), dry_run=False):
        self.source_history.update((message["ts"], message) for message in messages)
        self.source_history.update((message["ts"], message) for message in sources)
        return sync.SyncEngine(self.config, self.checkpoint, HistorySlack(messages, self.source_history.values()), self.notion).run(now=NOW, dry_run=dry_run)

    def saved(self):
        return json.loads(self.sidecar.read_text())

    def test_same_day_clock_ranges_project_separate_datetime_ranges_and_labels(self):
        result = self.run_sync([
            timed_message("100.000001"),
            timed_message("100.000002", schedule="11월 29일", rest_start="15:00:00", rest_end="19:00:00"),
        ])
        self.assertEqual(result["counts"]["created"], 2)
        payloads = [call["kwargs"] for call in self.notion.create_calls]
        self.assertEqual([item["start_date"].isoformat() for item in payloads],
                         ["2026-12-04T10:00:00+09:00", "2026-12-04T15:00:00+09:00"])
        self.assertEqual([item["end_date"].isoformat() for item in payloads],
                         ["2026-12-04T15:00:00+09:00", "2026-12-04T19:00:00+09:00"])
        self.assertEqual([item["time_segment"] for item in payloads], ["10:00–15:00", "15:00–19:00"])
        self.assertEqual([item["title"] for item in payloads],
                         ["Olivia Kim 10:00–15:00 휴일근로(시간)", "Olivia Kim 15:00–19:00 휴일근로(시간)"])
        self.assertEqual([item["leave_kind"] for item in payloads], ["휴일근로(시간)"] * 2)
        identity = self.saved()["applications"]["CTEST:100.000001"]
        self.assertEqual(identity["start_time"], "11:00:00")
        self.assertEqual(identity["end_time"], "16:00:00")
        self.assertEqual(identity["substitute_start_time"], "10:00:00")
        self.assertEqual(identity["substitute_end_time"], "15:00:00")

    def test_replacement_clocks_can_stand_alone_but_hourly_rest_cannot_guess_all_day(self):
        result = self.run_sync([
            timed_message("100.000001", start=None, end=None),
            timed_message("100.000002", rest_start=None, rest_end=None),
            timed_message("100.000003", heading="휴일근로 신청", rest_start=None, rest_end=None),
        ])
        self.assertEqual(result["counts"]["deferred"], 1)
        first, second = [call["kwargs"] for call in self.notion.create_calls]
        self.assertEqual(first["time_segment"], "10:00–15:00")
        self.assertEqual(first["start_date"].isoformat(), "2026-12-04T10:00:00+09:00")
        self.assertEqual(second["start_date"], date(2026, 12, 4))
        self.assertEqual(second["time_segment"], "종일")

    def test_time_label_without_effective_clocks_defers(self):
        result = self.run_sync([
            timed_message("100.000001", start=None, end=None, rest_start=None, rest_end=None),
            timed_message("100.000002", heading="휴일근로(2시간) 신청", start=None, end=None,
                          rest_start=None, rest_end=None),
        ])
        self.assertEqual(result["counts"]["deferred"], 2)
        self.assertEqual(self.notion.create_calls, [])

    def test_invalid_or_incomplete_clock_pairs_defer(self):
        cases = (
            {"rest_end": None}, {"rest_start": "25:00:00"}, {"rest_start": "10:60"},
            {"rest_start": "10:00", "rest_end": "10:00"},
            {"rest_start": "23:00", "rest_end": "01:00"},
            {"start": None}, {"end": "bad"},
            {"rest_date": None},
        )
        result = self.run_sync([timed_message("100.%06d" % index, **values)
                                for index, values in enumerate(cases, 1)])
        self.assertEqual(result["counts"]["deferred"], len(cases))
        self.assertEqual(self.notion.create_calls, [])

    def test_multi_day_clock_range_defers_but_date_only_range_remains_supported(self):
        result = self.run_sync([
            timed_message("100.000001", rest_date="12월 4일 - 5일", rest_start="23:00", rest_end="01:00"),
            slack_message("100.000002", schedule="12월 4일 - 5일"),
        ])
        self.assertEqual(result["counts"]["deferred"], 1)
        self.assertEqual(result["counts"]["created"], 1)
        payload = self.notion.create_calls[0]["kwargs"]
        self.assertEqual(payload["start_date"], date(2026, 12, 4))
        self.assertEqual(payload["end_date"], date(2026, 12, 5))

    def test_utc_normalized_notion_dates_recover_create_then_cancel_exact_range(self):
        application = timed_message("100.000001")
        with patch.object(sync, "record_success", side_effect=OSError("checkpoint save failed")):
            with self.assertRaises(sync.SyncError):
                self.run_sync([application])
        row = self.notion.rows[0]
        row["start_date"] = "2026-12-04T01:00:00.000Z"
        row["end_date"] = "2026-12-04T06:00:00+00:00"
        result = self.run_sync([application])
        self.assertEqual(result["counts"]["already_processed"], 1)
        self.assertEqual(len(self.notion.create_calls), 1)
        self.run_sync([timed_message("100.000002", schedule="11월 29일", rest_start="15:00:00", rest_end="19:00:00")])
        result = self.run_sync([timed_message("100.000003", heading="휴일근로(시간) 신청 (취소)")])
        self.assertEqual(result["counts"]["canceled"], 1)
        self.assertEqual(self.notion.trash_calls, ["created-1"])
        self.assertFalse(self.notion.rows[1]["in_trash"])

    def test_response_loss_retry_uses_original_timed_target(self):
        self.run_sync([timed_message("100.000001")])
        cancel = timed_message("100.000002", heading="휴일근로(시간) 신청 (취소)")
        original = self.notion.trash_attendance
        def lost_response(page_id):
            original(page_id)
            raise sync.NotionApiError("response lost")
        with patch.object(self.notion, "trash_attendance", side_effect=lost_response):
            with self.assertRaises(sync.SyncError):
                self.run_sync([cancel])
        self.notion.rows.append(attendance(page_id="new-application", leave_kind="휴일근로(시간)",
                                          time_segment="15:00–19:00", start_date="2026-12-04T15:00:00+09:00",
                                          end_date="2026-12-04T19:00:00+09:00"))
        self.run_sync([cancel])
        self.assertEqual(self.notion.trash_calls, ["created-1", "created-1"])
        self.assertFalse(self.notion.rows[-1]["in_trash"])

    def test_cancel_without_clock_range_never_deletes_timed_application(self):
        self.run_sync([timed_message("100.000001")])
        result = self.run_sync([timed_message("100.000002", heading="휴일근로(시간) 신청 (취소)",
                                             start=None, end=None, rest_start=None, rest_end=None)])
        self.assertEqual(result["counts"]["deferred"], 1)
        self.assertEqual(self.notion.trash_calls, [])

    def test_legacy_date_only_projection_needs_source_backed_repair_before_timed_cancel(self):
        self.notion.rows = [attendance(page_id="legacy", leave_kind="대휴", start_date="2026-12-04",
                                      end_date="2026-12-04", source_message_url="https://test-workspace.slack.com/archives/CTEST/p90000001")]
        result = self.run_sync([timed_message("100.000001", heading="휴일근로(시간) 신청 (취소)")],
                              sources=[timed_message("90.000001")])
        self.assertEqual(result["counts"]["deferred"], 1)
        self.assertEqual(self.notion.trash_calls, [])

    def test_clockless_cached_identity_does_not_prove_original_had_no_clocks(self):
        self.run_sync([slack_message("100.000001", schedule="12월 4일")])
        legacy = self.saved()["applications"]["CTEST:100.000001"]
        original_with_clocks = timed_message(
            "100.000001", heading="연차 신청", schedule="12월 4일", start="10:00", end="15:00",
            rest_date=None, rest_start=None, rest_end=None,
        )
        result = self.run_sync([slack_message("100.000002", heading="연차 신청 (취소)", schedule="12월 4일")],
                              sources=[original_with_clocks])
        self.assertEqual(result["counts"]["deferred"], 1)
        self.assertEqual(self.notion.trash_calls, [])
        self.assertEqual(self.saved()["applications"]["CTEST:100.000001"], legacy)

    def test_legacy_v1_identity_is_kept_while_new_clock_identity_is_added(self):
        self.run_sync([slack_message("100.000001")])
        legacy = self.saved()["applications"]["CTEST:100.000001"]
        self.run_sync([timed_message("100.000002")])
        saved = self.saved()
        self.assertEqual(saved["schema_version"], 1)
        self.assertEqual(saved["applications"]["CTEST:100.000001"], legacy)
        self.assertEqual(saved["applications"]["CTEST:100.000002"]["substitute_start_time"], "10:00:00")
        self.run_sync()

    def test_invalid_clock_identity_fails_closed(self):
        self.run_sync([timed_message("100.000001")])
        saved = self.saved()
        identity = saved["applications"]["CTEST:100.000001"]
        identity["substitute_start_time"] = "25:00:00"
        identity["substitute_end_time"] = "15:00:00"
        self.sidecar.write_text(json.dumps(saved))
        with self.assertRaises(sync.SyncError):
            self.run_sync()


class TimedNotionPayloadTests(unittest.TestCase):
    def test_existing_date_and_select_properties_accept_datetime_range_and_clock_label(self):
        http = FakeHTTP([FakeResponse(200, {"id": "timed-page"})])
        notion = sync.NotionClient(notion_config(), "notion-token", http=http)
        notion.create_attendance(
            title="Hong GilDong 10:00–15:00 휴일근로(시간)", time_segment="10:00–15:00", leave_kind="휴일근로(시간)",
            start_date=datetime.fromisoformat("2026-12-04T10:00:00+09:00"),
            end_date=datetime.fromisoformat("2026-12-04T15:00:00+09:00"),
            person_id="person-1", source_message_url="https://test-workspace.slack.com/archives/CTEST/p100000001",
        )
        properties = http.requests[0]["json"]["properties"]
        self.assertEqual(properties["일정"], {"date": {"start": "2026-12-04T10:00:00+09:00", "end": "2026-12-04T15:00:00+09:00"}})
        self.assertEqual(properties["시간대"], {"select": {"name": "10:00–15:00"}})
        self.assertEqual(len(properties), 6)
