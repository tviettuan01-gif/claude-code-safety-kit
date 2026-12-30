#!/usr/bin/env python3
"""Keeps the thread of a long session: through a compaction, and into a fresh session.

One script for four events:
  PreCompact        tells the summary what to keep, with the list of files edited so far
  Stop              when the conversation has grown a lot, asks Claude once to write a short handover note
  SessionStart      new session: points to recent notes; after a compaction: brings this session's note back;
                    reopened session: tells you how much an old conversation costs to reload
  UserPromptSubmit  only with --pause: holds your first message after a break of over an hour in a large
                    conversation, so you can choose a fresh session; send it again to continue

  --at TOKENS     a conversation counts as large from here (default 150000)
  --step TOKENS   growth before the note is asked for again (default 100000)
  --pause         see above; do not use it in a project with /loop or scheduled prompts

Every session has its own note in docs/claude/handover/ (ignored by git), so parallel sessions do not
overwrite each other. Unexpected input: it stays silent. No network access. Stdlib only.
"""
import argparse
import json
import os
import re
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

FOLDER = "docs/claude/handover"
BREAK = 3600
MAX_NOTE = 6000
EDIT_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}
FROM_ELSEWHERE = re.compile(r"<(?:cross-session-message|agent-message|task-notification|side-sessions-event|ci-monitor-event)\b")
KEEP = """Keep these in the summary, as exact as they were said:
- what the user wants in the end, and every rule, correction or limit the user gave
- decisions, each with its reason, and what was tried and rejected
- what is finished and checked, what is finished but not checked, and what is still open
- the next concrete step
- exact names, paths, numbers, commands and error messages that are still needed
Leave out long command output and file contents: they can be read again."""
NOTE = """Write it for someone who has not seen this conversation, in at most 60 lines: a title line (# what this work is about), \
the goal, the user's rules, what is done and checked, what is open, decisions with reasons, dead ends, the next step, files that matter. \
Rewrite the whole note, do not append. No passwords, keys or personal data."""


def seconds(stamp):
    return datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()


def read_session(transcript):
    """([(time, context tokens)], [(time, edited path)]). A compaction empties the context and the edits."""
    sizes, edits = [], []
    with open(transcript, encoding="utf-8", errors="replace") as f:
        for line in f:
            if '"usage"' not in line and "compact_boundary" not in line:
                continue
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if not isinstance(e, dict) or e.get("isSidechain"):
                continue
            if e.get("subtype") == "compact_boundary":
                sizes.append((seconds(e["timestamp"]), 0))
                edits = []
                continue
            m = e.get("message")
            if e.get("type") != "assistant" or not isinstance(m, dict) or not isinstance(m.get("usage"), dict):
                continue
            when = seconds(e["timestamp"])
            size = sum(m["usage"].get(k) or 0 for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))
            if size:
                sizes.append((when, size))
            for b in m.get("content") if isinstance(m.get("content"), list) else []:
                if isinstance(b, dict) and b.get("type") == "tool_use" and b.get("name") in EDIT_TOOLS:
                    given = b.get("input") or {}
                    edits.append((when, given.get("file_path") or given.get("notebook_path") or ""))
    return sizes, edits


def growth(sizes, since):
    """Tokens added after a moment, compactions included."""
    total = before = 0
    for when, size in sizes:
        if when > since:
            total += max(0, size - before)
        before = size
    return total


def later_work(sizes, saved):
    """Tokens of work after a note was saved. The first request after it only confirms the note."""
    after = [when for when, _ in sizes if when > saved]
    return growth(sizes, after[0]) if after else 0


def ago(when):
    minutes = max(0, time.time() - when) / 60
    if minutes < 90:
        return f"{round(minutes)} minutes ago"
    return f"{round(minutes / 60)} hours ago" if minutes < 48 * 60 else f"{round(minutes / 1440)} days ago"


def note_path(root, session):
    return root / FOLDER / (re.sub(r"[^\w-]", "", session)[:8] + ".md")


def marker(session, name):
    """A small file outside the project that remembers what was already asked in this session."""
    return Path(tempfile.gettempdir()) / ("claude-handover-" + re.sub(r"[^\w-]", "", session) + "-" + name)


def before_compaction(data, root, args):
    _, edits = read_session(data["transcript_path"])
    names = []
    for _, name in reversed(edits):
        path = (root / name).resolve()
        shown = path.relative_to(root).as_posix() if root in path.parents else path.name
        if name and shown not in names:
            names.append(shown)
    print(KEEP)
    if names:
        print(f"Files changed with the edit tools, newest first (list them, and add files written by shell commands): {', '.join(names[:40])}"
              + (f" and {len(names) - 40} more" if len(names) > 40 else ""))


def after_turn(data, root, args):
    if data.get("stop_hook_active"):
        return
    sizes, _ = read_session(data["transcript_path"])
    if not sizes or sizes[-1][1] < args.at:
        return
    note, asked = note_path(root, data["session_id"]), marker(data["session_id"], "asked")
    last = max([p.stat().st_mtime for p in (note, asked) if p.exists()] or [0])
    if growth(sizes, last) < args.step:
        return
    asked.write_text("")  # before asking: a note that is never written must not be asked for every turn
    note.parent.mkdir(parents=True, exist_ok=True)
    ignore = note.parent / ".gitignore"
    if not ignore.exists():
        ignore.write_text("*\n", encoding="utf-8")
    print(json.dumps({"decision": "block", "reason":
                      f"This conversation is at {sizes[-1][1]:,} tokens. Save a handover note in {FOLDER}/{note.name} now, so the work can "
                      f"continue in a fresh session. {NOTE} Then end your turn with one line that says the note is saved."}))


def session_start(data, root, args):
    source, note = data.get("source"), note_path(root, data["session_id"])
    if source == "compact":
        if note.is_file():
            text = note.read_text(encoding="utf-8", errors="replace")[:MAX_NOTE]
            context(f"Your handover note for this session, saved {ago(note.stat().st_mtime)}. "
                    f"Where it differs from the summary, the newer one is right:\n\n{text}")
    elif source in ("startup", "clear"):
        week = time.time() - 7 * 86400
        notes = sorted((p for p in (root / FOLDER).glob("*.md") if p.stat().st_mtime > week), key=lambda p: -p.stat().st_mtime)
        if notes:
            lines = [f"- {FOLDER}/{p.name}, {ago(p.stat().st_mtime)}: {title(p)}{outdated(p, data)}" for p in notes[:5]]
            context("Handover notes from earlier sessions. If the user wants to continue one of these, read that file first and "
                    "check its claims against the project. Otherwise ignore them.\n" + "\n".join(lines))
    elif source in ("resume", "fork") and not args.pause:
        size = data.get("context_tokens") or 0
        if data.get("prompt_cache_likely_expired") and size >= args.at:
            usd = data.get("estimated_cache_write_usd")
            price = f" (about ${usd:.2f} at API prices)" if isinstance(usd, (int, float)) else ""
            print(json.dumps({"systemMessage": f"This conversation has {size:,} tokens and its cache has expired: your next message loads "
                                               f"all of it again{price}. {choices(root, data)}"}))


def title(path):
    with open(path, encoding="utf-8", errors="replace") as f:
        return next((line.strip("# \r\n")[:120] for line in f if line.strip("# \r\n")), "no title")


def outdated(note, data):
    """A warning when the session that wrote the note went on working afterwards."""
    try:
        for log in Path(data["transcript_path"]).parent.glob(note.stem + "*.jsonl"):
            more = later_work(read_session(log)[0], note.stat().st_mtime)
            if more > 1000:
                return f" (that session went on for about {more:,} tokens after saving it: open points may be done already)"
    except (OSError, KeyError, ValueError):
        pass
    return ""


def context(text):
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": text}}))


def choices(root, data):
    note = note_path(root, data["session_id"])
    if not note.is_file():
        return "For a different task, start a new session instead. There is no handover note for this one yet."
    sizes, _ = read_session(data["transcript_path"])
    saved = note.stat().st_mtime
    newer = later_work(sizes, saved)
    return (f'Cheaper: start a new session and write "continue from {FOLDER}/{note.name}". The note was saved {ago(saved)}'
            + (f"; about {newer:,} tokens of work after it are not in it." if newer > 1000 else "."))


def before_prompt(data, root, args):
    prompt = re.sub(r"^\s*(?:<system-reminder>.*?</system-reminder>\s*)+", "", data.get("prompt") or "", flags=re.S)
    # Commands, messages from the app or other sessions, and prompts with images are never held back.
    if not args.pause or not prompt.strip() or prompt.lstrip()[0] in "/<!#" or data.get("attachments") or FROM_ELSEWHERE.search(prompt[:2000]):
        return
    sizes, _ = read_session(data["transcript_path"])
    if not sizes or sizes[-1][1] < args.at or time.time() - sizes[-1][0] < BREAK:
        return
    held = marker(data["session_id"], "held")
    if held.exists() and held.read_text() == str(sizes[-1][0]):
        return  # sent again: go on
    held.write_text(str(sizes[-1][0]))
    print(json.dumps({"decision": "block", "reason":
                      f"Paused once, nothing was sent. This conversation has {sizes[-1][1]:,} tokens and was last used {ago(sizes[-1][0])}, "
                      f"so your message would probably load all of it again. {choices(root, data)} To continue here, send your message again."}))


EVENTS = {"PreCompact": before_compaction, "Stop": after_turn, "SessionStart": session_start, "UserPromptSubmit": before_prompt}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--at", type=int, default=150_000)
    ap.add_argument("--step", type=int, default=100_000)
    ap.add_argument("--pause", action="store_true")
    args = ap.parse_args()
    data = json.loads(sys.stdin.buffer.read().decode("utf-8"))
    root = Path(os.environ.get("CLAUDE_PROJECT_DIR") or data["cwd"]).resolve()
    EVENTS[data["hook_event_name"]](data, root, args)


if __name__ == "__main__":
    try:
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8")
        main()
    except (Exception, SystemExit):  # exit code 2 would block a prompt or a compaction
        pass
    sys.exit(0)
