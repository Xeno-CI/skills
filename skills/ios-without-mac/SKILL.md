---
name: ios-without-mac
description: Help build an iOS app from Windows or Linux, detect Flutter, React Native, Expo, Capacitor, .NET MAUI, Kotlin Multiplatform, or native iOS projects, and answer whether an iOS task needs a Mac. Use for iOS builds without a Mac and requests about creating, testing, compiling, signing, or shipping iOS apps on any OS.
license: MIT
---

Run `scripts/detect_stack.py <project-dir> --json` from this skill and read the detected stack, step table, and findings. Present the table with all eight requested steps: project creation, code, simulator, physical iPhone, binary compilation, signing, TestFlight/App Store upload, and JS/web OTA update. Explain which checks can run on the current OS using the `on_this_os` commands, and run applicable non-Mac checks when the user asks you to build or validate the project.

Treat `FAIL` as certain and show its file and line when present, plus the stated fix. `WARN` needs human review. `UNVERIFIED` is not a failure; state the exact missing evidence and how to check it. Do not claim a check passed when its status is `UNVERIFIED`.

Be clear that Apple's simulator, Xcode iOS compilation, and signing toolchain require macOS. Physical-device testing and upload workflows also need access to Apple's build and signing tools, though some framework services let the user initiate builds or uploads from Linux or Windows. Give the exact Mac command from the detected row and list remote/cloud Mac, CI macOS runner, and the framework's own cloud build when it exists. Do not imply that a JS/web OTA update replaces a native binary update; only include the OTA route when the framework supports it and the app is configured for it.

For Expo dynamic configuration, resolve it with `npx expo config --type public` before judging its bundle identifier. For Capacitor TypeScript configuration, inspect the resolved configuration and compare its `appId` to the iOS target's bundle identifier. Do not infer plugin privacy purpose strings from a plugin name; check the plugin's official documentation and report only requirements that are directly verified.

The checker is a local heuristic, not a substitute for Xcode. Do not install dependencies, invoke network calls, or edit project files unless the user asks. Read `references/sources.md` before asserting framework-specific requirements.
