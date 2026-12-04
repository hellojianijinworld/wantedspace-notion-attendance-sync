import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

import scripts.sync as sync


SKILL_ROOT = Path(sync.__file__).resolve().parents[1]


def configured_files(root):
    config = json.loads(
        (SKILL_ROOT / "config" / "config.example.yaml").read_text(encoding="utf-8")
    )
    config["slack"]["api"]["token_env"] = "SLACK_BOT_TOKEN"
    config["notion"]["api"]["token_env"] = "NOTION_API_KEY"

    config_path = root / "config" / "config.yaml"
    checkpoint_path = root / "state" / "checkpoint.json"
    config_path.parent.mkdir(parents=True, exist_ok=True)
    checkpoint_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_text(
        json.dumps(config, ensure_ascii=False), encoding="utf-8"
    )
    checkpoint_path.write_text(
        json.dumps(
            {
                "schema_version": 2,
                "last_processed_message_id": None,
                "last_success_at": None,
                "last_outcome": None,
            }
        ),
        encoding="utf-8",
    )
    return config_path, checkpoint_path


class DotEnvLoadingTests(unittest.TestCase):
    @staticmethod
    def write_env(root, content, *, binary=False):
        path = root / "config" / ".env"
        path.parent.mkdir(parents=True, exist_ok=True)
        if binary:
            path.write_bytes(content)
        else:
            path.write_text(content, encoding="utf-8")

    def invoke(self, command, root, *, environ):
        config_path, checkpoint_path = configured_files(root)
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            result = sync.main(
                [
                    command,
                    "--config",
                    str(config_path),
                    "--checkpoint",
                    str(checkpoint_path),
                ],
                environ=environ,
            )
        return result, stdout.getvalue()

    def test_dry_run_loads_known_tokens_from_config_dotenv(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            self.write_env(
                root,
                "SLACK_BOT_TOKEN=slack-from-dotenv\n"
                "NOTION_API_KEY=notion-from-dotenv\n",
            )

            with (
                patch.object(sync, "SlackClient") as slack_client,
                patch.object(sync, "NotionClient") as notion_client,
                patch.object(sync, "SyncEngine") as engine,
            ):
                engine.return_value.run.return_value = {
                    "dry_run": True,
                    "message_count": 0,
                }
                result, output = self.invoke("dry-run", root, environ={})

            self.assertEqual(result, 0)
            self.assertNotIn("slack-from-dotenv", output)
            self.assertNotIn("notion-from-dotenv", output)
            self.assertEqual(slack_client.call_args.args[1], "slack-from-dotenv")
            self.assertEqual(notion_client.call_args.args[1], "notion-from-dotenv")

    def test_process_environment_takes_precedence_over_dotenv(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            self.write_env(
                root,
                "SLACK_BOT_TOKEN=slack-from-dotenv\n"
                "NOTION_API_KEY=notion-from-dotenv\n",
            )
            environ = {
                "SLACK_BOT_TOKEN": "slack-from-process",
                "NOTION_API_KEY": "notion-from-process",
            }

            with (
                patch.object(sync, "SlackClient") as slack_client,
                patch.object(sync, "NotionClient") as notion_client,
                patch.object(sync, "SyncEngine") as engine,
            ):
                engine.return_value.run.return_value = {"dry_run": True}
                self.invoke("dry-run", root, environ=environ)

            self.assertEqual(slack_client.call_args.args[1], "slack-from-process")
            self.assertEqual(notion_client.call_args.args[1], "notion-from-process")
            self.assertEqual(
                environ,
                {
                    "SLACK_BOT_TOKEN": "slack-from-process",
                    "NOTION_API_KEY": "notion-from-process",
                },
            )

    def test_blank_process_environment_is_not_overridden_by_dotenv(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            self.write_env(
                root,
                "SLACK_BOT_TOKEN=slack-from-dotenv\n"
                "NOTION_API_KEY=notion-from-dotenv\n",
            )
            environ = {"SLACK_BOT_TOKEN": "", "NOTION_API_KEY": ""}

            with self.assertRaisesRegex(sync.SyncError, "SLACK_BOT_TOKEN"):
                self.invoke("dry-run", root, environ=environ)

            self.assertEqual(
                environ, {"SLACK_BOT_TOKEN": "", "NOTION_API_KEY": ""}
            )

    def test_blank_malformed_and_unknown_entries_are_ignored_without_leaking(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            unknown_secret = "must-never-appear"
            self.write_env(
                root,
                "\n"
                "# comment\n"
                "SLACK_BOT_TOKEN=\n"
                "export NOTION_API_KEY=not-a-simple-entry\n"
                "MALFORMED_LINE\n"
                "UNKNOWN_TOKEN={}\n".format(unknown_secret),
            )
            environ = {"SLACK_BOT_TOKEN": "slack-from-process"}

            with self.assertRaises(sync.SyncError) as caught:
                self.invoke("dry-run", root, environ=environ)

            self.assertIn("NOTION_API_KEY", str(caught.exception))
            self.assertNotIn(unknown_secret, str(caught.exception))
            self.assertEqual(environ, {"SLACK_BOT_TOKEN": "slack-from-process"})

    def test_status_does_not_read_or_require_dotenv_secrets(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            # Invalid UTF-8 proves status does not even try to parse the secret file.
            self.write_env(root, b"SLACK_BOT_TOKEN=\xff\xfe\n", binary=True)

            result, output = self.invoke("status", root, environ={})

            self.assertEqual(result, 0)
            status = json.loads(output)
            self.assertEqual(status["channel_id"], "<attendance-channel-id>")
            self.assertNotIn("token", output.lower())


if __name__ == "__main__":
    unittest.main()
