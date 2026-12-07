---
name: ios-build-doctor
description: Finds why an iOS app does not build, on Linux, Windows or a Mac. Maps the project (which workspace, which shared scheme, which configuration, minimum iOS, the Xcode version the project format and Swift packages need, pod install / tuist / xcodegen / carthage steps, missing Info.plist or xcconfig files, user-only schemes CI cannot see) and explains xcodebuild, fastlane or CI build logs with the line to change. Use when an iOS or Xcode build fails, CI is red for an iOS app, or you need the right xcodebuild command for a project. Not for signing setup (ios-signing-check) or App Store upload checks (testflight-preflight).
license: MIT
---

# ios-build-doctor

## 1. Map the project

```
python3 scripts/project_map.py <project-folder> [--json] [--verbose]
```

It prints the app target, scheme and configuration to build, the Xcode version needed and why, steps to run before building, and an `xcodebuild` command. Run it before guessing a scheme or a workspace.

## 2. Explain a failed build

```
python3 scripts/diagnose_log.py build.log --project <project-folder> [--json]
xcodebuild ... 2>&1 | tee build.log
```

Download the CI job log when the failure happened in CI. `-` reads the log from standard input. It lists compile errors as file:line with the message, and known causes (missing module, linker symbols, signing team, missing profile, missing scheme, unavailable simulator, script sandboxing, Pods out of sync, Swift 6 isolation, failed script phases with the phase name) with a fix line each.

## Read the result

- `FAIL`: established by the project files or a log line. Show the evidence (file:line or log line) and the fix.
- `WARN`: depends on something outside the files read.
- `UNVERIFIED`: not checked or not recognised. Say so and point at the lines to read. Never present it as the cause.

Neither script can tell that a build will pass; compiling needs Xcode on macOS. Use the map to set up the build correctly, then build on a Mac (yours, CI, or a hosted one) and feed the log back to step 2.
