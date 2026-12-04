#!/usr/bin/env python3
"""Sequential WantedSpace-to-Notion attendance synchronization."""

import argparse
import fcntl
import json as jsonlib
import os
import re
import sys
import time
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

try:
    from .manage_checkpoint import load_checkpoint, record_success
    from .parse_message import ParseError, inspect_message, normalize_applicant, parse_message
    from .validate_config import ConfigError, load_and_validate
    from .sync_state import CLOCK_KEYS, StateError, SyncState
except ImportError:  # Direct execution: python scripts/sync.py ...
    from manage_checkpoint import load_checkpoint, record_success
    from parse_message import ParseError, inspect_message, normalize_applicant, parse_message
    from validate_config import ConfigError, load_and_validate
    from sync_state import CLOCK_KEYS, StateError, SyncState


class SyncError(RuntimeError):
    """Raised when sequential processing must stop."""


class DeferredError(ValueError):
    """A source requires corrected or unambiguous evidence before processing."""


class SlackApiError(SyncError):
    """Raised for a failed Slack Web API operation."""


class NotionApiError(SyncError):
    """Raised for a failed Notion API operation."""


class NotionDataError(SyncError):
    """Raised for data that violates the configured Notion schema."""


class _Response:
    def __init__(self, status_code, body, headers):
        self.status_code = status_code
        self._body = body
        self.headers = headers

    def json(self):
        if not self._body:
            return {}
        return jsonlib.loads(self._body.decode("utf-8"))


class StdlibHTTP:
    """Tiny requests-like adapter backed only by Python's standard library."""

    def __init__(self, timeout):
        self.timeout = timeout

    def request(self, method, url, *, headers=None, json=None):
        body = None
        if json is not None:
            body = jsonlib.dumps(json, ensure_ascii=False).encode("utf-8")
        request = Request(url, data=body, headers=headers or {}, method=method)
        try:
            with urlopen(request, timeout=self.timeout) as response:
                return _Response(response.status, response.read(), response.headers)
        except HTTPError as exc:
            return _Response(exc.code, exc.read(), exc.headers)
        except URLError as exc:
            raise SyncError("HTTP request failed: {}".format(exc)) from exc


def _json_response(response, label):
    try:
        payload = response.json()
    except (TypeError, ValueError) as exc:
        raise SyncError("{} returned invalid JSON".format(label)) from exc
    if not isinstance(payload, dict):
        raise SyncError("{} returned a non-object response".format(label))
    return payload


class SlackClient:
    def __init__(self, config, token, *, http=None, sleep=None):
        self.config = config
        self.token = token
        self.http = http or StdlibHTTP(config["api"]["request_timeout_seconds"])
        self.sleep = sleep or time.sleep

    def _history_page(self, request_body):
        url = self.config["api"]["base_url"].rstrip("/") + "/conversations.history"
        headers = {
            "Authorization": "Bearer {}".format(self.token),
            "Content-Type": "application/json",
        }
        retries = 0
        max_retries = self.config["api"]["max_rate_limit_retries"]
        while True:
            response = self.http.request(
                "POST", url, headers=headers, json=dict(request_body)
            )
            if response.status_code == 429:
                if retries >= max_retries:
                    raise SlackApiError(
                        "conversations.history hit HTTP 429 rate limit after {} retries".format(
                            retries
                        )
                    )
                try:
                    delay = float(response.headers.get("Retry-After", "1"))
                except (TypeError, ValueError):
                    delay = 1.0
                self.sleep(delay)
                retries += 1
                continue
            if not 200 <= response.status_code < 300:
                raise SlackApiError(
                    "conversations.history failed with HTTP {}".format(
                        response.status_code
                    )
                )
            payload = _json_response(response, "Slack")
            if payload.get("ok") is not True:
                raise SlackApiError(
                    "conversations.history failed: {}".format(
                        payload.get("error", "unknown_error")
                    )
                )
            return payload

    def fetch_messages_since(self, oldest_ts):
        """Fetch every configured bot message after oldest_ts, oldest first."""
        request_body = {
            "channel": self.config["channel_id"],
            "oldest": oldest_ts,
            "inclusive": False,
            "limit": self.config["api"]["history_page_size"],
        }
        messages = []
        while True:
            payload = self._history_page(request_body)
            page_messages = payload.get("messages", [])
            if not isinstance(page_messages, list):
                raise SlackApiError("Slack messages must be a list")
            messages.extend(
                item
                for item in page_messages
                if isinstance(item, dict)
                and item.get("user") == self.config["bot_user_id"]
            )
            metadata = payload.get("response_metadata") or {}
            cursor = metadata.get("next_cursor") if isinstance(metadata, dict) else None
            if not cursor:
                break
            request_body = dict(request_body)
            request_body["cursor"] = cursor
        try:
            return sorted(messages, key=lambda item: Decimal(item["ts"]))
        except (InvalidOperation, KeyError, TypeError, ValueError) as exc:
            raise SlackApiError("Slack message is missing a valid timestamp") from exc

    def fetch_message(self, ts):
        """Read one exact configured-bot source, including older deferred/legacy evidence."""
        if not isinstance(ts, str) or re.fullmatch(r"[0-9]+\.[0-9]+", ts) is None:
            raise SlackApiError("exact message lookup requires a valid Slack timestamp")
        payload = self._history_page({
            "channel": self.config["channel_id"], "oldest": ts, "latest": ts,
            "inclusive": True, "limit": 1,
        })
        messages = payload.get("messages", [])
        if not isinstance(messages, list):
            raise SlackApiError("Slack messages must be a list")
        exact = [message for message in messages if isinstance(message, dict)
                 and message.get("ts") == ts and message.get("user") == self.config["bot_user_id"]
                 and message.get("channel", self.config["channel_id"]) == self.config["channel_id"]]
        if len(exact) > 1:
            raise SlackApiError("exact Slack lookup returned duplicate messages")
        return exact[0] if exact else None



def _schedule_value(value):
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, date):
        return value
    elif isinstance(value, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        return date.fromisoformat(value)
    elif isinstance(value, str):
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    else:
        raise ValueError("schedule must be an ISO date or datetime")
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("schedule datetime must include a timezone")
    return parsed.astimezone(timezone.utc)


def _plain_text(property_value):
    if not isinstance(property_value, dict):
        return None
    property_type = property_value.get("type")
    items = property_value.get(property_type, []) if property_type else []
    if not isinstance(items, list):
        return None
    parts = []
    for item in items:
        if not isinstance(item, dict):
            continue
        text = item.get("plain_text")
        if not isinstance(text, str):
            nested = item.get("text")
            text = nested.get("content") if isinstance(nested, dict) else None
        if isinstance(text, str):
            parts.append(text)
    return "".join(parts) if parts else None


def _select_name(property_value):
    if not isinstance(property_value, dict):
        return None
    selected = property_value.get("select")
    return selected.get("name") if isinstance(selected, dict) else None


class NotionClient:
    def __init__(self, config, token, *, http=None, sleep=None):
        self.config = config
        self.token = token
        self.http = http or StdlibHTTP(config["api"]["request_timeout_seconds"])
        self.sleep = sleep or time.sleep

    @property
    def _headers(self):
        return {
            "Authorization": "Bearer {}".format(self.token),
            "Notion-Version": self.config["api"]["version"],
            "Content-Type": "application/json",
        }

    def _request(self, method, path, body):
        url = self.config["api"]["base_url"].rstrip("/") + path
        retries = 0
        max_retries = self.config["api"]["max_rate_limit_retries"]
        while True:
            response = self.http.request(
                method, url, headers=self._headers, json=body
            )
            if response.status_code == 429:
                if retries >= max_retries:
                    raise NotionApiError(
                        "Notion {} {} hit HTTP 429 rate limit after {} retries".format(
                            method, path, retries
                        )
                    )
                try:
                    delay = float(response.headers.get("Retry-After", "1"))
                except (TypeError, ValueError):
                    delay = 1.0
                self.sleep(delay)
                retries += 1
                continue
            if not 200 <= response.status_code < 300:
                payload = _json_response(response, "Notion")
                detail = payload.get("message") or payload.get("code") or "unknown error"
                raise NotionApiError(
                    "Notion {} {} failed with HTTP {}: {}".format(
                        method, path, response.status_code, detail
                    )
                )
            return _json_response(response, "Notion")

    def _query_data_source(self, data_source_id, query=None):
        body = {"page_size": 100}
        if query:
            body.update(query)
        rows = []
        while True:
            payload = self._request(
                "POST", "/data_sources/{}/query".format(data_source_id), body
            )
            results = payload.get("results", [])
            if not isinstance(results, list):
                raise NotionDataError("Notion query results must be a list")
            request_status = payload.get("request_status")
            if (
                isinstance(request_status, dict)
                and request_status.get("type") == "incomplete"
            ):
                raise NotionDataError("Notion query is incomplete")
            rows.extend(results)
            if not payload.get("has_more"):
                return rows
            cursor = payload.get("next_cursor")
            if not isinstance(cursor, str) or not cursor:
                raise NotionDataError("Notion query has_more without next_cursor")
            body = dict(body)
            body["start_cursor"] = cursor

    def load_mappings(self):
        resource = self.config["mapping"]
        names = resource["properties"]
        mappings = []
        for page in self._query_data_source(resource["data_source_id"]):
            properties = page.get("properties") if isinstance(page, dict) else None
            if not isinstance(properties, dict):
                raise NotionDataError("mapping page has no properties")
            active_property = properties.get(names["active"], {})
            if active_property.get("checkbox") is not True:
                continue
            applicant = _plain_text(properties.get(names["applicant"]))
            people_property = properties.get(names["person"], {})
            people = people_property.get("people")
            if not isinstance(applicant, str) or not applicant.strip():
                raise NotionDataError("active mapping has no applicant title")
            if not isinstance(people, list) or len(people) != 1:
                raise NotionDataError(
                    "active mapping {} must have exactly one person".format(applicant)
                )
            person_id = people[0].get("id") if isinstance(people[0], dict) else None
            person_name = (
                people[0].get("name") if isinstance(people[0], dict) else None
            )
            if not isinstance(person_id, str) or not person_id:
                raise NotionDataError("active mapping has an invalid person")
            if not isinstance(person_name, str) or not person_name.strip():
                raise NotionDataError("active mapping has an invalid person name")
            mappings.append(
                {
                    "applicant": applicant,
                    "person_id": person_id,
                    "person_name": person_name.strip(),
                }
            )
        return mappings

    def load_attendance(self):
        resource = self.config["destination"]
        names = resource["properties"]
        rows = []
        pages = self._query_data_source(resource["data_source_id"])
        for page in pages:
            properties = page.get("properties") if isinstance(page, dict) else None
            page_id = page.get("id") if isinstance(page, dict) else None
            if not isinstance(properties, dict) or not isinstance(page_id, str):
                raise NotionDataError("attendance page is malformed")
            source_property = properties.get(names["source_message_url"])
            if (
                not isinstance(source_property, dict)
                or source_property.get("type") != "url"
                or "url" not in source_property
            ):
                raise NotionDataError("attendance source property must exist and have URL type")
            source_message_url = source_property["url"]
            if source_message_url is None or source_message_url == "":
                # Rows without a source belong to manual calendar use, not this worker.
                continue
            people = properties.get(names["person"], {}).get("people")
            date_value = properties.get(names["date"], {}).get("date")
            title = _plain_text(properties.get(names["title"]))
            time_segment = _select_name(properties.get(names["time_segment"]))
            leave_kind = _select_name(properties.get(names["leave_kind"]))
            if not isinstance(people, list) or len(people) != 1:
                raise NotionDataError(
                    "attendance page {} must have exactly one person".format(page_id)
                )
            person_id = (
                people[0].get("id") if isinstance(people[0], dict) else None
            )
            if not isinstance(person_id, str) or not person_id:
                raise NotionDataError("attendance page has an invalid person")
            if not isinstance(date_value, dict) or not isinstance(
                date_value.get("start"), str
            ):
                raise NotionDataError("attendance page has an invalid date")
            try:
                first = _schedule_value(date_value["start"])
                last = _schedule_value(date_value.get("end") or date_value["start"])
                if type(first) is not type(last) or last < first:
                    raise ValueError("inconsistent date range")
            except (TypeError, ValueError) as exc:
                raise NotionDataError("attendance page has an invalid date range") from exc
            if not isinstance(title, str) or not title:
                raise NotionDataError("attendance page has an invalid title")
            if not isinstance(time_segment, str) or not time_segment:
                raise NotionDataError("attendance page has an invalid time segment")
            if not isinstance(source_message_url, str) or not source_message_url:
                raise NotionDataError("attendance page has an invalid Slack message URL")
            start = date_value["start"]
            rows.append(
                {
                    "page_id": page_id,
                    "title": title,
                    "time_segment": time_segment,
                    "leave_kind": leave_kind,
                    "person_id": person_id,
                    "start_date": start,
                    "end_date": date_value.get("end") or start,
                    "source_message_url": source_message_url,
                    "in_trash": bool(page.get("in_trash", False)),
                }
            )
        return rows

    @staticmethod
    def _date_value(start, end):
        value = {"start": start.isoformat()}
        if end != start:
            value["end"] = end.isoformat()
        return {"date": value}

    def create_attendance(
        self,
        *,
        title,
        time_segment,
        leave_kind,
        start_date,
        end_date,
        person_id,
        source_message_url
    ):
        resource = self.config["destination"]
        names = resource["properties"]
        properties = {
            names["title"]: {
                "title": [
                    {
                        "type": "text",
                        "text": {"content": title},
                    }
                ]
            },
            names["date"]: self._date_value(start_date, end_date),
            names["person"]: {"people": [{"id": person_id}]},
            names["time_segment"]: {"select": {"name": time_segment}},
            names["leave_kind"]: {"select": {"name": leave_kind}},
            names["source_message_url"]: {"url": source_message_url},
        }
        return self._request(
            "POST",
            "/pages",
            {
                "parent": {
                    "type": "data_source_id",
                    "data_source_id": resource["data_source_id"],
                },
                "properties": properties,
            },
        )

    def trash_attendance(self, page_id):
        return self._request(
            "PATCH",
            "/pages/{}".format(page_id),
            {"in_trash": True},
        )

    def update_attendance_projection(self, page_id, title, leave_kind):
        resource = self.config["destination"]
        names = resource["properties"]
        return self._request(
            "PATCH",
            "/pages/{}".format(page_id),
            {
                "properties": {
                    names["title"]: {
                        "title": [
                            {
                                "type": "text",
                                "text": {"content": title},
                            }
                        ]
                    },
                    names["leave_kind"]: {"select": {"name": leave_kind}},
                }
            },
        )


def compute_oldest_ts(checkpoint, now, *, first_run_days):
    """Return the exact exclusive Slack boundary for this run."""
    previous = checkpoint.get("last_processed_message_id")
    if previous is not None:
        return previous
    return "{:.6f}".format(now.timestamp() - first_run_days * 24 * 60 * 60)


def _mapping_index(rows):
    if not isinstance(rows, list):
        raise SyncError("mappings must be a list")
    index = {}
    for row in rows:
        if not isinstance(row, dict):
            raise SyncError("each mapping must be an object")
        applicant = row.get("applicant")
        person_id = row.get("person_id")
        person_name = row.get("person_name")
        try:
            _, key = normalize_applicant(applicant)
        except ParseError as exc:
            raise SyncError("invalid mapping applicant: {}".format(applicant)) from exc
        if not isinstance(person_id, str) or not person_id:
            raise SyncError("mapping {} has no person id".format(applicant))
        if not isinstance(person_name, str) or not person_name.strip():
            raise SyncError("mapping {} has no person name".format(applicant))
        index.setdefault(key, []).append(
            {"person_id": person_id, "person_name": person_name.strip()}
        )
    duplicates = [key for key, people in index.items() if len(people) != 1]
    if duplicates:
        raise SyncError(
            "multiple mappings found; exactly one is required for {}".format(
                duplicates[0]
            )
        )
    return {key: people[0] for key, people in index.items()}


def _display_title(person_name, time_segment, leave_kind):
    if not isinstance(person_name, str) or not person_name.strip():
        raise SyncError("display title requires a person name")
    if not isinstance(time_segment, str) or not time_segment.strip():
        raise SyncError("display title requires a time segment")
    if not isinstance(leave_kind, str) or not leave_kind.strip():
        raise SyncError("display title requires a leave kind")
    return "{} {} {}".format(
        person_name.strip(), time_segment.strip(), leave_kind.strip()
    )


def _title_has_kind(title, base_title):
    return isinstance(title, str) and (
        title == base_title or title.endswith(" {}".format(base_title))
    )


def reconcile_attendance_titles(config, notion, *, apply=False):
    """Repair the materialized title and backfill legacy leave-kind values."""
    mappings = _mapping_index(notion.load_mappings())
    names_by_person_id = {}
    for mapping in mappings.values():
        person_id = mapping["person_id"]
        person_name = mapping["person_name"]
        existing = names_by_person_id.get(person_id)
        if existing is not None and existing != person_name:
            raise SyncError(
                "person {} has conflicting display names".format(person_id)
            )
        names_by_person_id[person_id] = person_name

    attendance_rows = notion.load_attendance()
    if not isinstance(attendance_rows, list):
        raise SyncError("attendance rows must be a list")
    base_titles = tuple(config["sync"].get("titles", {"leave": "휴무", "substitute_leave": "대휴"}).values())
    counts = {
        "scanned": 0,
        "unchanged": 0,
        "would_update": 0,
        "updated": 0,
        "skipped_unmapped": 0,
        "skipped_unknown_title": 0,
    }
    for row in attendance_rows:
        if not isinstance(row, dict):
            raise SyncError("each attendance row must be an object")
        counts["scanned"] += 1
        person_name = names_by_person_id.get(row.get("person_id"))
        if person_name is None:
            counts["skipped_unmapped"] += 1
            continue
        leave_kind = row.get("leave_kind")
        if leave_kind not in base_titles:
            leave_kind = next(
                (
                    candidate
                    for candidate in base_titles
                    if _title_has_kind(row.get("title"), candidate)
                ),
                None,
            )
        if leave_kind is None:
            counts["skipped_unknown_title"] += 1
            continue
        expected = _display_title(
            person_name, row.get("time_segment"), leave_kind
        )
        if row.get("title") == expected and row.get("leave_kind") == leave_kind:
            counts["unchanged"] += 1
            continue
        if apply:
            notion.update_attendance_projection(
                row["page_id"], expected, leave_kind
            )
            counts["updated"] += 1
        else:
            counts["would_update"] += 1
    return {"apply": apply, "counts": counts}


def _slack_url(config, message_ts):
    return "{}/archives/{}/p{}".format(
        config["slack"]["workspace_url"].rstrip("/"),
        config["slack"]["channel_id"],
        message_ts.replace(".", ""),
    )


def _attendance_text(message):
    section_texts = []
    blocks = message.get("blocks")
    if isinstance(blocks, list):
        for block in blocks:
            if not isinstance(block, dict) or block.get("type") != "section":
                continue
            text = block.get("text")
            value = text.get("text") if isinstance(text, dict) else None
            if isinstance(value, str) and value:
                section_texts.append(value)
    if section_texts:
        return "\n".join(section_texts)

    text = message.get("text")
    if not isinstance(text, str):
        raise ParseError("Slack message text is missing")
    return text


def _message_posted_at(message_id, now, timezone_name):
    """Decode a Slack timestamp, retaining compatibility with tiny test IDs."""
    try:
        posted_at = datetime.fromtimestamp(
            float(Decimal(message_id)), tz=ZoneInfo(timezone_name)
        )
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise SyncError("Slack message id is not a valid timestamp") from exc
    # Real Slack timestamps are Unix epoch seconds.  Very small synthetic IDs are
    # useful in tests but cannot carry a meaningful schedule year.
    if posted_at.year < 2000:
        return now
    return posted_at


DEFAULT_EXCLUDED_PHRASES = ("재택근무", "외근", "휴일근로", "휴일근무", "연장근로", "연장근무")
LABOR_PHRASES = ("휴일근로", "휴일근무", "연장근로", "연장근무")


def _attendance_policy(attendance_name, has_substitute, sync_config):
    name = "".join(attendance_name.split())
    replacement = any(phrase in name for phrase in LABOR_PHRASES) and has_substitute
    phrases = sync_config.get("excluded_attendance_name_phrases", DEFAULT_EXCLUDED_PHRASES)
    excluded = not replacement and any("".join(phrase.split()) in name for phrase in phrases)
    return replacement, excluded


def _leave_event(parsed, sync_config):
    replacement, excluded = _attendance_policy(
        parsed.attendance_type, parsed.substitute_start_date is not None, sync_config
    )
    if excluded:
        return None
    if "," in parsed.attendance_type:
        raise DeferredError("attendance name cannot be a Notion Select option (comma)")
    start = parsed.substitute_start_date if replacement else parsed.start_date
    end = parsed.substitute_end_date if replacement else parsed.end_date
    segment = (parsed.substitute_time_segment or "종일") if replacement else parsed.time_segment
    start_time = parsed.substitute_start_time if replacement else parsed.start_time
    end_time = parsed.substitute_end_time if replacement else parsed.end_time
    if start_time is not None:
        zone = ZoneInfo(sync_config["timezone"])
        start = datetime.combine(start, start_time, tzinfo=zone)
        end = datetime.combine(end, end_time, tzinfo=zone)
        def label(clock):
            return clock.isoformat(timespec="seconds" if clock.second else "minutes")
        segment = "{}–{}".format(label(start_time), label(end_time))
    return {"leave_kind": parsed.attendance_type, "time_segment": segment, "start_date": start, "end_date": end}


def _same_schedule(row, event, person_id):
    return (
        row.get("person_id") == person_id
        and row.get("time_segment") == event["time_segment"]
        and row.get("in_trash") is False
        and _schedule_value(row.get("start_date")) == _schedule_value(event["start_date"])
        and _schedule_value(row.get("end_date") or row.get("start_date")) == _schedule_value(event["end_date"])
    )



def _same_calendar_schedule(row, event, person_id, timezone_name):
    if row.get("person_id") != person_id or row.get("in_trash") is not False:
        return False
    values = [_schedule_value(value) for value in (
        row.get("start_date"), row.get("end_date") or row.get("start_date"),
        event["start_date"], event["end_date"],
    )]
    if not any(isinstance(value, datetime) for value in values):
        return False
    def day(value):
        return value.astimezone(ZoneInfo(timezone_name)).date() if isinstance(value, datetime) else value
    return day(values[0]) == day(values[2]) and day(values[1]) == day(values[3])


def _application_identity(parsed, person_id, page_id):
    identity = {
        "attendance_name": parsed.attendance_type,
        "person_id": person_id,
        "start_date": parsed.start_date.isoformat(),
        "end_date": parsed.end_date.isoformat(),
        "time_segment": parsed.time_segment,
        "substitute_start_date": parsed.substitute_start_date.isoformat() if parsed.substitute_start_date else None,
        "substitute_end_date": parsed.substitute_end_date.isoformat() if parsed.substitute_end_date else None,
        "substitute_time_segment": (parsed.substitute_time_segment or "종일") if parsed.substitute_start_date else None,
        "page_id": page_id,
    }
    for name in CLOCK_KEYS:
        clock = getattr(parsed, name)
        if clock is not None:
            identity[name] = clock.isoformat()
    return identity


def _source_timestamp(config, url):
    prefix = "{}/archives/{}/p".format(config["slack"]["workspace_url"].rstrip("/"), config["slack"]["channel_id"])
    if not isinstance(url, str) or not url.startswith(prefix):
        raise DeferredError("application source link is unavailable or outside configured channel")
    digits = url[len(prefix):]
    if re.fullmatch(r"[0-9]{7,}", digits) is None:
        raise DeferredError("application source link has an invalid message id")
    return digits[:-6] + "." + digits[-6:]


class RunLock:
    """Prevent overlapping scheduled runs from processing the same checkpoint."""

    def __init__(self, checkpoint_path):
        checkpoint = Path(checkpoint_path)
        self.path = checkpoint.with_name(checkpoint.name + ".lock")
        self._handle = None

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._handle = self.path.open("a+")
        try:
            fcntl.flock(self._handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (BlockingIOError, OSError) as exc:
            self._handle.close()
            self._handle = None
            raise SyncError("sync lock is held; another run is already running") from exc
        return self

    def __exit__(self, exc_type, exc, traceback):
        if self._handle is not None:
            fcntl.flock(self._handle.fileno(), fcntl.LOCK_UN)
            self._handle.close()
            self._handle = None
        return False


class SyncEngine:
    """Process oldest-to-newest and commit progress after every success."""

    def __init__(self, config, checkpoint_path, slack, notion):
        self.config = config
        self.checkpoint_path = Path(checkpoint_path)
        self.slack = slack
        self.notion = notion

    def run(self, *, dry_run=False, now=None):
        with RunLock(self.checkpoint_path):
            return self._run_locked(dry_run=dry_run, now=now)

    def _parse(self, message, now):
        text = _attendance_text(message)
        attendance_name, has_substitute = inspect_message(text)
        replacement, _ = _attendance_policy(attendance_name, has_substitute, self.config["sync"])
        return parse_message(
            text,
            _message_posted_at(message["ts"], now, self.config["sync"]["timezone"]),
            self.config["slack"]["channel_id"], message["ts"], self.config.get("parser", {}),
            allow_work_duration=replacement,
        )

    def _remember(self, store, parsed, person_id, page_id):
        if not isinstance(page_id, str) or not page_id:
            raise SyncError("Notion application has no page id")
        identity = _application_identity(parsed, person_id, page_id)
        previous = store.data["applications"].get(parsed.source_key)
        if previous is not None and previous != identity:
            raise DeferredError("application source identity conflicts with saved evidence")
        store.data["applications"][parsed.source_key] = identity
        store.save()
        return identity

    def _cancel_target(self, parsed, event, person_id, rows, store, now):
        matches = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            same_projection = _same_schedule(row, event, person_id)
            if not same_projection and not _same_calendar_schedule(row, event, person_id, self.config["sync"]["timezone"]):
                continue
            source_ts = _source_timestamp(self.config, row.get("source_message_url"))
            if Decimal(source_ts) >= Decimal(parsed.source_message_id):
                continue
            source_key = self.config["slack"]["channel_id"] + ":" + source_ts
            identity = store.data["applications"].get(source_key)
            original = None
            if identity is None or not (set(identity) & CLOCK_KEYS):
                source = self.slack.fetch_message(source_ts)
                if source is None:
                    raise DeferredError("application source evidence is unavailable")
                try:
                    original = self._parse(source, now)
                except ParseError as exc:
                    raise DeferredError("application source evidence cannot be parsed") from exc
                if original.action != "apply" or original.applicant_key != parsed.applicant_key:
                    continue
                identity = _application_identity(original, person_id, row.get("page_id"))
                source_event = _leave_event(original, self.config["sync"])
                if source_event is not None and _same_schedule(row, source_event, person_id):
                    identity = self._remember(store, original, person_id, row.get("page_id"))
            if identity["page_id"] != row.get("page_id"):
                raise DeferredError("multiple Notion pages share application source identity")
            expected = _application_identity(parsed, person_id, identity["page_id"])
            if {key: value for key, value in identity.items() if key not in CLOCK_KEYS} != {
                key: value for key, value in expected.items() if key not in CLOCK_KEYS
            }:
                continue
            if set(identity) & CLOCK_KEYS != set(expected) & CLOCK_KEYS:
                raise DeferredError("cancellation clock range lacks exact application evidence")
            if identity != expected:
                continue
            if not same_projection:
                raise DeferredError("application calendar projection requires verified repair")
            matches.append(row)
        if len(matches) > 1:
            raise DeferredError("multiple exact application candidates")
        return matches[0] if matches else None

    def _run_locked(self, *, dry_run=False, now=None):
        if now is None:
            now = datetime.now(timezone.utc).astimezone(ZoneInfo(self.config["sync"]["timezone"]))
        if now.tzinfo is None:
            raise SyncError("now must be timezone-aware")
        checkpoint = load_checkpoint(self.checkpoint_path)
        try:
            store = SyncState(self.checkpoint_path, self.config["slack"]["channel_id"], dry_run=dry_run)
        except StateError as exc:
            raise SyncError(str(exc)) from exc
        oldest = compute_oldest_ts(checkpoint, now, first_run_days=self.config["sync"]["first_run_days"])
        fresh = self.slack.fetch_messages_since(oldest)
        messages = {}
        try:
            for message in fresh:
                message_id = message["ts"]
                if not isinstance(message_id, str) or re.fullmatch(r"[0-9]+\.[0-9]+", message_id) is None:
                    raise ValueError("invalid timestamp")
                if checkpoint.get("last_processed_message_id") is None or Decimal(message_id) > Decimal(oldest):
                    messages[message_id] = message
        except (InvalidOperation, KeyError, TypeError, ValueError) as exc:
            raise SyncError("Slack message has no valid message id") from exc
        unavailable = 0
        for source_key in list(store.data["deferred"]):
            message_id = source_key.split(":", 1)[1]
            if message_id not in messages:
                message = self.slack.fetch_message(message_id)
                if message is None:
                    unavailable += 1
                else:
                    messages[message_id] = message

        mappings = None
        attendance_rows = None
        counts = dict.fromkeys((
            "created", "canceled", "already_processed", "skipped_unmapped", "skipped_non_leave",
            "skipped_no_rest_date", "skipped_missing_application", "would_create", "would_cancel", "deferred",
        ), 0)
        counts["deferred"] = unavailable

        for message_id in sorted(messages, key=Decimal):
            message = messages[message_id]
            source_key = self.config["slack"]["channel_id"] + ":" + message_id
            try:
                intent = store.data["cancellations"].get(source_key)
                if intent is not None:
                    if intent["completed"]:
                        outcome = "already_processed"
                    elif dry_run:
                        outcome = "would_cancel"
                    else:
                        self.notion.trash_attendance(intent["page_id"])
                        intent["completed"] = True
                        store.save()
                        outcome = "canceled"
                else:
                    attendance_name, has_substitute = inspect_message(_attendance_text(message))
                    _, excluded = _attendance_policy(attendance_name, has_substitute, self.config["sync"])
                    if excluded:
                        event = None
                    else:
                        parsed = self._parse(message, now)
                        event = _leave_event(parsed, self.config["sync"])
                    if event is None:
                        name = "".join(attendance_name.split())
                        outcome = "skipped_no_rest_date" if any(phrase in name for phrase in LABOR_PHRASES) else "skipped_non_leave"
                    else:
                        if attendance_rows is None:
                            attendance_rows = self.notion.load_attendance()
                            if not isinstance(attendance_rows, list):
                                raise SyncError("attendance rows must be a list")
                        message_url = _slack_url(self.config, message_id)
                        duplicates = [row for row in attendance_rows if isinstance(row, dict)
                                      and row.get("source_message_url") == message_url]
                        if parsed.action == "apply" and len(duplicates) > 1:
                            raise DeferredError("multiple Notion pages share application source identity")
                        if parsed.action == "apply" and duplicates:
                            row = duplicates[0]
                            if not _same_schedule(dict(row, in_trash=False), event, row.get("person_id")):
                                raise DeferredError("application schedule conflicts with source evidence")
                            self._remember(store, parsed, row["person_id"], row.get("page_id"))
                            outcome = "already_processed"
                        elif parsed.action == "apply" and source_key in store.data["applications"]:
                            outcome = "already_processed"
                        else:
                            if mappings is None:
                                mappings = _mapping_index(self.notion.load_mappings())
                            mapping = mappings.get(parsed.applicant_key)
                            if mapping is None:
                                outcome = "skipped_unmapped"
                            elif parsed.action == "apply":
                                person_id = mapping["person_id"]
                                title = _display_title(mapping["person_name"], event["time_segment"], event["leave_kind"])
                                if dry_run:
                                    page_id = "dry-run:" + message_id
                                    outcome = "would_create"
                                else:
                                    response = self.notion.create_attendance(
                                        title=title, time_segment=event["time_segment"], leave_kind=event["leave_kind"],
                                        start_date=event["start_date"], end_date=event["end_date"],
                                        person_id=person_id, source_message_url=message_url,
                                    )
                                    page_id = (response.get("page_id") or response.get("id")) if isinstance(response, dict) else None
                                    outcome = "created"
                                self._remember(store, parsed, person_id, page_id)
                                attendance_rows.append(dict(
                                    page_id=page_id, person_id=person_id, title=title, leave_kind=event["leave_kind"],
                                    time_segment=event["time_segment"], start_date=event["start_date"].isoformat(),
                                    end_date=event["end_date"].isoformat(), source_message_url=message_url, in_trash=False,
                                ))
                            else:
                                if any(Decimal(source.split(":", 1)[1]) < Decimal(message_id)
                                       for source in store.data["deferred"]):
                                    raise DeferredError("earlier unresolved source may contain another matching application")
                                target = self._cancel_target(parsed, event, mapping["person_id"], attendance_rows, store, now)
                                if target is None:
                                    outcome = "skipped_missing_application"
                                elif dry_run:
                                    target["in_trash"] = True
                                    outcome = "would_cancel"
                                else:
                                    # Persist the exact target before a response can be lost or the checkpoint can fail.
                                    intent = {"page_id": target["page_id"], "completed": False}
                                    store.data["cancellations"][source_key] = intent
                                    store.save()
                                    self.notion.trash_attendance(intent["page_id"])
                                    intent["completed"] = True
                                    store.save()
                                    target["in_trash"] = True
                                    outcome = "canceled"
                store.data["deferred"].pop(source_key, None)
                store.save()
            except (ParseError, DeferredError) as exc:
                store.data["deferred"][source_key] = {"error": str(exc)}
                store.save()
                outcome = "deferred"
            except Exception as exc:
                raise SyncError("failed at message {}: {}".format(message_id, exc)) from exc
            counts[outcome] += 1
            if not dry_run:
                previous = checkpoint.get("last_processed_message_id")
                if previous is None or Decimal(message_id) > Decimal(previous):
                    try:
                        checkpoint = record_success(self.checkpoint_path, message_id, outcome, now=now)
                    except Exception as exc:
                        raise SyncError("failed to save checkpoint at message {}".format(message_id)) from exc

        return {"oldest_exclusive": oldest, "message_count": len(messages), "dry_run": dry_run, "counts": counts}


def _default_paths():
    root = Path(__file__).resolve().parents[1]
    return root / "config" / "config.yaml", root / "state" / "checkpoint.json"


def build_arg_parser():
    config_default, checkpoint_default = _default_paths()
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for command in (
        "status",
        "dry-run",
        "run",
        "preview-titles",
        "reconcile-titles",
    ):
        child = commands.add_parser(command)
        child.add_argument("--config", default=str(config_default))
        child.add_argument("--checkpoint", default=str(checkpoint_default))
    return parser


def resolve_token(api_config, provider, *, environ=None):
    """Resolve one configured API token without ever accepting a literal secret."""
    if environ is None:
        environ = os.environ
    variable = api_config.get("token_env")
    if not isinstance(variable, str) or not variable:
        raise SyncError("{} token environment variable is not configured".format(provider))
    token = environ.get(variable)
    if not isinstance(token, str) or not token.strip():
        raise SyncError(
            "{} token environment variable {} is not set".format(
                provider, variable
            )
        )
    return token.strip()


def load_token_environment(config_path, config, *, environ=None):
    """Load only the configured token names from the co-located .env file."""
    resolved = dict(os.environ if environ is None else environ)
    token_names = {
        config["slack"]["api"]["token_env"],
        config["notion"]["api"]["token_env"],
    }
    env_path = Path(config_path).resolve().parent / ".env"
    try:
        lines = env_path.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return resolved
    except (OSError, UnicodeError) as exc:
        raise SyncError("could not read the co-located .env file") from exc

    for raw_line in lines:
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, value = line.split("=", 1)
        name = name.strip()
        if name not in token_names:
            continue
        if name in resolved:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        if value:
            resolved[name] = value
    return resolved


def _status_result(config, checkpoint):
    return {
        "schema_version": config["schema_version"],
        "channel_id": config["slack"]["channel_id"],
        "mapping_data_source_id": config["notion"]["mapping"]["data_source_id"],
        "destination_data_source_id": config["notion"]["destination"][
            "data_source_id"
        ],
        "last_processed_message_id": checkpoint["last_processed_message_id"],
        "last_success_at": checkpoint["last_success_at"],
        "last_outcome": checkpoint["last_outcome"],
    }


def main(argv=None, *, environ=None, http=None, sleep=None):
    args = build_arg_parser().parse_args(argv)
    config, checkpoint = load_and_validate(args.config, args.checkpoint)
    if args.command == "status":
        result = _status_result(config, checkpoint)
    elif args.command in ("preview-titles", "reconcile-titles"):
        token_environment = load_token_environment(
            args.config, config, environ=environ
        )
        notion_token = resolve_token(
            config["notion"]["api"], "Notion", environ=token_environment
        )
        notion = NotionClient(
            config["notion"], notion_token, http=http, sleep=sleep
        )
        result = reconcile_attendance_titles(
            config, notion, apply=args.command == "reconcile-titles"
        )
    else:
        token_environment = load_token_environment(
            args.config, config, environ=environ
        )
        slack_token = resolve_token(
            config["slack"]["api"], "Slack", environ=token_environment
        )
        notion_token = resolve_token(
            config["notion"]["api"], "Notion", environ=token_environment
        )
        engine = SyncEngine(
            config,
            args.checkpoint,
            SlackClient(config["slack"], slack_token, http=http, sleep=sleep),
            NotionClient(config["notion"], notion_token, http=http, sleep=sleep),
        )
        result = engine.run(dry_run=args.command == "dry-run")
    jsonlib.dump(result, sys.stdout, ensure_ascii=False, indent=2)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (ConfigError, SyncError) as exc:
        print("error: {}".format(exc), file=sys.stderr)
        raise SystemExit(2)
