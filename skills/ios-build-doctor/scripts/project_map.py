from __future__ import annotations

import argparse
import fnmatch
import json
import os
import platform
import re
import subprocess
import sys
from typing import Any, Dict, List, Optional, Tuple

from xcproj import Project, Scheme, Target, find_containers, min_xcode_for_object_version, rel, walk_files, workspace_projects

SWIFT_TOOLS_MIN_XCODE = {
    "5.5": "13.0", "5.6": "13.3", "5.7": "14.0", "5.8": "14.3", "5.9": "15.0", "5.10": "15.3",
    "6.0": "16.0", "6.1": "16.3", "6.2": "26.0",
}

MAC_LINE = "Needs a Mac: compiling and running the app. If you have none, XenoCI Box (https://docs.xenoci.com) runs it on one from Linux or Windows."


def finding(status: str, ident: str, evidence: str, fix: str) -> Dict[str, str]:
    return {"status": status, "id": ident, "evidence": evidence, "fix": fix}


def version_key(value: str) -> Tuple[int, ...]:
    return tuple(int(part) for part in re.findall(r"\d+", value))


def is_ios_target(target: Target, configuration: str) -> bool:
    settings = target.settings(configuration)
    sdk, source = settings.raw("SDKROOT")
    platforms = settings.get("SUPPORTED_PLATFORMS") or ""
    if "iphoneos" in platforms:
        return True
    return source != "default" and str(sdk).startswith("iphoneos")


def git_ignored(root: str, path: str) -> Optional[bool]:
    try:
        result = subprocess.run(["git", "-C", root, "check-ignore", "-q", path], capture_output=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode in (0, 1):
        return result.returncode == 0
    return None


def listed_in_gitignore(root: str, name: str) -> bool:
    for path in walk_files(root, names={".gitignore"}, max_depth=3):
        try:
            with open(path, encoding="utf-8", errors="replace") as handle:
                patterns = [line.strip().lstrip("/") for line in handle if line.strip() and not line.startswith("#")]
        except OSError:
            continue
        if any(fnmatch.fnmatch(name, pattern) or pattern.endswith("/" + name) for pattern in patterns):
            return True
    return False


def pick_configuration(project: Project, scheme: Optional[Scheme]) -> str:
    if scheme and scheme.archive_configuration:
        return scheme.archive_configuration
    names = project.configuration_names
    if "Release" in names:
        return "Release"
    return project.default_configuration or (names[0] if names else "Release")


def scheme_for_target(schemes: List[Scheme], target: Target) -> List[Scheme]:
    launch = [s for s in schemes if s.launch_target and s.launch_target[0] == target.name]
    built = [s for s in schemes if s not in launch and any(name == target.name for name, _ in s.build_targets)]
    exact = [s for s in launch if s.name == target.name]
    return exact + [s for s in launch if s not in exact] + built


def lower_bound_xcode(object_version: int) -> Tuple[Optional[str], bool]:
    exact = min_xcode_for_object_version(object_version)
    if exact:
        return exact, True
    known = [v for v in (70, 63, 60, 56, 55, 54, 53, 52, 51, 50, 48, 47, 46) if v < object_version]
    if known:
        return min_xcode_for_object_version(known[0]), False
    return None, False


def swift_tools_versions(root: str) -> List[Tuple[str, str]]:
    found = []
    for path in walk_files(root, names={"Package.swift"}, max_depth=4):
        try:
            with open(path, encoding="utf-8", errors="replace") as handle:
                head = handle.readline()
        except OSError:
            continue
        match = re.search(r"swift-tools-version\s*:\s*([0-9]+\.[0-9]+)", head)
        if match:
            found.append((rel(path, root), match.group(1)))
    return found


def package_resolved_paths(projects: List[str], workspaces: List[str], root: str) -> List[str]:
    candidates = [os.path.join(p, "project.xcworkspace", "xcshareddata", "swiftpm", "Package.resolved") for p in projects]
    candidates += [os.path.join(w, "xcshareddata", "swiftpm", "Package.resolved") for w in workspaces]
    candidates.append(os.path.join(root, "Package.resolved"))
    return [rel(c, root) for c in candidates if os.path.isfile(c)]


def generator_steps(root: str, findings: List[Dict[str, str]]) -> List[Dict[str, str]]:
    steps = []
    for path in walk_files(root, names={"project.yml", "project.yaml"}, max_depth=3):
        folder = os.path.dirname(path)
        if not any(name.endswith(".xcodeproj") for name in os.listdir(folder)):
            steps.append({"step": "xcodegen generate", "where": rel(folder, root), "why": f"{rel(path, root)} exists and no .xcodeproj is checked in next to it"})
    if os.path.isfile(os.path.join(root, "Project.swift")) or os.path.isfile(os.path.join(root, "Workspace.swift")) or os.path.isdir(os.path.join(root, "Tuist")):
        steps.append({"step": "tuist install && tuist generate", "where": ".", "why": "Tuist manifest found (Project.swift, Workspace.swift or Tuist/)"})
    for podfile in walk_files(root, names={"Podfile"}, max_depth=3):
        folder = os.path.dirname(podfile)
        where = rel(folder, root)
        if not os.path.isdir(os.path.join(folder, "Pods")):
            steps.append({"step": "pod install", "where": where, "why": f"{rel(podfile, root)} exists and Pods/ is not checked in; build the .xcworkspace that pod install writes, not the .xcodeproj"})
        if not os.path.isfile(os.path.join(folder, "Podfile.lock")):
            findings.append(finding("WARN", "podfile-lock-missing", f"{rel(podfile, root)} has no Podfile.lock next to it", "Run pod install once and commit Podfile.lock so every machine gets the same pod versions."))
    for cartfile in walk_files(root, names={"Cartfile"}, max_depth=3):
        steps.append({"step": "carthage bootstrap --use-xcframeworks --platform iOS", "where": rel(os.path.dirname(cartfile), root), "why": f"{rel(cartfile, root)} exists"})
    return steps


def xcode_pins(root: str) -> Dict[str, str]:
    pins = {}
    for name in (".xcode-version", ".tool-versions", "mise.toml", ".mise.toml"):
        path = os.path.join(root, name)
        if not os.path.isfile(path):
            continue
        with open(path, encoding="utf-8", errors="replace") as handle:
            text = handle.read()
        if name == ".xcode-version":
            match = re.search(r"([0-9]+(?:\.[0-9]+)*)", text)
        else:
            match = re.search(r"xcode\"?\s*[= ]\s*\"?([0-9]+(?:\.[0-9]+)*)", text)
        if match:
            pins[name] = match.group(1)
    return pins


def mapping(root: str) -> Dict[str, Any]:
    root = os.path.abspath(root)
    findings: List[Dict[str, str]] = []
    projects, workspaces = find_containers(root)
    ws_members = {w: workspace_projects(w) for w in workspaces}
    all_projects = sorted(set(projects + [p for members in ws_members.values() for p in members if os.path.isdir(p)]))
    project_records = []
    apps = []
    for path in all_projects:
        try:
            project = Project(path)
        except (OSError, ValueError) as error:
            findings.append(finding("UNVERIFIED", "project-unreadable", f"{rel(path, root)}: {error}", "Open the project in Xcode to see whether the file is damaged."))
            continue
        schemes = project.shared_schemes()
        minimum_xcode, exact = lower_bound_xcode(project.object_version)
        project_records.append({
            "path": rel(path, root),
            "object_version": project.object_version,
            "minimum_xcode": minimum_xcode,
            "minimum_xcode_exact": exact,
            "configurations": project.configuration_names,
            "shared_schemes": [s.name for s in schemes],
            "user_only_schemes": sorted(set(project.user_scheme_names()) - {s.name for s in schemes}),
        })
        for target in project.targets():
            if not target.is_app:
                continue
            matching = scheme_for_target(schemes, target)
            configuration = pick_configuration(project, matching[0] if matching else None)
            settings = target.settings(configuration)
            info = settings.get("INFOPLIST_FILE")
            record = {
                "project": rel(path, root),
                "target": target.name,
                "ios": is_ios_target(target, configuration),
                "schemes": [s.name for s in matching],
                "configuration": configuration,
                "bundle_id": settings.get("PRODUCT_BUNDLE_IDENTIFIER"),
                "minimum_ios": settings.get("IPHONEOS_DEPLOYMENT_TARGET"),
                "swift_version": settings.get("SWIFT_VERSION"),
                "info_plist": info,
                "packages": target.package_products,
            }
            apps.append(record)
            if info and "$(" not in info and "${" not in info:
                full = info if os.path.isabs(info) else os.path.join(project.dir, info)
                if not os.path.isfile(full):
                    findings.append(finding("FAIL", "info-plist-missing", f"{target.name}: INFOPLIST_FILE = {info} (set in {settings.source('INFOPLIST_FILE')}) but {rel(full, root)} does not exist", "Restore the file or point INFOPLIST_FILE at the real Info.plist."))
            for label, _ in settings.layers:
                if label.startswith("missing xcconfig "):
                    missing = label[len("missing xcconfig "):]
                    full = os.path.normpath(os.path.join(project.dir, missing))
                    ignored = git_ignored(root, full)
                    if ignored is None:
                        ignored = listed_in_gitignore(root, os.path.basename(missing))
                    if ignored:
                        findings.append(finding("WARN", "xcconfig-generated", f"{target.name} ({configuration}) uses {missing}, which is git-ignored and not present", "Run the project's setup script that creates it (check README or Makefile) before building."))
                    elif ignored is False:
                        findings.append(finding("FAIL", "xcconfig-missing", f"{target.name} ({configuration}) uses {missing}, which is not in the checkout", "Restore the file or remove the base configuration reference in the project."))
                    else:
                        findings.append(finding("UNVERIFIED", "xcconfig-missing", f"{target.name} ({configuration}) uses {missing}, which is not present; could not ask git whether it is generated", "Check whether a setup script creates it."))
    ios_apps = [a for a in apps if a["ios"]]
    chosen = None
    if ios_apps:
        folder = os.path.basename(root).lower()

        def rank(app: Dict[str, Any]) -> Tuple[int, int, int, str]:
            project_name = os.path.splitext(os.path.basename(app["project"]))[0].lower()
            names = {folder, project_name, project_name + "-ios", project_name + " ios"}
            return (0 if app["schemes"] else 1, 0 if app["target"].lower() in names else 1, 0 if app["schemes"] and app["schemes"][0] == app["target"] else 1, app["target"])

        chosen = sorted(ios_apps, key=rank)[0]
    shared_any = any(r["shared_schemes"] for r in project_records)
    if chosen and not chosen["schemes"]:
        user_only = [s for r in project_records for s in r["user_only_schemes"]]
        if not shared_any and user_only:
            findings.append(finding("FAIL", "scheme-not-shared", f"only per-user schemes exist ({', '.join(user_only[:5])}) under xcuserdata, which CI checkouts do not have", f"In Xcode open Product > Scheme > Manage Schemes and tick Shared for {chosen['target']}, then commit the .xcscheme file."))
        elif shared_any:
            findings.append(finding("WARN", "no-scheme-for-app", f"no shared scheme launches or builds {chosen['target']}", f"Add a shared scheme for {chosen['target']} or build one of: {', '.join(s for r in project_records for s in r['shared_schemes'])}."))
        else:
            findings.append(finding("UNVERIFIED", "no-shared-schemes", "the project has no shared schemes; Xcode usually creates them automatically when none exist", f"Run xcodebuild -list on a Mac to confirm a scheme named {chosen['target']} exists."))
    elif not ios_apps:
        findings.append(finding("UNVERIFIED", "no-ios-app", "no iOS application target was found in the Xcode projects under this folder", "Pass the folder that holds the app's .xcodeproj, or generate the project first (see generator steps)."))
    steps = generator_steps(root, findings)
    workspace = None
    if chosen:
        app_project = os.path.join(root, chosen["project"])
        holders = [w for w, members in ws_members.items() if app_project in members]
        pod_ws = [w for w in workspaces if os.path.dirname(w) == os.path.dirname(app_project)]
        workspace = holders[0] if holders else (pod_ws[0] if pod_ws else None)
        app_dir = rel(os.path.dirname(app_project), root)
        if not workspace and any(s["step"] == "pod install" and s["where"] == app_dir for s in steps):
            workspace = rel(os.path.splitext(app_project)[0], root) + ".xcworkspace (created by pod install)"
    packages = []
    for path in all_projects:
        try:
            packages += [{"project": rel(path, root), **p} for p in Project(path).swift_packages()]
        except (OSError, ValueError):
            continue
    resolved = package_resolved_paths(all_projects, workspaces, root)
    remote = [p for p in packages if p.get("kind") == "remote"]
    if remote and not resolved:
        findings.append(finding("WARN", "package-resolved-missing", f"{len(remote)} remote Swift packages and no Package.resolved in the project or workspace", "Resolve packages once in Xcode and commit xcshareddata/swiftpm/Package.resolved so builds get the same versions."))
    for package in remote:
        if package.get("rule") == "branch":
            findings.append(finding("WARN", "package-branch-pin", f"{package['url']} follows branch {package['version']} ({package['project']})", "Pin it to a version or a revision so a new commit upstream cannot break the build."))
    tools = swift_tools_versions(root)
    needs = [(r["minimum_xcode"], f"{r['path']} objectVersion {r['object_version']}" + ("" if r["minimum_xcode_exact"] else " (newer than the table; lower bound)")) for r in project_records if r["minimum_xcode"]]
    for path, version in tools:
        if version in SWIFT_TOOLS_MIN_XCODE:
            needs.append((SWIFT_TOOLS_MIN_XCODE[version], f"{path} swift-tools-version {version}"))
    xcode_needed = max(needs, key=lambda item: version_key(item[0])) if needs else None
    pins = xcode_pins(root)
    for name, pinned in pins.items():
        if xcode_needed and version_key(pinned) < version_key(xcode_needed[0]):
            findings.append(finding("FAIL", "xcode-pin-too-old", f"{name} pins Xcode {pinned} but {xcode_needed[1]} needs Xcode {xcode_needed[0]} or newer", f"Raise the pin in {name} to {xcode_needed[0]} or later."))
    command = None
    if chosen and chosen["schemes"]:
        if workspace and workspace.endswith(")"):
            container = f"-workspace '{workspace.split(' (')[0]}'"
        elif workspace:
            container = f"-workspace '{rel(workspace, root)}'"
        else:
            container = f"-project '{chosen['project']}'"
        command = f"xcodebuild {container} -scheme '{chosen['schemes'][0]}' -configuration {chosen['configuration']} -destination 'generic/platform=iOS Simulator' build"
    status = "FAIL" if any(f["status"] == "FAIL" for f in findings) else "OK"
    return {
        "root": root,
        "status": status,
        "app": chosen,
        "other_apps": [a for a in apps if a is not chosen],
        "workspace": rel(workspace, root) if workspace and not workspace.endswith(")") else workspace,
        "xcode_needed": {"version": xcode_needed[0], "because": xcode_needed[1]} if xcode_needed else None,
        "xcode_pins": pins,
        "generator_steps": steps,
        "build_command": command,
        "projects": project_records,
        "swift_packages": packages,
        "package_resolved": resolved,
        "findings": findings,
    }


def render(result: Dict[str, Any], verbose: bool) -> str:
    out = []
    counts = {s: sum(1 for f in result["findings"] if f["status"] == s) for s in ("FAIL", "WARN", "UNVERIFIED")}
    app = result["app"]
    out.append(f"ios-build-doctor project map: {result['status']} ({counts['FAIL']} FAIL, {counts['WARN']} WARN, {counts['UNVERIFIED']} UNVERIFIED)")
    if app:
        out.append(f"App: {app['target']} in {app['project']}, scheme {app['schemes'][0] if app['schemes'] else 'none shared'}, configuration {app['configuration']}")
        out.append(f"  bundle id {app['bundle_id'] or 'unresolved'}, minimum iOS {app['minimum_ios'] or 'unresolved'}, Swift {app['swift_version'] or 'unresolved'}")
    if result["workspace"]:
        out.append(f"Build the workspace: {result['workspace']}")
    if result["xcode_needed"]:
        out.append(f"Xcode needed: {result['xcode_needed']['version']} or newer ({result['xcode_needed']['because']})")
    for name, value in result["xcode_pins"].items():
        out.append(f"Xcode pinned in {name}: {value}")
    for step in result["generator_steps"]:
        out.append(f"Before building: {step['step']} in {step['where']} ({step['why']})")
    if result["build_command"]:
        out.append(f"Build command: {result['build_command']}")
    others = [a for a in result["other_apps"] if a["ios"]]
    if others:
        out.append("Other iOS app targets: " + ", ".join(f"{a['target']} ({a['schemes'][0] if a['schemes'] else 'no scheme'})" for a in others[:8]))
    for item in result["findings"]:
        out.append(f"{item['status']} {item['id']}: {item['evidence']}")
        out.append(f"  fix: {item['fix']}")
    if verbose:
        out.append(f"Swift packages: {len(result['swift_packages'])}, Package.resolved: {', '.join(result['package_resolved']) or 'none'}")
    if platform.system() != "Darwin":
        out.append(MAC_LINE)
    return "\n".join(out)


def main() -> int:
    parser = argparse.ArgumentParser(description="Map an iOS project: what to build, with which scheme and Xcode, and what is missing.")
    parser.add_argument("project_dir")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()
    if not os.path.isdir(args.project_dir):
        print(f"not a folder: {args.project_dir}", file=sys.stderr)
        return 2
    result = mapping(args.project_dir)
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        print(render(result, args.verbose))
    return 1 if result["status"] == "FAIL" else 0


if __name__ == "__main__":
    sys.exit(main())
