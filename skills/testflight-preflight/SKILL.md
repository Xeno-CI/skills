---
name: testflight-preflight
description: Finds why an iOS build would be refused by App Store Connect or rejected in App Review before you upload it, on any OS. Checks version and build numbers, extension versions, launch screen, App Store icon (size and transparency), privacy manifest and required-reason APIs (ITMS-91053), purpose strings for camera, microphone, photos, location and others (ITMS-90683), iPad orientations and export compliance. Use before a TestFlight or App Store upload, or when an ITMS-90xxx / ITMS-91053 email arrives. Not for compile errors (ios-build-doctor) or signing errors (ios-signing-check).
license: MIT
---

# testflight-preflight

## Run

```
python3 scripts/preflight.py <project-folder> [--scheme S] [--configuration C] [--last-build-number N] [--json]
python3 scripts/preflight.py --ipa App.ipa [<project-folder>] [--json]
```

- Source mode reads the Xcode project, Info.plist (including `GENERATE_INFOPLIST_FILE` keys), asset catalogs, privacy manifests and Swift/Objective-C sources. It picks the app target the scheme launches and the scheme's archive configuration.
- `--ipa` checks the built app instead: more certain for versions, plist keys and the bundled privacy manifest.
- `--last-build-number` is the highest build number already uploaded for this version (from App Store Connect); the check fails if the new one is not higher.
- Python 3.9+ only, no network, nothing is written.

## Read the result

- `FAIL`: certain from the files. Show the user the file:line and the `fix` line, and the ITMS code when present.
- `WARN`: likely trouble that depends on something outside the files (for example an alpha channel whose pixels are all opaque).
- `UNVERIFIED`: not checked. Say what was not checked. Never tell the user these passed. Values from build settings CI sets at archive time, third-party SDK privacy manifests, and everything only App Store Connect knows (agreements, app record, processing, 90-day expiry) are always in this group.

A `PASS` means no problem was found in what was checked, not that the upload will succeed. Uploading needs a Mac (Xcode, Transporter or `xcrun altool`) or a service that runs one; the script prints one line about that when run off a Mac.

## Fixing

Edit the cited Info.plist key, build setting or PrivacyInfo.xcprivacy entry, then run the script again. For required-reason APIs, pick the reason code that matches the real use from Apple's list; do not copy a code that does not apply.
