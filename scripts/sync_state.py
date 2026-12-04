"""Minimal, atomic source identities and retry intents beside the checkpoint."""
import json
import re
from datetime import date
from pathlib import Path

try:
    from .manage_checkpoint import _write_checkpoint
    from .parse_message import _parse_clock_pair
except ImportError:
    from manage_checkpoint import _write_checkpoint
    from parse_message import _parse_clock_pair


class StateError(ValueError):
    """Stored identity or retry state is unsafe to use."""


IDENTITY_KEYS = {
    "attendance_name", "person_id", "start_date", "end_date", "time_segment",
    "substitute_start_date", "substitute_end_date", "substitute_time_segment", "page_id",
}


CLOCK_KEYS = {"start_time", "end_time", "substitute_start_time", "substitute_end_time"}


def _identity_valid(value):
    if (not isinstance(value, dict) or not IDENTITY_KEYS.issubset(value)
            or set(value) - IDENTITY_KEYS - CLOCK_KEYS):
        return False
    if not all(isinstance(value[key], str) and value[key].strip()
               for key in ("attendance_name", "person_id", "page_id")):
        return False
    if value["time_segment"] not in ("종일", "오전", "오후"):
        return False
    try:
        start, end = (date.fromisoformat(value[key]) for key in ("start_date", "end_date"))
        if end < start:
            return False
        replacement = [value[key] for key in (
            "substitute_start_date", "substitute_end_date", "substitute_time_segment")]
        if any(item is not None for item in replacement):
            first, last, segment = replacement
            if date.fromisoformat(last) < date.fromisoformat(first):
                return False
            if segment not in ("종일", "오전", "오후"):
                return False
        _parse_clock_pair(value, "start_time", "end_time", start, end)
        first = date.fromisoformat(value["substitute_start_date"]) if value["substitute_start_date"] else None
        last = date.fromisoformat(value["substitute_end_date"]) if value["substitute_end_date"] else None
        _parse_clock_pair(value, "substitute_start_time", "substitute_end_time", first, last)
    except (TypeError, ValueError):
        return False
    return True


class SyncState:
    def __init__(self, checkpoint_path, channel_id, *, dry_run=False):
        checkpoint = Path(checkpoint_path)
        self.path = checkpoint.with_name(checkpoint.name + ".sync-state.json")
        self.dry_run = dry_run
        try:
            self.data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            self.data = {"schema_version": 1, "applications": {}, "cancellations": {}, "deferred": {}}
        except (OSError, ValueError) as exc:
            raise StateError("could not read sync state") from exc
        self._validate(channel_id)

    def _validate(self, channel_id):
        data = self.data
        if not isinstance(data, dict) or set(data) != {"schema_version", "applications", "cancellations", "deferred"}:
            raise StateError("invalid sync state object")
        if data["schema_version"] != 1:
            raise StateError("invalid sync state schema")
        for collection in ("applications", "cancellations", "deferred"):
            values = data[collection]
            if not isinstance(values, dict):
                raise StateError("invalid sync state collection")
            for source, value in values.items():
                if not isinstance(source, str) or re.fullmatch(re.escape(channel_id) + r":[0-9]+\.[0-9]+", source) is None:
                    raise StateError("invalid sync state source")
                if collection == "applications":
                    valid = _identity_valid(value)
                elif collection == "cancellations":
                    valid = (isinstance(value, dict) and set(value) == {"page_id", "completed"}
                             and isinstance(value["page_id"], str) and bool(value["page_id"].strip())
                             and type(value["completed"]) is bool)
                else:
                    valid = (isinstance(value, dict) and set(value) == {"error"}
                             and isinstance(value["error"], str) and bool(value["error"]))
                if not valid:
                    raise StateError("invalid sync state record")

    def save(self):
        if not self.dry_run:
            _write_checkpoint(self.path, self.data)
