#!/usr/bin/env python3
"""Where do your Claude Code tokens go? Reads the session files on this computer and adds up the numbers.

  python token_report.py                     all projects, last 30 days
  python token_report.py --days 7            a shorter period
  python token_report.py --project my-app    only projects whose folder name contains "my-app"
  python token_report.py --save report.json  also save the numbers to send to someone

Privacy: it reads message sizes, times and model names. It never prints or saves chat text, file names
or commands. Projects appear as "Project 1", "Project 2"; --names shows real names on screen only.
No network access. Python 3.8+, standard library only. MIT License.
"""
import argparse
import json
import os
import statistics
import sys
import time
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

VERSION = "1.0.0"
PRICES_READ = "2026-12-30"
# USD per million tokens: input, 5-minute cache write, 1-hour cache write, cache read, output.
# Source: platform.claude.com/docs/en/about-claude/pricing. The longest matching name wins.
PRICES = {
    "claude-fable-5-2": (8, 10, 16, .20, 40), "claude-fable-5-1": (10, 12.5, 20, .25, 50),
    "claude-fable-5": (10, 12.5, 20, 1, 50),
    "claude-opus-5-6": (4, 5, 8, .20, 20), "claude-opus-5-5": (4, 5, 8, .20, 20),
    "claude-opus-5": (5, 6.25, 10, .50, 25), "claude-opus-4-8": (5, 6.25, 10, .50, 25),
    "claude-opus-4-7": (5, 6.25, 10, .50, 25), "claude-opus-4-6": (5, 6.25, 10, .50, 25),
    "claude-opus-4-5": (5, 6.25, 10, .50, 25),
    "claude-sonnet-5-6": (2, 2.5, 4, .10, 10), "claude-sonnet-5-5": (2, 2.5, 4, .10, 10),
    "claude-sonnet-5": (2, 2.5, 4, .20, 10), "claude-sonnet-4-6": (3, 3.75, 6, .30, 15),
    "claude-sonnet-4-5": (3, 3.75, 6, .30, 15),
    "claude-haiku-5-5": (.10, .125, .20, .01, .50), "claude-haiku-4-5": (1, 1.25, 2, .10, 5),
}
HAIKU_55_LONG = (.50, .625, 1, .05, 2.50)  # prompts over 100,000 tokens
LARGE = 200_000
LABELS = [("reread", "Re-reading the conversation on every request"),
          ("reload_break", "Reloading an old conversation after a break"),
          ("reload_other", "Reloading for another reason (model switch, settings)"),
          ("new", "New content (your messages, files, command output)"),
          ("output", "Claude's answers"),
          ("subagents", "Subagents")]


def price(model, context):
    if model.startswith("claude-haiku-5-5") and context > 100_000:
        return HAIKU_55_LONG
    match = max((k for k in PRICES if model == k or model.startswith(k + "-20")), key=len, default=None)
    return PRICES.get(match)


def estimate_tokens(text):
    ascii_chars = sum(c < "\x80" for c in text)
    return round(ascii_chars / 4 + (len(text) - ascii_chars) / 2)


def session_events(path):
    """Yields ("compact",) and ("request", id, model, time, usage, cwd, side). Skips everything else."""
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            if '"usage"' not in line and "compact_boundary" not in line:
                continue
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if not isinstance(e, dict):
                continue
            if e.get("subtype") == "compact_boundary":
                yield ("compact",)
                continue
            m = e.get("message")
            if e.get("type") != "assistant" or not isinstance(m, dict) or not isinstance(m.get("usage"), dict):
                continue
            try:
                when = datetime.fromisoformat(e["timestamp"].replace("Z", "+00:00")).timestamp()
            except (KeyError, ValueError, AttributeError):
                continue
            if m.get("id") and isinstance(m.get("model"), str) and m["model"].startswith("claude"):
                yield "request", m["id"], m["model"], when, m["usage"], e.get("cwd"), bool(e.get("isSidechain"))


def requests_of(path):
    """One entry per request: a long answer is stored on several lines, and the last one has the final numbers."""
    order, data = [], {}
    for ev in session_events(path):
        if ev[0] == "compact":
            order.append(None)
            continue
        if ev[1] not in data:
            order.append(ev[1])
            data[ev[1]] = ev
        else:
            data[ev[1]] = data[ev[1]][:4] + (ev[4],) + data[ev[1]][5:]
    return [data[i] if i else None for i in order]


def analyse(root, since=0, only=""):
    seen, total, projects = set(), new_bucket(), defaultdict(new_bucket)
    files = sorted((p for p in root.glob("*/**/*.jsonl") if p.stat().st_mtime >= since), key=lambda p: p.stat().st_mtime)
    for path in files:
        project = path.relative_to(root).parts[0]
        if only.lower() not in project.lower():
            continue
        sub_file = "subagents" in path.relative_to(root).parts
        targets = (total, projects[project])
        last = previous = None
        window, compacted, counted = 3600, False, False
        for ev in requests_of(path):
            if ev is None:
                compacted = True
                continue
            _, rid, model, when, usage, cwd, side = ev
            n = {k: usage.get(k) or 0 for k in ("input_tokens", "cache_creation_input_tokens",
                                                "cache_read_input_tokens", "output_tokens")}
            write, read = n["cache_creation_input_tokens"], n["cache_read_input_tokens"]
            context = n["input_tokens"] + write + read
            split = usage.get("cache_creation") if isinstance(usage.get("cache_creation"), dict) else {}
            hour = min(write, split.get("ephemeral_1h_input_tokens") or 0)
            # A resumed or forked session repeats earlier requests: follow them, count them once.
            if rid not in seen and when >= since and context:
                seen.add(rid)
                rate = price(model, context)
                for b in targets:
                    b["requests"] += 1
                    if not rate:
                        b["unpriced"][model] += 1
                if rate:
                    p_in, p5, p60, p_read, p_out = rate
                    p_write = (hour * p60 + (write - hour) * p5) / write if write else p60
                    cost = Counter(output=n["output_tokens"] * p_out, reread=read * p_read)
                    fresh = n["input_tokens"] * p_in
                    reload = 0
                    if side or sub_file:
                        cost = Counter(subagents=sum(cost.values()) + fresh + write * p_write)
                    else:
                        gap = when - last if last else 0
                        missed = previous and previous > 20_000 and read < previous / 2 and not compacted
                        if missed:
                            reload = min(write, previous)
                            cost["reload_break" if gap > window else "reload_other"] += reload * p_write
                        cost["new"] += fresh + (write - reload) * p_write
                        for b in targets:
                            b["contexts"].append(context)
                            b["above_large"] += max(0, read - LARGE) * p_read
                            if not counted:
                                b["sessions"] += 1
                                if last is None:  # not a resumed or forked one
                                    b["starts"].append(context)
                            if previous and previous > LARGE and gap > 3600:
                                b["long_breaks"] += 1
                                b["long_breaks_reloaded"] += bool(missed)
                            if reload and gap > window:
                                b["break_reload_tokens"].append(reload)
                                b["break_rates"].append(p_write)
                            b["memory_weight"][cwd or ""] += (p_write if not counted or missed or compacted else p_read)
                        counted = True
                    for b in targets:
                        b["cost"].update(cost)
            if not (side or sub_file):
                last, previous, compacted = when, context, False
                window = 3600 if hour or not write else 300
    return total, projects


def new_bucket():
    return {"requests": 0, "sessions": 0, "cost": Counter(), "contexts": [], "starts": [], "above_large": 0.0,
            "long_breaks": 0, "long_breaks_reloaded": 0, "break_reload_tokens": [], "break_rates": [],
            "memory_weight": Counter(), "unpriced": Counter()}


def memory_cost(bucket):
    """Share of today's root CLAUDE.md, as if it always had its current size. Only its length is used."""
    total = 0
    for cwd, weight in bucket["memory_weight"].items():
        for name in ("CLAUDE.md", ".claude/CLAUDE.md"):
            path = Path(cwd) / name if cwd else None
            if path and path.is_file():
                total += estimate_tokens(path.read_bytes().decode("utf-8", "replace")) * weight
                break
    return total


def summarise(bucket):
    cost = sum(bucket["cost"].values())
    if not cost:
        return None
    start = statistics.median(bucket["starts"]) if bucket["starts"] else 0
    avoidable = sum(max(0, t - start) * r for t, r in zip(bucket["break_reload_tokens"], bucket["break_rates"]))
    pct = lambda x: round(100 * x / cost, 1)  # noqa: E731
    return {
        "sessions": bucket["sessions"], "requests": bucket["requests"],
        "list_price_usd": round(cost / 1e6, 2),
        "share_percent": {k: pct(bucket["cost"][k]) for k, _ in LABELS},
        "typical_context_tokens": round(statistics.median(bucket["contexts"])) if bucket["contexts"] else 0,
        "typical_start_tokens": round(start),
        "breaks_over_1h_in_large_sessions": bucket["long_breaks"],
        "of_which_fully_reloaded": bucket["long_breaks_reloaded"],
        "claude_md_percent_estimate": pct(memory_cost(bucket)),
        "upper_limit_percent": {"fresh_session_after_a_break": pct(avoidable),
                                "keep_context_under_200k": pct(bucket["above_large"])},
        "requests_without_a_known_price": sum(bucket["unpriced"].values()),
    }


def advice(s):
    share, limit, tips = s["share_percent"], s["upper_limit_percent"], []
    if limit["fresh_session_after_a_break"] >= 10:
        tips.append("After a break of more than an hour, start a new session with a short handover note, or let Claude Code "
                    "compact while you are away: check that `idleCompaction` is not false and the computer stays awake.")
    if limit["keep_context_under_200k"] >= 10:
        tips.append("Your sessions run large. Use /clear between tasks, or a smaller window such as /autocompact 300k.")
    if s["typical_start_tokens"] > 60_000:
        tips.append("Sessions start heavy, before any work. Run /context and turn off MCP servers and plugins you do not use.")
    if s["claude_md_percent_estimate"] >= 5:
        tips.append("CLAUDE.md is a real part of the cost here. Run `python hygiene.py split`.")
    if share["subagents"] >= 25:
        tips.append("Subagents use a lot. Give simple ones a smaller model.")
    return tips or ["Nothing stands out. Shortening CLAUDE.md can still help Claude follow it."]


def show(s, title):
    print(f"\n{title}: {s['sessions']} sessions, {s['requests']:,} requests")
    for key, label in LABELS:
        value = s["share_percent"][key]
        print(f"  {value:5.1f}%  {'#' * round(value / 2.5):<24} {label}")
    print(f"  Typical context per request: {s['typical_context_tokens']:,} tokens; a session starts at {s['typical_start_tokens']:,}")
    if s["breaks_over_1h_in_large_sessions"]:
        print(f"  Breaks over 1 hour in sessions above {LARGE:,} tokens: {s['breaks_over_1h_in_large_sessions']}, "
              f"fully reloaded: {s['of_which_fully_reloaded']}")
    print(f"  CLAUDE.md at its current size: about {s['claude_md_percent_estimate']}% (already inside the lines above)")


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(prog="token_report.py", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--days", type=float, default=30, help="how far back to look (default 30, 0 = everything)")
    ap.add_argument("--project", default="", help="only folders whose name contains this")
    ap.add_argument("--names", action="store_true", help="show project folder names on screen")
    ap.add_argument("--save", metavar="FILE", help="save the numbers as JSON (never with names)")
    ap.add_argument("--folder", help=argparse.SUPPRESS)
    args = ap.parse_args(argv)
    root = Path(args.folder) if args.folder else Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "projects"
    if not root.is_dir():
        print(f"Stopped: no Claude Code sessions found in {root}", file=sys.stderr)
        return 2
    total, projects = analyse(root, time.time() - args.days * 86400 if args.days > 0 else 0, args.project)
    whole = summarise(total)
    if not whole:
        print("No requests with a known price in this period.")
        return 0
    ranked = sorted(((sum(b["cost"].values()), name, summarise(b)) for name, b in projects.items()), key=lambda x: -x[0])
    ranked = [(name, s) for _, name, s in ranked if s]
    show(whole, "All projects")
    for i, (name, s) in enumerate(ranked[:5] if len(ranked) > 1 else [], 1):
        show(s, name if args.names else f"Project {i}")
    print("\nWhere to start")
    for tip in advice(whole):
        print("  - " + tip)
    limit = whole["upper_limit_percent"]
    print(f"\nUpper limits, not promises: fresh session after a break {limit['fresh_session_after_a_break']}%, "
          f"context kept under {LARGE:,} tokens {limit['keep_context_under_200k']}%. They overlap and ignore the cost of the change.")
    print(f"Shares are weighted with API list prices read on {PRICES_READ}. Subscription limits may count differently.")
    if whole["requests_without_a_known_price"]:
        print(f"Left out: {whole['requests_without_a_known_price']} request(s) from models without a known price.")
    if args.save:
        out = {"token_report": VERSION, "days": args.days, "prices_read": PRICES_READ, "all": whole,
               "projects": [s for _, s in ranked]}
        Path(args.save).write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")
        print(f"Saved: {args.save} (numbers only)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
