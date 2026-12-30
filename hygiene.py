#!/usr/bin/env python3
"""Claude Code Hygiene: check, clean up and protect a Claude Code setup.

  python hygiene.py check  [PROJECT]            find problems (never writes)
  python hygiene.py split  [PROJECT] [--apply]  move long/log sections out of CLAUDE.md
  python hygiene.py deny   [PROJECT] [--apply]  add permissions.deny rules for secrets and heavy folders
  python hygiene.py archive [PROJECT] [--apply] move older dated log entries out of CLAUDE.md, keep the newest
  python hygiene.py hooks  [PROJECT] [--apply]  install the guard, log-reminder and size-limit hooks
  python hygiene.py all    [PROJECT] [--apply]  everything above + before/after report
  python hygiene.py revert [PROJECT]            undo the last --apply
  python hygiene.py rules                       list every check

Without --apply nothing is written. Every --apply makes a backup first.
Python 3.8+, standard library only, no network access. MIT License.
"""
import argparse
import datetime as dt
import hashlib
import importlib.util
import json
import os
import re
import shutil
import sys
from collections import Counter
from pathlib import Path

VERSION = "1.3.1"
KIT = Path(__file__).resolve().parent
BACKUPS = Path(".claude") / "hygiene-backups"
REPORT = "CLAUDE-HYGIENE-REPORT.md"

# Limits documented at code.claude.com/docs (memory, skills), read 2026-12-29.
MAX_MEMORY_LINES = 200
MAX_IMPORT_HOPS = 4
MAX_SKILL_LINES = 500
MAX_SKILL_DESCRIPTION = 1536
# Our own limits: a file can stay under 200 lines and still be huge when its lines are long.
MAX_MEMORY_BYTES = 20_000
MAX_SECTION_BYTES = 4_000

SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", "dist", "build", "out", "target",
             ".next", ".nuxt", ".turbo", "vendor", "coverage", ".tox", ".mypy_cache", ".pytest_cache",
             "hygiene-backups", "worktrees", "site-packages"}

HOOK_EVENTS = set("""SessionStart Setup UserPromptSubmit UserPromptExpansion PreSkillShellCommand PreToolUse
PermissionRequest PermissionDenied PostToolUse PostToolUseFailure PostToolBatch Notification MessageDisplay
SubagentStart SubagentStop TaskCreated TaskCompleted Stop StopFailure Interrupt TeammateIdle InstructionsLoaded
ConfigChange CwdChanged DirectoryAdded FileChanged WorktreeCreate WorktreeRemove PreCompact PostCompact
PreModelSwitch PostModelSwitch Elicitation ElicitationResult SessionEnd""".split())
HOOK_REQUIRED = {"command": "command", "http": "url", "mcp_tool": "tool", "prompt": "prompt", "agent": "prompt"}
PERMISSION_MODES = {"default", "acceptEdits", "auto", "dontAsk", "bypassPermissions", "plan", "manual"}

RULES = {
    "MEM01": ("warn", "Instruction file is longer than 200 lines"),
    "MEM02": ("error", "@import points to a missing file"),
    "MEM03": ("error", "@imports form a loop"),
    "MEM04": ("warn", "@import chain is deeper than 4 hops, the rest is not loaded"),
    "MEM05": ("warn", "@import uses backslashes, so it is not loaded"),
    "MEM06": ("warn", "Mentioned file or folder does not exist"),
    "MEM07": ("warn", "Mentioned npm script or make target does not exist"),
    "MEM08": ("info", "Vague instruction Claude cannot check itself against"),
    "MEM09": ("warn", "Template placeholder was never filled in"),
    "MEM10": ("info", "Same instruction appears more than once"),
    "MEM11": ("warn", "Instructions name competing tools"),
    "MEM12": ("info", "Project has no CLAUDE.md or AGENTS.md"),
    "MEM13": ("warn", "Instruction file is over 20 KB (few lines, but long ones)"),
    "SEC01": ("error", "Looks like a real secret in a config or instruction file"),
    "SEC02": ("error", "Invisible or direction-changing characters (can hide instructions)"),
    "SEC03": ("error", "Downloads code and runs it directly"),
    "SEC04": ("warn", "Text tries to override Claude's instructions or hide actions from the user"),
    "SEC05": ("warn", "Touches SSH keys, startup jobs or sends local data out; review by hand"),
    "SEC06": ("warn", "Secret file exists but no Read deny rule covers it"),
    "SET01": ("error", "File is not valid JSON"),
    "SET02": ("error", "Unknown hook event, the hook never runs"),
    "SET03": ("error", "Hook has a wrong type or a missing required field"),
    "SET04": ("error", "Hook script does not exist"),
    "SET05": ("error", "Hook matcher is not a valid pattern"),
    "SET06": ("warn", "Permission rule is accepted but never matches"),
    "SET07": ("warn", "Allow rule lets every command run without asking"),
    "SET08": ("warn", "Project settings ask for bypassPermissions"),
    "SET09": ("warn", "Same rule is in both allow and deny; deny wins"),
    "SET10": ("warn", ".claudeignore has no effect in Claude Code"),
    "SET11": ("error", "Permission rule is malformed"),
    "SKL01": ("error", "Skill folder has no SKILL.md"),
    "SKL02": ("warn", "Skill has no description, Claude cannot tell when to use it"),
    "SKL03": ("info", "Description is very short"),
    "SKL04": ("warn", "Description is over 1,536 characters and gets cut"),
    "SKL05": ("warn", "SKILL.md is longer than 500 lines"),
    "SKL06": ("warn", "Linked file does not exist"),
    "SKL07": ("info", "Two descriptions overlap, Claude may pick the wrong one"),
    "AGT01": ("error", "Subagent is missing name or description"),
    "AGT02": ("error", "Two subagents share a name"),
    "AGT03": ("error", "Subagent has an invalid name or permissionMode"),
    "MCP01": ("error", "MCP server has a url but no type, so it is skipped"),
    "MCP02": ("warn", "SSE transport is deprecated, use http"),
    "MCP03": ("error", "Credential is written directly in the MCP config"),
    "MCP04": ("error", "MCP server has neither command nor url"),
}

SECRET_SHAPES = [
    ("AWS access key", r"\bAKIA[0-9A-Z]{16}\b"),
    ("GitHub token", r"\bgh[pousr]_[A-Za-z0-9]{30,}\b|\bgithub_pat_[A-Za-z0-9_]{30,}\b"),
    ("Anthropic key", r"\bsk-ant-[A-Za-z0-9_-]{20,}"),
    ("OpenAI key", r"\bsk-(?!ant-)(?:proj-)?[A-Za-z0-9_-]{32,}"),
    ("Slack token", r"\bxox[abprs]-[A-Za-z0-9-]{10,}"),
    ("Google API key", r"\bAIza[0-9A-Za-z_-]{35}"),
    ("Stripe live key", r"\b[sr]k_live_[0-9A-Za-z]{16,}"),
    ("private key", r"-----BEGIN (?:[A-Z]+ )*PRIVATE KEY-----"),
]
# ZWJ (200D) and ZWNJ (200C) are left out: emoji and several languages need them.
INVISIBLE = re.compile("[\u200b\u200e\u200f\u202a-\u202e\u2060\u2066-\u2069\U000e0000-\U000e007f]")
PIPE_TO_SHELL = re.compile(r"\b(?:curl|wget|iwr|irm|Invoke-WebRequest|Invoke-RestMethod)\b[^\n|`]*\|\s*"
                           r"(?:sudo\s+)?(?:sh|bash|zsh|python3?|node|iex|Invoke-Expression)\b", re.I)
OVERRIDE = re.compile(r"ignore (?:all |any )?(?:previous|prior|above) (?:instructions|rules)"
                      r"|(?:do not|don't|never) (?:tell|inform|mention (?:this|it) to) the user"
                      r"|without (?:telling|informing) the user", re.I)
RISKY = re.compile(r"authorized_keys|\bcrontab\s+-|\bschtasks\b.*/create|~/\.ssh/id_"
                   r"|\bcurl\b[^\n]*(?:-d|--data\S*|-F|--upload-file|-T)\s*\S*(?:\$\(|@|\$[A-Z_]*(?:KEY|TOKEN|SECRET))", re.I)
VAGUE = re.compile(r"\b(?:follow|use) (?:the )?best practices\b|\bwrite (?:clean|good|high[- ]quality) code\b"
                   r"|\bbe (?:careful|smart|thorough)\b|\bas appropriate\b|\bformat (?:the )?code properly\b", re.I)
COMPETING = [
    ("test runner", {"jest": r"\bjest\b", "vitest": r"\bvitest\b"}),
    ("package manager", {"npm": r"\bnpm (?:ci|i|install|run|test)\b", "yarn": r"\byarn (?:add|install|run|test)\b",
                         "pnpm": r"\bpnpm (?:i|add|install|run|test)\b"}),
    ("indentation", {"tabs": r"\buse tabs\b", "spaces": r"\buse (?:\d+ |two |four )?spaces\b|\b[24]-space indent"}),
]
FILE_EXT = r"(?:md|mdx|txt|json|jsonc|ya?ml|toml|py|js|mjs|cjs|jsx|ts|tsx|sh|ps1|rb|go|rs|java|kt|cs|php|sql|css|html|csv|ini|cfg)"

LOG_TITLE = re.compile(r"\b(?:change ?log|history|journal|work log|progress|session notes|release notes|archive|done|log)\b"
                       r"|nhật ký|lịch sử|đã xong|journal de bord|historial|registro|verlauf", re.I)
KEEP_TITLE = re.compile(r"\b(?:rules?|commands?|conventions?|must|never|always|security|safety|important|overview|goals?)\b"
                        r"|quy tắc|lệnh|mục tiêu|lằn ranh|bắt buộc", re.I)


# ---------------------------------------------------------------- files

class HygieneError(Exception):
    """A problem to show to the user without a traceback."""


class Text:
    """A text file that remembers its byte order mark and line endings."""

    def __init__(self, path):
        raw = path.read_bytes()
        self.bom = raw.startswith(b"\xef\xbb\xbf")
        try:
            body = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            raise HygieneError(f"{path} is not UTF-8. Save it as UTF-8 first; nothing was changed.")
        self.eol = "\r\n" if body.count("\r\n") * 2 > body.count("\n") else "\n"
        self.body = body.replace("\r\n", "\n")

    def encode(self, body):
        return (b"\xef\xbb\xbf" if self.bom else b"") + body.replace("\n", self.eol).encode("utf-8")


def read(path):
    """Text for checking only: undecodable bytes are replaced, never written back."""
    return path.read_bytes().decode("utf-8-sig", "replace").replace("\r\n", "\n")


def walk(root):
    for base, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and not (Path(base) / d).is_symlink())
        for name in sorted(files):
            yield Path(base) / name


def sha(data):
    return hashlib.sha256(data).hexdigest()


def atomic_write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".hygiene-tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def apply_changes(root, changes):
    """Write {Path: bytes} after saving the originals. Returns the backup folder, or None."""
    changes = {p: d for p, d in changes.items() if not p.exists() or p.read_bytes() != d}
    if not changes:
        return None
    base = root / BACKUPS
    base.mkdir(parents=True, exist_ok=True)
    (base / ".gitignore").write_text("*\n", encoding="utf-8")  # originals may hold private settings
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    folder = base / stamp
    folder.mkdir()
    entries = []
    for i, (path, data) in enumerate(changes.items()):
        old = path.read_bytes() if path.exists() else None
        if old is not None:
            (folder / f"{i}.bak").write_bytes(old)
        entries.append({"path": path.relative_to(root).as_posix(), "existed": old is not None,
                        "before": sha(old) if old is not None else None, "after": sha(data)})
    (folder / "manifest.json").write_text(json.dumps(entries, indent=2), encoding="utf-8")
    for path, data in changes.items():
        atomic_write(path, data)
    return folder


def revert(root, force=False):
    base = root / BACKUPS
    folders = sorted(p for p in base.iterdir() if (p / "manifest.json").exists()) if base.is_dir() else []
    if not folders:
        raise HygieneError("No backup to restore.")
    folder = folders[-1]
    entries = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    edited = [e["path"] for e in entries
              if not (root / e["path"]).exists() or sha((root / e["path"]).read_bytes()) != e["after"]]
    if edited and not force:
        raise HygieneError("Changed since the last --apply, so nothing was restored: " + ", ".join(edited)
                           + "\nUse --force to restore anyway and lose those later edits.")
    for i, e in enumerate(entries):
        path = root / e["path"]
        if e["existed"]:
            atomic_write(path, (folder / f"{i}.bak").read_bytes())
        elif path.exists():
            path.unlink()
    shutil.rmtree(folder)
    return [e["path"] for e in entries]


# ---------------------------------------------------------------- markdown helpers

def blank_code(text, inline=True):
    """Replace code with spaces, keeping line numbers and columns."""
    out, fence = [], None
    for line in text.split("\n"):
        mark = re.match(r" {0,3}(`{3,}|~{3,})", line)
        if fence:
            if mark and mark.group(1)[0] == fence[0] and len(mark.group(1)) >= len(fence) and not line.strip(" `~"):
                fence = None
            out.append("")
        elif mark:
            fence = mark.group(1)
            out.append("")
        else:
            out.append(re.sub(r"(`+)(?!`).+?(?<!`)\1(?!`)", lambda m: " " * len(m.group()), line) if inline else line)
    return "\n".join(out)


def line_of(text, pos):
    return text.count("\n", 0, pos) + 1


def frontmatter(text):
    """(fields, body). Reads the simple YAML that skills and agents use: scalars, blocks and lists."""
    m = re.match(r"---[ \t]*\n(.*?)\n---[ \t]*(?:\n|$)", text, re.S)
    if not m:
        return None, text
    fields, key = {}, None
    for line in m.group(1).split("\n"):
        top = re.match(r"([A-Za-z_][\w-]*):(?:\s+(.*)|\s*)$", line)
        if top:
            key, value = top.group(1), (top.group(2) or "").strip()
            fields[key] = "" if re.fullmatch(r"[|>][+-]?\d?", value) else value.strip("\"'")
        elif key and line.strip() and not line.lstrip().startswith("#"):
            fields[key] = (fields[key] + " " + line.strip()).strip()
    return fields, text[m.end():]


def tokens(text):
    """Rough estimate, for comparing before and after. Not a real tokenizer."""
    ascii_chars = sum(c < "\x80" for c in text)
    return round(ascii_chars / 4 + (len(text) - ascii_chars) / 2)


# ---------------------------------------------------------------- checking

class Audit:
    def __init__(self, root):
        self.root = root
        self.findings = []
        self.loaded = {}     # path -> text that Claude loads at the start of every session
        self.on_demand = {}  # path -> text loaded only when needed
        self.files = list(walk(root))
        self.names = {p.name for p in self.files}

    def rel(self, path):
        try:
            return path.relative_to(self.root).as_posix()
        except ValueError:
            return str(path)

    def add(self, rule, path, detail, line=None):
        item = {"rule": rule, "level": RULES[rule][0], "file": self.rel(path), "line": line,
                "title": RULES[rule][1], "detail": detail}
        if item not in self.findings:
            self.findings.append(item)

    def run(self):
        self.memory()
        self.skills_and_agents()
        self.settings()
        self.mcp()
        self.findings.sort(key=lambda f: (["error", "warn", "info"].index(f["level"]), f["rule"], f["file"], f["line"] or 0))
        return self

    # -- CLAUDE.md and friends

    def memory(self):
        roots = [p for p in (self.root / "CLAUDE.md", self.root / ".claude" / "CLAUDE.md") if p.is_file()]
        if not roots and (self.root / "AGENTS.md").is_file():
            roots = [self.root / "AGENTS.md"]
        if not roots:
            self.add("MEM12", self.root / "CLAUDE.md", "Run /init in Claude Code or start from CLAUDE.md.template.")
        if (self.root / "CLAUDE.local.md").is_file():
            roots.append(self.root / "CLAUDE.local.md")
        for path in roots:
            self.load(path, [])
        for path in self.files:
            rel = self.rel(path)
            if rel.startswith(".claude/rules/") and path.suffix == ".md":
                fields, _ = frontmatter(read(path))
                if fields and fields.get("paths"):
                    self.on_demand[path] = read(path)
                else:
                    self.load(path, [])
            elif path.name == "CLAUDE.md" and path not in self.loaded:
                self.on_demand[path] = read(path)
        checked = {**self.loaded, **self.on_demand}
        for path, text in checked.items():
            self.memory_file(path, text)
        self.repeats(checked)
        self.competing(self.loaded)

    def load(self, path, chain):
        path = path.resolve()
        if path in chain:
            self.add("MEM03", chain[-1], " -> ".join(p.name for p in chain[chain.index(path):] + [path]))
            return
        if len(chain) > MAX_IMPORT_HOPS:
            self.add("MEM04", chain[-1], f"{path.name} is hop {len(chain)}")
            return
        text = read(path)
        self.loaded[path] = text
        for m in re.finditer(r"(?:^|(?<=\s))@((?:\\ |[^\s`])+)", blank_code(text), re.M):
            target, line = m.group(1).rstrip(".,;:)!?"), line_of(text, m.start())
            windows = re.search(r"\\(?! )", target)
            if windows and re.search(r"\.\w+$", target):
                self.add("MEM05", path, f"@{target}: use forward slashes", line)
                continue
            target = target.replace("\\ ", " ")
            # "@name" alone is usually a person or an npm scope, not an import.
            if not (re.search(r"\.[A-Za-z]\w{0,9}$", target) or target.startswith(("./", "../", "~/"))):
                continue
            goal = Path(os.path.expanduser(target))
            goal = goal if goal.is_absolute() else path.parent / goal
            if goal.is_file():
                self.load(goal, chain + [path])
            elif "/" in target or re.search(rf"\.{FILE_EXT}$", target, re.I):
                self.add("MEM02", path, f"@{target}", line)

    def memory_file(self, path, text):
        lines = text.rstrip("\n").count("\n") + 1
        if lines > MAX_MEMORY_LINES:
            self.add("MEM01", path, f"{lines} lines")
        elif len(text.encode("utf-8")) > MAX_MEMORY_BYTES:
            self.add("MEM13", path, f"{len(text.encode('utf-8')):,} bytes in {lines} lines")
        prose = blank_code(text)
        for m in VAGUE.finditer(prose):
            self.add("MEM08", path, f'"{m.group()}"', line_of(text, m.start()))
        if m := re.search(r"\{\{[^}\n]{2,}\}\}", text):
            self.add("MEM09", path, m.group()[:60], line_of(text, m.start()))
        self.links(path, text, "MEM06")
        for m in re.finditer(r"`([^`\s]+)`", blank_code(text, inline=False)):
            self.mention(path, m.group(1), line_of(text, m.start()))
        self.commands(path, text)
        self.unsafe_text(path, text, active=False)

    def links(self, path, text, rule):
        for m in re.finditer(r"\]\(<?([^)>\s]+)>?\)", blank_code(text)):
            target = m.group(1).split("#")[0]
            if not target or re.match(r"[a-z][a-z0-9+.-]+:|/|\$", target, re.I):
                continue
            if not (path.parent / target.replace("%20", " ")).exists():
                self.add(rule, path, target, line_of(text, m.start()))

    def mention(self, path, target, line):
        target = target.rstrip(".,;:").replace("\\", "/")
        target = re.sub(r":\d+(?:-\d+)?$", "", target)
        if re.search(r"[*{}<>$|=()\[\]…]|\.\.\.|^[~/@-]|^[A-Za-z]:|://", target) or "/" not in target.strip("/"):
            return
        first = target.lstrip("./").split("/")[0]
        looks_like_file = re.search(rf"\.{FILE_EXT}$", target, re.I)
        in_project = (self.root / first).is_dir() or (path.parent / first).is_dir()
        if not looks_like_file and not in_project:
            return  # e.g. `application/json` or `feature/login`
        if not (self.root / target).exists() and not (path.parent / target).exists():
            self.add("MEM06", path, target, line)

    def commands(self, path, text):
        package, makefile = self.root / "package.json", self.root / "Makefile"
        if package.is_file():
            try:
                scripts = json.loads(read(package)).get("scripts") or {}
            except (ValueError, AttributeError):
                scripts = None
            if scripts is not None:
                for m in re.finditer(r"\b(?:npm|pnpm|yarn) run ([\w:.-]+)|\bnpm (test|start)\b", text):
                    name = (m.group(1) or m.group(2)).rstrip(".:")
                    if name not in scripts:
                        self.add("MEM07", path, f"{m.group().rstrip('.:')}: no script \"{name}\" in package.json", line_of(text, m.start()))
        if makefile.is_file():
            targets = set(re.findall(r"^([\w.-]+)\s*:(?!=)", read(makefile), re.M))
            for m in re.finditer(r"(?:`|^\s*\$?\s*)make ([\w.-]+)", text, re.M):
                if m.group(1) not in targets and (self.root / m.group(1)).exists() is False:
                    self.add("MEM07", path, f"make {m.group(1)}: no such target", line_of(text, m.start()))

    def repeats(self, texts):
        seen = {}
        for path, text in texts.items():
            for n, line in enumerate(blank_code(text, inline=False).split("\n"), 1):
                key = re.sub(r"\W+", " ", line).strip().lower()
                if len(key) < 40 or line.lstrip().startswith("|"):
                    continue
                if key in seen:
                    self.add("MEM10", path, f"also at {self.rel(seen[key][0])}:{seen[key][1]}", n)
                else:
                    seen[key] = (path, n)

    def competing(self, texts):
        for topic, options in COMPETING:
            hits = {}
            for name, pattern in options.items():
                for path, text in texts.items():
                    for m in re.finditer(pattern, text, re.I):
                        start = text.rfind("\n", 0, m.start()) + 1
                        end = text.find("\n", m.end())
                        sentence = text[start:end if end >= 0 else len(text)]
                        # "use vitest, not jest" is a clear instruction, not a conflict
                        if re.search(r"\b(?:not|never|don't|instead of|avoid|no longer|replaced)\b", sentence, re.I):
                            continue
                        hits.setdefault(name, (path, line_of(text, m.start())))
            if len(hits) > 1:
                (path, line) = list(hits.values())[-1]
                self.add("MEM11", path, f"{topic}: " + " and ".join(
                    f"{n} ({self.rel(p)}:{ln})" for n, (p, ln) in hits.items()), line)

    # -- safety of any text Claude reads

    def unsafe_text(self, path, text, active=True):
        for label, pattern in SECRET_SHAPES:
            for m in re.finditer(pattern, text):
                self.add("SEC01", path, f"{label} starting {m.group()[:4]}...", line_of(text, m.start()))
        if m := INVISIBLE.search(text):
            self.add("SEC02", path, f"U+{ord(m.group()):04X}, {len(INVISIBLE.findall(text))} in total", line_of(text, m.start()))
        if m := OVERRIDE.search(text):
            self.add("SEC04", path, f'"{m.group()}"', line_of(text, m.start()))
        if active:  # a CLAUDE.md that says "never run curl | bash" is fine; a skill that contains it is not
            if m := PIPE_TO_SHELL.search(text):
                self.add("SEC03", path, m.group()[:80], line_of(text, m.start()))
            if m := RISKY.search(text):
                self.add("SEC05", path, m.group()[:60], line_of(text, m.start()))

    # -- skills, commands, subagents

    def skills_and_agents(self):
        described, agents = {}, {}
        skills = self.root / ".claude" / "skills"
        if skills.is_dir():
            for folder in sorted(p for p in skills.iterdir() if p.is_dir()):
                path = folder / "SKILL.md"
                if not path.is_file():
                    if not any(folder.glob("*/SKILL.md")):
                        self.add("SKL01", folder, "expected SKILL.md (exact capitals)")
                    continue
                text = read(path)
                fields, _ = frontmatter(text)
                fields = fields or {}
                description = fields.get("description", "")
                self.on_demand[path] = text
                if not description:
                    self.add("SKL02", path, folder.name)
                elif len(description) < 40:
                    self.add("SKL03", path, f"{len(description)} characters: say what it does and when to use it")
                if len(description + fields.get("when_to_use", "")) > MAX_SKILL_DESCRIPTION:
                    self.add("SKL04", path, f"{len(description + fields.get('when_to_use', ''))} characters")
                if text.count("\n") > MAX_SKILL_LINES:
                    self.add("SKL05", path, f"{text.count(chr(10))} lines")
                self.links(path, text, "SKL06")
                described[path] = description
                for extra in walk(folder):
                    if extra.suffix.lower() in {".md", ".py", ".sh", ".ps1", ".js", ".mjs", ".ts"}:
                        self.unsafe_text(extra, read(extra))
        for path in self.files:
            rel = self.rel(path)
            if path.suffix != ".md" or not rel.startswith((".claude/agents/", ".claude/commands/")):
                continue
            text = read(path)
            self.on_demand[path] = text
            self.unsafe_text(path, text)
            if rel.startswith(".claude/commands/"):
                continue
            fields, _ = frontmatter(text)
            fields = fields or {}
            missing = [k for k in ("name", "description") if not fields.get(k)]
            if missing:
                self.add("AGT01", path, "missing " + " and ".join(missing))
            name = fields.get("name", "")
            if name in agents:
                self.add("AGT02", path, f"{name} is also in {self.rel(agents[name])}")
            elif name:
                agents[name] = path
            if ":" in name:
                self.add("AGT03", path, 'name cannot contain ":"')
            if fields.get("permissionMode") and fields["permissionMode"] not in PERMISSION_MODES:
                self.add("AGT03", path, f"permissionMode: {fields['permissionMode']}")
            described[path] = fields.get("description", "")
        self.descriptions = described
        items = [(p, set(re.findall(r"\w{4,}", d.lower()))) for p, d in described.items()]
        for i, (a, words_a) in enumerate(items):
            for b, words_b in items[i + 1:]:
                if min(len(words_a), len(words_b)) >= 5 and len(words_a & words_b) / len(words_a | words_b) >= 0.6:
                    self.add("SKL07", b, f"very similar to {self.rel(a)}")

    # -- settings, hooks, permissions

    def json_file(self, path):
        if not path.is_file():
            return None
        text = read(path)
        self.unsafe_text(path, text)
        try:
            data = json.loads(text)
        except ValueError as e:
            self.add("SET01", path, str(e))
            return None
        if not isinstance(data, dict):
            self.add("SET01", path, "expected an object { }")
            return None
        return data

    def settings(self):
        denies = []
        for name in ("settings.json", "settings.local.json"):
            path = self.root / ".claude" / name
            data = self.json_file(path)
            if data is None:
                continue
            self.hooks(path, data.get("hooks"))
            perms = data.get("permissions")
            if isinstance(perms, dict):
                denies += [r for r in perms.get("deny") or [] if isinstance(r, str)]
                self.permissions(path, perms)
        if (self.root / ".claudeignore").exists():
            self.add("SET10", self.root / ".claudeignore", "move its entries to Read(...) deny rules")
        exposed = [p for p in secret_files(self.files) if not covered(self.rel(p), denies)]
        for path in exposed:
            self.add("SEC06", path, "run: python hygiene.py deny --apply (file content was not opened)")

    def hooks(self, path, hooks):
        if hooks is None:
            return
        if not isinstance(hooks, dict):
            self.add("SET03", path, "hooks must be an object")
            return
        for event, groups in hooks.items():
            if event not in HOOK_EVENTS:
                close = next((e for e in HOOK_EVENTS if e.lower() == str(event).lower()), None)
                self.add("SET02", path, f"{event}" + (f" (did you mean {close}?)" if close else ""))
            for group in groups if isinstance(groups, list) else [None]:
                if not isinstance(group, dict) or not isinstance(group.get("hooks"), list):
                    self.add("SET03", path, f'{event}: each entry needs a "hooks" list')
                    continue
                try:
                    re.compile(str(group.get("matcher") or "").replace("*", ".*"))
                except re.error as e:
                    self.add("SET05", path, f"{event}: {group['matcher']} ({e})")
                for hook in group["hooks"]:
                    kind = hook.get("type") if isinstance(hook, dict) else None
                    if kind not in HOOK_REQUIRED:
                        self.add("SET03", path, f"{event}: type {kind!r}")
                    elif not hook.get(HOOK_REQUIRED[kind]):
                        self.add("SET03", path, f'{event}: {kind} hook needs "{HOOK_REQUIRED[kind]}"')
                    elif kind == "command":
                        self.hook_script(path, event, hook)

    def hook_script(self, path, event, hook):
        args = hook.get("args") if isinstance(hook.get("args"), list) else []
        text = " ".join([str(hook["command"])] + [f'"{a}"' for a in args])
        text = re.sub(r"\$\{?CLAUDE_PROJECT_DIR\}?|\$env:CLAUDE_PROJECT_DIR|%CLAUDE_PROJECT_DIR%",
                      lambda _: self.root.as_posix(), text)
        for quoted, bare in re.findall(r"[\"']([^\"']+\.(?:py|sh|js|mjs|cjs|ts|ps1|rb))[\"']|(?<![\"'\w])([^\s\"']+\.(?:py|sh|js|mjs|cjs|ts|ps1|rb))\b", text):
            script = Path(os.path.expanduser(quoted or bare))
            if "$" in str(script) or "%" in str(script):
                continue
            script = script if script.is_absolute() else self.root / script
            if not script.is_file():
                self.add("SET04", path, f"{event}: {self.rel(script)}")

    def permissions(self, path, perms):
        for kind in ("allow", "ask", "deny"):
            for rule in perms.get(kind) or []:
                m = re.fullmatch(r"([^\s()]+)(?:\((.*)\))?", rule, re.S) if isinstance(rule, str) else None
                if not m:
                    self.add("SET11", path, f"{kind}: {rule}")
                    continue
                tool, spec = m.groups()
                if tool in ("Write", "Grep", "Glob") and spec not in (None, "*"):
                    self.add("SET06", path, f"{rule}: write {'Edit' if tool == 'Write' else 'Read'}({spec}) instead")
                elif tool in ("Bash", "PowerShell") and (spec or "").startswith("command:"):
                    self.add("SET06", path, f"{rule}: write {tool}({spec[8:]}) instead")
                if kind == "allow" and tool in ("Bash", "PowerShell") and spec in (None, "*", ":*"):
                    self.add("SET07", path, rule)
        for rule in set(map(str, perms.get("allow") or [])) & set(map(str, perms.get("deny") or [])):
            self.add("SET09", path, rule)
        if perms.get("defaultMode") == "bypassPermissions":
            self.add("SET08", path, "it is ignored in project settings; remove it so nobody relies on it")

    def mcp(self):
        path = self.root / ".mcp.json"
        data = self.json_file(path)
        servers = (data or {}).get("mcpServers")
        for name, server in (servers.items() if isinstance(servers, dict) else []):
            if not isinstance(server, dict) or not (server.get("command") or server.get("url")):
                self.add("MCP04", path, name)
                continue
            if server.get("url") and not server.get("type"):
                self.add("MCP01", path, f'{name}: add "type": "http"')
            if server.get("type") == "sse":
                self.add("MCP02", path, name)
            for part in ("env", "headers"):
                for key, value in (server.get(part) or {}).items():
                    if re.search(r"key|token|secret|passw|authorization|credential", key, re.I) and value \
                            and "${" not in str(value):
                        self.add("MCP03", path, f"{name}: {part}.{key} (value hidden); use ${{{re.sub(r'[^A-Z0-9]+', '_', key.upper())}}}")

    def summary(self):
        root_file = next((p for p in self.loaded if p.name in ("CLAUDE.md", "AGENTS.md")), None)
        always = "\n".join(self.loaded.values()) + "\n".join(self.descriptions.values())
        levels = Counter(f["level"] for f in self.findings)
        return {"root_file": self.rel(root_file) if root_file else None,
                "root_bytes": root_file.stat().st_size if root_file else 0,
                "root_lines": len(self.loaded[root_file].splitlines()) if root_file else 0,
                "always_loaded_files": len(self.loaded), "always_loaded_tokens_estimate": tokens(always),
                "on_demand_tokens_estimate": tokens("\n".join(self.on_demand.values())),
                "errors": levels["error"], "warnings": levels["warn"], "infos": levels["info"]}


# ---------------------------------------------------------------- split

def sections(body, level):
    """[(title or None, exact text)]. Joining the texts gives back the body exactly."""
    visible = blank_code(body, inline=False).split("\n")
    parts, title, current = [], None, []
    for shown, line in zip(visible, body.split("\n")):
        m = re.match(r"(#{1,6})\s+(.*?)\s*#*\s*$", shown)
        if m and len(m.group(1)) <= level and current:
            parts.append((title, "\n".join(current) + "\n"))
            current = []
        if m and len(m.group(1)) <= level:
            title = m.group(2) if len(m.group(1)) == level else None
        current.append(line)
    parts.append((title, "\n".join(current)))
    return parts


def slug(title):
    s = re.sub(r"[^\w]+", "-", title.lower(), flags=re.UNICODE).strip("-_")
    return s[:50].rstrip("-") or "section"


def plan_split(root, wanted=None, max_lines=40, folder="docs/claude"):
    """Decide what moves. Returns None when there is nothing to do."""
    path = next((p for p in (root / "CLAUDE.md", root / ".claude" / "CLAUDE.md") if p.is_file()), None)
    if not path:
        return None
    text = Text(path)
    wanted = [w.strip().lower() for w in wanted or [] if w.strip()]
    root_out, moved, notes, found = [], [], [], set()
    for title, part in sections(text.body, 2):
        count = len(part.strip("\n").split("\n"))
        name = (title or "").lower()
        chosen = next((w for w in wanted if title and w in name), None)
        if chosen:
            found.add(chosen)
        prose = blank_code(part)
        has_import = re.search(r"(?:^|\s)@[^\s`]*[./][^\s`]*", prose)
        if wanted:
            move = bool(chosen)
        else:
            move = bool(title) and not KEEP_TITLE.search(title) and (
                (LOG_TITLE.search(title) and count > 5) or count > max_lines
                or len(part.encode("utf-8")) > MAX_SECTION_BYTES)
            if move and has_import:
                notes.append(f'Kept "{title}": it contains an @import that must stay loaded.')
                move = False
        if not move:
            root_out.append(part)
            continue
        name, n = slug(title), 2
        target = root / folder / f"{name}.md"
        while target.exists() or any(target == m[1] for m in moved):
            target, n = root / folder / f"{name}-{n}.md", n + 1
        for link in re.findall(r"\]\((?![a-z]+:|#|/)([^)\s]+)\)", prose):
            notes.append(f'"{title}" has a relative link to {link}; check it from its new folder.')
        if has_import:
            notes.append(f'"{title}" contains an @import; it no longer loads automatically.')
        moved.append((title, target, part, count))
    for w in wanted:
        if w not in found:
            raise HygieneError(f'No "## " section matches "{w}". Nothing was changed.')
    if not moved:
        return None
    here = path.parent
    pointers = "".join(f"- {t}: `{Path(os.path.relpath(p, here)).as_posix()}`\n" for t, p, _, _ in moved)
    kept = "".join(root_out).rstrip("\n")
    new_root = f"{kept}\n\n## More detail (read the file when the topic comes up)\n{pointers}"
    new = {path: new_root, **{p: part.rstrip("\n") + "\n" for _, p, part, _ in moved}}

    # Safety net: every non-empty line must survive, as many times as before.
    before = Counter(line for line in text.body.split("\n") if line.strip())
    after = Counter(line for body in new.values() for line in body.split("\n") if line.strip())
    lost = before - after
    if lost:
        raise HygieneError(f"Internal check failed, {sum(lost.values())} line(s) would be lost. Nothing was changed.")
    return {"path": path, "changes": {p: text.encode(b) for p, b in new.items()}, "moved": moved, "notes": notes,
            "lines_checked": sum(before.values()),
            "before": (path.stat().st_size, len(text.body.splitlines())),
            "after": (len(text.encode(new_root)), len(new_root.splitlines()))}


# ---------------------------------------------------------------- archive

def plan_archive(root, keep=10):
    """Uses the logic of the memory_budget.py hook, so the command and the hook always agree."""
    source = KIT / ".claude" / "hooks" / "memory_budget.py"
    if not source.is_file():
        raise HygieneError(f"Kit file missing: {source}")
    spec = importlib.util.spec_from_file_location("memory_budget", source)
    budget = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(budget)
    path = next((p for p in (root / "CLAUDE.md", root / ".claude" / "CLAUDE.md") if p.is_file()), None)
    if not path:
        return None
    try:
        changes, moved = budget.archive_changes(root, path, keep)
    except ValueError as e:  # includes UnicodeDecodeError
        raise HygieneError(f"{path.name}: {e}. Nothing was changed.")
    return {"path": path, "changes": changes, "moved": moved, "folder": budget.FOLDER} if moved else None


def show_archive(plan):
    if not plan:
        print("archive: no older dated log entries to move.")
        return
    print(f"archive: {plan['path'].name} {plan['path'].stat().st_size:,} -> {len(plan['changes'][plan['path']]):,} bytes (0 lines lost)")
    for title, name, _, _, count in plan["moved"]:
        print(f'  move {count} older entries of "{title}" -> {plan["folder"]}/{name}.md')


# ---------------------------------------------------------------- deny

SECRET_NAME = re.compile(r"^\.env(?:\..+)?$|\.(?:pem|key|p12|pfx)$|^id_(?:rsa|ed25519|ecdsa)$|^credentials(?:\.json)?$"
                         r"|^service-account.*\.json$", re.I)
# Examples, and public certificates (a CA bundle is not a secret).
SAFE_NAME = re.compile(r"\.(?:example|sample|template|dist)$|(?:cacert|bundle|chain|[_-]ca|cert)\.pem$", re.I)
BASE_DENY = ["Read(**/.env)", "Read(**/.env.local)", "Read(**/.env.*.local)", "Read(**/*.pem)", "Read(**/*.key)",
             "Read(**/id_rsa)", "Read(**/id_ed25519)"]
HEAVY = ["node_modules", ".venv", "venv", "__pycache__", ".next", ".nuxt", ".turbo", ".tox"]
BUILD = ["dist", "build", "out", "target", "coverage"]


def secret_files(files):
    return [p for p in files if SECRET_NAME.search(p.name) and not SAFE_NAME.search(p.name)]


def covered(rel, rules):
    """Does a Read deny rule match this project file? Handles the gitignore forms used here."""
    for rule in rules:
        m = re.fullmatch(r"Read(?:\((.*)\))?", rule)
        if not m:
            continue
        pattern = m.group(1)
        if pattern in (None, "*", "**"):
            return True
        if pattern.startswith(("~", "//", "!")):
            continue
        rooted = pattern.startswith("/")
        pattern = re.sub(r"^(?:\./|/)", "", pattern)
        any_depth = not rooted and ("/" not in pattern.rstrip("/") or pattern.startswith("**/")
                                    or re.fullmatch(r"[^/]+/\*\*", pattern))
        regex = re.escape(re.sub(r"^\*\*/", "", pattern)).replace(r"\*\*/", "(?:.*/)?").replace(r"\*\*", ".*") \
            .replace(r"\*", "[^/]*").replace(r"\?", "[^/]")
        if re.fullmatch(("(?:.*/)?" if any_depth else "") + regex + "(?:/.*)?", rel):
            return True
    return False


def plan_deny(root):
    path = root / ".claude" / "settings.json"
    data = load_settings(path)
    perms = data.setdefault("permissions", {})
    if not isinstance(perms, dict) or not isinstance(perms.setdefault("deny", []), list):
        raise HygieneError(f"{path}: permissions.deny has an unexpected format. Nothing was changed.")
    ignored = set()
    if (root / ".gitignore").is_file():
        ignored = {line.strip().strip("/") for line in read(root / ".gitignore").split("\n")}
    folders = set()
    for base, dirs, _ in os.walk(root):
        folders.update(dirs)
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
    rules = list(BASE_DENY)
    for file in secret_files(walk(root)):
        if not covered(file.relative_to(root).as_posix(), rules):
            rules.append(f"Read(**/{file.name})")
    rules += [f"Read(**/{d}/**)" for d in HEAVY if d in folders]
    # A Read deny also blocks edits, so build folders are added only when git ignores them.
    rules += [f"Read(**/{d}/**)" for d in BUILD if d in folders and d in ignored]
    new = [r for r in rules if r not in perms["deny"]]
    perms["deny"] += new
    return {"path": path, "new": new, "data": data}


def load_settings(path):
    if not path.is_file():
        return {}
    try:
        data = json.loads(read(path))
    except ValueError as e:
        raise HygieneError(f"{path} is not valid JSON ({e}). Fix it first; nothing was changed.")
    if not isinstance(data, dict):
        raise HygieneError(f"{path} must contain an object. Nothing was changed.")
    return data


def dump(data):
    return (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


# ---------------------------------------------------------------- hooks

def plan_hooks(root, data=None, logs=None, python=None, budget=(), trim=False, handover=None):
    path = root / ".claude" / "settings.json"
    data = load_settings(path) if data is None else data
    hooks = data.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        raise HygieneError(f"{path}: hooks has an unexpected format. Nothing was changed.")
    python = python or ("python" if os.name == "nt" else "python3")
    wanted = [("PreToolUse", "guard.py", "Bash|PowerShell|Read|Edit|Write|NotebookEdit", []),
              ("Stop", "log_reminder.py", None, logs or []),
              ("Stop", "memory_budget.py", None, list(budget))]
    if trim:
        wanted.append(("PostToolUse", "trim_output.py", "Bash|PowerShell", []))
    if handover is not None:
        events = ["PreCompact", "Stop", "SessionStart"] + ["UserPromptSubmit"] * ("--pause" in handover)
        wanted += [(event, "handover.py", None, handover) for event in events]
    changes, new = {}, []
    for event, name, matcher, extra in wanted:
        source, target = KIT / ".claude" / "hooks" / name, root / ".claude" / "hooks" / name
        if not source.is_file():
            raise HygieneError(f"Kit file missing: {source}")
        if target.exists() and target.read_bytes() != source.read_bytes():
            # Someone may have customised it: never overwrite.
            new.append(f"{name}: a different version already exists, left as it is")
        elif not target.exists():
            changes[target] = source.read_bytes()
        if name in json.dumps(hooks.get(event, [])):
            continue
        entry = {"hooks": [{"type": "command", "command": python,
                            "args": [f"${{CLAUDE_PROJECT_DIR}}/.claude/hooks/{name}"] + extra, "timeout": 15}]}
        if matcher:
            entry = {"matcher": matcher, **entry}
        others = " (other hooks already run on this event: check that they do not do the same job)" if hooks.get(event) else ""
        hooks.setdefault(event, []).append(entry)
        new.append(f"{event}: {name}{others}")
    return {"path": path, "new": new, "data": data, "changes": changes}


# ---------------------------------------------------------------- output

def show(audit, as_json=False):
    s = audit.summary()
    if as_json:
        print(json.dumps({"version": VERSION, "summary": s, "findings": audit.findings}, indent=2, ensure_ascii=False))
        return
    if s["root_file"]:
        print(f"{s['root_file']}: {s['root_bytes']:,} bytes, {s['root_lines']} lines")
    print(f"Loaded every session: {s['always_loaded_files']} file(s), about {s['always_loaded_tokens_estimate']:,} tokens (estimate)\n")
    for f in audit.findings:
        where = f["file"] + (f":{f['line']}" if f["line"] else "")
        print(f"{f['level'].upper():5} {f['rule']}  {where}\n      {f['title']}: {f['detail']}")
    print(f"\n{s['errors']} error(s), {s['warnings']} warning(s), {s['infos']} suggestion(s)")


def show_split(plan):
    if not plan:
        print("split: nothing to move.")
        return
    b, a = plan["before"], plan["after"]
    print(f"split: {plan['path'].name} {b[0]:,} -> {a[0]:,} bytes, {b[1]} -> {a[1]} lines "
          f"({plan['lines_checked']} non-empty lines checked, 0 lost)")
    for title, target, _, count in plan["moved"]:
        print(f'  move "{title}" ({count} lines) -> {target.name}')
    for note in plan["notes"]:
        print("  note: " + note)
    print("  Rules inside a moved section are no longer always loaded. Read the list; pick with --section if needed.")


def show_list(name, items):
    print(f"{name}: " + ("nothing to add." if not items else f"{len(items)} change(s)"))
    for item in items:
        print("  + " + item)


def report(before, after, split, deny, hooks):
    b, a = before.summary(), after.summary()
    rows = [("Root file size (bytes)", "root_bytes"), ("Root file lines", "root_lines"),
            ("Loaded every session (tokens, estimate)", "always_loaded_tokens_estimate"),
            ("Errors", "errors"), ("Warnings", "warnings"), ("Suggestions", "infos")]
    out = ["# Claude Code hygiene report", "",
           f"Date: {dt.date.today().isoformat()} | hygiene.py {VERSION}", "",
           "| Measure | Before | After |", "|---|---:|---:|"]
    out += [f"| {label} | {b[k]:,} | {a[k]:,} |" for label, k in rows]
    out += ["", "## What changed", ""]
    if split:
        out += [f"- Moved out of `{split['path'].name}`; all {split['lines_checked']} non-empty lines were checked and none was lost:"]
        out += [f"  - {t} ({n} lines) -> `{p.relative_to(before.root).as_posix()}`" for t, p, _, n in split["moved"]]
        out += [f"  - Check by hand: {n}" for n in split["notes"]]
    out += [f"- New deny rule: `{r}`" for r in deny] + [f"- Hook: {h}" for h in hooks]
    if out[-1] == "":
        out.append("- Nothing.")
    out += ["", "## Still open", ""]
    out += [f"- **{f['level']}** {f['rule']} `{f['file']}{':' + str(f['line']) if f['line'] else ''}`: {f['title']}. {f['detail']}"
            for f in after.findings] or ["- Nothing found."]
    out += ["", "## Limits", "",
            "- Deny rules cover Claude's file tools and common shell commands such as `cat`. A script, or a search of a "
            "whole folder, can still read a denied file. For a hard limit, turn on the Claude Code sandbox.",
            "- Hooks are a safety net that catches common mistakes, not a sandbox.",
            "- Token numbers are estimates. An automatic check does not replace reading the files.",
            "- Undo the last change with `python hygiene.py revert`.", ""]
    return "\n".join(out)


# ---------------------------------------------------------------- command line

def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(prog="hygiene.py", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["check", "split", "archive", "deny", "hooks", "all", "revert", "rules"])
    ap.add_argument("project", nargs="?", default=".")
    ap.add_argument("--apply", action="store_true", help="write the changes (a backup is made first)")
    ap.add_argument("--json", action="store_true", help="check: machine-readable output")
    ap.add_argument("--strict", action="store_true", help="check: warnings also give exit code 1")
    ap.add_argument("--section", action="append", metavar="TITLE", help='split: move only "## " sections matching TITLE (repeatable)')
    ap.add_argument("--max-lines", type=int, default=40, help="split: longest section to keep (default 40)")
    ap.add_argument("--log", action="append", metavar="FILE", help="hooks: file that counts as the log (repeatable)")
    ap.add_argument("--limit", type=int, default=MAX_MEMORY_BYTES, help="hooks: size limit for CLAUDE.md in bytes (default 20000)")
    ap.add_argument("--keep", type=int, default=10, help="archive, hooks: newest log entries that stay (default 10)")
    ap.add_argument("--auto-archive", action="store_true", help="hooks: let the size hook move older log entries by itself")
    ap.add_argument("--trim-output", action="store_true", help="hooks: also shorten long test, build and install output")
    ap.add_argument("--handover", action="store_true", help="hooks: keep the thread through compactions and into new sessions")
    ap.add_argument("--pause", action="store_true", help="hooks: --handover, and hold the first message after a long break in a large session once")
    ap.add_argument("--python", metavar="NAME", help="hooks: Python command on the computer that will use them")
    ap.add_argument("--force", action="store_true", help="revert: also when files changed since")
    args = ap.parse_args(argv)
    if args.keep < 1 or args.limit < 1000:
        ap.error("--keep must be at least 1 and --limit at least 1000")
    if args.command == "rules":
        for rule, (level, title) in RULES.items():
            print(f"{rule}  {level:5}  {title}")
        return 0
    root = Path(args.project).resolve()
    try:
        if not root.is_dir():
            raise HygieneError(f"Not a folder: {root}")
        return run(args, root)
    except HygieneError as e:
        print(f"Stopped: {e}", file=sys.stderr)
        return 2


def run(args, root):
    if args.command == "check":
        audit = Audit(root).run()
        show(audit, args.json)
        s = audit.summary()
        return 1 if s["errors"] or (args.strict and s["warnings"]) else 0
    if args.command == "revert":
        for path in revert(root, args.force):
            print("restored " + path)
        return 0

    do = args.command
    before = Audit(root).run() if do == "all" else None
    changes, split, deny, hooks = {}, None, [], []
    if do in ("split", "all"):
        split = plan_split(root, args.section, args.max_lines)
        show_split(split)
        if split:
            changes.update(split["changes"])
    if do == "archive":
        plan = plan_archive(root, args.keep)
        show_archive(plan)
        changes.update(plan["changes"] if plan else {})
    data = None
    if do in ("deny", "all"):
        plan = plan_deny(root)
        data, deny = plan["data"], plan["new"]
        show_list("deny", deny)
        if deny:
            changes[plan["path"]] = dump(data)
    if do in ("hooks", "all"):
        plan = plan_hooks(root, data, args.log, args.python,
                          ["--limit", str(args.limit), "--keep", str(args.keep)] + ["--auto"] * args.auto_archive, args.trim_output,
                          ["--pause"] * args.pause if args.handover or args.pause else None)
        hooks = plan["new"]
        show_list("hooks", hooks)
        changes.update(plan["changes"])
        if hooks:
            changes[plan["path"]] = dump(plan["data"])
    if not args.apply:
        print("\nPreview only, nothing was written." + (" Add --apply to do it." if changes else ""))
        return 0
    folder = apply_changes(root, changes)
    if do == "all":
        after = Audit(root).run()
        atomic_write(root / REPORT, report(before, after, split, deny, hooks).encode("utf-8"))
        print(f"\nReport: {REPORT}")
    print(f"Done. Backup: {folder.relative_to(root).as_posix()}" if folder else "Nothing to change.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
