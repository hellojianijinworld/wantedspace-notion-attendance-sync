"""Validate the dependency-free JSON-compatible YAML configuration."""

import json
import re
from pathlib import Path
from urllib.parse import urlparse


class ConfigError(ValueError):
    """Raised when configuration or checkpoint state is unsafe to use."""


ENV_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
SLACK_TIMESTAMP_RE = re.compile(r"^[0-9]+\.[0-9]+$")
UUID_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)
MAPPING_PROPERTY_KEYS = ("applicant", "person", "active")
DESTINATION_PROPERTY_KEYS = (
    "title",
    "date",
    "person",
    "time_segment",
    "leave_kind",
    "source_message_url",
)


def _load_object(path: Path, label: str) -> dict:
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ConfigError("could not load {}: {}".format(label, exc)) from exc
    if not isinstance(value, dict):
        raise ConfigError("{} must be an object".format(label))
    return value


def _object(parent: dict, key: str, label: str) -> dict:
    value = parent.get(key)
    if not isinstance(value, dict):
        raise ConfigError("{}.{} must be an object".format(label, key))
    return value


def _string(parent: dict, key: str, label: str) -> str:
    value = parent.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ConfigError("{}.{} must be a non-empty string".format(label, key))
    return value


def _https_url(parent: dict, key: str, label: str) -> None:
    value = _string(parent, key, label)
    parsed = urlparse(value)
    if parsed.scheme != "https" or not parsed.netloc:
        raise ConfigError("{}.{} must be an HTTPS URL".format(label, key))


def _token_env(api: dict, label: str) -> None:
    if "token" in api:
        raise ConfigError("{}.token must not store a secret".format(label))
    value = api.get("token_env")
    if not isinstance(value, str) or ENV_NAME_RE.fullmatch(value) is None:
        raise ConfigError("{}.token_env must be an environment variable name".format(label))


def _api_limits(api: dict, label: str) -> None:
    timeout = api.get("request_timeout_seconds")
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or timeout <= 0:
        raise ConfigError(
            "{}.request_timeout_seconds must be a positive number".format(label)
        )
    retries = api.get("max_rate_limit_retries")
    if type(retries) is not int or retries < 0:
        raise ConfigError(
            "{}.max_rate_limit_retries must be a non-negative integer".format(label)
        )


def _property_map(resource: dict, required: tuple, label: str) -> None:
    properties = _object(resource, "properties", label)
    for key in required:
        _string(properties, key, "{}.properties".format(label))
    configured = [properties[key] for key in required]
    if len(configured) != len(set(configured)):
        raise ConfigError("{}.properties values must be unique".format(label))


def _validate_config(config: dict) -> None:
    if config.get("schema_version") != 4:
        raise ConfigError("config schema_version must be 4")

    slack = _object(config, "slack", "config")
    slack_api = _object(slack, "api", "config.slack")
    _https_url(slack_api, "base_url", "config.slack.api")
    _token_env(slack_api, "config.slack.api")
    _api_limits(slack_api, "config.slack.api")
    page_size = slack_api.get("history_page_size")
    if type(page_size) is not int or not 1 <= page_size <= 200:
        raise ConfigError("config.slack.api.history_page_size must be 1..200")
    for key in ("workspace_id", "channel_id", "bot_user_id"):
        _string(slack, key, "config.slack")
    _https_url(slack, "workspace_url", "config.slack")

    notion = _object(config, "notion", "config")
    notion_api = _object(notion, "api", "config.notion")
    _https_url(notion_api, "base_url", "config.notion.api")
    _token_env(notion_api, "config.notion.api")
    _api_limits(notion_api, "config.notion.api")
    _string(notion_api, "version", "config.notion.api")

    mapping = _object(notion, "mapping", "config.notion")
    destination = _object(notion, "destination", "config.notion")
    for resource, label in (
        (mapping, "config.notion.mapping"),
        (destination, "config.notion.destination"),
    ):
        resource_id = _string(resource, "data_source_id", label)
        if UUID_RE.fullmatch(resource_id) is None:
            raise ConfigError("{}.data_source_id must be a UUID".format(label))
    _property_map(mapping, MAPPING_PROPERTY_KEYS, "config.notion.mapping")
    if set(mapping["properties"]) != set(MAPPING_PROPERTY_KEYS):
        raise ConfigError("mapping properties must be applicant, person, and active only")
    _property_map(
        destination,
        DESTINATION_PROPERTY_KEYS,
        "config.notion.destination",
    )
    if set(destination["properties"]) - {"calendar_display"} != set(DESTINATION_PROPERTY_KEYS):
        raise ConfigError(
            "destination properties must be title, date, person, time_segment, "
            "leave_kind, and source_message_url (optional legacy calendar_display)"
        )

    sync = _object(config, "sync", "config")
    days = sync.get("first_run_days")
    if type(days) is not int or days <= 0:
        raise ConfigError("config.sync.first_run_days must be a positive integer")
    _string(sync, "timezone", "config.sync")
    if "excluded_attendance_name_phrases" in sync:
        phrases = sync["excluded_attendance_name_phrases"]
        if not isinstance(phrases, list) or not all(isinstance(phrase, str) and phrase.strip() for phrase in phrases):
            raise ConfigError("config.sync.excluded_attendance_name_phrases must be a list of non-empty strings")


def _validate_state(state: dict) -> None:
    if state.get("schema_version") != 2:
        raise ConfigError("state schema_version must be 2")
    message_id = state.get("last_processed_message_id")
    if message_id is not None and (
        not isinstance(message_id, str)
        or SLACK_TIMESTAMP_RE.fullmatch(message_id) is None
    ):
        raise ConfigError("state.last_processed_message_id must be a Slack timestamp or null")
    for key in ("last_success_at", "last_outcome"):
        value = state.get(key)
        if value is not None and not isinstance(value, str):
            raise ConfigError("state.{} must be text or null".format(key))


def load_and_validate(config_path: Path, state_path: Path):
    """Load config.yaml (JSON syntax, valid YAML 1.2) and checkpoint JSON."""
    config = _load_object(Path(config_path), "config")
    state = _load_object(Path(state_path), "state")
    _validate_config(config)
    _validate_state(state)
    return config, state
