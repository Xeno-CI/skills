from __future__ import annotations

import argparse
import json
import os
import re
import sys
from typing import Any, Dict, List, Optional

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import xcproj

COMPILE_ERROR = re.compile(r"^(?P<path>/?[^\s:][^:]*\.(?:swift|m|mm|c|cc|cpp|h|hpp|metal|storyboard|xib|plist|xcassets)):(?P<row>\d+):(?:(?P<col>\d+):)?\s*error:\s*(?P<message>.*)$")

KNOWN_CAUSES = [
    ("no-such-module", r"error: (?:[Nn]o such module|Unable to find module dependency:) '([^']+)'", "Module {0} was not built before this file. Run the generator step (pod install, swift package resolve), check the target links the package product, and build the workspace rather than the project when Pods are used."),
    ("undefined-symbol", r"Undefined symbols? for architecture (\S+)", "The linker did not find a symbol for {0}. Read the lines after this one for the symbol name, then link the library or framework that defines it to this target."),
    ("framework-not-found", r"ld: (?:warning: )?framework (?:not found|'([^']+)' not found) ?(\S*)", "A linked framework is not on the search path. Run the step that builds it (pod install, carthage bootstrap) or fix FRAMEWORK_SEARCH_PATHS."),
    ("signing-team-required", r"Signing for \"([^\"]+)\" requires a development team", "Target {0} has no DEVELOPMENT_TEAM. Set it in Signing & Capabilities, or pass DEVELOPMENT_TEAM=<team id> to xcodebuild. Run ios-signing-check for the rest of the signing setup."),
    ("no-profiles", r"No profiles for '([^']+)' were found", "No provisioning profile matches bundle id {0}. Register the bundle id and create the profile, or pass -allowProvisioningUpdates with an App Store Connect API key. Run ios-signing-check."),
    ("profile-missing-certificate", r"Provisioning profile \"([^\"]+)\" doesn't include signing certificate", "Profile {0} was made for a different certificate than the one in the keychain. Regenerate the profile with this certificate or import the certificate the profile lists."),
    ("profile-missing-capability", r"Provisioning profile \"([^\"]+)\" doesn't (?:support|include) the ([^.]+?) (?:capability|entitlement)", "Profile {0} does not grant {1}. Enable the capability on the App ID, regenerate the profile, or remove the entitlement."),
    ("requires-profile", r"\"([^\"]+)\" requires a provisioning profile", "Target {0} is set to manual signing without a profile. Set PROVISIONING_PROFILE_SPECIFIER or switch to automatic signing."),
    ("scheme-missing", r"(?:workspace|project)(?: named)? [\"']?([^\"']+?)[\"']? does not contain a scheme named [\"']?([^\"']+?)[\"']?(?:\.|\s|$)", "There is no shared scheme named {1} in {0}. A scheme visible in local Xcode may be a per-user scheme that is not committed."),
    ("destination-unavailable", r"Unable to find a destination matching the provided destination specifier", "The simulator or OS named in -destination is not installed on this Mac. Use 'generic/platform=iOS Simulator' or pick a device listed by xcrun simctl list devices available."),
    ("platform-not-installed", r"(iOS [0-9.]+) is not installed|iOS [0-9.]+ Platform Not Installed", "{0} runtime is missing on this Mac. Install it with xcodebuild -downloadPlatform iOS or choose an installed runtime."),
    ("script-sandbox-deny", r"Sandbox: (\S+)\(\d+\) deny\(1\) (file-\S+)", "A build script ({0}) was blocked by script sandboxing ({1}). Set ENABLE_USER_SCRIPT_SANDBOXING = NO for this target, or declare the script's input and output files."),
    ("pods-out-of-sync", r"The sandbox is not in sync with the Podfile\.lock", "Pods/ is out of date with Podfile.lock. Run pod install and build again."),
    ("multiple-commands-produce", r"Multiple commands produce '([^']+)'", "Two build steps write {0}. Remove the duplicate file from Copy Bundle Resources or the second target membership."),
    ("package-resolution", r"(?:Could not resolve package dependencies|Failed to resolve dependencies|package resolution failed)", "Swift packages could not be resolved. Check network access to the package hosts, Package.resolved, and that pinned versions still exist."),
    ("swift6-isolation", r"error: .*(?:actor-isolated|Sendable|data race|nonisolated context|risks causing data races)", "This is a Swift 6 strict concurrency error. Fix the isolation, or set SWIFT_VERSION = 5 for the target to keep Swift 5 checking while you migrate."),
    ("phase-script-failed", r"Command PhaseScriptExecution failed with a nonzero exit code", "A Run Script build phase failed. Its output is above this line; the phase name is on the PhaseScriptExecution line."),
    ("asset-validation", r"Asset validation failed|The app icon set named \"([^\"]+)\" did not have any applicable content", "An asset catalog entry is invalid. Open the named set and fix the missing or mis-sized image."),
    ("upload-validation", r"(ITMS-\d{5})", "{0} comes from App Store Connect validation. Run testflight-preflight on the project or the .ipa."),
]


def finding(status: str, ident: str, line: Optional[int], text: str, fix: str, **extra: Any) -> Dict[str, Any]:
    item: Dict[str, Any] = {"status": status, "id": ident, "evidence": {"line": line, "text": text.strip()} if line else text, "fix": fix}
    item.update(extra)
    return item


def shared_schemes(project_dir: str) -> List[str]:
    names = set()
    projects, workspaces = xcproj.find_containers(project_dir)
    for workspace in workspaces:
        projects += xcproj.workspace_projects(workspace)
    for path in sorted(set(projects)):
        try:
            names.update(s.name for s in xcproj.Project(path).shared_schemes())
        except (OSError, ValueError):
            continue
    for workspace in workspaces:
        names.update(s.name for s in xcproj.load_schemes(os.path.join(workspace, "xcshareddata", "xcschemes"), os.path.dirname(workspace)))
    return sorted(names)


def relative_path(path: str, project_dir: Optional[str]) -> str:
    if project_dir and os.path.isabs(path):
        root = os.path.abspath(project_dir)
        if path.startswith(root + os.sep):
            return os.path.relpath(path, root)
        folder = os.path.basename(root) + os.sep
        if folder in path:
            return path.split(folder, 1)[1]
    return path


def diagnose(text: str, project_dir: Optional[str] = None, first: int = 10) -> Dict[str, Any]:
    lines = text.splitlines()
    findings: List[Dict[str, Any]] = []
    seen_compile = set()
    seen_causes = set()
    compile_count = 0
    last_phase = None
    explained_lines = set()
    for number, line in enumerate(lines, 1):
        stripped = line.strip()
        if stripped.startswith("PhaseScriptExecution "):
            last_phase = re.sub(r"\\ ", " ", stripped.split(" /", 1)[0][len("PhaseScriptExecution "):])
        match = COMPILE_ERROR.match(stripped)
        if match:
            key = (match.group("path"), match.group("row"), match.group("message"))
            if key in seen_compile:
                continue
            seen_compile.add(key)
            explained_lines.add(number)
            compile_count += 1
            if compile_count <= first:
                where = f"{relative_path(match.group('path'), project_dir)}:{match.group('row')}" + (f":{match.group('col')}" if match.group("col") else "")
                findings.append(finding("FAIL", "compile-error", number, stripped, f"Fix the code at {where}: {match.group('message')}", file=where, message=match.group("message")))
        for ident, pattern, fix in KNOWN_CAUSES:
            cause = re.search(pattern, line)
            if not cause:
                continue
            explained_lines.add(number)
            groups = [g or "" for g in cause.groups()]
            key = (ident, tuple(groups))
            if key in seen_causes:
                continue
            seen_causes.add(key)
            extra: Dict[str, Any] = {}
            if ident == "phase-script-failed":
                extra["phase"] = last_phase or "unknown (no PhaseScriptExecution line above)"
                extra["preceding_lines"] = [l.strip() for l in lines[max(0, number - 6):number - 1] if l.strip()]
            if ident == "scheme-missing" and project_dir:
                extra["available_shared_schemes"] = shared_schemes(project_dir)
            if ident == "swift6-isolation" and any(f["id"] == "swift6-isolation" for f in findings):
                continue
            findings.append(finding("FAIL", ident, number, line, fix.format(*groups) if groups else fix, **extra))
    if compile_count > first:
        findings.append(finding("FAIL", "more-compile-errors", None, f"{compile_count - first} more distinct compile errors not listed", "Fix the listed errors first; later errors are often caused by earlier ones."))
    unexplained = [n for n, l in enumerate(lines, 1) if re.search(r"(^|\s)error:", l) and n not in explained_lines]
    if unexplained:
        findings.append(finding("UNVERIFIED", "unrecognised-error", None, f"not recognised; read lines {unexplained[0]}..{unexplained[-1]}", "Read those lines; this script has no rule for them and does not guess."))
    if not findings and "** BUILD FAILED **" in text:
        findings.append(finding("UNVERIFIED", "build-failed-no-error", None, "the log says BUILD FAILED but has no error: line", "The log may be truncated; capture it with 2>&1 | tee build.log so stderr is included."))
    status = "FAIL" if any(f["status"] == "FAIL" for f in findings) else ("UNVERIFIED" if findings else "OK")
    return {"status": status, "findings": findings}


def render(result: Dict[str, Any]) -> str:
    out = [f"ios-build-doctor log: {result['status']}"]
    for item in result["findings"]:
        evidence = item["evidence"]
        where = f"line {evidence['line']}: {evidence['text'][:200]}" if isinstance(evidence, dict) else evidence
        out.append(f"{item['status']} {item['id']} ({where})")
        if item.get("phase"):
            out.append(f"  script phase: {item['phase']}")
        if item.get("available_shared_schemes") is not None:
            out.append(f"  shared schemes in the project: {', '.join(item['available_shared_schemes']) or 'none'}")
        out.append(f"  fix: {item['fix']}")
    return "\n".join(out)


def main() -> int:
    parser = argparse.ArgumentParser(description="Explain an xcodebuild or fastlane log.")
    parser.add_argument("log", help="build log file, or - for standard input")
    parser.add_argument("--project", help="project folder, used to list shared schemes and shorten paths")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    if args.log == "-":
        text = sys.stdin.read()
    else:
        try:
            with open(args.log, encoding="utf-8", errors="replace") as handle:
                text = handle.read()
        except OSError as error:
            print(f"cannot read {args.log}: {error}", file=sys.stderr)
            return 2
    result = diagnose(text, args.project)
    print(json.dumps(result, indent=2) if args.json else render(result))
    return 1 if result["status"] == "FAIL" else 0


if __name__ == "__main__":
    sys.exit(main())
