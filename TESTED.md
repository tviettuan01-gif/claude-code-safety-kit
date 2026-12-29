# Tested with

| Date | What | System | Python | Result |
|---|---|---|---|---|
| 2026-12-29 | Full test suite | Windows 11 | 3.12.10 | Passed |
| 2026-12-29 | `split` on a copy of a real 42.8 KB `CLAUDE.md` | Windows 11 | 3.12.10 | 12.7 KB, 0 lines lost, `revert` byte-identical |
| 2026-12-29 | Both hooks in a live Claude Code 2.1.358 session | Windows 11 | 3.12.10 | `rm -rf` and a script reading `.env` blocked; one log reminder, no loop |

The checks follow the official Claude Code documentation as read on 2026-12-29.

The test suite also runs on Windows, macOS and Linux with every push; see the **Actions** tab for the current result.
