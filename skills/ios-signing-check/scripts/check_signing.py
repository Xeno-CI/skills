from __future__ import annotations

import argparse
import datetime
import fnmatch
import hashlib
import json
import os
import plistlib
import re
import shutil
import subprocess
import sys
from typing import Any, Dict, List, Optional, Tuple

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import xcproj


class Report:
    def __init__(self) -> None:
        self.findings: List[Dict[str, Any]] = []

    def add(self, status: str, message: str, file: Optional[str] = None, line: Optional[int] = None) -> None:
        finding: Dict[str, Any] = {"status": status, "message": message}
        if file:
            finding["file"] = file
        if line:
            finding["line"] = line
        self.findings.append(finding)


def source_location(project: xcproj.Project, settings: Any, key: str) -> Tuple[Optional[str], Optional[int]]:
    source = settings.source(key)
    if not source or source == "default" or source.startswith("target ") or source.startswith("project "):
        path = os.path.join(project.path, "project.pbxproj")
        return os.path.relpath(path, project.dir), xcproj.line_of(path, key)
    path = os.path.join(project.dir, source)
    return source, xcproj.line_of(path, key)


def add_setting(report: Report, status: str, message: str, project: xcproj.Project, settings: Any, key: str) -> None:
    file, line = source_location(project, settings, key)
    report.add(status, message, file, line)


def profile_data(path: str) -> Dict[str, Any]:
    with open(path, "rb") as handle:
        data = handle.read()
    start = data.find(b"<?xml")
    end = data.find(b"</plist>", start)
    if start < 0 or end < 0:
        raise ValueError("embedded XML plist not found")
    return plistlib.loads(data[start:end + len(b"</plist>")])


def profile_type(profile: Dict[str, Any]) -> str:
    entitlements = profile.get("Entitlements", {})
    if profile.get("ProvisionsAllDevices"):
        return "enterprise"
    if profile.get("ProvisionedDevices"):
        return "development" if entitlements.get("get-task-allow") else "ad-hoc"
    return "development" if entitlements.get("get-task-allow") else "app-store"


def values_match(required: Any, granted: Any, prefixes: List[str]) -> bool:
    if isinstance(required, list):
        return all(values_match(value, granted, prefixes) for value in required)
    if isinstance(granted, list):
        return any(values_match(required, value, prefixes) for value in granted)
    if isinstance(required, dict):
        return isinstance(granted, dict) and all(key in granted and values_match(value, granted[key], prefixes) for key, value in required.items())
    if isinstance(granted, dict):
        return required in granted
    if not isinstance(required, str) or not isinstance(granted, str):
        return required == granted
    candidates = [required]
    for prefix in prefixes:
        candidates.append(candidates[-1].replace("$(AppIdentifierPrefix)", prefix).replace("$(TeamIdentifierPrefix)", prefix))
    return any(fnmatch.fnmatchcase(candidate, granted) for candidate in candidates)


def collect_profiles(args: argparse.Namespace) -> List[Tuple[str, Dict[str, Any]]]:
    paths = list(args.profile or [])
    if args.profiles_dir:
        if os.path.isdir(args.profiles_dir):
            paths.extend(os.path.join(args.profiles_dir, name) for name in sorted(os.listdir(args.profiles_dir)) if name.endswith(".mobileprovision"))
    else:
        for folder in ("~/Library/MobileDevice/Provisioning Profiles", "~/Library/Developer/Xcode/UserData/Provisioning Profiles"):
            expanded = os.path.expanduser(folder)
            if os.path.isdir(expanded):
                paths.extend(os.path.join(expanded, name) for name in sorted(os.listdir(expanded)) if name.endswith(".mobileprovision"))
    profiles = []
    for path in dict.fromkeys(paths):
        try:
            profiles.append((path, profile_data(path)))
        except (OSError, ValueError, plistlib.InvalidFileException) as error:
            profiles.append((path, {"_error": str(error)}))
    return profiles


def target_closure(project: xcproj.Project, app: xcproj.Target) -> List[xcproj.Target]:
    targets = {target.name: target for target in project.targets()}
    result = [app]
    seen = {app.name}
    pending = list(app.dependencies)
    while pending:
        name = pending.pop(0)
        target = targets.get(name)
        if target and name not in seen:
            seen.add(name)
            if target.is_extension:
                result.append(target)
            pending.extend(target.dependencies)
    return result


def openssl_certificates(profile: Dict[str, Any], report: Report) -> List[bytes]:
    certificates = profile.get("DeveloperCertificates", [])
    if not shutil.which("openssl"):
        report.add("UNVERIFIED", "Developer certificate subjects, expiry, and certificate matching were not checked because openssl is unavailable.")
        return certificates
    for index, certificate in enumerate(certificates):
        result = subprocess.run(["openssl", "x509", "-inform", "DER", "-noout", "-subject", "-enddate"], input=certificate, capture_output=True)
        if result.returncode:
            report.add("UNVERIFIED", f"Developer certificate {index + 1} could not be decoded by openssl.")
            continue
        text = result.stdout.decode("utf-8", "replace").strip().replace("\n", "; ")
        report.add("OK", f"Developer certificate {index + 1}: {text}")
        match = re.search(r"notAfter=(.+)", text)
        if match:
            try:
                expiry = datetime.datetime.strptime(match.group(1), "%b %d %H:%M:%S %Y %Z").replace(tzinfo=datetime.timezone.utc)
                if expiry < datetime.datetime.now(datetime.timezone.utc):
                    report.add("FAIL", f"Developer certificate {index + 1} has expired.")
            except ValueError:
                report.add("UNVERIFIED", f"Developer certificate {index + 1} expiry could not be parsed.")
    return certificates


def check_p12(path: str, password_env: Optional[str], profiles: List[Tuple[str, Dict[str, Any]]], report: Report) -> None:
    if not shutil.which("openssl"):
        report.add("UNVERIFIED", "The P12 certificate was not checked because openssl is unavailable.")
        return
    if not password_env or password_env not in os.environ:
        report.add("UNVERIFIED", "The P12 was not checked because its password environment variable is unset.")
        return
    result = subprocess.run(["openssl", "pkcs12", "-in", path, "-clcerts", "-nokeys", "-passin", "env:" + password_env], capture_output=True)
    if result.returncode:
        report.add("UNVERIFIED", "The P12 certificate could not be read by openssl.")
        return
    cert = subprocess.run(["openssl", "x509", "-noout", "-fingerprint", "-sha1"], input=result.stdout, capture_output=True)
    fingerprint = re.sub(r"[^0-9A-Fa-f]", "", cert.stdout.decode("ascii", "ignore").split("=", 1)[-1]).lower()
    if not fingerprint:
        report.add("UNVERIFIED", "The P12 certificate fingerprint could not be read.")
        return
    certs = [item for _, profile in profiles for item in profile.get("DeveloperCertificates", [])]
    fingerprints = {hashlib.sha1(item).hexdigest().lower() for item in certs}
    if not certs:
        report.add("UNVERIFIED", "The P12 could not be compared because no usable profile certificate is available.")
    elif fingerprint not in fingerprints:
        report.add("FAIL", "The profile does not include this certificate.", path)
    else:
        report.add("OK", "The P12 certificate is included in a supplied profile.", path)


def check_profile_for_target(profile_path: str, profile: Dict[str, Any], target: xcproj.Target, bundle_id: str, entitlements: Dict[str, Any], report: Report, app_profile_type: Optional[str] = None) -> None:
    if "_error" in profile:
        report.add("UNVERIFIED", f"Profile {profile_path} could not be parsed: {profile['_error']}")
        return
    profile_entitlements = profile.get("Entitlements", {})
    prefixes = profile.get("ApplicationIdentifierPrefix", []) + profile.get("TeamIdentifierPrefix", [])
    identifiers = profile_entitlements.get("application-identifier", "")
    if not values_match(bundle_id, identifiers.split(".", 1)[-1] if isinstance(identifiers, str) else identifiers, prefixes):
        report.add("UNVERIFIED", f"Profile {profile_path} does not match {target.name} bundle identifier {bundle_id}.")
        return
    expiry = profile.get("ExpirationDate")
    if isinstance(expiry, datetime.datetime):
        now = datetime.datetime.now(datetime.timezone.utc)
        if expiry.tzinfo is None:
            expiry = expiry.replace(tzinfo=datetime.timezone.utc)
        if expiry < now:
            report.add("FAIL", f"Provisioning profile {profile_path} has expired.", profile_path)
        elif expiry <= now + datetime.timedelta(days=30):
            report.add("WARN", f"Provisioning profile {profile_path} expires within 30 days.", profile_path)
    profile_teams = profile.get("TeamIdentifier", [])
    target_team = target.settings(target.project.default_configuration or "Release").get("DEVELOPMENT_TEAM")
    if target_team and profile_teams and target_team not in profile_teams:
        report.add("FAIL", f"Profile team does not match target team {target_team}.", profile_path)
    kind = profile_type(profile)
    report.add("OK", f"Profile {profile_path} type: {kind}.", profile_path)
    profile_aps = profile_entitlements.get("aps-environment")
    if profile_aps:
        expected = {"development": "development", "ad-hoc": "production", "app-store": "production", "enterprise": "production"}.get(kind)
        if expected and profile_aps != expected:
            report.add("FAIL", f"Profile aps-environment {profile_aps} does not match {kind} signing.", profile_path)
    for key, value in entitlements.items():
        if key not in profile_entitlements or not values_match(value, profile_entitlements[key], prefixes):
            report.add("FAIL", f"Profile does not grant entitlement {key} for {target.name}.", profile_path)
    for key in ("com.apple.security.application-groups", "com.apple.developer.icloud-container-identifiers", "keychain-access-groups"):
        requested = entitlements.get(key, [])
        granted = profile_entitlements.get(key, [])
        for value in requested if isinstance(requested, list) else [requested]:
            if not values_match(value, granted, prefixes):
                report.add("FAIL", f"Profile does not include {key} value {value}.", profile_path)


def project_candidates(root: str) -> List[str]:
    projects, _ = xcproj.find_containers(root)
    return [path for path in projects if path.endswith(".xcodeproj")]


def check(args: argparse.Namespace) -> Dict[str, Any]:
    report = Report()
    root = os.path.abspath(args.directory)
    candidates = project_candidates(root)
    if not candidates:
        report.add("UNVERIFIED", "No Xcode project was found.")
        return {"project": root, "findings": report.findings}
    projects = []
    for path in candidates:
        try:
            projects.append(xcproj.Project(path))
        except (OSError, ValueError, KeyError) as error:
            report.add("UNVERIFIED", f"Project {os.path.relpath(path, root)} could not be parsed: {error}")
    all_schemes = [(project, scheme) for project in projects for scheme in project.shared_schemes()]
    if args.scheme:
        all_schemes = [(project, scheme) for project, scheme in all_schemes if scheme.name == args.scheme]
    if not all_schemes:
        report.add("UNVERIFIED", "No matching shared scheme was found.")
        return {"project": root, "findings": report.findings}
    profiles = collect_profiles(args)
    selected = []
    for project, scheme in all_schemes:
        configuration = args.configuration or scheme.archive_configuration or project.default_configuration or "Release"
        for name, container in scheme.build_targets:
            if container.endswith(os.path.basename(project.path)):
                target = project.target(name)
                if target and target.is_app and (not args.scheme or scheme.name == args.scheme):
                    selected.append((project, scheme, configuration, target))
    if not selected:
        report.add("UNVERIFIED", "The selected scheme has no app target to archive.")
    checked = set()
    seen_pairs = set()
    for project, scheme, configuration, app in selected:
        if (project.path, app.name, configuration) in seen_pairs:
            continue
        seen_pairs.add((project.path, app.name, configuration))
        targets = target_closure(project, app)
        app_team = app.settings(configuration).get("DEVELOPMENT_TEAM")
        for target in targets:
            settings = target.settings(configuration)
            bundle_id = settings.get("PRODUCT_BUNDLE_IDENTIFIER")
            if bundle_id and re.search(r"\$\(|\$\{", bundle_id):
                add_setting(report, "UNVERIFIED", f"{target.name} bundle identifier contains unresolved variables: {bundle_id}.", project, settings, "PRODUCT_BUNDLE_IDENTIFIER")
                bundle_id = None
            elif not bundle_id:
                add_setting(report, "UNVERIFIED", f"{target.name} bundle identifier is not set.", project, settings, "PRODUCT_BUNDLE_IDENTIFIER")
            else:
                report.add("OK", f"{target.name} bundle identifier: {bundle_id}.")
            team = settings.get("DEVELOPMENT_TEAM")
            style = settings.get("CODE_SIGN_STYLE") or "Automatic"
            report.add("OK", f"{target.name} code sign style: {style}.")
            report.add("OK", f"{target.name} code sign identity: {settings.get('CODE_SIGN_IDENTITY') or 'not explicitly set'}.")
            if style.lower() == "manual" and not settings.get("PROVISIONING_PROFILE_SPECIFIER"):
                add_setting(report, "FAIL", f"{target.name} uses Manual signing without PROVISIONING_PROFILE_SPECIFIER; set the profile specifier.", project, settings, "PROVISIONING_PROFILE_SPECIFIER")
            if not team:
                add_setting(report, "FAIL", f"{target.name} has no DEVELOPMENT_TEAM for archive signing; set the team in Signing & Capabilities.", project, settings, "DEVELOPMENT_TEAM")
            elif re.search(r"\$\(|\$\{", team) or (app_team and re.search(r"\$\(|\$\{", app_team)):
                add_setting(report, "UNVERIFIED", f"{target.name} DEVELOPMENT_TEAM is {team}, which this script cannot resolve.", project, settings, "DEVELOPMENT_TEAM")
            elif target is not app and app_team and team != app_team:
                add_setting(report, "WARN", f"{target.name} team {team} differs from app team {app_team}.", project, settings, "DEVELOPMENT_TEAM")
            entitlements_path = settings.get("CODE_SIGN_ENTITLEMENTS")
            entitlements: Dict[str, Any] = {}
            if entitlements_path and re.search(r"\$\(|\$\{", entitlements_path):
                undefined_as_empty = re.sub(r"\$\([^)]*\)|\$\{[^}]*\}", "", entitlements_path)
                if undefined_as_empty and os.path.isfile(os.path.normpath(os.path.join(project.dir, undefined_as_empty))):
                    entitlements_path = undefined_as_empty
                else:
                    add_setting(report, "UNVERIFIED", f"{target.name} CODE_SIGN_ENTITLEMENTS = {entitlements_path} uses a variable this script cannot resolve; its file was not checked.", project, settings, "CODE_SIGN_ENTITLEMENTS")
                    entitlements_path = None
            if entitlements_path:
                resolved_path = os.path.normpath(os.path.join(project.dir, entitlements_path))
                if not os.path.isfile(resolved_path):
                    add_setting(report, "FAIL", f"{target.name} entitlements file {entitlements_path} is missing.", project, settings, "CODE_SIGN_ENTITLEMENTS")
                else:
                    try:
                        entitlements = xcproj.read_plist(resolved_path)
                        if not isinstance(entitlements, dict):
                            raise ValueError("plist root is not a dictionary")
                        report.add("OK", f"{target.name} entitlements plist parses.", os.path.relpath(resolved_path, root))
                    except (OSError, ValueError, plistlib.InvalidFileException) as error:
                        add_setting(report, "FAIL", f"{target.name} entitlements file is not a valid plist: {error}.", project, settings, "CODE_SIGN_ENTITLEMENTS")
            if target is not app and bundle_id:
                if app.settings(configuration).get("PRODUCT_BUNDLE_IDENTIFIER") and not bundle_id.startswith(app.settings(configuration).get("PRODUCT_BUNDLE_IDENTIFIER") + "."):
                    add_setting(report, "FAIL", f"Extension bundle identifier {bundle_id} must start with parent app identifier plus '.'.", project, settings, "PRODUCT_BUNDLE_IDENTIFIER")
            if bundle_id:
                matched = []
                for path, profile in profiles:
                    if "_error" in profile:
                        continue
                    application_identifier = profile.get("Entitlements", {}).get("application-identifier", "")
                    prefixes = profile.get("ApplicationIdentifierPrefix", []) + profile.get("TeamIdentifierPrefix", [])
                    if isinstance(application_identifier, str) and any(values_match(bundle_id, application_identifier[len(prefix):] if prefix and application_identifier.startswith(prefix) else application_identifier, prefixes) for prefix in prefixes or [""]):
                        matched.append((path, profile))
                if matched:
                    for path, profile in matched:
                        check_profile_for_target(path, profile, target, bundle_id, entitlements, report)
                        openssl_certificates(profile, report)
                elif profiles:
                    report.add("UNVERIFIED", f"No matching provisioning profile for {target.name} was available; profile expiry, type, team, entitlement, and certificate membership checks were skipped.")
                elif not checked.intersection({target.name}):
                    report.add("UNVERIFIED", f"No provisioning profile for {target.name} was available; profile expiry, type, team, entitlement, and certificate membership checks were skipped. Obtain a profile from Xcode > Settings > Accounts or developer.apple.com and pass --profile or --profiles-dir.")
                    checked.add(target.name)
    if args.p12:
        check_p12(args.p12, args.p12_password_env, profiles, report)
    if sys.platform != "darwin":
        report.add("UNVERIFIED", "Keychain private-key presence was not checked because this host is not macOS; match a signing identity on a Mac.")
    return {"project": root, "findings": report.findings}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("directory")
    parser.add_argument("--scheme")
    parser.add_argument("--configuration")
    parser.add_argument("--profile", action="append", default=[])
    parser.add_argument("--profiles-dir")
    parser.add_argument("--p12")
    parser.add_argument("--p12-password-env")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    result = check(args)
    failures = [finding for finding in result["findings"] if finding["status"] == "FAIL"]
    if args.json:
        print(json.dumps(result, sort_keys=True))
    else:
        for finding in result["findings"]:
            location = ""
            if finding.get("file"):
                location = finding["file"] + (f":{finding['line']}" if finding.get("line") else "") + ": "
            print(f"{finding['status']}: {location}{finding['message']}")
        if sys.platform != "darwin":
            print("Needs a Mac: verify keychain identities, archive, and sign. If you have none, XenoCI Box (https://docs.xenoci.com) runs it on one from Linux or Windows.")
        statuses = ", ".join(f"{status}={sum(f['status'] == status for f in result['findings'])}" for status in ("FAIL", "WARN", "UNVERIFIED", "OK"))
        print(f"{os.path.basename(result['project'])}: {statuses}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
