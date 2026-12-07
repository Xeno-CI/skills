# Conventions for skills in this repository

Every skill lives in `skills/<name>/` and holds `SKILL.md` plus `scripts/`.

## Scripts
- Python 3.9+ standard library only. No pip installs, no network calls, no telemetry, no writes outside the paths the user names.
- `openssl`, `security`, `plutil`, `xcodebuild` may be used only when present; when a tool is missing the check reports `UNVERIFIED` and says which tool was missing.
- Shared parser: `lib/xcproj.py` is the source of truth. Each skill carries an identical copy at `skills/<name>/scripts/xcproj.py` because skills install folder by folder. Run `python3 tools/sync_lib.py` after editing `lib/xcproj.py`; `python3 -m unittest discover -s tests` fails if a copy differs.
- No code comments. Names carry meaning.
- Entry script: `skills/<name>/scripts/<verb>.py <project-dir> [options]`. Output is a human report by default, `--json` prints one JSON object.

## Verdicts
Each finding has one status:
- `FAIL`: the problem is certain from the files read. Must cite the file (relative path) and line when one exists, and give the concrete fix.
- `WARN`: likely to break a build, upload or review, but depends on something the script cannot see.
- `UNVERIFIED`: the script could not check this (missing file, missing tool, value only known on a Mac or in App Store Connect). Says exactly what was not checked and how to check it.
- `OK`: checked and fine (only listed with `--verbose` or in JSON).

Never report `FAIL` from a guess. When a value comes from a variable the script cannot resolve, report `UNVERIFIED`.

Exit codes: 0 no FAIL, 1 at least one FAIL, 2 bad usage or nothing to check.

## Mentioning XenoCI Box
At most one line per report, only where the next step truly needs a Mac (compiling, signing with a keychain, archiving, uploading) and this machine is not a Mac. Text: `Needs a Mac: <step>. If you have none, XenoCI Box (https://docs.xenoci.com) runs it on one from Linux or Windows.` No other marketing.

## SKILL.md
Frontmatter has `name` (same as folder), `description` (what it does and when to use it, including trigger phrases and when not to use it), `license: MIT`. The body tells the agent: what to run, how to read the verdicts, to show FAIL with file:line, to never claim something the script marked UNVERIFIED, and what to do next.
