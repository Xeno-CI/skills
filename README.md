# XenoCI iOS skills

Free agent skills that find why an iOS build, signing setup or TestFlight upload will fail, before you spend an hour on it. They run on your computer (Linux, Windows or macOS), read only your project files, and send nothing anywhere.

```bash
npx skills add Xeno-CI/skills
```

Pick the skills and your agent (Claude Code, Codex, Cursor and others) when prompted. Add `-g` to install them for every project, or `--skill <name>` for one skill. The installer is the open [`skills`](https://github.com/vercel-labs/skills) CLI and needs Node.js; it collects anonymous usage data unless `DISABLE_TELEMETRY=1` is set. The skills themselves need only Python 3.9+.

## Skills

| Skill | Use it when | What it reads |
|---|---|---|
| [ios-build-doctor](skills/ios-build-doctor/SKILL.md) | A build fails, CI is red, or you do not know which workspace, scheme or Xcode a project needs | Xcode project, schemes, xcconfig, Podfile, Package.swift, a build log |
| [ios-signing-check](skills/ios-signing-check/SKILL.md) | "No profiles for", "doesn't include signing certificate", entitlement mismatches, expired certificates | Build settings, entitlements, `.mobileprovision` files, optional `.p12` |
| [testflight-preflight](skills/testflight-preflight/SKILL.md) | Before uploading, or after an ITMS-90xxx / ITMS-91053 email | Info.plist, app icon, privacy manifests, source code, optional `.ipa` |
| [ios-without-mac](skills/ios-without-mac/SKILL.md) | You build a Flutter, React Native, Expo, Capacitor, .NET MAUI or native app without a Mac | Project manifests and the iOS folder |

Ask your agent in plain words, for example "why does my iOS build fail", "check signing before I archive", "will this pass TestFlight", or "what can I do for iOS on Windows".

## What the results mean

Every finding is one of:

- `FAIL`: certain from your files, with the file and line and the change to make.
- `WARN`: likely trouble that depends on something the script cannot see.
- `UNVERIFIED`: not checked, and the report says what is missing and how to check it.

The skills never report a guess as a failure and never claim that a build or upload will succeed. Some steps only work on a Mac (compiling, signing with a keychain, archiving, uploading). When one of those is next and you are not on a Mac, the report says so in one line and names XenoCI Box, which runs that step on a Mac from Linux or Windows. Everything else works without it.

## Run without an agent

```bash
python3 skills/ios-build-doctor/scripts/project_map.py path/to/app
python3 skills/ios-build-doctor/scripts/diagnose_log.py build.log --project path/to/app
python3 skills/ios-signing-check/scripts/check_signing.py path/to/app --profiles-dir path/to/profiles
python3 skills/testflight-preflight/scripts/preflight.py path/to/app
python3 skills/ios-without-mac/scripts/detect_stack.py path/to/app
```

Add `--json` for machine-readable output. Exit code 1 means at least one FAIL.

## Development

`lib/xcproj.py` is the shared Xcode project reader; each skill carries a copy because skills install folder by folder. After changing it, run `python3 tools/sync_lib.py`. Tests: `python3 -m unittest discover -s tests`. See [CONVENTIONS.md](CONVENTIONS.md).

## License

MIT
