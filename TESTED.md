# Tested with

| Date | What | System | Python | Result |
|---|---|---|---|---|
| 2026-12-29 | Full test suite | Windows 11 | 3.12.10 | Passed |
| 2026-12-29 | `split` on a copy of a real 42.8 KB `CLAUDE.md` | Windows 11 | 3.12.10 | 12.7 KB, 0 lines lost, `revert` byte-identical |
| 2026-12-29 | Both hooks in a live Claude Code 2.1.358 session | Windows 11 | 3.12.10 | `rm -rf` and a script reading `.env` blocked; one log reminder, no loop |
| 2026-12-30 | `archive` + `split` on copies of three real files (43 to 82 KB) | Windows 11 | 3.12.10 | 0 lines lost in each, `revert` identical |
| 2026-12-30 | `token_report.py` on 75 real sessions | Windows 11 | 3.12.10 | Ran; shares close to a separate earlier calculation |
| 2026-12-30 | `context_check.py` on 75 real sessions | Windows 11 | 3.12.10 | Ran; found 26 of 64 listed items unused. `trim_output.py` would have saved 0% on this computer, so it stays optional |
| 2026-12-30 | `trim_output.py` in a live Claude Code 2.1.358 session, 400 made-up tests | Windows 11 | 3.12.10 | Claude received 1,780 of 21,346 characters; the warning line stayed, the full copy was saved |
| 2026-12-30 | `memory_budget.py --auto` in the same session | Windows 11 | 3.12.10 | 21 old log entries archived at the end of the turn, all 31 still there |
| 2026-12-30 | `handover.py` at the end of a turn, live, with a lower limit | Windows 11 | 3.12.10 | Claude was asked once and wrote a 53-line note with rules, reasons and open work |
| 2026-12-30 | `handover.py` through `/compact` and `/clear`, live | Windows 11 | 3.12.10 | The summary kept rules, reasons and open work; the empty session found the note from "continue the unfinished work" and did the right task |
| 2026-12-30 | `token_report.py --changed` with made-up change dates on real sessions | Windows 11 | 3.12.10 | Never reported a saving that was not there. With a simulated saving it found 20% in 3 of 10 cases, 30% in 9 of 10 |

`/memory-quiz`: the first live run showed that it needs a new session; this is now checked by the skill. Then a full run on a made-up project (2026-12-30, Claude Code desktop app): `CLAUDE.md` went from 2,777 to 740 bytes, 10 of 10 right before and after. After the cleanup, the answers about moved detail came from opening the moved files. One small project, one run each.

The other parts of `handover.py` (reopened session, `--pause`) have automated tests with simulated input. They have not been tried in a live session yet.

The checks follow the official Claude Code documentation as read on 2026-12-29.

The test suite also runs on Windows, macOS and Linux with every push; see the **Actions** tab for the current result.
