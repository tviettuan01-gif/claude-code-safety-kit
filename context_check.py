#!/usr/bin/env python3
"""What fills Claude's context before you type, and what do you never use? Reads the session files on this computer.

  python context_check.py                     all projects, last 30 days
  python context_check.py --project my-app    only projects whose folder name contains "my-app"
  python context_check.py --save context.json also save the numbers to send to someone

It shows the size of a new session, the skills, plugins and MCP servers that were listed but not used, and
how long command output is. It changes nothing: you decide what to turn off.
Privacy: names of skills and servers appear on your screen only; the saved file has numbers. Chat text, file
names and commands are never shown or saved. No network access. Python 3.8+, standard library only. MIT License.
"""
import argparse
import importlib.util
import json
import os
import re
import statistics
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

from token_report import estimate_tokens

VERSION = "1.0.0"
RECENT = 5  # an item counts as "still on" when one of the newest sessions lists it
PARTS = [("prompt", "Claude Code's own instructions"), ("memory", "CLAUDE.md, rules and memory"),
         ("skills", "Skill names and descriptions"), ("tools", "Names of tools loaded on demand"),
         ("servers", "Instructions from MCP servers"), ("agents", "Subagent descriptions")]
KINDS = [("reading files", r"cat|sed|head|tail|less|awk|jq|type|Get-Content|gc"),
         ("listing and searching", r"ls|find|tree|dir|grep|rg|fd|Get-ChildItem|gci|Select-String"),
         ("git", r"git|gh"), ("scripts", r"python3?|py|node|ruby|php|bash|sh")]
APP = re.compile(r"ccd_|Claude_Browser$|claude-in-chrome$|computer-use$|visualize$|terminal$|scheduled-tasks$|mcp-registry$"
                 r"|claude-code-remote$|claude-artifacts$|ide$")
HOW = {"plugin": "turn it off with /plugin", "connector": "turn it off for this project in /mcp",
       "server": "turn it off for this project in /mcp", "synced": "turn off the ones you do not need on claude.ai",
       "skill": '/skills, or "skillOverrides" in settings: "name-only" or "off"'}


def trim_hook():
    path = Path(__file__).resolve().parent / ".claude" / "hooks" / "trim_output.py"
    spec = importlib.util.spec_from_file_location("trim_output", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def text_of(value):
    """All strings inside an attachment, joined: only their length is used."""
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        return "\n".join(text_of(v) for v in value.values())
    return "\n".join(text_of(v) for v in value) if isinstance(value, list) else ""


def strings(value):
    return [v for v in value if isinstance(v, str)] if isinstance(value, list) else []


def server_group(server, titles):
    if server.startswith("plugin_"):
        return "plugin", server[7:]
    if APP.match(server):
        return "app", server
    if server in titles or re.fullmatch(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}", server) or server.startswith("claude_ai_"):
        return "connector", titles.get(server, server)
    return "server", server


def read_start(attachments):
    """(tokens per part, {(kind, name): tokens}, {(kind, name): ids that count as a use})."""
    parts, items, ids, titles = Counter(), Counter(), defaultdict(set), {}
    skills, tools, blocks = {}, [], []
    for a in attachments:
        kind = a.get("type")
        if kind == "prompt_snapshot":
            parts["prompt"] = max(parts["prompt"], estimate_tokens(text_of(a.get("systemPrompt"))))
        elif kind == "instructions":
            parts["memory"] += estimate_tokens(text_of(a.get("files")))
        elif kind == "agent_listing_delta":
            parts["agents"] += estimate_tokens("\n".join(strings(a.get("addedLines"))))
        elif kind == "skill_listing":
            content = a.get("content") if isinstance(a.get("content"), str) else ""
            parts["skills"] += estimate_tokens(content)
            entries = {n: "" for n in strings(a.get("names"))}
            current = None
            for line in content.split("\n"):
                # The longest name wins: "- a:b: text" belongs to the skill "a:b", not to "a".
                name = max((n for n in entries if line.startswith((f"- {n}:", f"- {n} (")) or line == f"- {n}"), key=len, default=None)
                current = name or current
                if current:
                    entries[current] += line + "\n"
            skills.update(entries)
        elif kind == "deferred_tools_delta":
            lines = strings(a.get("addedLines")) or strings(a.get("addedNames"))
            parts["tools"] += estimate_tokens("\n".join(lines))
            tools += [t for t in lines if t.startswith("mcp__")]
        elif kind == "mcp_instructions_delta":
            names, texts = strings(a.get("addedNames")), strings(a.get("addedBlocks"))
            parts["servers"] += estimate_tokens("\n".join(texts))
            if len(names) == len(texts):
                for name, block in zip(names, texts):
                    title = re.search(r'This connector is named "([^"\n]{1,60})"', block)
                    if title:
                        titles[name] = title[1]
                    blocks.append((re.sub(r"[^\w-]", "_", name), block))
    plugins = {n.split(":")[0] for n in skills if ":" in n and "/" not in n}
    for server, line in [(t.split("__")[1], t) for t in tools] + blocks:
        kind, name = server_group(server, titles)
        if kind == "plugin":
            name = max((p for p in plugins if name == p or name.startswith(p + "_")), key=len, default=name)
        items[kind, name] += estimate_tokens(line + "\n")
        ids[kind, name].add("mcp:" + server)
    for skill, line in skills.items():
        if "/" in skill.split(":")[0]:
            key = "skill", skill
        elif skill.startswith("anthropic-skills:"):
            key = "synced", "Skills from your claude.ai account"
        else:
            key = ("plugin", skill.split(":")[0]) if ":" in skill else ("skill", skill)
        items[key] += estimate_tokens(line)
        ids[key].add("skill:" + skill.split(":")[-1])
    return parts, items, ids


def kind_of(command, noisy):
    if noisy(command):
        return "tests, builds, installs"
    first = re.sub(r"^(?:\s*(?:(?:cd|export|set|mkdir|echo)\b|\$?\w+\s?=)[^&;\n]*(?:&&|[;\n]))+", "", command).strip()
    return next((name for name, words in KINDS if re.match(rf"(?:{words})(?=$|\s)", first, re.I)), "other")


def scan(root, since=0, only="", hook=None):
    hook = hook or trim_hook()
    starts, used, output = [], set(), defaultdict(Counter)
    for path in root.glob("*/**/*.jsonl"):
        parts = path.relative_to(root).parts
        if path.stat().st_mtime < since or only.lower() not in parts[0].lower():
            continue
        waiting = len(parts) == 2  # subagent files count for use, not for the size of a session
        attachments, commands, first_time = [], {}, None
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                if not (waiting or '"tool_use"' in line or "toolUseResult" in line or "<command-name>" in line):
                    continue
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(e, dict):
                    continue
                m = e.get("message") if isinstance(e.get("message"), dict) else {}
                content = m.get("content")
                if waiting and e.get("type") == "attachment" and isinstance(e.get("attachment"), dict):
                    attachments.append(e["attachment"])
                    first_time = first_time or e.get("timestamp")
                if e.get("type") == "user":
                    typed = content if isinstance(content, str) else text_of([b.get("text") for b in content or [] if isinstance(b, dict)])
                    used.update("skill:" + n.split(":")[-1] for n in re.findall(r"<command-name>/?([^<\s]+)</command-name>", typed))
                    result = e.get("toolUseResult")
                    for b in content if isinstance(content, list) else []:
                        command = commands.pop(b.get("tool_use_id"), None) if isinstance(b, dict) else None
                        if command is None:
                            continue
                        if not isinstance(result, dict):
                            output["failed commands"].update(count=1, chars=len(result) if isinstance(result, str) else 0)
                            continue
                        texts = [result[k] for k in ("stdout", "stderr") if isinstance(result.get(k), str)]
                        c = output[kind_of(command, hook.is_noisy)]
                        c.update(count=1, chars=sum(map(len, texts)))
                        if any("[Shortened by trim_output.py." in t[-300:] for t in texts):
                            c["already_short"] += 1  # the session file holds the short version
                        if hook.is_noisy(command) and not result.get("persistedOutputPath"):
                            c["trimmed"] += sum(len(t) - len(s) for t in texts for s in [hook.shorten(t)] if s is not None)
                if e.get("type") != "assistant":
                    continue
                usage = m.get("usage")
                if waiting and isinstance(usage, dict) and str(m.get("model")).startswith("claude"):
                    size = sum(usage.get(k) or 0 for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))
                    if size:
                        waiting = False
                        if attachments:
                            starts.append((str(first_time), size) + read_start(attachments))
                for b in content if isinstance(content, list) else []:
                    if not isinstance(b, dict) or b.get("type") != "tool_use":
                        continue
                    name, given = str(b.get("name")), b.get("input") if isinstance(b.get("input"), dict) else {}
                    if name.startswith("mcp__") and name.count("__") >= 2:
                        used.add("mcp:" + name.split("__")[1])
                    elif name == "Skill":
                        used.add("skill:" + str(given.get("skill")).split(":")[-1])
                    elif name in ("Bash", "PowerShell"):
                        commands[b.get("id")] = str(given.get("command") or "")
                    if isinstance(given.get("server"), str):  # tools that read a server's resources
                        used.add("mcp:" + re.sub(r"[^\w-]", "_", given["server"]))
    return sorted(starts, key=lambda s: s[0]), used, output


def summarise(starts, used, output):
    out = {"sessions": len(starts)}
    if starts:
        out["start_tokens"] = round(statistics.median(s[1] for s in starts))
        newest = starts[-RECENT:]
        # Middle value per part over the newest sessions, so that things removed long ago do not count.
        out["newest_start_tokens"] = round(statistics.median(s[1] for s in newest))
        out["parts"] = {k: round(statistics.median(s[2][k] for s in newest)) for k, _ in PARTS}
        out["rest"] = max(0, out["newest_start_tokens"] - sum(out["parts"].values()))
    items, ids = {}, defaultdict(set)
    for s in starts[-RECENT:]:
        items.update(s[3])
        for key, names in s[4].items():
            ids[key] |= names
    out["items"] = len(items)
    out["unused"] = sorted(((key, size) for key, size in items.items() if not ids[key] & used and key[0] != "app"), key=lambda x: -x[1])
    out["output"] = {k: dict(c) for k, c in sorted(output.items(), key=lambda x: -x[1]["chars"])}
    return out


def show(s):
    if s["sessions"]:
        print(f"A new session starts at {s['newest_start_tokens']:,} tokens (newest {min(RECENT, s['sessions'])} sessions; "
              f"{s['start_tokens']:,} over all {s['sessions']}). Your first message is included. Parts are estimates.")
        for key, label in PARTS:
            print(f"  {s['parts'][key]:>8,}  {label}")
        print(f"  {s['rest']:>8,}  Everything else, mostly tools built into Claude Code and the app (see /context)")
        total = sum(size for _, size in s["unused"])
        print(f"\nListed in the newest sessions, not used in this period: {len(s['unused'])} of {s['items']}, about {total:,} tokens")
        for kind in HOW:
            group = [(name, size) for (k, name), size in s["unused"] if k == kind]
            if not group:
                continue
            label = {"plugin": "Plugins", "connector": "claude.ai connectors", "server": "MCP servers",
                     "synced": "Synced skills", "skill": "Single skills"}[kind]
            print(f"  {label}: {HOW[kind]}")
            for name, size in group[:8]:
                print(f"    {size:>6,}  {name}")
            if len(group) > 8:
                print(f"    {sum(x for _, x in group[8:]):>6,}  {len(group) - 8} more")
        if s["unused"]:
            print("  Not used does not mean not needed. Keep what you want ready, and check who else uses the project settings.")
    else:
        print("No session start could be read in this period.")
    chars = sum(c.get("chars", 0) for c in s["output"].values())
    if chars:
        print("\nCommand output Claude received, by kind")
        for kind, c in s["output"].items():
            print(f"  {100 * c.get('chars', 0) / chars:5.1f}%  {c['count']:>6,} commands  {kind}")
        active = sum(c.get("already_short", 0) for c in s["output"].values())
        if active:
            print(f"  trim_output.py is active: it shortened {active:,} of these results. What it saved is not visible here.")
            return
        saved = 100 * sum(c.get("trimmed", 0) for c in s["output"].values()) / chars
        print(f"  trim_output.py would have removed {saved:.1f}% of all command output. "
              + ("Worth trying: `python hygiene.py hooks --trim-output`." if saved >= 5 else "Not worth installing here."))


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(prog="context_check.py", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--days", type=float, default=30, help="how far back to look (default 30, 0 = everything)")
    ap.add_argument("--project", default="", help="only folders whose name contains this")
    ap.add_argument("--save", metavar="FILE", help="save the numbers as JSON (never with names)")
    ap.add_argument("--folder", help=argparse.SUPPRESS)
    args = ap.parse_args(argv)
    root = Path(args.folder) if args.folder else Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "projects"
    if not root.is_dir():
        print(f"Stopped: no Claude Code sessions found in {root}", file=sys.stderr)
        return 2
    s = summarise(*scan(root, time.time() - args.days * 86400 if args.days > 0 else 0, args.project))
    show(s)
    if args.save:
        groups = defaultdict(lambda: {"count": 0, "tokens": 0})
        for (kind, _), size in s["unused"]:
            groups[kind]["count"] += 1
            groups[kind]["tokens"] += size
        out = {"context_check": VERSION, "days": args.days, **s, "unused": groups}
        Path(args.save).write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")
        print(f"Saved: {args.save} (numbers only)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
