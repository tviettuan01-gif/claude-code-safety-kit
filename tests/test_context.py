"""Tests for context_check.py and the trim_output.py hook. Run: python -m unittest discover tests"""
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

KIT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(KIT))
import context_check as cc  # noqa: E402
import hygiene  # noqa: E402

HOOK = KIT / ".claude/hooks/trim_output.py"
trim = cc.trim_hook()
LOG = "\n".join(["start"] + [f"tests/test_{i}.py::test_case PASSED [{i // 4}%]" for i in range(400)]
                + ["DeprecationWarning: old call", "detail of the warning"]
                + [f"tests/test_{i}.py::test_more PASSED" for i in range(100)] + ["500 passed in 3.2s"])


class Folder(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()


class Trim(Folder):
    def run_hook(self, command="pytest -v", stdout=LOG, *args, **more):
        data = {"tool_name": "Bash", "tool_input": {"command": command}, "tool_use_id": "toolu_1", "cwd": str(self.root),
                "tool_response": {"stdout": stdout, "stderr": "", "interrupted": False, "isImage": False, "extra": 1}, **more}
        env = {**os.environ, "CLAUDE_PROJECT_DIR": str(self.root)}
        p = subprocess.run([sys.executable, str(HOOK), *args], input=json.dumps(data).encode(), capture_output=True, env=env)
        self.assertEqual(p.returncode, 0, p.stderr)
        return json.loads(p.stdout)["hookSpecificOutput"]["updatedToolOutput"] if p.stdout else None

    def test_keeps_what_matters_and_the_full_copy(self):
        new = self.run_hook()
        self.assertLess(len(new["stdout"]), len(LOG) / 4)
        for text in ("start", "DeprecationWarning: old call", "detail of the warning", "500 passed", "lines left out",
                     "Full output: .claude/command-output/toolu_1.txt"):
            self.assertIn(text, new["stdout"])
        self.assertEqual(set(new), {"stdout", "stderr", "interrupted", "isImage", "extra"})
        self.assertEqual((self.root / ".claude/command-output/toolu_1.txt").read_bytes().decode(), LOG)
        self.assertEqual((self.root / ".claude/command-output/.gitignore").read_text(), "*\n")

    def test_leaves_these_alone(self):
        self.assertIsNone(self.run_hook(stdout="short"))
        self.assertIsNone(self.run_hook("cat test.log"))
        self.assertIsNone(self.run_hook(stdout="\n".join(f"error {i} in some file" for i in range(500))))
        self.assertIsNone(self.run_hook(tool_name="Read"))
        self.assertIsNone(self.run_hook(tool_response="Exit code 1"))
        self.assertIsNone(self.run_hook("pytest", LOG, "--wrong"))
        self.assertFalse((self.root / ".claude").exists())

    def test_which_commands(self):
        for yes in ("npm test", "cd app && npm run build", "CI=1 npx jest --ci 2>&1", "python -m pytest -q", "npm ci && npm test",
                    "python3 -m unittest discover tests", "cargo test", "make", "pip install -r requirements.txt", "./gradlew build"):
            self.assertTrue(trim.is_noisy(yes), yes)
        for no in ("cat pytest.ini", "npm test | grep x", "npm test && cat out.txt", "grep pytest .", "make-something", "git log",
                   "npm test > out.txt", "npm run deploy", "pytest $(cat list)", "", None, "echo hi"):
            self.assertFalse(trim.is_noisy(no), no)

    def test_colours_and_progress_bars(self):
        self.assertEqual(trim.clean("\x1b[32mok\x1b[0m\r\n10%\r50%\r100%\nend"), ["ok", "100%", "end"])

    def test_harmless_words(self):
        self.assertFalse(trim.important("found 0 vulnerabilities"))
        self.assertTrue(trim.important("0 errors, 3 warnings"))
        self.assertFalse(trim.important("test_error_page PASSED"))

    def test_only_the_newest_copies_stay(self):
        for i in range(25):
            trim.save(self.root, f"t{i}", "x")
        self.assertEqual(len(list((self.root / ".claude/command-output").glob("*.txt"))), 20)

    def test_installed_only_when_asked(self):
        with contextlib.redirect_stdout(io.StringIO()):
            hygiene.main(["hooks", str(self.root), "--apply"])
            self.assertNotIn("trim_output", (self.root / ".claude/settings.json").read_text())
            hygiene.main(["hooks", str(self.root), "--trim-output", "--apply"])
        data = json.loads((self.root / ".claude/settings.json").read_text())
        self.assertEqual(data["hooks"]["PostToolUse"][0]["matcher"], "Bash|PowerShell")
        self.assertTrue((self.root / ".claude/hooks/trim_output.py").is_file())
        self.assertEqual({f["level"] for f in hygiene.Audit(self.root).run().findings} - {"info"}, set())


def attach(**a):
    return {"type": "attachment", "timestamp": "2026-12-01T00:00:00Z", "attachment": a}


def answer(*content, size=50_000):
    return {"type": "assistant", "message": {"model": "claude-opus-5-6", "content": list(content), "usage": {"input_tokens": size}}}


def call(name, id="1", **given):
    return {"type": "tool_use", "id": id, "name": name, "input": given}


START = [
    attach(type="prompt_snapshot", systemPrompt=["p" * 4000]),
    attach(type="instructions", files=[{"path": "x", "content": "m" * 8000}]),
    attach(type="skill_listing", names=["a", "a:b", "mine", "typed"],
           content="- a: one\n- a:b: two\n- mine: " + "d" * 400 + "\nsecond line\n- typed: three"),
    attach(type="deferred_tools_delta", addedLines=["WebSearch", "mcp__plugin_a_srv__x", "mcp__0123__q", "mcp__db__q", "mcp__idle__q", "mcp__ccd_x__y"]),
    attach(type="mcp_instructions_delta", addedNames=["0123", "plugin:a:srv"],
           addedBlocks=['## 0123\nThis connector is named "Mail", whatever', "## plugin:a:srv\nhello"]),
]


class Context(Folder):
    def put(self, name, *entries):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(e if isinstance(e, str) else json.dumps(e) for e in entries), encoding="utf-8")

    def summary(self):
        return cc.summarise(*cc.scan(self.root))

    def unused(self):
        return {key for key, _ in self.summary()["unused"]}

    def test_parts_add_up(self):
        self.put("p/a.jsonl", *START, answer())
        s = self.summary()
        self.assertEqual((s["parts"]["prompt"], s["parts"]["memory"]), (1000, 2000))
        self.assertEqual(sum(s["parts"].values()) + s["rest"], 50_000)

    def test_unused_items(self):
        self.put("p/a.jsonl", *START, answer())
        self.assertEqual(self.unused(), {("plugin", "a"), ("connector", "Mail"), ("server", "db"), ("server", "idle"),
                                         ("skill", "a"), ("skill", "mine"), ("skill", "typed")})

    def test_every_kind_of_use_counts(self):
        typed = {"type": "user", "message": {"content": "<command-name>/typed</command-name>"}}
        self.put("p/a.jsonl", *START, answer(call("Skill", skill="mine")), typed, answer(call("ReadMcpResourceTool", server="0123")))
        self.put("p/a/subagents/b.jsonl", answer(call("mcp__db__q")))
        self.put("p/c.jsonl", answer(call("mcp__plugin_a_srv__x")))
        self.assertEqual(self.unused(), {("server", "idle"), ("skill", "a")})

    def test_removed_items_are_not_reported(self):
        self.put("p/0.jsonl", *START, answer())
        for i in range(cc.RECENT):
            self.put(f"p/{i + 1}.jsonl", {**attach(type="instructions", files=[]), "timestamp": "2026-12-02T00:00:00Z"}, answer())
        self.assertEqual(self.unused(), set())

    def test_output_kinds(self):
        def done(id, result):
            return {"type": "user", "toolUseResult": result, "message": {"content": [{"type": "tool_result", "tool_use_id": id}]}}
        ok = {"stdout": LOG, "stderr": ""}
        self.put("p/a.jsonl", *START, answer(call("Bash", "1", command="cd x && pytest"), call("Bash", "2", command="S=1; cat f"),
                                             call("Bash", "3", command="npm test")),
                 done("1", ok), done("2", ok), done("3", "Error: Exit code 1"))
        out = self.summary()["output"]
        self.assertEqual(set(out), {"tests, builds, installs", "reading files", "failed commands"})
        self.assertGreater(out["tests, builds, installs"]["trimmed"], len(LOG) * .7)
        self.assertNotIn("trimmed", out["reading files"])

    def test_hook_already_active(self):
        short = {"stdout": "x\n[Shortened by trim_output.py. Full output: y]", "stderr": ""}
        self.put("p/a.jsonl", *START, answer(call("Bash", "1", command="pytest")),
                 {"type": "user", "toolUseResult": short, "message": {"content": [{"type": "tool_result", "tool_use_id": "1"}]}})
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            cc.show(self.summary())
        self.assertIn("is active: it shortened 1", out.getvalue())
        self.assertNotIn("Not worth", out.getvalue())

    def test_broken_lines_and_unknown_shapes(self):
        self.put("p/a.jsonl", "{broken", "[1]", attach(type="skill_listing", names=5, content=None),
                 attach(type="deferred_tools_delta", addedLines="x"), attach(type="new thing"),
                 {"type": "user", "message": {"content": ["x", {"text": 5}]}}, answer())
        self.assertEqual(self.summary()["sessions"], 1)

    def test_saved_file_has_no_names(self):
        self.put("PRIVATE-project/a.jsonl", *START, answer())
        out, target = io.StringIO(), self.root / "out.json"
        with contextlib.redirect_stdout(out):
            self.assertEqual(cc.main(["--folder", str(self.root), "--days", "0", "--save", str(target)]), 0)
        self.assertIn("Mail", out.getvalue())
        self.assertNotIn("PRIVATE", out.getvalue())
        saved = target.read_text()
        for name in ("Mail", "mine", "idle", "PRIVATE"):
            self.assertNotIn(name, saved)
        self.assertEqual(json.loads(saved)["unused"]["server"]["count"], 2)

    def test_no_sessions(self):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(cc.main(["--folder", str(self.root)]), 0)
            self.assertEqual(cc.main(["--folder", str(self.root / "none")]), 2)


if __name__ == "__main__":
    unittest.main()
