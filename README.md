# Claude Code Safety Kit

Check, clean up and protect a Claude Code setup. One Python file, two hooks, no dependencies, no network access.

New to the command line? Start with [GETTING-STARTED.md](GETTING-STARTED.md).

## Try it (nothing is written)
```
python hygiene.py check path/to/your/project
python hygiene.py all   path/to/your/project
```
On macOS and Linux, type `python3` instead of `python`.

## What it does
| Command | Result |
|---|---|
| `check` | Looks for problems in `CLAUDE.md`, rules, skills, subagents, commands, settings, hooks and `.mcp.json`. `--json` and `--strict` for CI. |
| `split` | Moves logs and long sections out of `CLAUDE.md` into `docs/claude/` and leaves a pointer. Stops if a single line would be lost. |
| `deny` | Adds `permissions.deny` rules for secret files and heavy folders found in your project. Keeps your existing settings. |
| `hooks` | Installs the two hooks below. Never overwrites a hook you changed. |
| `all` | Everything above, plus `CLAUDE-HYGIENE-REPORT.md` with before and after numbers. |
| `revert` | Undoes the last change, byte for byte. Refuses if you edited the files since, unless you add `--force`. |
| `rules` | Lists every check with its ID and level. |

`split`, `deny`, `hooks` and `all` only show a preview until you add `--apply`. Every `--apply` saves a backup in `.claude/hygiene-backups/`.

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

## Also included
`CLAUDE.md.template`, a ready `.claude/settings.json`, and three skills: `/release-notes`, `/review-diff`, `/write-tests`. To use them, copy them into your project. On macOS and Linux, change `"python"` to `"python3"` in the copied `settings.json` (`hygiene.py hooks` does this for you).

## Limits
- Hooks and deny rules catch common mistakes. They are not a sandbox: a script can still open a denied file. For a hard limit, turn on the Claude Code sandbox and keep secrets out of the repo.
- Rules inside a section that `split` moves are no longer loaded in every session. Read the preview and choose with `--section "Title"` if needed.
- Token numbers are estimates. The checks do not judge whether your instructions are good.

## Tests
```
python -m unittest discover tests
```
See [TESTED.md](TESTED.md) for versions. License: MIT.
