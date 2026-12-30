"""Tests for token_report.py with made-up sessions. Run: python -m unittest discover tests"""
import contextlib
import io
import json
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import token_report as tr  # noqa: E402

T0 = 1_790_000_000


def request(rid, minute, write=0, read=0, out=0, new=0, model="claude-opus-5-6", hour=True, **more):
    stamp = datetime.fromtimestamp(T0 + minute * 60, timezone.utc).isoformat().replace("+00:00", "Z")
    usage = {"input_tokens": new, "output_tokens": out, "cache_creation_input_tokens": write, "cache_read_input_tokens": read,
             "cache_creation": {"ephemeral_1h_input_tokens": write if hour else 0, "ephemeral_5m_input_tokens": 0 if hour else write}}
    return {"type": "assistant", "timestamp": stamp, "message": {"id": rid, "model": model, "usage": usage,
            "content": [{"type": "text", "text": "PRIVATE-CHAT"}]}, "cwd": "/PRIVATE/path", **more}


class Report(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def put(self, name, *entries):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(e if isinstance(e, str) else json.dumps(e) for e in entries), encoding="utf-8")

    def cost(self):
        return {k: round(v / 1e6, 6) for k, v in tr.analyse(self.root)[0]["cost"].items() if v}

    def test_prices(self):
        self.put("p/a.jsonl", request("1", 0, write=100_000, out=1000), request("2", 1, write=1000, read=100_000))
        self.assertEqual(self.cost(), {"new": .8 + .008, "output": .02, "reread": .02})

    def test_five_minute_cache(self):
        self.put("p/a.jsonl", request("1", 0, write=100_000, hour=False), request("2", 10, write=101_000, hour=False))
        self.assertEqual(self.cost(), {"new": round(.5 + .005, 6), "reload_break": .5})

    def test_break_reload_and_its_limit(self):
        self.put("p/a.jsonl", request("1", 0, write=50_000), request("2", 1, write=250_000, read=50_000),
                 request("3", 120, write=301_000))
        s = tr.summarise(tr.analyse(self.root)[0])
        self.assertEqual((s["breaks_over_1h_in_large_sessions"], s["of_which_fully_reloaded"]), (1, 1))
        self.assertAlmostEqual(s["upper_limit_percent"]["fresh_session_after_a_break"], 100 * 2.0 / (.4 + 2 + .01 + 2.408), places=1)

    def test_compaction_is_not_a_reload(self):
        self.put("p/a.jsonl", request("1", 0, write=300_000), {"type": "system", "subtype": "compact_boundary"}, request("2", 90, write=60_000))
        self.assertNotIn("reload_break", self.cost())

    def test_model_switch_is_another_reason(self):
        self.put("p/a.jsonl", request("1", 0, write=100_000), request("2", 1, write=100_000, model="claude-sonnet-5-6"))
        self.assertEqual(self.cost()["reload_other"], .4)

    def test_same_request_is_counted_once(self):
        first = request("1", 0, write=100_000, out=5)
        self.put("p/a.jsonl", first, request("1", 0, write=100_000, out=1000))
        self.put("p/b.jsonl", first)  # a forked session repeats it
        total = tr.analyse(self.root)[0]
        self.assertEqual((total["requests"], total["sessions"]), (1, 1))

    def test_subagents_are_separate(self):
        self.put("p/a.jsonl", request("1", 0, write=100_000))
        self.put("p/s/subagents/x.jsonl", request("2", 0, write=100_000, isSidechain=True))
        self.assertEqual(self.cost(), {"new": .8, "subagents": .8})

    def test_unknown_model_and_garbage(self):
        self.put("p/a.jsonl", "{broken usage", "[]", request("1", 0, write=1000, model="claude-future-9"), request("2", 1, write=1000))
        s = tr.summarise(tr.analyse(self.root)[0])
        self.assertEqual((s["requests"], s["requests_without_a_known_price"]), (2, 1))

    def test_price_lookup(self):
        self.assertEqual(tr.price("claude-haiku-4-5-20251001", 0), tr.PRICES["claude-haiku-4-5"])
        self.assertIsNone(tr.price("claude-opus-5-9", 0))
        self.assertEqual(tr.price("claude-haiku-5-5", 150_000), tr.HAIKU_55_LONG)

    def test_nothing_private_is_printed_or_saved(self):
        self.put("PRIVATE-project/a.jsonl", request("1", 0, write=100_000))
        self.put("PRIVATE-other/a.jsonl", request("2", 0, write=100_000))
        out = self.root / "r.json"
        with contextlib.redirect_stdout(io.StringIO()) as screen:
            code = tr.main(["--folder", str(self.root), "--days", "0", "--save", str(out)])
        self.assertEqual(code, 0)
        text = screen.getvalue().replace(str(out), "") + out.read_text(encoding="utf-8")
        self.assertIn("Project 1", text)
        self.assertNotIn("PRIVATE", text)


if __name__ == "__main__":
    unittest.main()
