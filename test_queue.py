import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import turnpike


class QueueTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.db = self.folder / "bus #1.db"
        self.cli("create", "demo", "--goal", "test queue")

    def cli(self, *args, code=0):
        result = subprocess.run([sys.executable, turnpike.__file__, *args],
                                env=dict(os.environ, TURNPIKE_DB=str(self.db), PYTHONUTF8="1"),
                                capture_output=True, encoding="utf8")
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        return result.stdout

    def queue(self):
        return json.loads(self.cli("my-queue", "demo", "--as", "reader", "--json"))

    def test_poll_without_write_or_ack(self):
        self.cli("create", "other", "--goal", "isolation")
        for project, who, title in [("demo", "reader", "one"), ("demo", "reader", "two"),
                                    ("demo", "reader", "three"), ("demo", "reader", "closed"),
                                    ("demo", "peer", "theirs"), ("other", "reader", "elsewhere")]:
            self.cli("task-add", project, title, "--as", "lead", "--assignee", who,
                     "--detail", "full requirements")
        for number, state in enumerate(("doing", "blocked", "done"), 2):
            self.cli("task-update", str(number), "--as", "lead", "--status", state)
        for project in ("demo", "other"):
            self.cli("post", project, project, "--as", "lead", "--kind", "directive")
        first = self.queue()
        self.assertEqual(["one", "two", "three"], [r["title"] for r in first["tasks"]])
        self.assertEqual(["demo"], [r["body"] for r in first["directives"]])
        self.assertIn("full requirements", self.cli("my-queue", "demo", "--as", "reader"))
        with patch.object(turnpike, "DB_PATH", self.db), patch.object(turnpike, "connect",
                side_effect=AssertionError("write connection")), patch.object(turnpike, "emit") as out:
            turnpike.main(["my-queue", "demo", "--as", "reader", "--json"])
            self.assertEqual(first, out.call_args.args[0])
        self.cli("pull", "demo", "--as", "reader")
        self.assertFalse(self.queue()["directives"])
        self.assertEqual(first["tasks"], self.queue()["tasks"])

    def test_writes_do_not_skip_waiting_mail(self):
        self.cli("post", "demo", "read me", "--as", "lead", "--kind", "directive")
        self.cli("post", "demo", "progress", "--as", "reader")
        self.cli("task-add", "demo", "work", "--as", "reader")
        self.assertEqual(["read me"], [r["body"] for r in self.queue()["directives"]])

    def test_drop_is_idempotent_and_visible_to_watchers(self):
        drop = self.folder / "handoff.json"
        source = "https://example.org/pull/1#comment-5"
        data = dict(project="demo", body="Ready", source=source)
        drop.write_text(json.dumps(data), encoding="utf8")
        cmd = ("ingest", "demo", "--inbox", str(self.folder), "--json")
        self.assertEqual(1, json.loads(self.cli(*cmd))["imported"])
        self.assertEqual(0, json.loads(self.cli(*cmd))["imported"])
        messages = json.loads(self.cli("pull", "demo", "--as", "reader", "--json"))["new_messages"]
        self.assertEqual(1, len(messages))
        self.assertEqual("handoff", messages[0]["kind"])
        self.assertEqual("handoff-inbox", messages[0]["author"])
        self.assertIn(source, messages[0]["body"])
        self.assertEqual(messages, json.loads(self.cli("log", "demo", "--json")))
        for change in [dict(body="conflict"), dict(kind="directive"), dict(author="lead"),
                       dict(source="file:///x"), dict(project="other"), dict(body=" ")]:
            drop.write_text(json.dumps(dict(data, **change)), encoding="utf8")
            self.assertTrue(json.loads(self.cli(*cmd, code=1))["errors"])
        drop.write_text("{", encoding="utf8")
        (self.folder / "next.json").write_text(json.dumps(dict(data, source=source+"1")), encoding="utf8")
        self.assertEqual(1, json.loads(self.cli(*cmd, code=1))["imported"])


if __name__ == "__main__":
    unittest.main()
