import json
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path
from unittest.mock import patch

import scripts.sync as sync


NOW = datetime.fromisoformat("2026-07-19T12:00:00+09:00")


def make_config():
    return {
        "slack": {
            "api": {"base_url": "https://slack.com/api", "history_page_size": 15},
            "workspace_url": "https://test-workspace.slack.com",
            "channel_id": "CTEST",
            "bot_user_id": "UWANTED",
        },
        "notion": {
            "mapping": {
                "data_source_id": "mapping-ds",
                "properties": {
                    "applicant": "WantedSpace 신청인",
                    "person": "동료",
                    "active": "활성",
                },
            },
            "destination": {
                "data_source_id": "destination-ds",
                "properties": {
                    "title": "이름",
                    "date": "일정",
                    "person": "구성원",
                    "time_segment": "시간대",
                    "leave_kind": "휴무 종류",
                    "source_message_url": "Slack 메시지 링크",
                },
            },
        },
        "parser": {
            "attendance_types": [
                "연차",
                "재택근무",
                "외근",
                "외근-간주",
                "휴일근로",
                "예비군 공가",
                "건강검진",
                "특별휴가",
            ],
            "time_segments": ["종일", "오전", "오후"],
            "statuses": ["신청", "취소"],
        },
        "sync": {
            "first_run_days": 180,
            "timezone": "Asia/Seoul",
            "titles": {
                "leave": "휴무",
                "substitute_leave": "대휴",
            },
        },
    }


def state(last_id=None):
    return {
        "schema_version": 2,
        "last_processed_message_id": last_id,
        "last_success_at": None,
        "last_outcome": None,
    }


def slack_message(
    ts,
    heading="연차 신청",
    applicant="김옥빈(Olivia)",
    schedule="7월 20일(월)",
    extra="",
):
    required = []
    if heading.startswith("연차") and "연차사용:" not in extra:
        required.append("&gt;연차사용: 1.0")
    if heading.startswith("휴일근로") and not any(
        field in extra
        for field in ("휴일대체 일정:", "대체휴가 발생:", "보상휴가 발생:")
    ):
        required.extend(
            ["&gt;대체휴가 발생: 0.5", "&gt;보상휴가 발생: 0.75"]
        )
    fields = "\n".join(required + ([extra] if extra else []))
    suffix = "\n" + fields if fields else ""
    return {
        "ts": ts,
        "user": "UWANTED",
        "text": "*{}*\n&gt;신청인: {}\n&gt;일정: {}\n&gt;사유: 테스트{}".format(
            heading, applicant, schedule, suffix
        ),
    }


def slack_block_message(
    ts,
    heading="연차 신청",
    applicant="김옥빈(Olivia)",
    schedule="7월 20일(월)",
    extra="&gt;연차사용: 1.0",
):
    details = "&gt;신청인: {}\n&gt;일정: {}\n&gt;사유: 테스트".format(
        applicant, schedule
    )
    if extra:
        details += "\n" + extra
    return {
        "ts": ts,
        "user": "UWANTED",
        "text": "*[결재] {}*".format(heading),
        "blocks": [
            {
                "type": "section",
                "text": {"type": "mrkdwn", "text": "*{}*".format(heading)},
            },
            {
                "type": "section",
                "text": {"type": "mrkdwn", "text": details},
            },
        ],
    }


def mapping(
    applicant="김옥빈(Olivia)",
    person_id="person-1",
    person_name="Olivia Kim",
):
    return {
        "applicant": applicant,
        "person_id": person_id,
        "person_name": person_name,
    }


def attendance(**overrides):
    row = {
        "page_id": "page-1",
        "title": "Olivia Kim 종일 휴무",
        "time_segment": "종일",
        "leave_kind": "휴무",
        "person_id": "person-1",
        "start_date": "2026-07-20",
        "end_date": "2026-07-20",
        "source_message_url": (
            "https://test-workspace.slack.com/archives/CTEST/p90000001"
        ),
        "in_trash": False,
    }
    row.update(overrides)
    return row


class FakeSlack:
    def __init__(self, messages, events=None):
        self.messages = list(messages)
        self.oldest_calls = []
        self.events = events
        self.exact_messages = {}
        self.exact_calls = []

    def fetch_message(self, ts):
        self.exact_calls.append(ts)
        return self.exact_messages.get(ts)

    def fetch_messages_since(self, oldest_ts):
        self.oldest_calls.append(oldest_ts)
        if self.events is not None:
            self.events.append("fetch")
        return list(self.messages)


class FakeNotion:
    def __init__(self, mappings=None, rows=None, events=None):
        self.mappings = list(mappings or [])
        self.rows = list(rows or [])
        self.events = events
        self.mapping_reads = 0
        self.attendance_reads = 0
        self.create_calls = []
        self.trash_calls = []
        self.update_projection_calls = []

    def load_mappings(self):
        self.mapping_reads += 1
        if self.events is not None:
            self.events.append("mappings")
        return list(self.mappings)

    def load_attendance(self):
        self.attendance_reads += 1
        if self.events is not None:
            self.events.append("attendance")
        return list(self.rows)

    def create_attendance(self, *args, **kwargs):
        self.create_calls.append({"args": args, "kwargs": kwargs})
        return {"id": "created-{}".format(len(self.create_calls))}

    def trash_attendance(self, page_id):
        self.trash_calls.append(page_id)
        return {"id": page_id, "in_trash": True}

    def update_attendance_projection(self, page_id, title, leave_kind):
        self.update_projection_calls.append(
            {"page_id": page_id, "title": title, "leave_kind": leave_kind}
        )
        return {"id": page_id}


class BoundaryTests(unittest.TestCase):
    def test_first_run_starts_exactly_180_days_before_now(self):
        oldest = sync.compute_oldest_ts(state(), NOW, first_run_days=180)
        self.assertEqual(oldest, "{:.6f}".format(NOW.timestamp() - 180 * 86400))

    def test_subsequent_run_uses_exact_checkpoint_message_id(self):
        self.assertEqual(
            sync.compute_oldest_ts(
                state("1784422800.123456"), NOW, first_run_days=180
            ),
            "1784422800.123456",
        )


class RunLockTests(unittest.TestCase):
    def test_second_lock_fails_then_release_allows_reacquisition(self):
        self.assertTrue(hasattr(sync, "RunLock"), "RunLock is required")
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "checkpoint.json"
            path.write_text(json.dumps(state()), encoding="utf-8")
            with sync.RunLock(path):
                with self.assertRaisesRegex(sync.SyncError, "lock|already running"):
                    with sync.RunLock(path):
                        self.fail("second lock acquired")
            with sync.RunLock(path):
                pass

    def test_sync_engine_holds_lock_around_entire_run(self):
        events = []

        class RecordingLock:
            def __init__(self, path):
                events.append("lock_init")

            def __enter__(self):
                events.append("lock_enter")

            def __exit__(self, exc_type, exc, traceback):
                events.append("lock_exit")

        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "checkpoint.json"
            path.write_text(json.dumps(state()), encoding="utf-8")
            engine = sync.SyncEngine(
                make_config(),
                path,
                FakeSlack([], events=events),
                FakeNotion(events=events),
            )
            with patch.object(sync, "RunLock", RecordingLock, create=True):
                engine.run(now=NOW)

        self.assertEqual(
            events,
            ["lock_init", "lock_enter", "fetch", "lock_exit"],
        )


class MinimalRoutingTests(unittest.TestCase):
    def run_engine(self, root, messages, notion, *, dry_run=False):
        path = Path(root) / "checkpoint.json"
        path.write_text(json.dumps(state()), encoding="utf-8")
        slack = FakeSlack(messages)
        slack.exact_messages = {
            "90.000001": slack_message("90.000001"),
            "90.000002": slack_message("90.000002", heading="대체휴가 신청"),
        }
        engine = sync.SyncEngine(make_config(), path, slack, notion)
        result = engine.run(dry_run=dry_run, now=NOW)
        return result, path

    def test_leave_families_create_calendar_titles_and_separate_time_segments(self):
        cases = (
            ("연차 신청", "7월 20일(월)", "Olivia Kim 종일 연차", "종일", date(2026, 7, 20)),
            ("연차(오후) 신청", "7월 20일(월) 오후", "Olivia Kim 오후 연차", "오후", date(2026, 7, 20)),
            ("특별휴가 신청", "7월 21일(화)", "Olivia Kim 종일 특별휴가", "종일", date(2026, 7, 21)),
            ("건강검진(오전) 신청", "7월 22일(수) 오전", "Olivia Kim 오전 건강검진", "오전", date(2026, 7, 22)),
            ("[공가] 예비군 공가 신청", "7월 23일(목)", "Olivia Kim 종일 [공가] 예비군 공가", "종일", date(2026, 7, 23)),
        )
        for index, (heading, schedule, expected_title, expected_segment, expected_date) in enumerate(cases, 1):
            with self.subTest(heading=heading), tempfile.TemporaryDirectory() as temp:
                notion = FakeNotion(mappings=[mapping()])
                message_id = "100.{:06d}".format(index)
                self.run_engine(
                    temp,
                    [slack_message(message_id, heading=heading, schedule=schedule)],
                    notion,
                )
                self.assertEqual(len(notion.create_calls), 1)
                self.assertEqual(
                    notion.create_calls[0],
                    {
                        "args": (),
                        "kwargs": {
                            "title": expected_title,
                            "time_segment": expected_segment,
                            "leave_kind": expected_title.split(expected_segment + " ", 1)[1],
                            "start_date": expected_date,
                            "end_date": expected_date,
                            "person_id": "person-1",
                            "source_message_url": (
                                "https://test-workspace.slack.com/archives/"
                                "CTEST/p{}"
                            ).format(message_id.replace(".", "")),
                        },
                    },
                )

    def test_slack_block_sections_supply_the_attendance_text(self):
        notion = FakeNotion(mappings=[mapping()])
        message = slack_block_message("100.000001")

        with tempfile.TemporaryDirectory() as temp:
            self.run_engine(temp, [message], notion)

        self.assertEqual(len(notion.create_calls), 1)
        self.assertEqual(
            notion.create_calls[0]["kwargs"]["source_message_url"],
            "https://test-workspace.slack.com/archives/CTEST/p100000001",
        )

    def test_remote_and_field_work_skip_without_any_notion_read_or_write(self):
        messages = [
            slack_message("100.000001", heading="재택근무 신청"),
            slack_message("100.000002", heading="외근 신청"),
            slack_message("100.000003", heading="외근-간주 신청"),
        ]
        notion = FakeNotion()
        with tempfile.TemporaryDirectory() as temp:
            _, path = self.run_engine(temp, messages, notion)
            saved = json.loads(path.read_text(encoding="utf-8"))

        self.assertEqual(notion.mapping_reads, 0)
        self.assertEqual(notion.attendance_reads, 0)
        self.assertEqual(notion.create_calls, [])
        self.assertEqual(notion.trash_calls, [])
        self.assertEqual(saved["last_processed_message_id"], "100.000003")

    def test_holiday_substitute_creates_substitute_leave_on_substitute_schedule(self):
        message = slack_message(
            "100.000001",
            heading="휴일근로 신청",
            schedule="7월 20일(월)",
            extra="&gt;휴일대체 일정: 7월 25일(토) 오후",
        )
        notion = FakeNotion(mappings=[mapping()])
        with tempfile.TemporaryDirectory() as temp:
            self.run_engine(temp, [message], notion)

        self.assertEqual(
            notion.create_calls,
            [
                {
                    "args": (),
                    "kwargs": {
                        "title": "Olivia Kim 오후 휴일근로",
                        "time_segment": "오후",
                        "leave_kind": "휴일근로",
                        "start_date": date(2026, 7, 25),
                        "end_date": date(2026, 7, 25),
                        "person_id": "person-1",
                        "source_message_url": (
                            "https://test-workspace.slack.com/archives/"
                            "CTEST/p100000001"
                        ),
                    },
                }
            ],
        )

    def test_holiday_without_substitute_date_skips_and_checkpoints_without_notion(self):
        message = slack_message("100.000001", heading="휴일근로 신청")
        notion = FakeNotion()
        with tempfile.TemporaryDirectory() as temp:
            _, path = self.run_engine(temp, [message], notion)
            saved = json.loads(path.read_text(encoding="utf-8"))

        self.assertEqual(notion.mapping_reads, 0)
        self.assertEqual(notion.attendance_reads, 0)
        self.assertEqual(notion.create_calls, [])
        self.assertEqual(saved["last_processed_message_id"], "100.000001")

    def test_active_source_url_is_idempotent(self):
        message = slack_message("100.000001")
        row = attendance(
            source_message_url=(
                "https://test-workspace.slack.com/archives/CTEST/p100000001"
            )
        )
        with tempfile.TemporaryDirectory() as temp:
            notion = FakeNotion(mappings=[mapping()], rows=[row])
            _, path = self.run_engine(temp, [message], notion)
            saved = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(notion.create_calls, [])
            self.assertEqual(notion.trash_calls, [])
            self.assertEqual(saved["last_processed_message_id"], message["ts"])

    def test_cancellation_matches_title_segment_person_and_date(self):
        rows = [
            attendance(page_id="exact"),
            attendance(page_id="wrong-kind", title="Olivia Kim 종일 대휴", leave_kind="대휴", source_message_url="https://test-workspace.slack.com/archives/CTEST/p90000002"),
            attendance(page_id="wrong-segment", title="Olivia Kim 오전 휴무", time_segment="오전"),
            attendance(page_id="wrong-person", person_id="person-2"),
            attendance(page_id="wrong-date", start_date="2026-07-21", end_date="2026-07-21"),
        ]
        notion = FakeNotion(mappings=[mapping()], rows=rows)
        cancel = slack_message("100.000002", heading="연차 신청 (취소)")
        with tempfile.TemporaryDirectory() as temp:
            self.run_engine(temp, [cancel], notion)

        self.assertEqual(
            notion.trash_calls,
            ["exact"],
        )

    def test_cancellation_still_matches_legacy_base_title_during_migration(self):
        notion = FakeNotion(
            mappings=[mapping()],
            rows=[attendance(page_id="legacy", title="휴무", leave_kind=None)],
        )
        cancel = slack_message("100.000002", heading="연차 신청 (취소)")
        with tempfile.TemporaryDirectory() as temp:
            self.run_engine(temp, [cancel], notion)

        self.assertEqual(notion.trash_calls, ["legacy"])

    def test_cancellation_without_an_active_row_is_a_checkpointed_noop(self):
        notion = FakeNotion(mappings=[mapping()], rows=[])
        cancel = slack_message("100.000002", heading="연차 신청 (취소)")
        with tempfile.TemporaryDirectory() as temp:
            result, path = self.run_engine(temp, [cancel], notion)
            saved = json.loads(path.read_text(encoding="utf-8"))

        self.assertEqual(result["counts"]["skipped_missing_application"], 1)
        self.assertEqual(notion.trash_calls, [])
        self.assertEqual(saved["last_processed_message_id"], "100.000002")

    def test_dry_run_never_writes_or_changes_checkpoint(self):
        notion = FakeNotion(mappings=[mapping()])
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "checkpoint.json"
            path.write_text(json.dumps(state()), encoding="utf-8")
            original = path.read_bytes()
            engine = sync.SyncEngine(
                make_config(), path, FakeSlack([slack_message("100.000001")]), notion
            )
            engine.run(dry_run=True, now=NOW)
            self.assertEqual(path.read_bytes(), original)

        self.assertEqual(notion.create_calls, [])
        self.assertEqual(notion.trash_calls, [])


class TitleReconciliationTests(unittest.TestCase):
    def test_preview_reports_repairs_without_writing(self):
        notion = FakeNotion(
            mappings=[mapping()],
            rows=[
                attendance(page_id="legacy", title="휴무", leave_kind=None),
                attendance(page_id="wrong-name", title="Old Name 대휴", leave_kind=None),
                attendance(page_id="current"),
            ],
        )

        result = sync.reconcile_attendance_titles(
            make_config(), notion, apply=False
        )

        self.assertEqual(
            result["counts"],
            {
                "scanned": 3,
                "unchanged": 1,
                "would_update": 2,
                "updated": 0,
                "skipped_unmapped": 0,
                "skipped_unknown_title": 0,
            },
        )
        self.assertEqual(notion.update_projection_calls, [])

    def test_reconcile_backfills_kind_and_materialized_title(self):
        notion = FakeNotion(
            mappings=[mapping()],
            rows=[attendance(page_id="legacy", title="휴무", leave_kind=None)],
        )

        result = sync.reconcile_attendance_titles(make_config(), notion, apply=True)

        self.assertEqual(result["counts"]["updated"], 1)
        self.assertEqual(
            notion.update_projection_calls,
            [
                {
                    "page_id": "legacy",
                    "title": "Olivia Kim 종일 휴무",
                    "leave_kind": "휴무",
                }
            ],
        )

    def test_reconcile_skips_unmapped_and_unknown_titles(self):
        notion = FakeNotion(
            mappings=[mapping()],
            rows=[
                attendance(page_id="unmapped", person_id="person-2"),
                attendance(page_id="unknown", title="출장", leave_kind=None),
            ],
        )

        result = sync.reconcile_attendance_titles(make_config(), notion, apply=True)

        self.assertEqual(result["counts"]["skipped_unmapped"], 1)
        self.assertEqual(result["counts"]["skipped_unknown_title"], 1)
        self.assertEqual(notion.update_projection_calls, [])

    def test_display_title_joins_person_segment_and_leave_kind(self):
        self.assertEqual(
            sync._display_title("Olivia Kim", "오전", "휴무"),
            "Olivia Kim 오전 휴무",
        )


if __name__ == "__main__":
    unittest.main()
