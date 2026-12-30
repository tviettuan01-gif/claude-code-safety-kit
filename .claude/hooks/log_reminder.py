#!/usr/bin/env python3
"""Stop hook: if Claude edited project files this turn but did not update the log, remind it once.

Arguments: files that count as the log, relative to the project. Default: CLAUDE.md, CHANGELOG.md
and any .md file under docs/claude/ except handover notes.

It compares the log's modification time with the start of the turn, so it does not matter how the
log was written (Edit tool, shell or script). `stop_hook_active` guarantees one reminder, no loop.
On anything unexpected it stays silent. Stdlib only.
"""
import json
import os
import sys
from datetime import datetime
from pathlib import Path

EDIT_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}


def log_files(root, names):
    if names:
        return [root / n for n in names]
    return [root / "CLAUDE.md", root / ".claude" / "CLAUDE.md", root / "CHANGELOG.md", 
            *(p for p in root.glob("docs/claude/**/*.md") if p.parent.name != "handover")]


def last_turn(transcript):
    """(start time, edited paths) since the last message the user typed."""
    start, edited = None, []
    with open(transcript, encoding="utf-8", errors="replace") as f:
        for line in f:
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if not isinstance(entry, dict) or entry.get("isSidechain") or entry.get("isMeta"):
                continue
            message = entry.get("message")
            content = message.get("content") if isinstance(message, dict) else None
            blocks = [b for b in content if isinstance(b, dict)] if isinstance(content, list) else []
            if entry.get("type") == "user" and not any(b.get("type") == "tool_result" for b in blocks):
                start, edited = entry.get("timestamp"), []
            elif entry.get("type") == "assistant":
                for b in blocks:
                    if b.get("type") == "tool_use" and b.get("name") in EDIT_TOOLS:
                        tin = b.get("input") or {}
                        edited.append(tin.get("file_path") or tin.get("notebook_path") or "")
    return start, edited


def main():
    data = json.load(sys.stdin)
    if data.get("stop_hook_active"):
        return
    root = Path(os.environ.get("CLAUDE_PROJECT_DIR") or data["cwd"]).resolve()
    start, edited = last_turn(data["transcript_path"])
    if not start:
        return
    inside = []
    for name in filter(None, edited):
        path = (root / name).resolve()
        if root in path.parents:
            inside.append(path.relative_to(root).as_posix())
    if not inside:
        return
    began = datetime.fromisoformat(start.replace("Z", "+00:00")).timestamp()
    logs = [p for p in log_files(root, sys.argv[1:]) if p.is_file()]
    if any(p.stat().st_mtime >= began - 1 for p in logs):
        return
    where = sys.argv[1] if len(sys.argv) > 1 else "CLAUDE.md or the changelog"
    print(json.dumps({"decision": "block", "reason":
                      f"You edited {', '.join(sorted(set(inside))[:5])} but {where} was not updated this turn. "
                      "If there is a decision, rule or result worth keeping, record it briefly now. "
                      "Dated history belongs in the log, not in the rules part of CLAUDE.md. "
                      "If not, just say that nothing needs recording."}))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        pass  # a reminder must never break a session
    sys.exit(0)
