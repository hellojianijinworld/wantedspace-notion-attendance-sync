import copy
import json
import tempfile
import unittest
from pathlib import Path

import scripts.validate_config as validator


MAPPING_DS = "22222222-2222-4222-8222-222222222222"
DESTINATION_DS = "55555555-5555-4555-8555-555555555555"
CALENDAR_VIEW = "66666666-6666-4666-8666-666666666666"
BS_CALENDAR_VIEW = "77777777-7777-4777-8777-777777777777"
CALENDAR_FORMULA = (
    'prop("이름") == format(prop("구성원")) + " " + '
    'prop("시간대") + " " + prop("휴무 종류")'
)


def make_config():
    # JSON is valid YAML 1.2.  Keeping config.yaml in this subset makes the
    # scheduled worker dependency-free on /usr/bin/python3.
    return {
        "schema_version": 4,
        "slack": {
            "api": {
                "base_url": "https://slack.com/api",
                "token_env": "SLACK_BOT_TOKEN",
                "history_page_size": 15,
                "request_timeout_seconds": 30,
                "max_rate_limit_retries": 2,
            },
            "workspace_id": "TTEST",
            "workspace_url": "https://test-workspace.slack.com",
            "channel_id": "CTEST",
            "bot_user_id": "UWANTED",
        },
        "notion": {
            "api": {
                "base_url": "https://api.notion.com/v1",
                "version": "2026-03-11",
                "token_env": "NOTION_API_KEY",
                "request_timeout_seconds": 30,
                "max_rate_limit_retries": 2,
            },
            "mapping": {
                "data_source_id": MAPPING_DS,
                "properties": {
                    "applicant": "WantedSpace 신청인",
                    "person": "동료",
                    "active": "활성",
                },
            },
            "destination": {
                "data_source_id": DESTINATION_DS,
                "properties": {
                    "title": "이름",
                    "date": "일정",
                    "person": "구성원",
                    "time_segment": "시간대",
                    "leave_kind": "휴무 종류",
                    "source_message_url": "Slack 메시지 링크",
                    "calendar_display": "캘린더 표시",
                },
                "calendar_view_ids": [CALENDAR_VIEW, BS_CALENDAR_VIEW],
                "calendar_display_formula": CALENDAR_FORMULA,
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


def make_checkpoint():
    return {
        "schema_version": 2,
        "last_processed_message_id": None,
        "last_success_at": None,
        "last_outcome": None,
    }


class ConfigValidationTests(unittest.TestCase):
    def validate(self, config=None, state=None):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            config_path = root / "config.yaml"
            state_path = root / "checkpoint.json"
            config_path.write_text(
                json.dumps(config or make_config(), ensure_ascii=False),
                encoding="utf-8",
            )
            state_path.write_text(json.dumps(state or make_checkpoint()), encoding="utf-8")
            return validator.load_and_validate(config_path, state_path)

    def test_json_compatible_yaml_loads_without_third_party_yaml(self):
        config, state = self.validate()
        self.assertEqual(config["sync"]["first_run_days"], 180)
        self.assertEqual(state["last_processed_message_id"], None)

    def test_token_environment_variable_names_are_configured_but_secrets_are_not(self):
        config, _ = self.validate()
        self.assertEqual(
            config["slack"]["api"]["token_env"], "SLACK_BOT_TOKEN"
        )
        self.assertEqual(
            config["notion"]["api"]["token_env"], "NOTION_API_KEY"
        )
        rendered = json.dumps(config)
        self.assertNotIn("xoxb-", rendered)
        self.assertNotIn("secret_", rendered)
        self.assertNotIn('"token":', rendered)

    def test_repository_config_uses_the_supported_dotenv_variable_names(self):
        config_path = Path(__file__).resolve().parents[1] / "config" / "config.example.yaml"
        config = json.loads(config_path.read_text(encoding="utf-8"))
        self.assertEqual(config["slack"]["api"]["token_env"], "SLACK_BOT_TOKEN")
        self.assertEqual(config["notion"]["api"]["token_env"], "NOTION_API_KEY")

    def test_repository_config_omits_legacy_parser_mapping_and_calendar_requirements(self):
        config_path = Path(__file__).resolve().parents[1] / "config" / "config.example.yaml"
        config = json.loads(config_path.read_text(encoding="utf-8"))
        self.assertNotIn("parser", config)
        self.assertNotIn("titles", config["sync"])
        self.assertNotIn("included_leave_types", config["sync"])
        self.assertNotIn("calendar_display_formula", config["notion"]["destination"])
        self.assertNotIn("calendar_view_ids", config["notion"]["destination"])
        self.assertNotIn("calendar_display", config["notion"]["destination"]["properties"])

    def test_minimal_config_accepts_no_parser_or_title_or_calendar_policy(self):
        config = make_config()
        del config["parser"]
        del config["sync"]["titles"]
        destination = config["notion"]["destination"]
        del destination["calendar_view_ids"]
        del destination["calendar_display_formula"]
        del destination["properties"]["calendar_display"]
        self.validate(config)

    def test_old_policy_fields_are_ignored_and_exclusion_policy_is_validated(self):
        config = make_config()
        config["parser"] = {"attendance_types": None, "heading_aliases": None}
        config["sync"].update(titles=None, included_leave_types=None, leave_kind_by_attendance_type=None)
        self.validate(config)
        config["sync"]["excluded_attendance_name_phrases"] = []
        self.validate(config)
        for invalid in ("외근", [""], [" "] , [1], None):
            config["sync"]["excluded_attendance_name_phrases"] = invalid
            with self.subTest(invalid=invalid), self.assertRaises(validator.ConfigError):
                self.validate(config)

    def test_source_mapping_destination_and_properties_are_all_replaceable(self):
        config = make_config()
        config["slack"].update(
            {"workspace_id": "TOTHER", "channel_id": "COTHER", "bot_user_id": "UOTHER"}
        )
        config["notion"]["mapping"]["data_source_id"] = (
            "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
        )
        config["notion"]["destination"]["data_source_id"] = (
            "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
        )
        config["notion"]["mapping"]["properties"]["applicant"] = "지원자"
        loaded, _ = self.validate(config)
        self.assertEqual(loaded["slack"]["channel_id"], "COTHER")
        self.assertEqual(
            loaded["notion"]["mapping"]["properties"]["applicant"], "지원자"
        )

    def test_mapping_contract_has_title_person_active_only_and_no_applicant_key(self):
        config, _ = self.validate()
        properties = config["notion"]["mapping"]["properties"]
        self.assertEqual(set(properties), {"applicant", "person", "active"})
        self.assertEqual(properties["applicant"], "WantedSpace 신청인")
        self.assertNotIn("applicant_key", properties)

    def test_destination_has_minimal_stored_properties_and_calendar_display_config(self):
        config, _ = self.validate()
        destination = config["notion"]["destination"]
        self.assertEqual(
            set(destination["properties"]),
            {
                "title",
                "date",
                "person",
                "time_segment",
                "leave_kind",
                "source_message_url",
                "calendar_display",
            },
        )
        self.assertEqual(
            destination["calendar_view_ids"],
            [CALENDAR_VIEW, BS_CALENDAR_VIEW],
        )
        self.assertEqual(destination["calendar_display_formula"], CALENDAR_FORMULA)
        self.assertEqual(
            config["sync"]["titles"],
            {"leave": "휴무", "substitute_leave": "대휴"},
        )

    def test_missing_api_resource_or_property_abstraction_is_rejected(self):
        mutations = (
            lambda value: value["slack"]["api"].pop("token_env"),
            lambda value: value["slack"]["api"].pop("request_timeout_seconds"),
            lambda value: value["slack"]["api"].pop("max_rate_limit_retries"),
            lambda value: value["notion"]["api"].pop("version"),
            lambda value: value["notion"]["api"].pop("request_timeout_seconds"),
            lambda value: value["notion"]["api"].pop("max_rate_limit_retries"),
            lambda value: value["notion"]["mapping"].pop("data_source_id"),
            lambda value: value["notion"]["mapping"]["properties"].pop("person"),
            lambda value: value["notion"]["destination"]["properties"].pop(
                "source_message_url"
            ),
            lambda value: value["notion"]["destination"]["properties"].pop(
                "time_segment"
            ),
            lambda value: value["notion"]["destination"]["properties"].pop(
                "leave_kind"
            ),
            lambda value: value["notion"]["destination"]["properties"].__setitem__(
                "extra", "불필요"
            ),
            lambda value: value["sync"].pop("first_run_days"),
        )
        for mutate in mutations:
            with self.subTest(mutate=mutate):
                config = copy.deepcopy(make_config())
                mutate(config)
                with self.assertRaises(validator.ConfigError):
                    self.validate(config)

    def test_literal_tokens_and_invalid_environment_names_are_rejected(self):
        bad_values = ("xoxb-literal", "NOT VALID", "", 123)
        for value in bad_values:
            with self.subTest(value=value):
                config = make_config()
                config["slack"]["api"]["token_env"] = value
                with self.assertRaises(validator.ConfigError):
                    self.validate(config)

        config = make_config()
        config["notion"]["api"]["token"] = "secret_literal"
        with self.assertRaises(validator.ConfigError):
            self.validate(config)

    def test_timeout_and_rate_limit_retry_settings_are_strictly_validated(self):
        for section in ("slack", "notion"):
            for invalid_timeout in (0, -1, True, "30", None):
                with self.subTest(section=section, timeout=invalid_timeout):
                    config = make_config()
                    config[section]["api"]["request_timeout_seconds"] = invalid_timeout
                    with self.assertRaises(validator.ConfigError):
                        self.validate(config)

            for invalid_retries in (-1, 1.5, True, "2", None):
                with self.subTest(section=section, retries=invalid_retries):
                    config = make_config()
                    config[section]["api"]["max_rate_limit_retries"] = invalid_retries
                    with self.assertRaises(validator.ConfigError):
                        self.validate(config)

        config = make_config()
        config["slack"]["api"]["request_timeout_seconds"] = 2.5
        config["slack"]["api"]["max_rate_limit_retries"] = 0
        loaded, _ = self.validate(config)
        self.assertEqual(loaded["slack"]["api"]["request_timeout_seconds"], 2.5)
        self.assertEqual(loaded["slack"]["api"]["max_rate_limit_retries"], 0)


if __name__ == "__main__":
    unittest.main()
