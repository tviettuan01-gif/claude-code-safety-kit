# Claude Code Safety Kit

See where your tokens go, clean up a Claude Code setup, protect it and keep it small. Plain Python, no dependencies, no network access.

New to the command line? Start with [GETTING-STARTED.md](GETTING-STARTED.md).

## Try it (nothing is written)
```
python hygiene.py check path/to/your/project
python hygiene.py all   path/to/your/project
```
On macOS and Linux, type `python3` instead of `python`.

## Where do your tokens go?
```
python token_report.py
```
Adds up the session files on your computer and shows the share of each cost: re-reading the conversation, reloading an old session after a break, new content, answers, subagents, and `CLAUDE.md`. It prints numbers only: no chat text, file names or commands, and projects appear as "Project 1". `--save report.json` writes the same numbers so you can send them to someone. Shares use API list prices; subscription limits may count differently.

After a change, `python token_report.py --changed 2026-12-15` compares the days before and after that date: cost per message, size of a new session, context per request, and reloads after breaks. It counts every model at one price list and says so when the difference is no larger than your usual ups and downs. Claude Code deletes old sessions after 30 days by default, so run it in time.

## Does Claude still know the rules?
`/memory-quiz write`, then `/memory-quiz before`, clean up, and `/memory-quiz after`. It asks a fresh Claude ten questions about your project and shows which rule got lost. Start each run in a new session. Copy `.claude/skills/memory-quiz` into your project first.

## What fills a new session?
```
python context_check.py
```
Shows how many tokens a session uses before any work, and which plugins, MCP servers and skills were listed but never used in the last 30 days, with the place to turn each one off. It changes nothing. Most of a new session is Claude Code itself, which you cannot remove; this shows the part you can. Names stay on your screen: `--save` writes numbers only.

It also replays your past command output through `trim_output.py` and tells you whether that hook is worth installing.

## What it does
| Command | Result |
|---|---|
| `check` | Looks for problems in `CLAUDE.md`, rules, skills, subagents, commands, settings, hooks and `.mcp.json`. `--json` and `--strict` for CI. |
| `split` | Moves logs and long sections out of `CLAUDE.md` into `docs/claude/` and leaves a pointer. Stops if a single line would be lost. |
| `archive` | Moves older dated entries from a log section to `docs/claude/archive/` and keeps the newest 10 (`--keep N`). |
| `deny` | Adds `permissions.deny` rules for secret files and heavy folders found in your project. Keeps your existing settings. |
| `hooks` | Installs the hooks below (the last two only when you ask for them). Never overwrites a hook you changed. |
| `all` | Everything above, plus `CLAUDE-HYGIENE-REPORT.md` with before and after numbers. |
| `revert` | Undoes the last change, byte for byte. Refuses if you edited the files since, unless you add `--force`. |
| `rules` | Lists every check with its ID and level. |

`split`, `archive`, `deny`, `hooks` and `all` only show a preview until you add `--apply`. Every `--apply` saves a backup in `.claude/hygiene-backups/`.

### Examples of what `check` finds
- `CLAUDE.md` over 200 lines or 20 KB, broken or circular `@imports`, files and npm scripts that no longer exist
- Secrets pasted into config files (never printed), invisible characters, skills that download and run code
- Hooks that never run because of a typo or a missing script, permission rules that never match
- Secret files that no deny rule covers (reported by name, never opened)
- MCP servers with a missing type or a credential written in the file

## The hooks
| Hook | What it does |
|---|---|
| `guard.py` | Blocks `rm -rf`, force push, `git reset --hard`, `DROP TABLE`, download-and-run commands, and access to secret files. |
| `log_reminder.py` | If Claude edited files but not the log, reminds it once per turn. Never loops. Choose the log with `--log docs/LOG.md`. |
| `memory_budget.py` | If `CLAUDE.md` changed and is over the limit (`--limit`, default 20000 bytes), asks Claude once to move detail out. With `--auto-archive` it first moves older log entries by itself. |
| `trim_output.py` | Optional. Shortens long output of successful tests, builds and installs: first and last lines plus every error or warning. The full text stays in `.claude/command-output/`. Commands that read or search files, and failed commands, are never touched. |
| `handover.py` | Optional, `--handover`. Keeps the thread of long sessions; see below. |

### Long sessions
Long conversations are often the largest cost: every request reads all of it, and after a break of over an hour it is usually loaded again in full. Starting fresh is cheaper, but only if nothing important is lost. `python hygiene.py hooks --handover --apply` installs one script that:
- tells a compaction what to keep: your rules, decisions with reasons, open work, the files edited so far
- asks Claude for a short handover note when the conversation passes 150,000 tokens, and again after 100,000 more
- shows new sessions where the recent notes are, so you can write "continue from ..."
- tells you the size and price of reopening an old conversation, before you send a message

With `--pause` it also holds your first message once after a break of over an hour in a large session, so you can choose. Send it again to continue. Do not use `--pause` in a project with `/loop` or scheduled prompts.

Each session has its own note in `docs/claude/handover/`, ignored by git. Delete old ones when you like. Claude Code also has its own idle compaction; this works next to it.

## Also included
`CLAUDE.md.template`, a ready `.claude/settings.json`, and four skills: `/release-notes`, `/review-diff`, `/write-tests` and `/memory-quiz`. To use them, copy them into your project. On macOS and Linux, change `"python"` to `"python3"` in the copied `settings.json` (`hygiene.py hooks` does this for you).

## Limits
- Hooks and deny rules catch common mistakes. They are not a sandbox: a script can still open a denied file. For a hard limit, turn on the Claude Code sandbox and keep secrets out of the repo.
- Rules inside a section that `split` moves are no longer loaded in every session. Read the preview and choose with `--section "Title"` if needed.
- Token numbers are estimates. The checks do not judge whether your instructions are good.

## Tests
```
python -m unittest discover tests
```
See [TESTED.md](TESTED.md) for versions. License: MIT.
