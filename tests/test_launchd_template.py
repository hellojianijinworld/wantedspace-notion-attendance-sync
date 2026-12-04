"""Validate the portable job without installing or starting a launchd service."""
import html
import json
import os
import plistlib
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / "ops" / "launchd" / "org.example.wantedspace-attendance-sync.plist.example"


def rendered_job(private_root):
    values = {
        "__SERVICE_USER__": "attendance-test-user",
        "__PYTHON_EXECUTABLE__": sys.executable,
        "__CODE_ROOT__": str(ROOT),
        "__PRIVATE_ROOT__": str(private_root),
    }
    text = TEMPLATE.read_text(encoding="utf-8")
    for placeholder, value in values.items():
        text = text.replace(placeholder, html.escape(value))
    return plistlib.loads(text.encode("utf-8"))


class LaunchDaemonTemplateTests(unittest.TestCase):
    def test_prepared_job_is_disabled_non_root_with_private_paths_and_ten_minute_interval(self):
        job = rendered_job(Path("/private/attendance-runtime"))
        self.assertNotEqual(job["UserName"], "root")
        self.assertTrue(job["Disabled"])
        self.assertFalse(job["RunAtLoad"])
        self.assertFalse(job["KeepAlive"])
        self.assertEqual(job["StartInterval"], 600)
        self.assertNotIn("StartCalendarInterval", job)
        self.assertEqual(job["Umask"], 0o077)
        self.assertEqual(job["EnvironmentVariables"], {"PYTHONDONTWRITEBYTECODE": "1"})
        args = job["ProgramArguments"]
        self.assertEqual(args[:4], [sys.executable, "-B", str(ROOT / "scripts" / "sync.py"), "run"])
        self.assertEqual(args[4:], ["--config", "/private/attendance-runtime/config/config.yaml",
                                    "--checkpoint", "/private/attendance-runtime/state/checkpoint.json"])
        self.assertEqual(job["WorkingDirectory"], str(ROOT))
        for key in ("StandardOutPath", "StandardErrorPath"):
            self.assertTrue(job[key].startswith("/private/attendance-runtime/logs/"))

    def test_rendered_cli_accepts_external_paths_and_status_requires_no_tokens_or_network(self):
        with tempfile.TemporaryDirectory() as temp:
            private = Path(temp) / "private & separated runtime"
            (private / "config").mkdir(parents=True)
            (private / "state").mkdir()
            (private / "config" / "config.yaml").write_bytes((ROOT / "config" / "config.example.yaml").read_bytes())
            (private / "config" / ".env").write_bytes(b"NOTION_API_KEY=\xff")
            (private / "state" / "checkpoint.json").write_bytes((ROOT / "state" / "checkpoint.example.json").read_bytes())
            job = rendered_job(private)
            args = job["ProgramArguments"]
            args[3] = "status"
            result = subprocess.run(args, cwd=job["WorkingDirectory"], capture_output=True, text=True,
                                    env={"PATH": os.defpath, **job["EnvironmentVariables"]}, timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIsNone(json.loads(result.stdout)["last_processed_message_id"])
            self.assertNotIn("token", result.stdout.lower())
