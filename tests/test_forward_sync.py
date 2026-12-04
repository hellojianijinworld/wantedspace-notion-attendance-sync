"""Forward-only source identity, deferral, and crash recovery contracts."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import scripts.sync as sync
from test_sync import FakeNotion, FakeSlack, NOW, attendance, make_config, mapping, slack_message, state


class HistorySlack(FakeSlack):
    def __init__(self, messages=(), sources=()):
        super().__init__(messages)
        self.exact_messages = {message["ts"]: message for message in sources}
        self.exact_messages.update({message["ts"]: message for message in messages})

    def fetch_messages_since(self, oldest_ts):
        from decimal import Decimal
        return [message for message in self.messages if Decimal(message["ts"]) > Decimal(oldest_ts)]


class StoredNotion(FakeNotion):
    def load_attendance(self):
        self.attendance_reads += 1
        return [dict(row) for row in self.rows if not row["in_trash"]]

    def create_attendance(self, **kwargs):
        response = super().create_attendance(**kwargs)
        self.rows.append(attendance(
            page_id=response["id"], title=kwargs["title"], person_id=kwargs["person_id"],
            leave_kind=kwargs["leave_kind"], time_segment=kwargs["time_segment"],
            start_date=kwargs["start_date"].isoformat(), end_date=kwargs["end_date"].isoformat(),
            source_message_url=kwargs["source_message_url"],
        ))
        return response

    def trash_attendance(self, page_id):
        response = super().trash_attendance(page_id)
        for row in self.rows:
            if row["page_id"] == page_id:
                row["in_trash"] = True
        return response


class ForwardSyncTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.checkpoint = Path(self.temp.name) / "checkpoint.json"
        self.checkpoint.write_text(json.dumps(state("99.000000")), encoding="utf-8")
        self.sidecar = self.checkpoint.with_name("checkpoint.json.sync-state.json")
        self.config = make_config()
        self.source_history = {}
        self.notion = StoredNotion(mappings=[mapping()])

    def run_sync(self, messages=(), *, sources=(), dry_run=False, notion=None):
        self.source_history.update((message["ts"], message) for message in messages)
        self.source_history.update((message["ts"], message) for message in sources)
        slack = HistorySlack(messages, self.source_history.values())
        result = sync.SyncEngine(self.config, self.checkpoint, slack, notion or self.notion).run(now=NOW, dry_run=dry_run)
        return result, slack

    def saved(self):
        return json.loads(self.sidecar.read_text(encoding="utf-8"))

    def test_policy_uses_source_name_only_and_ignores_old_allowlist_and_aliases(self):
        self.config["sync"]["included_leave_types"] = ["연차"]
        self.config["sync"]["leave_kind_by_attendance_type"] = {"출산휴가(배우자)": "휴무"}
        self.config["parser"]["heading_aliases"] = {"출산휴가(배우자)": "연차"}
        names = ["출산휴가(배우자)", "연챠", "[공가]  새 공가", "대체휴가", "보상휴가"]
        self.run_sync([slack_message("100.%06d" % n, heading=name + " 신청", extra=">사유: 외근 때문에")
                       for n, name in enumerate(names, 1)])
        self.assertEqual([call["kwargs"]["leave_kind"] for call in self.notion.create_calls], names)
        self.assertEqual([call["kwargs"]["title"] for call in self.notion.create_calls],
                         ["Olivia Kim 종일 " + name for name in names])
        self.assertNotIn("외근 때문에", self.sidecar.read_text())
        self.assertNotIn("테스트", self.sidecar.read_text())

    def test_whitespace_exclusions_and_labor_replacement_priority(self):
        names = ["재 택 근무", "외 근-간주", "휴일 근무", "연장근로", "연장 근무"]
        messages = [slack_message("100.%06d" % n, heading=name + " 신청") for n, name in enumerate(names, 1)]
        messages += [slack_message("101.000001", heading="연장 근무 신청", extra=">휴일대체 일정: 7월 25일 오후")]
        result, _ = self.run_sync(messages)
        self.assertEqual(len(self.notion.create_calls), 1)
        payload = self.notion.create_calls[0]["kwargs"]
        self.assertEqual(payload["leave_kind"], "연장 근무")
        self.assertEqual(payload["start_date"].isoformat(), "2026-07-25")
        self.assertEqual(payload["time_segment"], "오후")
        self.assertEqual(result["counts"]["created"], 1)

    def test_exclusions_are_configurable(self):
        self.config["sync"]["excluded_attendance_name_phrases"] = ["교육"]
        self.run_sync([slack_message("100.000001", heading="교육 휴가 신청"),
                       slack_message("100.000002", heading="외근 신청")])
        self.assertEqual([call["kwargs"]["leave_kind"] for call in self.notion.create_calls], ["외근"])

    def test_excluded_hourly_work_does_not_defer_or_block_later_cancel(self):
        result, _ = self.run_sync([
            slack_message("100.000001"),
            slack_message("100.000002", heading="휴일근로(2시간) 신청",
                          schedule="7월 20일 09:00-11:00"),
            slack_message("100.000003", heading="휴일근로(3시간) 신청",
                          schedule="7월 20일 11:00-13:00"),
            slack_message("100.000004", heading="연차 신청 (취소)"),
        ])
        self.assertEqual(result["counts"]["skipped_no_rest_date"], 2)
        self.assertEqual(result["counts"]["deferred"], 0)
        self.assertEqual(result["counts"]["canceled"], 1)
        self.assertEqual(self.notion.trash_calls, ["created-1"])
        self.assertEqual(self.saved()["deferred"], {})
        self.assertEqual(json.loads(self.checkpoint.read_text())["last_processed_message_id"], "100.000004")

    def test_hourly_labor_with_any_explicit_replacement_field_is_not_early_skipped(self):
        result, _ = self.run_sync([
            slack_message("100.000001", heading="휴일근로(2시간) 신청",
                          extra=">휴일대체 일정: 7월 25일 오후"),
            slack_message("100.000002", heading="휴일근로(3시간) 신청",
                          extra=">휴일대체 일정:"),
        ])
        self.assertEqual(result["counts"]["deferred"], 2)
        self.assertEqual(result["counts"]["skipped_no_rest_date"], 0)
        self.assertEqual(self.notion.create_calls, [])

    def test_hourly_work_uses_replacement_clock_ranges_and_cancels_exact_source(self):
        result, _ = self.run_sync([
            slack_message("100.000001", heading="휴일근로(2시간) 신청",
                          schedule="7월 20일", extra=">휴일대체 일정: 7월 25일\n>휴일대체 시작시간: 10:00\n>휴일대체 종료시간: 15:00"),
            slack_message("100.000002", heading="휴일근로(3시간) 신청",
                          schedule="7월 20일", extra=">휴일대체 일정: 7월 25일 오후\n>휴일대체 시작시간: 15:00\n>휴일대체 종료시간: 19:00"),
            slack_message("100.000003", heading="휴일근로(2시간) 신청 (취소)",
                          schedule="7월 20일", extra=">휴일대체 일정: 7월 25일\n>휴일대체 시작시간: 10:00\n>휴일대체 종료시간: 15:00"),
        ])
        self.assertEqual(result["counts"]["created"], 2)
        self.assertEqual(result["counts"]["canceled"], 1)
        self.assertEqual(result["counts"]["deferred"], 0)
        payloads = [call["kwargs"] for call in self.notion.create_calls]
        self.assertEqual([item["leave_kind"] for item in payloads], ["휴일근로(2시간)", "휴일근로(3시간)"])
        self.assertEqual([item["time_segment"] for item in payloads], ["10:00–15:00", "15:00–19:00"])
        self.assertEqual([item["start_date"].isoformat() for item in payloads], ["2026-07-25T10:00:00+09:00", "2026-07-25T15:00:00+09:00"])
        self.assertEqual([item["title"] for item in payloads],
                         ["Olivia Kim 10:00–15:00 휴일근로(2시간)", "Olivia Kim 15:00–19:00 휴일근로(3시간)"])
        self.assertEqual(self.notion.trash_calls, ["created-1"])
        self.assertFalse(self.notion.rows[1]["in_trash"])
        identity = self.saved()["applications"]["CTEST:100.000001"]
        self.assertEqual(identity["attendance_name"], "휴일근로(2시간)")
        self.assertEqual(identity["start_date"], "2026-07-20")
        self.assertEqual(identity["substitute_start_date"], "2026-07-25")
        self.assertEqual(self.saved()["cancellations"]["CTEST:100.000003"],
                         {"page_id": "created-1", "completed": True})

    def test_legacy_hourly_work_replacement_source_is_recovered_for_cancel(self):
        original = slack_message("90.000001", heading="휴일근로(2시간) 신청",
                                 schedule="7월 20일", extra=">휴일대체 일정: 7월 25일 오후\n>휴일대체 시작시간: 15:00\n>휴일대체 종료시간: 19:00")
        self.notion.rows = [attendance(
            page_id="legacy-work", leave_kind="대휴", time_segment="15:00–19:00",
            start_date="2026-07-25T15:00:00+09:00", end_date="2026-07-25T19:00:00+09:00",
            source_message_url="https://test-workspace.slack.com/archives/CTEST/p90000001",
        )]
        result, _ = self.run_sync([
            slack_message("100.000001", heading="휴일근로(2시간) 신청 (취소)",
                          schedule="7월 20일", extra=">휴일대체 일정: 7월 25일 오후\n>휴일대체 시작시간: 15:00\n>휴일대체 종료시간: 19:00"),
        ], sources=[original])
        self.assertEqual(result["counts"]["canceled"], 1)
        self.assertEqual(self.notion.trash_calls, ["legacy-work"])
        self.assertEqual(self.saved()["applications"]["CTEST:90.000001"]["attendance_name"], "휴일근로(2시간)")

    def test_replacement_time_validation_and_hourly_leave_remain_strict(self):
        result, _ = self.run_sync([
            slack_message("100.000001", heading="휴일근로(2시간) 신청",
                          extra=">휴일대체 일정:"),
            slack_message("100.000002", heading="휴일근로(2시간) 신청",
                          extra=">휴일대체 일정: 2월 30일"),
            slack_message("100.000003", heading="휴일근로(2시간) 신청",
                          extra=">휴일대체 일정: 7월 25일 09:00-11:00"),
            slack_message("100.000004", heading="연차(2시간) 신청",
                          extra=">휴일대체 일정: 7월 25일"),
        ])
        self.assertEqual(result["counts"]["deferred"], 4)
        self.assertEqual(result["counts"]["skipped_no_rest_date"], 0)
        self.assertEqual(self.notion.create_calls, [])
        self.assertEqual(self.notion.trash_calls, [])

    def test_hourly_nonleave_classification_honors_custom_exclusions(self):
        self.config["sync"]["excluded_attendance_name_phrases"] = ["교육"]
        result, _ = self.run_sync([
            slack_message("100.000001", heading="교 육(2시간) 신청",
                          schedule="7월 20일 09:00-11:00"),
        ])
        self.assertEqual(result["counts"]["skipped_non_leave"], 1)
        self.assertEqual(result["counts"]["deferred"], 0)
        self.assertEqual(self.notion.attendance_reads, 0)
        self.assertEqual(self.notion.create_calls, [])

    def test_empty_exclusions_and_hourly_leave_still_defer(self):
        self.config["sync"]["excluded_attendance_name_phrases"] = []
        result, _ = self.run_sync([
            slack_message("100.000001", heading="휴일근로(2시간) 신청"),
            slack_message("100.000002", heading="휴일근로(3시간) 신청"),
            slack_message("100.000003", heading="연차(3시간) 신청",
                          extra=">사유: 휴일근로 때문에"),
        ])
        self.assertEqual(result["counts"]["deferred"], 3)
        self.assertEqual(self.notion.create_calls, [])

    def test_bad_message_is_deferred_and_next_valid_message_checkpoints(self):
        cases = [slack_message("100.000001", heading="출산,휴가 신청"),
                 slack_message("100.000002", heading="연차(오전) 신청", schedule="7월 20일 오후"),
                 slack_message("100.000003", schedule="2월 30일"),
                 slack_message("100.000004", extra=">일정: 7월 21일"),
                 {"ts": "100.000005", "user": "UWANTED", "text": "PRIVATE REASON ONLY"}]
        result, _ = self.run_sync(cases + [slack_message("101.000001")])
        self.assertEqual(result["counts"]["deferred"], 5)
        self.assertEqual(result["counts"]["created"], 1)
        self.assertEqual(set(self.saved()["deferred"]), {"CTEST:" + message["ts"] for message in cases})
        self.assertEqual(json.loads(self.checkpoint.read_text())["last_processed_message_id"], "101.000001")
        self.assertNotIn("PRIVATE REASON", self.sidecar.read_text())

    def test_deferred_exact_replay_does_not_regress_checkpoint(self):
        self.run_sync([slack_message("100.000001", schedule="bad"), slack_message("101.000001")])
        checkpoint = self.checkpoint.read_bytes()
        result, slack = self.run_sync(sources=[slack_message("100.000001", heading="새 휴가 신청")])
        self.assertEqual(result["counts"]["created"], 1)
        self.assertEqual(slack.exact_calls, ["100.000001"])
        self.assertEqual(self.checkpoint.read_bytes(), checkpoint)
        self.assertEqual(self.saved()["deferred"], {})

    def test_deferred_application_keeps_later_cancel_pending_until_both_replay(self):
        application = slack_message("100.000001", heading="새 휴가 신청", schedule="invalid")
        cancel = slack_message("100.000002", heading="새 휴가 신청 (취소)")
        result, _ = self.run_sync([application, cancel])
        self.assertEqual(result["counts"]["deferred"], 2)
        self.assertEqual(set(self.saved()["deferred"]), {"CTEST:100.000001", "CTEST:100.000002"})
        self.assertEqual(json.loads(self.checkpoint.read_text())["last_processed_message_id"], "100.000002")

        corrected = slack_message("100.000001", heading="새 휴가 신청")
        result, _ = self.run_sync(sources=[corrected, cancel])
        self.assertEqual(result["counts"]["created"], 1)
        self.assertEqual(result["counts"]["canceled"], 1)
        self.assertEqual(self.notion.load_attendance(), [])
        self.assertEqual(self.saved()["deferred"], {})
        self.assertEqual(json.loads(self.checkpoint.read_text())["last_processed_message_id"], "100.000002")

    def test_earlier_unknown_application_blocks_cancellation_of_known_unique_candidate(self):
        unknown_application = slack_message("100.000001", heading="새 휴가 신청", schedule="invalid")
        known_application = slack_message("100.000002", heading="새 휴가 신청")
        cancel = slack_message("100.000003", heading="새 휴가 신청 (취소)")
        result, _ = self.run_sync([unknown_application, known_application, cancel])
        self.assertEqual(result["counts"]["created"], 1)
        self.assertEqual(result["counts"]["deferred"], 2)
        self.assertEqual(self.notion.trash_calls, [])
        self.assertEqual(self.saved()["cancellations"], {})
        self.assertEqual(set(self.saved()["deferred"]), {"CTEST:100.000001", "CTEST:100.000003"})

        corrected = slack_message("100.000001", heading="새 휴가 신청")
        result, _ = self.run_sync(sources=[corrected, cancel])
        self.assertEqual(result["counts"]["created"], 1)
        self.assertEqual(result["counts"]["deferred"], 1)
        self.assertEqual(self.notion.trash_calls, [])
        self.assertEqual(len(self.notion.load_attendance()), 2)
        self.assertEqual(set(self.saved()["deferred"]), {"CTEST:100.000003"})

    def test_unsupported_hour_heading_is_deferred_and_next_message_processes(self):
        result, _ = self.run_sync([slack_message("100.000001", heading="연차(1시간) 신청"),
                                   slack_message("100.000002", heading="출산휴가(배우자) 신청")])
        self.assertEqual(result["counts"]["deferred"], 1)
        self.assertEqual([call["kwargs"]["leave_kind"] for call in self.notion.create_calls], ["출산휴가(배우자)"])

    def test_new_policy_does_not_reprocess_checkpointed_history(self):
        self.checkpoint.write_text(json.dumps(state("100.000001")))
        slack = FakeSlack([slack_message("100.000001"), slack_message("100.000002", heading="새 휴가 신청")])
        sync.SyncEngine(self.config, self.checkpoint, slack, self.notion).run(now=NOW)
        self.assertEqual([call["kwargs"]["leave_kind"] for call in self.notion.create_calls], ["새 휴가"])

    def test_two_types_same_schedule_cancel_only_exact_source_identity(self):
        self.run_sync([slack_message("100.000001", heading="연차 신청"),
                       slack_message("100.000002", heading="출산휴가(배우자) 신청"),
                       slack_message("100.000003", heading="연차 신청 (취소)")])
        self.assertEqual(self.notion.trash_calls, ["created-1"])
        self.assertEqual(len(self.saved()["applications"]), 2)

    def test_same_type_multiple_applications_defer_without_newest_fallback(self):
        result, _ = self.run_sync([slack_message("100.000001"), slack_message("100.000002"),
                                   slack_message("100.000003", heading="연차 신청 (취소)")])
        self.assertEqual(self.notion.trash_calls, [])
        self.assertEqual(result["counts"]["deferred"], 1)

    def test_cancel_retry_after_checkpoint_failure_preserves_new_application(self):
        self.run_sync([slack_message("100.000001")])
        cancel = slack_message("100.000002", heading="연차 신청 (취소)")
        with patch.object(sync, "record_success", side_effect=OSError("disk full")):
            with self.assertRaises(sync.SyncError):
                self.run_sync([cancel])
        self.assertEqual(self.saved()["cancellations"]["CTEST:100.000002"]["page_id"], "created-1")
        self.notion.rows.append(attendance(page_id="new-application", leave_kind="연차",
                                          source_message_url="https://test-workspace.slack.com/archives/CTEST/p100000003"))
        self.run_sync([cancel])
        self.assertEqual(self.notion.trash_calls, ["created-1"])
        self.assertFalse(self.notion.rows[-1]["in_trash"])
        self.assertTrue(self.saved()["cancellations"]["CTEST:100.000002"]["completed"])

    def test_cancel_response_loss_retries_only_persisted_target(self):
        self.run_sync([slack_message("100.000001")])
        cancel = slack_message("100.000002", heading="연차 신청 (취소)")
        original_trash = self.notion.trash_attendance
        def response_lost(page_id):
            original_trash(page_id)
            raise sync.NotionApiError("response lost")
        with patch.object(self.notion, "trash_attendance", side_effect=response_lost):
            with self.assertRaises(sync.SyncError):
                self.run_sync([cancel])
        self.assertFalse(self.saved()["cancellations"]["CTEST:100.000002"]["completed"])
        self.notion.rows.append(attendance(page_id="new", leave_kind="연차"))
        self.run_sync([cancel])
        self.assertEqual(self.notion.trash_calls, ["created-1", "created-1"])
        self.assertFalse(self.notion.rows[-1]["in_trash"])

    def test_create_response_loss_recovers_source_identity_before_future_cancel(self):
        application = slack_message("100.000001", heading="새 휴가 신청")
        original_create = self.notion.create_attendance
        def response_lost(**kwargs):
            original_create(**kwargs)
            raise sync.NotionApiError("response lost")
        with patch.object(self.notion, "create_attendance", side_effect=response_lost):
            with self.assertRaises(sync.SyncError):
                self.run_sync([application])
        result, _ = self.run_sync([application])
        self.assertEqual(result["counts"]["already_processed"], 1)
        self.assertEqual(self.saved()["applications"]["CTEST:100.000001"]["attendance_name"], "새 휴가")
        self.run_sync([slack_message("100.000002", heading="새 휴가 신청 (취소)")])
        self.assertEqual(self.notion.trash_calls, ["created-1"])
        self.assertEqual(len(self.notion.create_calls), 1)

    def test_legacy_source_link_recovers_original_name_despite_generic_kind(self):
        self.notion.rows = [attendance(page_id="annual", source_message_url="https://test-workspace.slack.com/archives/CTEST/p90000001"),
                            attendance(page_id="spouse", source_message_url="https://test-workspace.slack.com/archives/CTEST/p90000002")]
        sources = [slack_message("90.000001"), slack_message("90.000002", heading="출산휴가(배우자) 신청")]
        result, slack = self.run_sync([slack_message("100.000001", heading="출산휴가(배우자) 신청 (취소)")], sources=sources)
        self.assertEqual(result["counts"]["canceled"], 1)
        self.assertEqual(self.notion.trash_calls, ["spouse"])
        self.assertEqual(set(slack.exact_calls), {"90.000001", "90.000002"})
        self.assertEqual(len(self.saved()["applications"]), 2)

    def test_legacy_unavailable_or_duplicate_exact_evidence_defers(self):
        for sources in ([], [slack_message("90.000001"), slack_message("90.000002")]):
            with self.subTest(source_count=len(sources)):
                self.notion.rows = [attendance(page_id="one", source_message_url="https://test-workspace.slack.com/archives/CTEST/p90000001"),
                                    attendance(page_id="two", source_message_url="https://test-workspace.slack.com/archives/CTEST/p90000002")]
                result, _ = self.run_sync([slack_message("100.000001", heading="연차 신청 (취소)")], sources=sources)
                self.assertEqual(result["counts"]["deferred"], 1)
                self.assertEqual(self.notion.trash_calls, [])
                self.checkpoint.write_text(json.dumps(state("99.000000")))
                self.sidecar.unlink()

    def test_dry_run_keeps_checkpoint_and_sidecar_bytes(self):
        self.run_sync([slack_message("100.000001")])
        original = (self.checkpoint.read_bytes(), self.sidecar.read_bytes())
        self.run_sync([slack_message("100.000002", heading="연차 신청 (취소)"),
                       slack_message("100.000003", schedule="bad")], dry_run=True)
        self.assertEqual((self.checkpoint.read_bytes(), self.sidecar.read_bytes()), original)
        self.assertEqual(self.notion.trash_calls, [])
        self.assertEqual(len(self.notion.create_calls), 1)

    def test_corrupt_sidecar_fails_closed_before_api_or_write(self):
        for raw in ('{', '{}', '{"schema_version":1,"applications":[],"cancellations":{},"deferred":{}}'):
            with self.subTest(raw=raw):
                self.sidecar.write_text(raw)
                with self.assertRaises(sync.SyncError):
                    self.run_sync([slack_message("100.000001")])
                self.assertEqual(self.notion.create_calls, [])
                self.assertEqual(self.notion.trash_calls, [])
