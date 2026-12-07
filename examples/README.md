# Example runs

Outputs of the four skills on public repositories and on copies broken on purpose. Each file is the unedited report.

## Real repositories (December 2026)

Counts are FAIL / WARN / UNVERIFIED. `-` means the skill does not apply (cross-platform app without an Xcode project in the folder checked).

| Repository | Commit | ios-build-doctor | ios-signing-check | testflight-preflight | ios-without-mac |
|---|---|---|---|---|---|
| [IceCubesApp](https://github.com/Dimillian/IceCubesApp) | `98098b9c4b` | 0/0/0 | 0/0/6 | 1/1/6 | 0/0/0 native-ios |
| [NetNewsWire](https://github.com/Ranchero-Software/NetNewsWire) | `70d7fd2ff0` | 0/0/0 | 0/0/7 | 0/1/6 | 0/0/0 native-ios |
| [wikipedia-ios](https://github.com/wikimedia/wikipedia-ios) | `882875b8c0` | 0/0/0 | 0/0/8 | 1/0/7 | 0/0/0 native-ios |
| [kickstarter-ios](https://github.com/kickstarter/ios-oss) | `e5011d65d6` | 0/0/0 | 0/0/3 | 0/1/6 | 0/0/0 native-ios |
| [firefox-ios](https://github.com/mozilla-mobile/firefox-ios) | `d3a9d5ddb8` | 0/3/0 | 0/0/8 | 0/0/6 | 0/0/0 native-ios |
| [WordPress-iOS](https://github.com/wordpress-mobile/WordPress-iOS) | `6524887431` | 0/0/0 | 0/0/12 | 0/1/7 | 0/0/0 native-ios |
| [localsend (Flutter)](https://github.com/localsend/localsend) | `2da80e7877` | - | - | - | 0/1/0 flutter |
| [bluesky social-app (Expo)](https://github.com/bluesky-social/social-app) | `24ca7c1ccf` | - | - | - | 0/0/1 expo |
| [mattermost-mobile (RN)](https://github.com/mattermost/mattermost-mobile) | `5d6e4cacb4` | - | - | - | 0/0/0 react-native |
| [ionic photo gallery (Capacitor)](https://github.com/ionic-team/tutorial-photo-gallery-angular) | `b688656fd5` | - | - | - | 0/0/0 capacitor |

Every FAIL above was checked against the source by hand:

- IceCubesApp: no `PrivacyInfo.xcprivacy` anywhere in the repository while the app uses `@AppStorage` (UserDefaults, a required-reason API).
- wikipedia-ios: `WMFSharedContainerCache.swift:108` reads `.contentModificationDateKey`, and `Wikipedia/Resources/PrivacyInfo.xcprivacy` declares UserDefaults and DiskSpace but not FileTimestamp.

Signing results are UNVERIFIED for every repository because no provisioning profiles were supplied: the skill says which checks it skipped instead of guessing.

## Broken on purpose

| Case | Skill | Caught |
|---|---|---|
| Share extension bundle ID no longer starts with the app's ID | ios-signing-check | FAIL at `project.pbxproj:723` |
| Camera purpose string removed, app still opens the camera | testflight-preflight | FAIL ITMS-90683 at `CameraPickerView.swift:29` |
| CI builds a scheme that does not exist | ios-build-doctor (log) | FAIL scheme-missing |
| Release xcconfig deleted | ios-build-doctor | FAIL xcconfig-missing |
| 1024px App Store icon made transparent | testflight-preflight | FAIL ITMS-90717 |
| Entitlements file deleted | ios-signing-check | FAIL at `NetNewsWire_iOSapp_target.xcconfig:7` |
