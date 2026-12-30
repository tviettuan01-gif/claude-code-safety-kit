#!/usr/bin/env python3
"""PostToolUse hook: shortens long output of tests, builds and installs before Claude reads it.

  --min CHARS   leave shorter output alone (default 3000)

It keeps the first and last lines and every line that mentions an error, failure or warning, saves the full
output in .claude/command-output/ (newest 20 files, ignored by git) and tells Claude where it is.
It never touches commands that read or search files. Claude Code only lets a hook replace the output of
commands that succeed, so failed commands reach Claude unchanged. If anything is unexpected, it changes
nothing. Stdlib only.
"""
import argparse
import json
import os
import re
import sys
from pathlib import Path

FOLDER = Path(".claude") / "command-output"
HEAD, TAIL, MOST, KEEP_FILES = 5, 30, 200, 20
RUNNER = r"(?:npm|pnpm|yarn|bun)"
NOISY = re.compile(
    r"(?:npx |bunx |uv run |poetry run |python3? -m |py -m )?(?:"
    r"pytest|unittest|tox|nox|jest|vitest|mocha|playwright test|cypress run|phpunit|rspec|ctest"
    rf"|{RUNNER} (?:run |run-script )?(?:test|build|lint|ci|install|i|add|compile|typecheck)|yarn$"
    r"|node --test|go (?:test|build|vet|mod download)|cargo (?:test|build|check|clippy|install)"
    r"|dotnet (?:test|build|restore|publish)|(?:\./)?(?:mvnw?|gradlew?)\b|make|cmake|ninja|tsc|webpack|vite build|next build|eslint"
    r"|docker (?:build|pull|compose build|compose pull)|pip3? install|uv (?:sync|pip install)|poetry install"
    r"|composer install|bundle install|brew install|apt(?:-get)? install|terraform (?:init|plan)"
    r")(?=$|[\s:;])", re.I)
QUIET = re.compile(r"(?:cd|pushd|popd|set|export|source|\.|sudo|time|echo|mkdir|true)(?=$|\s)", re.I)
IMPORTANT = re.compile(r"error|fail|fatal|warn|exception|traceback|panic|denied|not found|cannot|unable|missing|deprecat"
                       r"|vulnerab|conflict|abort|skipped|assert|\b(?:expected|received|actual)\b|✗|✘|✖|×", re.I)
HARMLESS = re.compile(r"\b(?:0|no) (?:errors?|failures?|failed|warnings?|vulnerabilities|skipped)\b", re.I)
PASSED = re.compile(r"^\s*(?:✓|✔|√|PASS(?:ED)?\b|ok \d)|(?:\bPASSED|\.\.\. ok)\s*(?:\[\s*\d+%\])?\s*$")
ANSI = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[@-Z\\-_])")


def is_noisy(command):
    """True only when every part of the command is a test, build, install or a harmless helper."""
    if not isinstance(command, str) or re.search(r"[`<]|\$\(", command):
        return False
    command = re.sub(r"\d?>&\d|&>\s*/dev/null|\d?>\s*/dev/null", " ", command)
    if ">" in command:
        return False
    found = False
    for part in re.split(r"&&|\|\||[;|\n&]", command):
        part = re.sub(r"^(?:\w+=\S*\s+)+", "", part.strip())
        if NOISY.match(part):
            found = True
        elif part and not QUIET.match(part):
            return False
    return found


def clean(text):
    """No colours, and only the final state of a progress bar."""
    lines = ANSI.sub("", text).replace("\r\n", "\n").split("\n")
    return [line.rstrip("\r").rsplit("\r", 1)[-1].rstrip() for line in lines]


def important(line):
    return bool(IMPORTANT.search(HARMLESS.sub("", line))) and not PASSED.search(line)


def shorten(text, least=3000):
    """The shorter text, or None when it is short already or too much of it matters."""
    if len(text) < least:
        return None
    lines = clean(text)
    keep = set(range(min(HEAD, len(lines)))) | set(range(max(0, len(lines) - TAIL), len(lines)))
    for i, line in enumerate(lines):
        if important(line):
            keep.update(range(max(0, i - 1), min(len(lines), i + 4)))
    if len(keep) > MOST:
        return None
    out, gap = [], 0
    for i, line in enumerate(lines + [None]):
        if i in keep or line is None:
            if gap:
                out.append(f"[... {gap} lines left out ...]")
                gap = 0
            if line is not None:
                out.append(line)
        else:
            gap += 1
    result = "\n".join(out)
    return result if len(result) <= len(text) * .7 else None


def save(root, name, text):
    folder = root / FOLDER
    folder.mkdir(parents=True, exist_ok=True)
    ignore = folder / ".gitignore"
    if not ignore.exists():
        ignore.write_text("*\n", encoding="utf-8")
    path = folder / (re.sub(r"[^\w-]", "", str(name))[:80] + ".txt")
    path.write_bytes(text.encode("utf-8", "replace"))
    files = sorted(folder.glob("*.txt"), key=lambda p: p.stat().st_mtime)
    for old in files[:-KEEP_FILES]:
        old.unlink()
    return (FOLDER / path.name).as_posix()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--min", type=int, default=3000)
    args = ap.parse_args()
    data = json.loads(sys.stdin.buffer.read().decode("utf-8"))
    result = data.get("tool_response")
    if data.get("tool_name") not in ("Bash", "PowerShell") or not isinstance(result, dict):
        return
    if result.get("isImage") or result.get("interrupted") or result.get("persistedOutputPath"):
        return  # an image, a stopped command, or output Claude Code already moved to a file
    if not is_noisy((data.get("tool_input") or {}).get("command")):
        return
    new = {k: shorten(result[k], args.min) for k in ("stdout", "stderr") if isinstance(result.get(k), str)}
    new = {k: v for k, v in new.items() if v is not None}
    if not new or not data.get("tool_use_id"):
        return
    root = Path(os.environ.get("CLAUDE_PROJECT_DIR") or data["cwd"])
    full = "\n--- stderr ---\n".join(result[k] for k in ("stdout", "stderr") if result.get(k))
    where = save(root, data["tool_use_id"], full)  # first the full copy, then the short version
    last = list(new)[-1]
    new[last] += f"\n[Shortened by trim_output.py. Full output: {where}]"
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PostToolUse", "updatedToolOutput": {**result, **new}}}))


if __name__ == "__main__":
    try:
        main()
    except (Exception, SystemExit):  # a wrong option must not become exit code 2
        pass
    sys.exit(0)
