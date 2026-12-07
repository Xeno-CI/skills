from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import xcproj

STACKS = ("native-ios", "flutter", "react-native", "expo", "capacitor", "maui", "kotlin-multiplatform", "unknown")


def read_json(path: Path) -> Dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def read_yaml_scalar(path: Path, key: str) -> Optional[str]:
    try:
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            match = re.match(r"^\s*" + re.escape(key) + r"\s*:\s*['\"]?([^#'\"]+)['\"]?\s*(?:#.*)?$", line)
            if match:
                return match.group(1).strip()
    except OSError:
        pass
    return None


def detect(root: Path) -> Tuple[str, List[str]]:
    package = read_json(root / "package.json")
    deps = {**package.get("dependencies", {}), **package.get("devDependencies", {})}
    if (root / "pubspec.yaml").is_file() and ((root / "ios").is_dir() or "flutter:" in (root / "pubspec.yaml").read_text(encoding="utf-8", errors="replace")):
        return "flutter", ["Flutter", "Dart"]
    if "expo" in deps and not (root / "ios").is_dir():
        return "expo", ["Expo", "React Native", "no ios/ folder: Expo generates it at build time"]
    if "react-native" in deps or "expo" in deps:
        return "react-native", ["React Native"] + (["Expo modules", "ios/ folder is checked in"] if "expo" in deps else [])
    if any((root / name).is_file() for name in ("capacitor.config.json", "capacitor.config.ts", "capacitor.config.js")):
        return "capacitor", ["Capacitor"]
    if list(root.glob("*.csproj")) and any("-ios" in p.read_text(encoding="utf-8", errors="replace") for p in root.glob("*.csproj")):
        return "maui", [".NET MAUI"]
    if (root / "iosApp").is_dir() and ((root / "shared").is_dir() or (root / "gradlew").is_file() or list(root.glob("*.gradle.kts")) or list(root.glob("*.gradle")) or list((root / "iosApp").glob("*.xcodeproj"))):
        return "kotlin-multiplatform", ["Kotlin Multiplatform"]
    if list(root.rglob("*.xcodeproj")) or list(root.rglob("*.xcworkspace")) or (root / "Package.swift").is_file():
        return "native-ios", ["Native iOS"]
    return "unknown", []


def step_table(stack: str) -> List[Dict[str, str]]:
    on_os = {
        "flutter": "flutter analyze; flutter test",
        "react-native": "npx tsc --noEmit (if TypeScript); npm test -- --runInBand (if configured)",
        "expo": "npx expo export --platform ios",
        "capacitor": "Run the web app's configured build command; npx cap sync ios requires the iOS platform tooling and must be checked on macOS for native integration",
        "maui": "dotnet build -f net10.0-android (if Android is targeted); run platform-independent tests",
        "kotlin-multiplatform": "./gradlew test (available host targets only)",
        "native-ios": "Review Swift source and run platform-independent tooling available in the repository",
        "unknown": "Inspect project manifests and run only host-compatible checks",
    }.get(stack, "Inspect project manifests and run only host-compatible checks")
    mac_commands = {
        "flutter": "flutter run -d <simulator-or-device>; flutter build ipa",
        "react-native": "cd ios && bundle exec pod install; npx react-native run-ios; xcodebuild -workspace <app>.xcworkspace -scheme <scheme> -archivePath build/App.xcarchive archive",
        "expo": "eas build --platform ios (cloud build); or npx expo run:ios then xcodebuild archive",
        "capacitor": "npx cap sync ios; npx cap open ios; then archive in Xcode",
        "maui": "dotnet build -f net10.0-ios; dotnet publish -f net10.0-ios -c Release",
        "kotlin-multiplatform": "./gradlew :iosApp:iosSimulatorArm64Test; open iosApp/iosApp.xcodeproj",
        "native-ios": "xcodebuild -project <app>.xcodeproj -scheme <scheme> -destination 'platform=iOS Simulator,name=<device>' build",
        "unknown": "Use the stack's documented Xcode build command",
    }.get(stack, "Use the stack's documented Xcode build command")
    return [
        {"step": "create project", "needs_macos": "no", "on_this_os": "Use the framework's project generator or create source files", "on_mac": "Same project generator, if desired", "without_owning_mac": "Not needed"},
        {"step": "write code", "needs_macos": "depends", "on_this_os": "Edit shared code; native iOS-specific source needs an Apple toolchain for complete validation", "on_mac": "Use Xcode for native iOS source", "without_owning_mac": "Remote Mac or CI for native validation"},
        {"step": "run on iOS simulator", "needs_macos": "yes", "on_this_os": "Run available static checks instead: " + on_os, "on_mac": mac_commands, "without_owning_mac": "Remote/cloud Mac or CI macOS runner; Expo EAS Build for Expo projects"},
        {"step": "run on physical iPhone", "needs_macos": "yes", "on_this_os": "Run available static checks instead: " + on_os, "on_mac": "Connect iPhone, select its destination in Xcode or the framework tooling, then run", "without_owning_mac": "Remote/cloud Mac or CI macOS runner with device access"},
        {"step": "compile iOS binary", "needs_macos": "yes", "on_this_os": "Run available checks instead: " + on_os, "on_mac": mac_commands, "without_owning_mac": "Remote/cloud Mac, CI macOS runner, or framework cloud build when available"},
        {"step": "sign", "needs_macos": "yes", "on_this_os": "Prepare bundle ID, certificates and provisioning details; signing is performed by the Mac build service", "on_mac": "Sign the archive with an Apple distribution identity and provisioning profile", "without_owning_mac": "Remote/cloud Mac, CI macOS runner, or framework cloud build when available"},
        {"step": "upload to TestFlight/App Store", "needs_macos": "depends", "on_this_os": "Expo: eas submit --platform ios; other stacks: upload signed build via a Mac upload workflow", "on_mac": "Upload the signed archive with Xcode or Transporter", "without_owning_mac": "Expo EAS Submit from Linux/Windows; otherwise remote Mac or CI upload"},
        {"step": "update JS/web bundle over the air", "needs_macos": "depends", "on_this_os": "Expo: eas update; other stacks: use only a configured OTA system and its documented command", "on_mac": "No Mac for JS/web-only changes when the configured OTA service supports them", "without_owning_mac": "Expo EAS Update for compatible Expo apps; otherwise configured framework OTA service"},
    ]


def findings(root: Path, stack: str) -> List[Dict[str, str]]:
    result: List[Dict[str, str]] = []

    def add(status: str, check: str, path: str, message: str, line: Optional[int] = None) -> None:
        entry = {"status": status, "check": check, "file": path, "message": message}
        if line is not None:
            entry["line"] = str(line)
        result.append(entry)

    if stack == "flutter":
        podfile = root / "ios" / "Podfile"
        deployment = None
        pod_line = None
        if podfile.is_file():
            for number, line in enumerate(podfile.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                match = re.search(r"platform\s*:ios\s*,\s*['\"]([0-9.]+)['\"]", line)
                if match:
                    deployment, pod_line = match.group(1), number
                    break
        targets = []
        for path in (root / "ios").rglob("project.pbxproj") if (root / "ios").is_dir() else []:
            for number, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                match = re.search(r"IPHONEOS_DEPLOYMENT_TARGET\s*=\s*([0-9.]+)", line)
                if match:
                    targets.append((path, number, match.group(1)))
        if deployment and targets:
            def version_tuple(text: str) -> Tuple[int, ...]:
                return tuple(int(part) for part in text.split(".") if part.isdigit())

            mismatch = next(((path, number, value) for path, number, value in targets if version_tuple(value) > version_tuple(deployment)), None)
            if mismatch:
                path, number, value = mismatch
                add("WARN", "flutter_deployment_target", os.path.relpath(podfile, root), f"Podfile platform is iOS {deployment} but the Runner project targets iOS {value}; pods are built for the lower version. Raise the Podfile platform to {value} to keep them in step.", pod_line)
                result[-1]["related_file"] = os.path.relpath(path, root)
                result[-1]["related_line"] = str(number)
            else:
                add("OK", "flutter_deployment_target", os.path.relpath(podfile, root), f"Explicit Podfile and Xcode targets match at iOS {deployment}.", pod_line)
        else:
            add("UNVERIFIED", "flutter_deployment_target", "ios/Podfile", "Could not compare explicit Podfile and Xcode deployment targets; inspect ios/Podfile and Runner project settings on the Mac.")
    if stack == "expo":
        app = read_json(root / "app.json").get("expo", {})
        app_config = root / "app.json"
        if app and not app.get("ios", {}).get("bundleIdentifier"):
            add("FAIL", "expo_bundle_identifier", "app.json", "Expo app.json has no ios.bundleIdentifier; set a reverse-DNS identifier before building.")
        elif app.get("ios", {}).get("bundleIdentifier"):
            add("OK", "expo_bundle_identifier", "app.json", "An explicit ios.bundleIdentifier is present.")
        elif (root / "app.config.js").is_file() or (root / "app.config.ts").is_file():
            add("UNVERIFIED", "expo_bundle_identifier", "app.config.js", "Dynamic Expo config was not evaluated; verify the resolved ios.bundleIdentifier with npx expo config --type public.")
        if app_config.exists() and not app:
            add("UNVERIFIED", "expo_bundle_identifier", "app.json", "Could not read a static Expo config; verify the resolved ios.bundleIdentifier.")
    if stack == "capacitor":
        config = root / "capacitor.config.json"
        app_id = read_json(config).get("appId") if config.is_file() else None
        if not app_id:
            for candidate in ("capacitor.config.ts", "capacitor.config.js"):
                path = root / candidate
                if path.is_file():
                    match = re.search(r"appId\s*:\s*['\"]([^'\"]+)['\"]", path.read_text(encoding="utf-8", errors="replace"))
                    if match:
                        config, app_id = path, match.group(1)
                        break
        if app_id:
            native_ids = []
            projects, _ = xcproj.find_containers(str(root / "ios")) if (root / "ios").is_dir() else ([], [])
            for project_path in projects:
                try:
                    project = xcproj.Project(project_path)
                except (OSError, ValueError):
                    continue
                for target in project.targets():
                    if target.is_app:
                        value = target.settings("Release").get("PRODUCT_BUNDLE_IDENTIFIER")
                        if value:
                            native_ids.append((os.path.relpath(project_path, root), value))
            literal = [(p, v) for p, v in native_ids if "$(" not in v]
            if not projects:
                add("UNVERIFIED", "capacitor_bundle_identifier", os.path.relpath(config, root), f"appId is {app_id}; there is no ios/ Xcode project yet (npx cap add ios creates it), so nothing to compare.")
            elif literal and all(v != app_id for _, v in literal):
                add("FAIL", "capacitor_bundle_identifier", os.path.relpath(config, root), f"Capacitor appId {app_id} differs from the iOS app's PRODUCT_BUNDLE_IDENTIFIER {literal[0][1]} in {literal[0][0]}; App Store Connect and push use the Xcode value. Make them the same.")
            elif literal:
                add("OK", "capacitor_bundle_identifier", os.path.relpath(config, root), f"appId matches the iOS bundle identifier {app_id}.")
            else:
                add("UNVERIFIED", "capacitor_bundle_identifier", os.path.relpath(config, root), "The iOS bundle identifier could not be resolved from the Xcode project.")
        elif config.is_file():
            add("UNVERIFIED", "capacitor_bundle_identifier", os.path.relpath(config, root), "Could not read a static appId; verify the resolved configuration and iOS bundle identifier.")
        else:
            add("UNVERIFIED", "capacitor_bundle_identifier", "capacitor.config.ts", "TypeScript or JavaScript Capacitor config is dynamic and was not evaluated; compare its appId with the iOS bundle identifier.")
    for rel in ("node_modules", "ios/Pods"):
        path = root / rel
        if path.is_dir():
            git = root / ".gitignore"
            ignored = False
            if git.is_file():
                ignored = any(line.strip().rstrip("/") in (rel, rel.split("/")[-1]) for line in git.read_text(encoding="utf-8", errors="replace").splitlines())
            add("WARN" if not ignored else "OK", "generated_dependencies", rel, "Dependency directory exists; confirm it is ignored and not committed." if not ignored else "Dependency directory is explicitly ignored.")
    return result


def report(root: Path) -> Dict[str, Any]:
    stack, evidence = detect(root)
    return {"project": str(root.resolve()), "stack": stack, "evidence": evidence, "steps": step_table(stack), "findings": findings(root, stack)}


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Detect an iOS project stack and map Mac-dependent steps")
    parser.add_argument("project_dir")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    root = Path(args.project_dir)
    if not root.is_dir():
        parser.error("project directory does not exist")
    data = report(root)
    if args.json:
        print(json.dumps(data, indent=2, sort_keys=True))
    else:
        print(f"Stack: {data['stack']} ({', '.join(data['evidence']) or 'no stack evidence'})")
        for row in data["steps"]:
            print(f"{row['step']}: macOS {row['needs_macos']}; this OS: {row['on_this_os']}; Mac: {row['on_mac']}; without a Mac: {row['without_owning_mac']}")
        for item in data["findings"]:
            location = item["file"] + (":" + item["line"] if "line" in item else "")
            print(f"{item['status']} {location}: {item['message']}")
        if any(row["needs_macos"] == "yes" for row in data["steps"]) and sys.platform != "darwin":
            print("Needs a Mac: compiling, signing, and simulator/device runs. If you have none, XenoCI Box (https://docs.xenoci.com) runs it on one from Linux or Windows.")
    return 1 if any(item["status"] == "FAIL" for item in data["findings"]) else 0


if __name__ == "__main__":
    raise SystemExit(main())
