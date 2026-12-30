"""Tests for the handover.py hook with made-up sessions. Run: python -m unittest discover tests"""
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path

KIT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(KIT))
import hygiene  # noqa: E402

HOOK = KIT / ".claude/hooks/handover.py"
SESSION = "0123abcd-1111-2222"


def stamp(minutes_ago):
    return datetime.fromtimestamp(time.time() - minutes_ago * 60, timezone.utc).isoformat().replace("+00:00", "Z")


def turn(minutes_ago, size, *edited, **more):
    return {"type": "assistant", "timestamp": stamp(minutes_ago), "message": {
        "usage": {"cache_read_input_tokens": size}, "content": [{"type": "tool_use", "name": "Edit", "input": {"file_path": e}} for e in edited]}, **more}


def compacted(minutes_ago):
    return {"type": "system", "subtype": "compact_boundary", "timestamp": stamp(minutes_ago)}


class Handover(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / "project"
        self.temp = Path(tmp.name).resolve() / "temp"
        self.root.mkdir()
        self.temp.mkdir()
        self.log = self.temp / "session.jsonl"
        self.note = self.root / "docs/claude/handover/0123abcd.md"
        self.log.write_text("")

    def session(self, *entries):
        self.log.write_text("{broken\n" + "\n".join(json.dumps(e) for e in entries), encoding="utf-8")

    def save_note(self, text="# Shop prices\nNext: tax\n", minutes_ago=0, path=None):
        path = path or self.note
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        os.utime(path, (time.time() - minutes_ago * 60,) * 2)

    def run_hook(self, event, *args, **more):
        data = {"hook_event_name": event, "session_id": SESSION, "transcript_path": str(self.log), "cwd": str(self.root), **more}
        env = {**os.environ, "CLAUDE_PROJECT_DIR": str(self.root), "TMPDIR": str(self.temp), "TEMP": str(self.temp), "TMP": str(self.temp)}
        p = subprocess.run([sys.executable, str(HOOK), *args], input=json.dumps(data).encode(), capture_output=True, env=env)
        self.assertEqual(p.returncode, 0, p.stderr)
        return p.stdout.decode("utf-8")

    def test_summary_gets_rules_and_files(self):
        self.session(turn(9, 1000, str(self.root / "old.py")), compacted(8), turn(7, 1000, str(self.root / "src/a.py"), "/elsewhere/b.py"),
                     turn(6, 1000, "src/c.py"), turn(5, 1000, "src/a.py"))
        out = self.run_hook("PreCompact", trigger="auto")
        self.assertIn("decisions, each with its reason", out)
        self.assertIn("src/a.py, src/c.py, b.py", out)
        self.assertNotIn("old.py", out)

    def test_note_is_asked_for_once(self):
        self.session(turn(5, 60_000), turn(4, 160_000))
        out = json.loads(self.run_hook("Stop"))
        self.assertEqual(out["decision"], "block")
        self.assertIn("docs/claude/handover/0123abcd.md", out["reason"])
        self.assertEqual((self.note.parent / ".gitignore").read_text(), "*\n")
        self.assertEqual(self.run_hook("Stop"), "")  # never written: still no nagging

    def test_note_is_asked_for_again_after_growth(self):
        self.save_note(minutes_ago=10)
        self.session(turn(20, 160_000), turn(5, 250_000))
        self.assertEqual(self.run_hook("Stop"), "")
        self.session(turn(20, 160_000), turn(5, 261_000))
        self.assertIn("block", self.run_hook("Stop"))

    def test_growth_counts_through_a_compaction(self):
        self.save_note(minutes_ago=10)
        self.session(turn(20, 160_000), compacted(9), turn(8, 40_000), turn(5, 155_000))
        self.assertIn("block", self.run_hook("Stop"))

    def test_note_not_asked_for(self):
        self.session(turn(5, 140_000))
        self.assertEqual(self.run_hook("Stop"), "")
        self.session(turn(5, 200_000), compacted(4))
        self.assertEqual(self.run_hook("Stop"), "")
        self.session(turn(5, 200_000))
        self.assertEqual(self.run_hook("Stop", stop_hook_active=True), "")
        self.assertFalse((self.root / "docs").exists())

    def test_note_returns_after_compaction(self):
        self.assertEqual(self.run_hook("SessionStart", source="compact"), "")
        self.save_note("# Giá\n" + "x" * 9000)
        text = json.loads(self.run_hook("SessionStart", source="compact"))["hookSpecificOutput"]["additionalContext"]
        self.assertIn("# Giá", text)
        self.assertLess(len(text), 6500)

    def test_new_session_gets_a_pointer_only(self):
        self.assertEqual(self.run_hook("SessionStart", source="startup"), "")
        self.save_note()
        self.save_note("# Too old\n", 60 * 24 * 9, self.note.with_name("old.md"))
        for source in ("startup", "clear"):
            text = json.loads(self.run_hook("SessionStart", source=source))["hookSpecificOutput"]["additionalContext"]
            self.assertIn("0123abcd.md, 0 minutes ago: Shop prices", text)
            self.assertNotIn("Next: tax", text)
            self.assertNotIn("Too old", text)

    def test_pointer_warns_when_work_went_on(self):
        self.save_note(minutes_ago=10)
        own = self.log.with_name(SESSION + ".jsonl")
        def pointer(*entries):
            own.write_text("\n".join(json.dumps(e) for e in entries))
            return self.run_hook("SessionStart", source="clear")
        self.assertNotIn("went on", pointer(turn(11, 90_000), turn(9, 91_200)))  # only confirms the note
        self.assertIn("went on for about 2,100 tokens", pointer(turn(11, 90_000), turn(9, 91_000), turn(8, 93_100)))

    def test_reopened_session_shows_the_cost(self):
        old = dict(source="resume", context_tokens=353_000, prompt_cache_likely_expired=True, estimated_cache_write_usd=2.8)
        self.assertIn("353,000 tokens", self.run_hook("SessionStart", **old))
        self.assertIn("$2.80", self.run_hook("SessionStart", **old))
        self.assertEqual(self.run_hook("SessionStart", **{**old, "context_tokens": 50_000}), "")
        self.assertEqual(self.run_hook("SessionStart", **{**old, "prompt_cache_likely_expired": False}), "")
        self.assertEqual(self.run_hook("SessionStart", "--pause", **old), "")  # the pause says it instead

    def test_pause_holds_the_message_once(self):
        self.session(turn(200, 100_000), turn(189, 101_000), turn(180, 301_000))
        self.save_note(minutes_ago=190)
        out = json.loads(self.run_hook("UserPromptSubmit", "--pause", prompt="<system-reminder>\nx\n</system-reminder>\nnext step"))
        self.assertEqual(out["decision"], "block")
        self.assertIn('continue from docs/claude/handover/0123abcd.md', out["reason"])
        self.assertIn("about 200,000 tokens of work after it", out["reason"])
        self.assertEqual(self.run_hook("UserPromptSubmit", "--pause", prompt="next step"), "")

    def test_pause_lets_these_through(self):
        self.session(turn(180, 300_000))
        self.assertEqual(self.run_hook("UserPromptSubmit", prompt="hi"), "")
        for prompt in ("/clear", "<task-notification>", "Another session sent a message:\n<cross-session-message from=\"x\">hi", "! ls", " "):
            self.assertEqual(self.run_hook("UserPromptSubmit", "--pause", prompt=prompt), "", prompt)
        self.assertEqual(self.run_hook("UserPromptSubmit", "--pause", prompt="see", attachments=[{"type": "image"}]), "")
        for entries in ([turn(30, 300_000)], [turn(180, 90_000)], [turn(180, 300_000), compacted(170)]):
            self.session(*entries)
            self.assertEqual(self.run_hook("UserPromptSubmit", "--pause", prompt="hi"), "")

    def test_never_fails(self):
        self.assertEqual(self.run_hook("Stop", "--wrong"), "")
        self.assertEqual(self.run_hook("Unknown"), "")
        self.assertEqual(self.run_hook("PreCompact", transcript_path="missing"), "")

    def test_installed_only_when_asked(self):
        def install(*args):
            with contextlib.redirect_stdout(io.StringIO()):
                hygiene.main(["hooks", str(self.root), "--apply", *args])
            return json.loads((self.root / ".claude/settings.json").read_text())["hooks"]
        self.assertNotIn("handover", json.dumps(install()))
        hooks = install("--handover")
        self.assertEqual({e for e in hooks if "handover.py" in json.dumps(hooks[e])}, {"PreCompact", "Stop", "SessionStart"})
        self.assertEqual(install("--pause")["UserPromptSubmit"][0]["hooks"][0]["args"][1:], ["--pause"])
        self.assertEqual({f["level"] for f in hygiene.Audit(self.root).run().findings} - {"info"}, set())


if __name__ == "__main__":
    unittest.main()
