import json
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import scripts.manage_checkpoint as checkpoint


def initial_state(last_message_id=None):
    return {
        "schema_version": 2,
        "last_processed_message_id": last_message_id,
        "last_success_at": None,
        "last_outcome": None,
    }


class CheckpointTests(unittest.TestCase):
    def write_state(self, root, last_message_id=None):
        path = Path(root) / "checkpoint.json"
        path.write_text(
            json.dumps(initial_state(last_message_id)), encoding="utf-8"
        )
        return path

    def test_each_success_is_persisted_immediately_and_atomically(self):
        with tempfile.TemporaryDirectory() as temp:
            path = self.write_state(temp, "100.000001")
            original = path.read_bytes()
            real_replace = os.replace
            observed = []

            def inspect_replace(source, destination):
                source = Path(source)
                destination = Path(destination)
                observed.append((source, destination))
                self.assertEqual(destination, path)
                self.assertEqual(source.parent, path.parent)
                self.assertNotEqual(source, path)
                self.assertEqual(path.read_bytes(), original)
                real_replace(source, destination)

            now = datetime(2026, 7, 19, 1, 2, 3, tzinfo=timezone.utc)
            with patch(
                "scripts.manage_checkpoint.os.replace", side_effect=inspect_replace
            ) as replace:
                result = checkpoint.record_success(
                    path, "100.000002", "created", now=now
                )

            replace.assert_called_once()
            self.assertEqual(len(observed), 1)
            self.assertEqual(result["last_processed_message_id"], "100.000002")
            self.assertEqual(result["last_outcome"], "created")
            self.assertEqual(result["last_success_at"], now.isoformat())
            self.assertEqual(checkpoint.load_checkpoint(path), result)
            self.assertEqual([item.name for item in Path(temp).iterdir()], [path.name])

    def test_duplicate_message_id_can_be_recorded_as_success(self):
        with tempfile.TemporaryDirectory() as temp:
            path = self.write_state(temp, "100.000002")
            result = checkpoint.record_success(
                path,
                "100.000002",
                "already_processed",
                now=datetime(2026, 7, 19, tzinfo=timezone.utc),
            )
            self.assertEqual(result["last_processed_message_id"], "100.000002")
            self.assertEqual(result["last_outcome"], "already_processed")

    def test_older_or_invalid_message_id_never_overwrites_state(self):
        invalid_ids = ("99.999999", "NaN", "Infinity", "1", "1.", ".1", "1e3")
        for message_id in invalid_ids:
            with self.subTest(message_id=message_id), tempfile.TemporaryDirectory() as temp:
                path = self.write_state(temp, "100.000002")
                original = path.read_bytes()
                with self.assertRaises((ValueError, checkpoint.CheckpointError)):
                    checkpoint.record_success(
                        path,
                        message_id,
                        "created",
                        now=datetime(2026, 7, 19, tzinfo=timezone.utc),
                    )
                self.assertEqual(path.read_bytes(), original)


if __name__ == "__main__":
    unittest.main()
