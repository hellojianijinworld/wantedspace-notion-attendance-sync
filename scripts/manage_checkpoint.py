"""Small, atomic checkpoint store for sequential message processing."""

import json
import os
import re
import tempfile
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path


SLACK_TIMESTAMP_RE = re.compile(r"^[0-9]+\.[0-9]+$")


class CheckpointError(ValueError):
    """Raised when checkpoint state is malformed or would move backwards."""


def _timestamp_decimal(value: str) -> Decimal:
    if not isinstance(value, str) or SLACK_TIMESTAMP_RE.fullmatch(value) is None:
        raise CheckpointError("message id must be a Slack timestamp")
    try:
        parsed = Decimal(value)
    except InvalidOperation as exc:
        raise CheckpointError("message id must be a Slack timestamp") from exc
    if not parsed.is_finite():
        raise CheckpointError("message id must be a finite Slack timestamp")
    return parsed


def load_checkpoint(path: Path) -> dict:
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise CheckpointError("could not load checkpoint: {}".format(exc)) from exc
    if not isinstance(value, dict):
        raise CheckpointError("checkpoint must be an object")
    return value


def _write_checkpoint(path: Path, value: dict) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=str(path.parent),
            prefix=".{}-".format(path.name),
            suffix=".tmp",
            delete=False,
        ) as temporary:
            temporary_path = Path(temporary.name)
            json.dump(value, temporary, ensure_ascii=False, indent=2)
            temporary.write("\n")
            temporary.flush()
            os.fsync(temporary.fileno())
        os.replace(temporary_path, path)
    except BaseException:
        if temporary_path is not None:
            try:
                temporary_path.unlink()
            except FileNotFoundError:
                pass
        raise


def record_success(
    path: Path,
    message_id: str,
    outcome: str,
    *,
    now: datetime = None,
) -> dict:
    """Persist one successful outcome before the next message is attempted."""
    current = _timestamp_decimal(message_id)
    if not isinstance(outcome, str) or not outcome.strip():
        raise CheckpointError("outcome must be a non-empty string")
    checkpoint = load_checkpoint(path)
    if checkpoint.get("schema_version") != 2:
        raise CheckpointError("checkpoint schema_version must be 2")
    previous_raw = checkpoint.get("last_processed_message_id")
    if previous_raw is not None and current < _timestamp_decimal(previous_raw):
        raise CheckpointError("message id is older than the checkpoint")
    if now is None:
        now = datetime.now(timezone.utc)
    if now.tzinfo is None:
        raise CheckpointError("now must be timezone-aware")

    updated = {
        "schema_version": 2,
        "last_processed_message_id": message_id,
        "last_success_at": now.isoformat(),
        "last_outcome": outcome,
    }
    _write_checkpoint(Path(path), updated)
    return updated
