#!/usr/bin/env python3
"""Stop hook: keeps CLAUDE.md under a size limit, so it does not grow back after a cleanup.

  --limit BYTES   size limit (default 20000)
  --keep N        newest log entries that stay in CLAUDE.md (default 10)
  --auto          first move older dated log entries to docs/claude/archive/ by itself

Under the limit it does nothing. Over the limit, if CLAUDE.md was changed this turn, it asks Claude once to
move detail out. With --auto it moves whole dated entries from log sections only, after checking that every
line survives; the archive is written before CLAUDE.md. Unexpected input: it stays silent. Stdlib only.
"""
import argparse
import json
import os
import re
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

LOG_TITLE = re.compile(r"\b(?:change ?log|history|journal|work log|progress|session notes|release notes|archive|done|log)\b"
                       r"|nhật ký|lịch sử|đã xong|journal de bord|historial|registro|verlauf", re.I)
KEEP_TITLE = re.compile(r"\b(?:rules?|commands?|conventions?|must|never|always|security|safety|important|overview|goals?|decisions?)\b"
                        r"|quy tắc|lệnh|mục tiêu|lằn ranh|bắt buộc|quyết định", re.I)
ENTRY = re.compile(r"(?:[-*+] |#{3,6} |\d+\. )[\s*_~\[(]*(?:(\d{4})-(\d{1,2})-(\d{1,2})|(\d{1,2})[-/.](\d{1,2})(?:[-/.](\d{2,4}))?)(?![\d.])")
FOLDER = "docs/claude/archive"


def newest_last(matches):
    """True or False from the order of the dates, None when it cannot be told."""
    pairs = [(int(m[4]), int(m[5])) for m in matches if m[4]]
    month_first = any(b > 12 for _, b in pairs) and not any(a > 12 for a, _ in pairs)
    dates = []
    for m in matches:
        if m[1]:
            dates.append((int(m[1]), int(m[2]), int(m[3])))
        else:
            day, month = (int(m[5]), int(m[4])) if month_first else (int(m[4]), int(m[5]))
            dates.append((int(m[6]) % 100 + 2000 if m[6] else None, month, day))
    votes = 0
    for a, b in zip(dates, dates[1:]):
        a, b = (a, b) if a[0] and b[0] else (a[1:], b[1:])
        votes += (b > a) - (b < a)
    return None if votes == 0 else votes > 0


def slug(title):
    return re.sub(r"[^\w]+", "-", title.lower()).strip("-_")[:50].rstrip("-") or "log"


def plan(body, keep=10):
    """(new body, [(title, archive name, moved text, newest last, entries)]). Works on "\\n" line endings."""
    lines, fence, heads, entries = body.split("\n"), None, [], {}
    for i, line in enumerate(lines):
        mark = re.match(r" {0,3}(`{3,}|~{3,})", line)
        if fence:
            if mark and mark[1][0] == fence[0] and len(mark[1]) >= len(fence) and not line.strip(" `~"):
                fence = None
            continue
        if mark:
            fence = mark[1]
            continue
        head = re.match(r"(#{1,2})\s+(.*?)\s*#*\s*$", line)
        if head:
            heads.append((i, head[2]))
        elif ENTRY.match(line):
            entries[i] = ENTRY.match(line)
    drop, notes, moved, used = set(), {}, [], set()
    for n, (start, title) in enumerate(heads):
        end = heads[n + 1][0] if n + 1 < len(heads) else len(lines)
        if not LOG_TITLE.search(title) or KEEP_TITLE.search(title):
            continue
        at = [i for i in entries if start < i < end]
        if len(at) <= keep or len({lines[i][0] for i in at}) > 1:
            continue  # short, or lists mixed with headings: leave it to a person
        order = newest_last([entries[i] for i in at])
        if order is None:
            continue
        blocks = []
        for a, b in zip(at, at[1:] + [end]):
            # An entry runs until the next one, but a new undated top-level item or paragraph ends it.
            stop = a + 1
            while stop < b and (not lines[stop].strip() or lines[stop][0] in " \t" or lines[a][0] == "#"):
                stop += 1
            while stop > a + 1 and not lines[stop - 1].strip():
                stop -= 1
            blocks.append(range(a, stop))
        old = blocks[:len(blocks) - keep] if order else blocks[keep:]
        old = [b for b in old if not any(re.search(r"(?:^|\s)@[^\s`]*[./]", lines[i]) for i in b)]
        if not old:
            continue
        name = slug(title)
        while name in used:
            name += "-2"
        used.add(name)
        moved.append((title, name, "\n".join("\n".join(lines[i] for i in b) for b in old) + "\n", order, len(old)))
        drop.update(i for b in old for i in b)
        link = f"Older entries: `{FOLDER}/{name}.md`"
        if not any(link in lines[i] for i in range(start, end)):
            notes[start] = link
    out = []
    for i, line in enumerate(lines):
        if i not in drop:
            out.append(line)
        if i in notes:
            out += ["", notes[i]] + ([""] if i + 1 < len(lines) and lines[i + 1].strip() else [])
    return "\n".join(out), moved


def merged(existing, title, text, order):
    """The archive with the moved entries added on the side where the newest ones belong."""
    header = f"# {title}: older entries\n\n"
    if not existing:
        return header + text
    if order or not existing.startswith(header):
        return existing.rstrip("\n") + "\n" + text
    return header + text + existing[len(header):]


def count_lines(*texts):
    return Counter(line for t in texts for line in t.split("\n") if line.strip())


def archive_changes(root, path, keep=10):
    """({path: bytes}, moved). Raises ValueError instead of losing a line."""
    raw = path.read_bytes()
    bom = b"\xef\xbb\xbf" if raw.startswith(b"\xef\xbb\xbf") else b""
    text = raw.decode("utf-8-sig")
    eol = "\r\n" if text.count("\r\n") * 2 > text.count("\n") else "\n"
    body = text.replace("\r\n", "\n")
    new, moved = plan(body, keep)
    if not moved:
        return {}, []
    changes, olds, news = {}, [body], [new]
    for title, name, part, order, _ in moved:
        target = root / FOLDER / f"{name}.md"
        old = target.read_bytes().decode("utf-8-sig").replace("\r\n", "\n") if target.exists() else ""
        now = merged(old, title, part, order)
        changes[target] = now.encode("utf-8")
        olds.append(old)
        news.append(now)
    if count_lines(*olds) - count_lines(*news):
        raise ValueError("a line would be lost")
    changes[path] = bom + new.replace("\n", eol).encode("utf-8")  # last: the archive must exist first
    return changes, moved


def turn_start(transcript):
    start = None
    with open(transcript, encoding="utf-8", errors="replace") as f:
        for line in f:
            if '"user"' not in line:
                continue
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if not isinstance(e, dict) or e.get("type") != "user" or e.get("isSidechain") or e.get("isMeta"):
                continue
            content = (e.get("message") or {}).get("content")
            if not (isinstance(content, list) and any(isinstance(b, dict) and b.get("type") == "tool_result" for b in content)):
                start = e.get("timestamp") or start
    return datetime.fromisoformat(start.replace("Z", "+00:00")).timestamp()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=20_000)
    ap.add_argument("--keep", type=int, default=10)
    ap.add_argument("--auto", action="store_true")
    args = ap.parse_args()
    data = json.loads(sys.stdin.buffer.read().decode("utf-8"))
    if data.get("stop_hook_active"):
        return
    root = Path(os.environ.get("CLAUDE_PROJECT_DIR") or data["cwd"]).resolve()
    path = next((p for p in (root / "CLAUDE.md", root / ".claude" / "CLAUDE.md") if p.is_file()), None)
    if not path or path.stat().st_size <= args.limit:
        return
    changed = path.stat().st_mtime >= turn_start(data["transcript_path"]) - 1
    note = ""
    if args.auto:
        changes, moved = archive_changes(root, path, max(1, args.keep))
        for target, content in changes.items():
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp = target.with_name(target.name + ".tmp")
            tmp.write_bytes(content)
            os.replace(tmp, target)
        if moved:
            note = f"Moved {sum(m[4] for m in moved)} older log entries from CLAUDE.md to {FOLDER}/. No line was lost."
    size = path.stat().st_size
    if size > args.limit and changed:
        print(json.dumps({"decision": "block", "reason":
                          f"{note} CLAUDE.md is {size:,} bytes, over the {args.limit:,} limit for this project. It loads in every session. "
                          "Move history, finished work and long detail to a file under docs/claude/ and leave a one-line pointer. "
                          "Keep rules, commands and current state. Move text, do not delete or rewrite it. "
                          "If everything in it is needed, change nothing and tell the user the size and the limit.".strip()}))
    elif note:
        print(json.dumps({"systemMessage": note}))


if __name__ == "__main__":
    try:
        main()
    except (Exception, SystemExit):  # a wrong option must not become exit code 2, which blocks
        pass  # a size check must never break a session
    sys.exit(0)
