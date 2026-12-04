from datetime import date
import unittest
from unittest.mock import patch

import scripts.sync as sync


class FakeResponse:
    def __init__(self, status_code, payload=None, headers=None):
        self.status_code = status_code
        self._payload = payload or {}
        self.headers = headers or {}

    def json(self):
        return self._payload


class FakeHTTP:
    def __init__(self, responses):
        self.responses = list(responses)
        self.requests = []

    def request(self, method, url, *, headers=None, json=None):
        self.requests.append(
            {"method": method, "url": url, "headers": headers or {}, "json": json}
        )
        if not self.responses:
            raise AssertionError("unexpected HTTP request")
        return self.responses.pop(0)


def slack_config():
    return {
        "api": {
            "base_url": "https://slack.com/api",
            "history_page_size": 15,
            "request_timeout_seconds": 12.5,
            "max_rate_limit_retries": 2,
        },
        "workspace_url": "https://test-workspace.slack.com",
        "channel_id": "CTEST",
        "bot_user_id": "UWANTED",
    }


def notion_config():
    return {
        "api": {
            "base_url": "https://api.notion.com/v1",
            "version": "2026-03-11",
            "request_timeout_seconds": 12.5,
            "max_rate_limit_retries": 2,
        },
        "mapping": {
            "data_source_id": "mapping-data-source",
            "properties": {
                "applicant": "WantedSpace 신청인",
                "person": "동료",
                "active": "활성",
            },
        },
        "destination": {
            "data_source_id": "attendance-data-source",
            "properties": {
                "title": "이름",
                "date": "일정",
                "person": "구성원",
                "time_segment": "시간대",
                "leave_kind": "휴무 종류",
                "source_message_url": "Slack 메시지 링크",
            },
        },
    }


def notion_row(applicant, people, active=True):
    return {
        "id": "mapping-page",
        "properties": {
            "WantedSpace 신청인": {
                "type": "title",
                "title": [{"type": "text", "plain_text": applicant}],
            },
            "동료": {"type": "people", "people": people},
            "활성": {"type": "checkbox", "checkbox": active},
        },
    }


def attendance_notion_row(
    page_id,
    *,
    title,
    person_id,
    start_date,
    end_date,
    time_segment,
    leave_kind,
    source_message_url,
    in_trash=False,
):
    return {
        "object": "page",
        "id": page_id,
        "in_trash": in_trash,
        "properties": {
            "이름": {
                "id": "title",
                "type": "title",
                "title": [
                    {
                        "type": "text",
                        "plain_text": title,
                        "text": {
                            "content": title,
                            "link": None,
                        },
                    }
                ],
            },
            "일정": {
                "id": "date",
                "type": "date",
                "date": {
                    "start": start_date,
                    "end": end_date,
                    "time_zone": None,
                },
            },
            "구성원": {
                "id": "person",
                "type": "people",
                "people": [
                    {
                        "object": "user",
                        "id": person_id,
                        "type": "person",
                        "person": {"email": "lucas@example.com"},
                    }
                ],
            },
            "시간대": {
                "id": "segment",
                "type": "select",
                "select": {"id": "segment-option", "name": time_segment},
            },
            "휴무 종류": {
                "id": "leave-kind",
                "type": "select",
                "select": (
                    {"id": "leave-kind-option", "name": leave_kind}
                    if leave_kind is not None
                    else None
                ),
            },
            "Slack 메시지 링크": {
                "id": "source",
                "type": "url",
                "url": source_message_url,
            },
        },
    }


class SlackApiClientTests(unittest.TestCase):
    def test_history_uses_exact_exclusive_oldest_paginates_filters_bot_and_sorts(self):
        http = FakeHTTP(
            [
                FakeResponse(
                    200,
                    {
                        "ok": True,
                        "messages": [
                            {"ts": "103.000003", "user": "UWANTED", "text": "three"},
                            {"ts": "102.000002", "user": "UOTHER", "text": "ignore"},
                        ],
                        "response_metadata": {"next_cursor": "cursor-2"},
                    },
                ),
                FakeResponse(
                    200,
                    {
                        "ok": True,
                        "messages": [
                            {"ts": "101.000001", "user": "UWANTED", "text": "one"},
                            {"ts": "102.000001", "user": "UWANTED", "text": "two"},
                        ],
                        "response_metadata": {"next_cursor": ""},
                    },
                ),
            ]
        )
        client = sync.SlackClient(
            slack_config(), token="slack-token", http=http, sleep=lambda _: None
        )

        messages = client.fetch_messages_since("100.123456")

        self.assertEqual(
            [item["ts"] for item in messages],
            ["101.000001", "102.000001", "103.000003"],
        )
        self.assertEqual(len(http.requests), 2)
        first, second = http.requests
        self.assertEqual(first["method"], "POST")
        self.assertEqual(
            first["url"], "https://slack.com/api/conversations.history"
        )
        self.assertEqual(first["headers"]["Authorization"], "Bearer slack-token")
        self.assertEqual(
            first["json"],
            {
                "channel": "CTEST",
                "oldest": "100.123456",
                "inclusive": False,
                "limit": 15,
            },
        )
        self.assertEqual(second["json"]["oldest"], "100.123456")
        self.assertIs(second["json"]["inclusive"], False)
        self.assertEqual(second["json"]["cursor"], "cursor-2")

    def test_exact_message_lookup_is_inclusive_and_checks_bot_channel_and_timestamp(self):
        exact = {"ts": "100.000001", "user": "UWANTED", "text": "source"}
        http = FakeHTTP([FakeResponse(200, {"ok": True, "messages": [exact]})])
        client = sync.SlackClient(slack_config(), token="slack-token", http=http)
        self.assertEqual(client.fetch_message("100.000001"), exact)
        self.assertEqual(http.requests[0]["json"], {
            "channel": "CTEST", "oldest": "100.000001", "latest": "100.000001", "inclusive": True, "limit": 1,
        })
        for invalid in (dict(exact, user="OTHER"), dict(exact, ts="100.000002"), dict(exact, channel="OTHER")):
            http = FakeHTTP([FakeResponse(200, {"ok": True, "messages": [invalid]})])
            client = sync.SlackClient(slack_config(), token="slack-token", http=http)
            self.assertIsNone(client.fetch_message("100.000001"))

    def test_429_retries_same_request_after_retry_after_seconds(self):
        http = FakeHTTP(
            [
                FakeResponse(429, headers={"Retry-After": "3"}),
                FakeResponse(
                    200,
                    {
                        "ok": True,
                        "messages": [],
                        "response_metadata": {"next_cursor": ""},
                    },
                ),
            ]
        )
        sleeps = []
        client = sync.SlackClient(
            slack_config(), token="slack-token", http=http, sleep=sleeps.append
        )

        self.assertEqual(client.fetch_messages_since("100.000001"), [])
        self.assertEqual(sleeps, [3.0])
        self.assertEqual(http.requests[0], http.requests[1])

    def test_429_stops_after_configured_max_retries(self):
        http = FakeHTTP(
            [
                FakeResponse(429, headers={"Retry-After": "1"}),
                FakeResponse(429, headers={"Retry-After": "1"}),
                FakeResponse(429, headers={"Retry-After": "1"}),
                FakeResponse(500, {"ok": False, "error": "retry loop escaped"}),
            ]
        )
        sleeps = []
        client = sync.SlackClient(
            slack_config(), token="slack-token", http=http, sleep=sleeps.append
        )

        with self.assertRaisesRegex(sync.SyncError, "429|rate limit|retries"):
            client.fetch_messages_since("100.000001")

        self.assertEqual(len(http.requests), 3)
        self.assertEqual(sleeps, [1.0, 1.0])

    def test_default_stdlib_http_passes_configured_timeout_to_urlopen(self):
        class UrlOpenResponse:
            status = 200
            headers = {}

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, traceback):
                return False

            def read(self):
                return (
                    b'{"ok": true, "messages": [], '
                    b'"response_metadata": {"next_cursor": ""}}'
                )

        with patch("scripts.sync.urlopen", return_value=UrlOpenResponse()) as urlopen:
            client = sync.SlackClient(slack_config(), token="slack-token")
            client.fetch_messages_since("100.000001")

        self.assertEqual(urlopen.call_count, 1)
        self.assertEqual(urlopen.call_args.kwargs.get("timeout"), 12.5)


class NotionApiClientTests(unittest.TestCase):
    def test_mapping_query_uses_data_source_api_pagination_and_exact_one_person(self):
        http = FakeHTTP(
            [
                FakeResponse(
                    200,
                    {
                        "results": [
                            notion_row(
                                "김동근(Lucas)",
                                [
                                    {
                                        "object": "user",
                                        "id": "person-1",
                                        "name": "Lucas Kim",
                                    }
                                ],
                            )
                        ],
                        "has_more": True,
                        "next_cursor": "next-mapping-page",
                    },
                ),
                FakeResponse(
                    200,
                    {
                        "results": [
                            notion_row(
                                "비활성(Inactive)",
                                [{"object": "user", "id": "person-2"}],
                                active=False,
                            )
                        ],
                        "has_more": False,
                        "next_cursor": None,
                    },
                ),
            ]
        )
        client = sync.NotionClient(notion_config(), token="notion-token", http=http)

        self.assertEqual(
            client.load_mappings(),
            [
                {
                    "applicant": "김동근(Lucas)",
                    "person_id": "person-1",
                    "person_name": "Lucas Kim",
                }
            ],
        )
        first, second = http.requests
        self.assertEqual(first["method"], "POST")
        self.assertEqual(
            first["url"],
            "https://api.notion.com/v1/data_sources/mapping-data-source/query",
        )
        self.assertEqual(first["headers"]["Authorization"], "Bearer notion-token")
        self.assertEqual(first["headers"]["Notion-Version"], "2026-03-11")
        self.assertEqual(first["headers"]["Content-Type"], "application/json")
        self.assertEqual(first["json"], {"page_size": 100})
        self.assertEqual(
            second["json"], {"page_size": 100, "start_cursor": "next-mapping-page"}
        )

    def test_mapping_row_with_zero_or_multiple_people_is_invalid(self):
        for people in ([], [{"id": "one"}, {"id": "two"}]):
            with self.subTest(people=people):
                http = FakeHTTP(
                    [
                        FakeResponse(
                            200,
                            {
                                "results": [notion_row("김동근(Lucas)", people)],
                                "has_more": False,
                                "next_cursor": None,
                            },
                        )
                    ]
                )
                client = sync.NotionClient(
                    notion_config(), token="notion-token", http=http
                )
                with self.assertRaises(sync.NotionDataError):
                    client.load_mappings()

    def test_mapping_row_without_a_person_name_is_invalid(self):
        http = FakeHTTP(
            [
                FakeResponse(
                    200,
                    {
                        "results": [
                            notion_row(
                                "김동근(Lucas)",
                                [{"object": "user", "id": "person-1"}],
                            )
                        ],
                        "has_more": False,
                        "next_cursor": None,
                    },
                )
            ]
        )
        client = sync.NotionClient(notion_config(), token="notion-token", http=http)

        with self.assertRaisesRegex(sync.NotionDataError, "name"):
            client.load_mappings()

    def test_query_fails_closed_on_incomplete_request_status_on_any_page(self):
        complete_first_page = FakeResponse(
            200,
            {
                "results": [],
                "has_more": True,
                "next_cursor": "second-page",
                "request_status": {"type": "complete"},
            },
        )
        incomplete_page = FakeResponse(
            200,
            {
                "results": [],
                "has_more": False,
                "next_cursor": None,
                "request_status": {"type": "incomplete"},
            },
        )
        response_sets = (
            [incomplete_page],
            [complete_first_page, incomplete_page],
        )
        for responses in response_sets:
            with self.subTest(page=len(responses)):
                client = sync.NotionClient(
                    notion_config(),
                    token="notion-token",
                    http=FakeHTTP(responses),
                )
                with self.assertRaisesRegex(sync.NotionDataError, "incomplete"):
                    client.load_attendance()

    def test_429_stops_after_configured_max_retries(self):
        http = FakeHTTP(
            [
                FakeResponse(429, headers={"Retry-After": "2"}),
                FakeResponse(429, headers={"Retry-After": "2"}),
                FakeResponse(429, headers={"Retry-After": "2"}),
                FakeResponse(500, {"message": "retry loop escaped"}),
            ]
        )
        sleeps = []
        client = sync.NotionClient(
            notion_config(), token="notion-token", http=http, sleep=sleeps.append
        )

        with self.assertRaisesRegex(sync.SyncError, "429|rate limit|retries"):
            client.load_mappings()

        self.assertEqual(len(http.requests), 3)
        self.assertEqual(sleeps, [2.0, 2.0])

    def test_attendance_query_ignores_manual_row_without_source_link(self):
        managed = attendance_notion_row(
            "managed-page",
            title="Hong GilDong 종일 연차",
            person_id="person-1",
            start_date="2026-12-02",
            end_date=None,
            time_segment="종일",
            leave_kind="연차",
            source_message_url="https://test-workspace.slack.com/archives/CTEST/p1796000000000001",
        )
        for empty_source in (None, ""):
            with self.subTest(source_message_url=empty_source):
                manual = attendance_notion_row(
                    "manual-page",
                    title="",
                    person_id="person-1",
                    start_date="2026-12-01",
                    end_date=None,
                    time_segment=None,
                    leave_kind=None,
                    source_message_url=empty_source,
                )
                manual["properties"]["이름"]["title"] = []
                manual["properties"]["시간대"]["select"] = None
                http = FakeHTTP([FakeResponse(200, {
                    "results": [managed, manual], "has_more": False, "next_cursor": None,
                })])
                client = sync.NotionClient(notion_config(), token="notion-token", http=http)

                rows = client.load_attendance()

                self.assertEqual([row["page_id"] for row in rows], ["managed-page"])
                self.assertEqual(len(http.requests), 1)
                self.assertEqual(http.requests[0]["method"], "POST")
                self.assertTrue(http.requests[0]["url"].endswith("/data_sources/attendance-data-source/query"))

    def test_managed_attendance_with_blank_title_still_fails_closed(self):
        managed = attendance_notion_row(
            "managed-page",
            title="",
            person_id="person-1",
            start_date="2026-12-02",
            end_date=None,
            time_segment="종일",
            leave_kind="연차",
            source_message_url="https://test-workspace.slack.com/archives/CTEST/p1796000000000001",
        )
        managed["properties"]["이름"]["title"] = []
        http = FakeHTTP([FakeResponse(200, {
            "results": [managed], "has_more": False, "next_cursor": None,
        })])
        client = sync.NotionClient(notion_config(), token="notion-token", http=http)

        with self.assertRaisesRegex(sync.NotionDataError, "invalid title"):
            client.load_attendance()

    def test_attendance_source_property_must_exist_and_have_url_shape(self):
        invalid_properties = (
            None,
            {"type": "rich_text", "rich_text": []},
            {"type": "url"},
            "not-a-property-object",
        )
        for source_property in invalid_properties:
            with self.subTest(source_property=source_property):
                row = attendance_notion_row(
                    "managed-page",
                    title="Hong GilDong 종일 연차",
                    person_id="person-1",
                    start_date="2026-12-02",
                    end_date=None,
                    time_segment="종일",
                    leave_kind="연차",
                    source_message_url=None,
                )
                if source_property is None:
                    del row["properties"]["Slack 메시지 링크"]
                else:
                    row["properties"]["Slack 메시지 링크"] = source_property
                http = FakeHTTP([FakeResponse(200, {
                    "results": [row], "has_more": False, "next_cursor": None,
                })])
                client = sync.NotionClient(notion_config(), token="notion-token", http=http)

                with self.assertRaises(sync.NotionDataError):
                    client.load_attendance()

    def test_attendance_query_loads_time_segment_leave_kind_and_source_url(self):
        first_page = attendance_notion_row(
            "attendance-page-1",
            title="휴무",
            person_id="person-1",
            start_date="2026-07-20",
            end_date="2026-07-23",
            time_segment="오전",
            leave_kind="휴무",
            source_message_url=(
                "https://test-workspace.slack.com/archives/CTEST/"
                "p1784422800000001"
            ),
            in_trash=False,
        )
        http = FakeHTTP(
            [
                FakeResponse(
                    200,
                    {
                        "object": "list",
                        "results": [first_page],
                        "has_more": False,
                        "next_cursor": None,
                    },
                ),
            ]
        )
        client = sync.NotionClient(notion_config(), token="notion-token", http=http)

        rows = client.load_attendance()

        self.assertEqual(
            rows,
            [
                {
                    "page_id": "attendance-page-1",
                    "title": "휴무",
                    "time_segment": "오전",
                    "leave_kind": "휴무",
                    "person_id": "person-1",
                    "start_date": "2026-07-20",
                    "end_date": "2026-07-23",
                    "source_message_url": (
                        "https://test-workspace.slack.com/archives/CTEST/"
                        "p1784422800000001"
                    ),
                    "in_trash": False,
                },
            ],
        )
        self.assertEqual(len(http.requests), 1)
        first = http.requests[0]
        self.assertEqual(first["method"], "POST")
        self.assertEqual(
            first["url"],
            "https://api.notion.com/v1/data_sources/attendance-data-source/query",
        )
        self.assertEqual(first["headers"]["Authorization"], "Bearer notion-token")
        self.assertEqual(first["headers"]["Notion-Version"], "2026-03-11")
        self.assertEqual(first["json"], {"page_size": 100})

    def test_create_page_payload_has_title_segment_kind_and_clickable_source_url(self):
        http = FakeHTTP([FakeResponse(200, {"id": "created-page"})])
        client = sync.NotionClient(notion_config(), token="notion-token", http=http)

        result = client.create_attendance(
            title="Lucas Kim 오전 휴무",
            time_segment="오전",
            leave_kind="휴무",
            start_date=date(2026, 7, 21),
            end_date=date(2026, 7, 21),
            person_id="person-1",
            source_message_url=(
                "https://test-workspace.slack.com/archives/CTEST/"
                "p1784422800000001"
            ),
        )

        self.assertEqual(result["id"], "created-page")
        request = http.requests[0]
        self.assertEqual(request["method"], "POST")
        self.assertEqual(request["url"], "https://api.notion.com/v1/pages")
        self.assertEqual(
            request["json"]["parent"],
            {"type": "data_source_id", "data_source_id": "attendance-data-source"},
        )
        properties = request["json"]["properties"]
        self.assertEqual(
            set(properties),
            {
                "이름",
                "일정",
                "구성원",
                "시간대",
                "휴무 종류",
                "Slack 메시지 링크",
            },
        )
        self.assertEqual(
            properties["이름"]["title"][0]["text"]["content"],
            "Lucas Kim 오전 휴무",
        )
        self.assertEqual(properties["일정"], {"date": {"start": "2026-07-21"}})
        self.assertEqual(properties["구성원"], {"people": [{"id": "person-1"}]})
        self.assertEqual(
            properties["시간대"], {"select": {"name": "오전"}}
        )
        self.assertEqual(
            properties["휴무 종류"], {"select": {"name": "휴무"}}
        )
        self.assertEqual(
            properties["Slack 메시지 링크"],
            {
                "url": (
                    "https://test-workspace.slack.com/archives/CTEST/"
                    "p1784422800000001"
                )
            },
        )

    def test_cancel_page_only_trashes_the_page(self):
        http = FakeHTTP([FakeResponse(200, {"id": "page-1"})])
        client = sync.NotionClient(notion_config(), token="notion-token", http=http)

        client.trash_attendance("page-1")

        request = http.requests[0]
        self.assertEqual(request["method"], "PATCH")
        self.assertEqual(request["url"], "https://api.notion.com/v1/pages/page-1")
        self.assertEqual(
            request["json"],
            {"in_trash": True},
        )

    def test_update_projection_payload_changes_title_and_leave_kind_only(self):
        http = FakeHTTP([FakeResponse(200, {"id": "page-1"})])
        client = sync.NotionClient(notion_config(), token="notion-token", http=http)

        client.update_attendance_projection(
            "page-1", "Lucas Kim 오전 휴무", "휴무"
        )

        request = http.requests[0]
        self.assertEqual(request["method"], "PATCH")
        self.assertEqual(request["url"], "https://api.notion.com/v1/pages/page-1")
        self.assertEqual(
            request["json"],
            {
                "properties": {
                    "이름": {
                        "title": [
                            {
                                "type": "text",
                                "text": {"content": "Lucas Kim 오전 휴무"},
                            }
                        ]
                    },
                    "휴무 종류": {"select": {"name": "휴무"}},
                }
            },
        )


class CliContractTests(unittest.TestCase):
    def test_all_commands_share_config_and_checkpoint_flags(self):
        parser = sync.build_arg_parser()
        for command in (
            "status",
            "dry-run",
            "run",
            "preview-titles",
            "reconcile-titles",
        ):
            with self.subTest(command=command):
                args = parser.parse_args(
                    [
                        command,
                        "--config",
                        "config/config.yaml",
                        "--checkpoint",
                        "state/checkpoint.json",
                    ]
                )
                self.assertEqual(args.command, command)
                self.assertEqual(args.config, "config/config.yaml")
                self.assertEqual(args.checkpoint, "state/checkpoint.json")


if __name__ == "__main__":
    unittest.main()
