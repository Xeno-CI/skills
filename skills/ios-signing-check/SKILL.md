---
name: ios-signing-check
description: Checks iOS code signing before you archive, on any OS. Reads bundle IDs, team, signing style, entitlements for the app and its extensions, and compares them with provisioning profiles (expiry, type, team, granted entitlements, app groups, push environment) and the certificates inside them. Use for "No profiles for", "provisioning profile doesn't include signing certificate", "requires a development team", entitlement or capability mismatches, expired certificates, or before a TestFlight archive. Not for compile errors (ios-build-doctor) or App Store metadata (testflight-preflight).
license: MIT
---

# ios-signing-check

## Run

```
python3 scripts/check_signing.py <project-folder> [--scheme S] [--configuration C] [--profile X.mobileprovision ...] [--profiles-dir DIR] [--p12 cert.p12 --p12-password-env VAR] [--json]
```

- Without profiles it checks the project alone: team set, manual signing has a profile name, extension bundle IDs start with the app's ID, entitlements files exist and parse.
- With profiles (`--profile`, `--profiles-dir`, or the standard Xcode folders on a Mac) it matches each target to its profile and checks expiry, team, type and every entitlement the target asks for.
- `openssl` on PATH lets it read certificate expiry and compare a `.p12` with the profile; without it those checks are UNVERIFIED.
- The `.p12` password is read only from the environment variable you name. Nothing is printed from keys or passwords. No network.

## Read the result

- `FAIL`: certain from the files. Show the file:line (the build setting's line in project.pbxproj or the xcconfig) and the fix.
- `WARN`: likely trouble that depends on Apple's side.
- `UNVERIFIED`: not checked. Say what is missing (usually the profile, `openssl`, or a keychain on a Mac). Never say signing works while relevant items are UNVERIFIED.

Download profiles from Xcode > Settings > Accounts or the Apple Developer site and run again. Whether the private key is in a keychain can only be checked on a Mac.
