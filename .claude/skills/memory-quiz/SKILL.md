---
name: memory-quiz
description: Check that Claude still knows the project's rules after CLAUDE.md was shortened. Use when the user asks to write a memory quiz, run the memory quiz, or compare what Claude knows before and after a cleanup.
disable-model-invocation: true
argument-hint: "write | before | after"
---

# Memory quiz

Files, all in `docs/claude/quiz/`:
- `questions.md`: numbered questions only
- `answers.md`: for each number, the expected answer and the line it comes from
- `results.md`: one table row per question, one column per run

## `write` (before the cleanup)
1. Read `CLAUDE.md` and every file it imports.
2. Write 10 questions a new team member could get wrong, and save both files:
   - 5 about rules that must always hold. Describe a situation ("A customer asks for X. What do you do?"), do not quote the rule.
   - 2 about commands or paths, with one exact answer
   - 2 about detail or history that a cleanup is likely to move to another file
   - 1 about something `CLAUDE.md` does not say. Expected answer: "not in the instructions".
3. Every expected answer must rest on a line you can quote. No secrets or personal data in the files.
4. Show the user the questions and ask which rules matter most to them, if any are missing.

## `before` or `after` (a run)
Run this in a new session. A subagent sees `CLAUDE.md` as it was when the session started, so a run in the session
that changed the file tests the old text.

1. Start one general-purpose subagent. Give it the text of `questions.md` and this instruction, nothing else:
   "First list the headings of the project's CLAUDE.md as you were given it, without opening the file. Then answer from the project instructions you were given. You may open a file only if those instructions point to it for this topic.
   Do not open or search `docs/claude/quiz/`. Answer each question in one or two sentences, name any file you opened, and write
   'not in the instructions' when they do not say."
   Do not give it the expected answers, hints, or this conversation.
2. Compare its headings with `CLAUDE.md` on disk. If they differ, stop: do not score, and ask the user to type `/clear` and
   start the run again.
3. Compare its answers with `answers.md`. Mark each: `ok` (right without opening a file), `ok, opened FILE`, `partly`, or `wrong`.
   Judge the meaning, not the wording. When in doubt, choose the lower mark.
4. Add the column to `results.md` with the date and the size of `CLAUDE.md` in bytes. Keep the earlier columns.
5. Report the score as "N of 10", and quote every answer that is not `ok`, with what was expected.

## After the second run
- A rule that went from `ok` to anything else: propose moving that rule back into `CLAUDE.md`, and quote the line. Do not edit it yourself.
- Say plainly that ten questions are a sample, not a proof, and that one run can differ from the next.
