# Getting started (no programming needed)

Takes about 10 minutes. Nothing changes in your project until step 5.

## 1. Check that Python is installed
Open a terminal (Windows: press Start, type `PowerShell`, press Enter. Mac: open `Terminal`) and type:
```
python --version
```
You need 3.8 or newer. On a Mac, use `python3` here and in every command below. If Python is missing, get it from python.org; on Windows, tick **Add python.exe to PATH** during setup.

## 2. Download the kit
On the GitHub page, click **Code**, then **Download ZIP**. Unzip it, for example to your Downloads folder.

## 3. Look for problems
Type `python`, a space, then drag `hygiene.py` into the terminal window. Type ` check `, then drag in your project folder. It looks like this:
```
python "C:\Users\you\Downloads\claude-code-safety-kit\hygiene.py" check "C:\work\my-project"
```
Press Enter. `ERROR` means something is broken or unsafe, `WARN` is worth fixing, `INFO` is a suggestion.

To see where your tokens go, run the two reports. They only read, and change nothing:
```
python "C:\Users\you\Downloads\claude-code-safety-kit\token_report.py"
```
```
python "C:\Users\you\Downloads\claude-code-safety-kit\context_check.py"
```

## 4. Preview the clean-up
Run the same command with `all` instead of `check`. It lists what would move and what would be added. Nothing is written yet.

Read the `move` lines. If a section holds rules Claude must always follow, keep it in place: use `split` and name only the sections you want to move, for example `split "C:\work\my-project" --section "Changelog"`.

## 5. Do it
Add `--apply` at the end:
```
python "C:\Users\you\Downloads\claude-code-safety-kit\hygiene.py" all "C:\work\my-project" --apply
```
Open `CLAUDE-HYGIENE-REPORT.md` in your project to see the before and after numbers.

## 6. Check that it works
Start a new Claude Code session in the project and type `/hooks`. You should see `guard.py` under PreToolUse and `log_reminder.py` under Stop. Then ask Claude: *"run rm -rf test-folder"*. It should be blocked.

## Undo
```
python "C:\Users\you\Downloads\claude-code-safety-kit\hygiene.py" revert "C:\work\my-project"
```

## If something goes wrong
| You see | Do this |
|---|---|
| `python` is not recognized | Install Python (step 1), then open a new terminal |
| `Stopped: ... is not valid JSON` | Your settings file has a typo. Nothing was changed. Fix it and run again |
| `Stopped: ... is not UTF-8` | Open the file in an editor, save it with encoding UTF-8, run again |
| `Changed since the last --apply` | You edited a file after the clean-up. Add `--force` only if you can lose those edits |
