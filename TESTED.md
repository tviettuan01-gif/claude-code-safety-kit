# Tested with

| Date | What | System | Python | Result |
|---|---|---|---|---|
| 2026-12-29 | Full test suite | Windows 11 | 3.12.10 | Passed |
| 2026-12-29 | `split` on a copy of a real 42.8 KB `CLAUDE.md` | Windows 11 | 3.12.10 | 12.7 KB, 0 lines lost, `revert` byte-identical |
| 2026-12-29 | Both hooks in a live Claude Code 2.1.358 session | Windows 11 | 3.12.10 | `rm -rf` and a script reading `.env` blocked; one log reminder, no loop |
| 2026-12-30 | `archive` + `split` on copies of three real files (43 to 82 KB) | Windows 11 | 3.12.10 | 0 lines lost in each, `revert` identical |
| 2026-12-30 | `token_report.py` on 75 real sessions | Windows 11 | 3.12.10 | Ran; shares close to a separate earlier calculation |
| 2026-12-30 | `context_check.py` on 75 real sessions | Windows 11 | 3.12.10 | Ran; found 26 of 64 listed items unused. `trim_output.py` would have saved 0% on this computer, so it stays optional |

`memory_budget.py` and `trim_output.py` have automated tests with simulated input. They have not been tried in a live session yet.

The checks follow the official Claude Code documentation as read on 2026-12-29.

The test suite also runs on Windows, macOS and Linux with every push; see the **Actions** tab for the current result.
