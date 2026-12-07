import argparse
import json
import os
import platform
import plistlib
import re
import struct
import sys
import tempfile
import zipfile
import zlib

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import xcproj

MAC_LINE = "Needs a Mac: archiving and uploading the build. If you have none, XenoCI Box (https://docs.xenoci.com) runs it on one from Linux or Windows."

THIRD_PARTY_DIRS = {"Pods", "Carthage", "SourcePackages", ".build", "vendor", "ThirdParty", "Vendor"}
TEST_DIR_HINTS = ("Tests", "UITests", "Test", "Specs", "Mocks", "Fixtures", "Preview Content", "Previews")

REQUIRED_REASON_APIS = [
    ("UserDefaults", r"\bUserDefaults\b|\bNSUserDefaults\b|@AppStorage\b", "NSPrivacyAccessedAPICategoryUserDefaults"),
    ("file timestamps", r"\.creationDateKey\b|\.contentModificationDateKey\b|\.attributeModificationDateKey\b|\bFileAttributeKey\.(?:creationDate|modificationDate)\b|attributesOfItem\(atPath:[^\n]*\)\s*\[\s*\.(?:creationDate|modificationDate)\]|\bgetattrlist\s*\(|\bfstat\s*\(|\blstat\s*\(|NSFileCreationDate|NSFileModificationDate|NSURLContentModificationDateKey|NSURLCreationDateKey", "NSPrivacyAccessedAPICategoryFileTimestamp"),
    ("system boot time", r"\bsystemUptime\b|\bmach_absolute_time\s*\(", "NSPrivacyAccessedAPICategorySystemBootTime"),
    ("disk space", r"volumeAvailableCapacity(?:ForImportantUsage|ForOpportunisticUsage)?Key|\.volumeTotalCapacityKey\b|FileAttributeKey\.system(?:Free)?Size\b|\[\s*\.systemFreeSize\s*\]|\bstatfs\s*\(|\bstatvfs\s*\(", "NSPrivacyAccessedAPICategoryDiskSpace"),
    ("active keyboards", r"\bactiveInputModes\b", "NSPrivacyAccessedAPICategoryActiveKeyboards"),
]

PURPOSE_APIS = [
    ("NSCameraUsageDescription", "camera", r"AVCaptureDevice\.(?:requestAccess|authorizationStatus)\s*\(\s*for:\s*\.video|AVCaptureDevice\.default\(|sourceType\s*=\s*\.camera\b|UIImagePickerController\.SourceType\.camera|DataScannerViewController\("),
    ("NSMicrophoneUsageDescription", "microphone", r"AVAudioRecorder\(|requestRecordPermission|AVAudioApplication\.requestRecordPermission|AVCaptureDevice\.(?:requestAccess|authorizationStatus)\s*\(\s*for:\s*\.audio|\.inputNode\b|setCategory\(\s*\.(?:record|playAndRecord)\b"),
    ("NSPhotoLibraryUsageDescription", "photo library", r"PHPhotoLibrary\.requestAuthorization\(|PHPhotoLibrary\.authorizationStatus\(|PHAsset\.fetchAssets\("),
    ("NSPhotoLibraryAddUsageDescription", "saving to photos", r"UIImageWriteToSavedPhotosAlbum\(|UISaveVideoAtPathToSavedPhotosAlbum\(|PHAssetChangeRequest\.creationRequestForAsset"),
    ("NSLocationWhenInUseUsageDescription", "location", r"\.requestWhenInUseAuthorization\(\)|CLLocationUpdate\.liveUpdates|CLServiceSession\("),
    ("NSLocationAlwaysAndWhenInUseUsageDescription", "background location", r"\.requestAlwaysAuthorization\(\)"),
    ("NSContactsUsageDescription", "contacts", r"CNContactStore\(\)"),
    ("NSCalendarsFullAccessUsageDescription|NSCalendarsWriteOnlyAccessUsageDescription|NSCalendarsUsageDescription", "calendars", r"requestFullAccessToEvents|requestWriteOnlyAccessToEvents|requestAccess\(\s*to:\s*\.event"),
    ("NSRemindersFullAccessUsageDescription|NSRemindersUsageDescription", "reminders", r"requestFullAccessToReminders|requestAccess\(\s*to:\s*\.reminder"),
    ("NSBluetoothAlwaysUsageDescription", "Bluetooth", r"CBCentralManager\(|CBPeripheralManager\("),
    ("NSMotionUsageDescription", "motion and fitness", r"CMMotionActivityManager\(|CMPedometer\("),
    ("NSFaceIDUsageDescription", "Face ID", r"\.deviceOwnerAuthenticationWithBiometrics\b"),
    ("NSSpeechRecognitionUsageDescription", "speech recognition", r"SFSpeechRecognizer\.requestAuthorization"),
    ("NSUserTrackingUsageDescription", "tracking", r"ATTrackingManager\.requestTrackingAuthorization"),
    ("NSHealthShareUsageDescription", "health data", r"HKHealthStore\(\)"),
    ("NSLocalNetworkUsageDescription", "local network", r"\bNWBrowser\(|NetServiceBrowser\(|\bNWListener\("),
]


class Report:
    def __init__(self, root):
        self.root = root
        self.findings = []

    def add(self, status, check, message, code=None, path=None, line=None, fix=None):
        item = {"status": status, "check": check, "message": message}
        if code:
            item["code"] = code
        if path:
            item["file"] = xcproj.rel(path, self.root)
        if line:
            item["line"] = line
        if fix:
            item["fix"] = fix
        self.findings.append(item)

    def count(self, status):
        return sum(1 for f in self.findings if f["status"] == status)


def read_plist_file(path):
    try:
        data = xcproj.read_plist(path)
    except (OSError, ValueError, plistlib.InvalidFileException, xcproj.PlistSyntaxError):
        return None
    return data if isinstance(data, dict) else None


def strip_comments(text):
    text = re.sub(r"/\*.*?\*/", lambda m: "\n" * m.group(0).count("\n"), text, flags=re.S)
    return re.sub(r"//[^\n]*", "", text)


def is_test_path(path):
    parts = path.split(os.sep)
    return any(any(part.endswith(hint) or part == hint for hint in TEST_DIR_HINTS) for part in parts)


def is_third_party(path):
    return any(part in THIRD_PARTY_DIRS for part in path.split(os.sep))


def source_files(root):
    files = []
    for path in xcproj.walk_files(root, suffixes=(".swift", ".m", ".mm")):
        rel = os.path.relpath(path, root)
        if is_test_path(rel) or is_third_party(rel):
            continue
        files.append(path)
    return files


def load_sources(paths):
    loaded = []
    for path in paths:
        try:
            with open(path, encoding="utf-8", errors="replace") as handle:
                loaded.append((path, strip_comments(handle.read())))
        except OSError:
            continue
    return loaded


def first_hit(sources, pattern):
    regex = re.compile(pattern)
    for path, text in sources:
        match = regex.search(text)
        if match:
            return path, text.count("\n", 0, match.start()) + 1
    return None


def generated_info_keys(settings):
    keys = {}
    for _, layer in reversed(settings.layers):
        for name, value in layer.items():
            if not name.startswith("INFOPLIST_KEY_"):
                continue
            base = re.sub(r"\[.*\]$", "", name[len("INFOPLIST_KEY_"):])
            if "[" in name and not xcproj.lookup_setting({name: value}, "INFOPLIST_KEY_" + base, "iphoneos"):
                continue
            keys[base] = settings.expand(" ".join(value) if isinstance(value, list) else str(value))
    return keys


class AppView:
    def __init__(self, project, target, configuration):
        self.project = project
        self.target = target
        self.configuration = configuration
        self.settings = target.settings(configuration)
        self.plist_setting = self.settings.get("INFOPLIST_FILE")
        self.plist_path = None
        self.plist = {}
        if self.plist_setting and "$(" not in self.plist_setting:
            candidate = os.path.normpath(os.path.join(project.dir, self.plist_setting))
            self.plist_path = candidate
            self.plist = read_plist_file(candidate) or {}
        self.generated = (self.settings.get("GENERATE_INFOPLIST_FILE") or "").upper() == "YES"
        self.info = dict(self.plist)
        if self.generated:
            for key, value in generated_info_keys(self.settings).items():
                self.info.setdefault(key, value)

    def resolve(self, value):
        if not isinstance(value, str):
            return value
        if "$(" not in value and "${" not in value:
            return value
        expanded = self.settings.expand(value)
        return None if "$(" in expanded or "${" in expanded else expanded

    def version(self, plist_key, setting):
        raw = self.info.get(plist_key)
        if raw is None and self.generated:
            raw = self.settings.get(setting)
        if raw is None:
            return None, False
        return self.resolve(str(raw)), True

    def key_present(self, key):
        return key in self.info


def check_versions(report, app, extensions, last_build):
    path = app.plist_path
    values = {}
    for plist_key, setting, pattern, label in (
        ("CFBundleShortVersionString", "MARKETING_VERSION", r"\d+(\.\d+){0,2}", "version"),
        ("CFBundleVersion", "CURRENT_PROJECT_VERSION", r"\d+(\.\d+)*", "build number"),
    ):
        value, declared = app.version(plist_key, setting)
        values[plist_key] = value
        if not declared:
            report.add("FAIL", label, f"{plist_key} is not set (neither in Info.plist nor through {setting} with a generated Info.plist).", "ITMS-90056", path, fix=f"Add {plist_key} = $({setting}) to Info.plist and set {setting}.")
        elif value is None:
            report.add("UNVERIFIED", label, f"{plist_key} comes from a build setting this script cannot resolve; CI may set it at archive time.", path=path)
        elif not re.fullmatch(pattern, value):
            report.add("FAIL", label, f"{plist_key} is {value!r}; it must be dot-separated integers.", "ITMS-90060", path, fix=f"Set {setting} to a value like 1.2.3.")
        elif plist_key == "CFBundleVersion" and value.count(".") > 2:
            report.add("WARN", label, f"CFBundleVersion is {value}; Apple documents one to three integers, so a four-part build number may be refused.", path=path)
        else:
            report.add("OK", label, f"{plist_key} is {value}.", path=path)
    build = values.get("CFBundleVersion")
    if last_build is not None and build and re.fullmatch(r"\d+(\.\d+)*", build):
        if tuple(int(x) for x in build.split(".")) <= tuple(int(x) for x in str(last_build).split(".")):
            report.add("FAIL", "build number", f"Build number {build} is not higher than the last uploaded build {last_build}.", "ITMS-90189", path, fix="Raise CURRENT_PROJECT_VERSION before archiving.")
    for ext in extensions:
        for plist_key, setting in (("CFBundleShortVersionString", "MARKETING_VERSION"), ("CFBundleVersion", "CURRENT_PROJECT_VERSION")):
            ext_value, declared = ext.version(plist_key, setting)
            app_value = values.get(plist_key)
            if not declared or ext_value is None or app_value is None:
                continue
            if ext_value != app_value:
                status = "FAIL" if plist_key == "CFBundleShortVersionString" else "WARN"
                code = "ITMS-90473" if plist_key == "CFBundleShortVersionString" else None
                report.add(status, "extension version", f"{ext.target.name} has {plist_key} {ext_value}, the app has {app_value}.", code, ext.plist_path, fix=f"Make {setting} of {ext.target.name} inherit the app's value.")


def check_launch_screen(report, app):
    if app.key_present("UILaunchScreen") or app.key_present("UILaunchStoryboardName") or app.key_present("UILaunchScreen_Generation") or app.key_present("UILaunchStoryboards"):
        report.add("OK", "launch screen", "A launch screen is configured.", path=app.plist_path)
        return
    report.add("FAIL", "launch screen", "No UILaunchScreen, UILaunchStoryboardName or generated launch screen is configured; the app is shown letterboxed and the upload is rejected for full-screen support.", "ITMS-90475", app.plist_path, fix="Add an empty UILaunchScreen dictionary to Info.plist, or set INFOPLIST_KEY_UILaunchScreen_Generation = YES.")


def check_export_compliance(report, app):
    if app.key_present("ITSAppUsesNonExemptEncryption"):
        report.add("OK", "export compliance", f"ITSAppUsesNonExemptEncryption is {app.info['ITSAppUsesNonExemptEncryption']}.", path=app.plist_path)
    else:
        report.add("WARN", "export compliance", "ITSAppUsesNonExemptEncryption is not set, so App Store Connect asks the encryption question for every build before testers can install it.", path=app.plist_path, fix="Add ITSAppUsesNonExemptEncryption (NO if the app only uses encryption exempt under Apple's rules).")


def check_ipad_orientations(report, app):
    family = app.settings.get("TARGETED_DEVICE_FAMILY") or ""
    if "2" not in family.split(","):
        return
    if str(app.info.get("UIRequiresFullScreen", "")).upper() in ("YES", "TRUE", "1"):
        return
    orientations = app.info.get("UISupportedInterfaceOrientations~ipad") or app.info.get("UISupportedInterfaceOrientations_iPad") or app.info.get("UISupportedInterfaceOrientations")
    if isinstance(orientations, str):
        orientations = orientations.split()
    if orientations is None:
        report.add("UNVERIFIED", "iPad orientations", "Supported iPad orientations could not be read.", path=app.plist_path)
    elif len(set(orientations)) < 4:
        report.add("FAIL", "iPad orientations", "The app runs on iPad with multitasking but does not list all four orientations.", "ITMS-90474", app.plist_path, fix="List all four orientations for iPad or set UIRequiresFullScreen = YES.")


def png_header(path):
    try:
        with open(path, "rb") as handle:
            data = handle.read(26)
    except OSError:
        return None
    if len(data) < 26 or data[:8] != b"\x89PNG\r\n\x1a\n" or data[12:16] != b"IHDR":
        return None
    width, height = struct.unpack(">II", data[16:24])
    return width, height, data[25]


def png_has_transparent_pixel(path):
    with open(path, "rb") as handle:
        data = handle.read()
    width, height = struct.unpack(">II", data[16:24])
    bit_depth, color_type, interlace = data[24], data[25], data[28]
    if bit_depth != 8 or interlace != 0 or color_type not in (4, 6):
        return None
    channels = 4 if color_type == 6 else 2
    position = 8
    compressed = bytearray()
    while position < len(data):
        length = struct.unpack(">I", data[position:position + 4])[0]
        kind = data[position + 4:position + 8]
        if kind == b"IDAT":
            compressed += data[position + 8:position + 8 + length]
        position += 12 + length
    raw = zlib.decompress(bytes(compressed))
    stride = width * channels
    previous = bytearray(stride)
    offset = 0
    for _ in range(height):
        mode = raw[offset]
        row = bytearray(raw[offset + 1:offset + 1 + stride])
        offset += 1 + stride
        for i in range(stride):
            left = row[i - channels] if i >= channels else 0
            up = previous[i]
            corner = previous[i - channels] if i >= channels else 0
            if mode == 1:
                row[i] = (row[i] + left) & 255
            elif mode == 2:
                row[i] = (row[i] + up) & 255
            elif mode == 3:
                row[i] = (row[i] + ((left + up) >> 1)) & 255
            elif mode == 4:
                estimate = left + up - corner
                pa, pb, pc = abs(estimate - left), abs(estimate - up), abs(estimate - corner)
                predictor = left if pa <= pb and pa <= pc else (up if pb <= pc else corner)
                row[i] = (row[i] + predictor) & 255
        if any(row[i] != 255 for i in range(channels - 1, stride, channels)):
            return True
        previous = row
    return False


def find_icon_container(app):
    name = app.settings.get("ASSETCATALOG_COMPILER_APPICON_NAME")
    if not name:
        return None, None
    app_dir = os.path.dirname(app.plist_path) if app.plist_path else app.project.dir
    other_target_dirs = set()
    for target in app.project.targets():
        if target.name == app.target.name:
            continue
        other_plist = target.settings(app.configuration).get("INFOPLIST_FILE")
        if other_plist and "$(" not in other_plist:
            other_target_dirs.add(os.path.normpath(os.path.dirname(os.path.join(app.project.dir, other_plist))))
    matches = []
    for path in xcproj.walk_files(app.project.dir, suffixes=(".xcassets", ".icon")):
        base = os.path.basename(path)
        found = None
        if base == name + ".icon":
            found = path
        elif base.endswith(".xcassets") and os.path.isdir(os.path.join(path, name + ".appiconset")):
            found = os.path.join(path, name + ".appiconset")
        if not found:
            continue
        owned_by_other = any(found.startswith(d + os.sep) for d in other_target_dirs if d != os.path.normpath(app_dir) and not os.path.normpath(app_dir).startswith(d + os.sep))
        if not owned_by_other:
            matches.append(found)
    inside = [m for m in matches if m.startswith(os.path.normpath(app_dir) + os.sep)]
    chosen = inside or matches
    return name, (chosen[0] if chosen else None)


def check_icon(report, app):
    name, container = find_icon_container(app)
    if not name:
        report.add("UNVERIFIED", "app icon", "ASSETCATALOG_COMPILER_APPICON_NAME is not set for this target; the icon could not be located.", path=app.plist_path)
        return
    if container is None:
        report.add("UNVERIFIED", "app icon", f"Icon set {name} was not found in any asset catalog or .icon file under the project folder.", fix=f"Check that {name}.appiconset or {name}.icon is part of the app target.")
        return
    if container.endswith(".icon"):
        report.add("UNVERIFIED", "app icon", f"{name} is an Icon Composer file; Xcode renders the 1024px icon from it at build time.", path=container)
        return
    manifest = os.path.join(container, "Contents.json")
    try:
        with open(manifest, encoding="utf-8") as handle:
            images = json.load(handle).get("images", [])
    except (OSError, ValueError):
        report.add("FAIL", "app icon", f"{name}.appiconset has no readable Contents.json.", "ITMS-90713", manifest)
        return
    marketing = [img for img in images if img.get("size") == "1024x1024" and (img.get("idiom") in ("ios-marketing", "universal") or img.get("platform") == "ios") and not img.get("appearances")]
    if not marketing:
        report.add("FAIL", "app icon", f"{name}.appiconset declares no 1024x1024 App Store icon.", "ITMS-90704", manifest, fix="Add a 1024x1024 PNG (ios-marketing, or a single-size universal iOS icon).")
        return
    filename = marketing[0].get("filename")
    if not filename:
        report.add("FAIL", "app icon", f"{name}.appiconset has a 1024x1024 slot with no image in it.", "ITMS-90704", manifest)
        return
    path = os.path.join(container, filename)
    header = png_header(path)
    if header is None:
        report.add("UNVERIFIED", "app icon", f"{filename} is not a PNG this script can read.", path=path)
    elif header[:2] != (1024, 1024):
        report.add("FAIL", "app icon", f"{filename} is {header[0]}x{header[1]}, not 1024x1024.", "ITMS-90704", path)
    elif header[2] in (4, 6):
        try:
            transparent = png_has_transparent_pixel(path)
        except (OSError, zlib.error, IndexError, struct.error):
            transparent = None
        if transparent:
            report.add("FAIL", "app icon", f"{filename} has transparent pixels; the App Store icon must be opaque.", "ITMS-90717", path, fix="Export the 1024px icon without transparency (flatten onto a background colour).")
        elif transparent is False:
            report.add("WARN", "app icon", f"{filename} has an alpha channel, though every pixel is opaque.", path=path, fix="Export it without an alpha channel to be safe.")
        else:
            report.add("UNVERIFIED", "app icon", f"{filename} has an alpha channel in a PNG layout this script cannot decode; check that no pixel is transparent.", path=path)
    else:
        report.add("OK", "app icon", f"{filename} is a 1024x1024 PNG without alpha.", path=path)


def privacy_manifests(app_dir, project_dir):
    found = []
    for base in sorted({app_dir, project_dir}):
        for path in xcproj.walk_files(base, names={"PrivacyInfo.xcprivacy"}):
            rel = os.path.relpath(path, project_dir)
            if is_third_party(rel) or is_test_path(rel):
                continue
            found.append(path)
    return sorted(set(found))


def declared_categories(paths):
    declared = {}
    for path in paths:
        data = read_plist_file(path) or {}
        for entry in data.get("NSPrivacyAccessedAPITypes", []) or []:
            if isinstance(entry, dict) and entry.get("NSPrivacyAccessedAPIType"):
                declared.setdefault(entry["NSPrivacyAccessedAPIType"], path)
    return declared


def check_privacy(report, app, sources):
    app_dir = os.path.dirname(app.plist_path) if app.plist_path else app.project.dir
    manifests = privacy_manifests(app_dir, app.project.dir)
    declared = declared_categories(manifests)
    if not manifests:
        report.add("WARN", "privacy manifest", "No PrivacyInfo.xcprivacy was found in the project.", path=app.plist_path, fix="Add PrivacyInfo.xcprivacy to the app target, declaring tracking, collected data and the required-reason APIs the app uses.")
    else:
        report.add("OK", "privacy manifest", f"Found {', '.join(xcproj.rel(p, report.root) for p in manifests)}.")
        report.add("UNVERIFIED", "privacy manifest", "Whether each PrivacyInfo.xcprivacy is a member of the app target (Copy Bundle Resources) needs Xcode or the built .app.")
    for label, pattern, category in REQUIRED_REASON_APIS:
        hit = first_hit(sources, pattern)
        if not hit:
            continue
        if category in declared:
            report.add("OK", "required reason API", f"{label} is used and {category} is declared.", path=declared[category])
        else:
            report.add("FAIL", "required reason API", f"{label} is used here but no privacy manifest declares {category}.", "ITMS-91053", hit[0], hit[1], fix=f"Add an NSPrivacyAccessedAPITypes entry for {category} with the approved reason code that matches this use.")
    report.add("UNVERIFIED", "third-party SDK privacy", "Pods, Carthage frameworks and binary SDKs were not scanned; each must ship its own privacy manifest.")


def check_purpose_strings(report, app, sources):
    for keys, label, pattern in PURPOSE_APIS:
        hit = first_hit(sources, pattern)
        if not hit:
            continue
        names = keys.split("|")
        present = [k for k in names if app.key_present(k)]
        if not present:
            report.add("FAIL", "purpose string", f"This code asks for {label} access but Info.plist has no {names[0]}; iOS terminates the app at that call and review rejects it.", "ITMS-90683", hit[0], hit[1], fix=f"Add {names[0]} with one sentence saying why the app needs {label}.")
            continue
        value = app.info.get(present[0])
        if isinstance(value, str) and not value.strip():
            report.add("FAIL", "purpose string", f"{present[0]} is empty.", "ITMS-90683", app.plist_path, fix=f"Write one sentence explaining why the app needs {label}.")
        else:
            report.add("OK", "purpose string", f"{present[0]} is set for the {label} use.", path=app.plist_path)


def check_app_store_connect(report):
    for text in ("the bundle ID is registered and an app record exists", "the Paid Apps / Free Apps agreement is active", "the build number was not uploaded before", "processing finished and the build has not passed its 90-day TestFlight expiry"):
        report.add("UNVERIFIED", "App Store Connect", f"Only App Store Connect knows whether {text}.")


def pick_app(project, scheme_name):
    schemes = project.shared_schemes()
    apps = [t for t in project.targets() if t.is_app]
    ios = [t for t in apps if "iphoneos" in (t.settings("Release").get("SUPPORTED_PLATFORMS") or "") or str(t.settings("Release").raw("SDKROOT")[0]).startswith("iphoneos")]
    candidates = ios or apps
    if scheme_name:
        scheme = next((s for s in schemes if s.name == scheme_name), None)
        if scheme is None:
            return None, None, f"no shared scheme named {scheme_name}"
        launch = scheme.launch_target[0] if scheme.launch_target else None
        target = next((t for t in candidates if t.name == launch), None) or next((t for t in candidates if any(n == t.name for n, _ in scheme.build_targets)), None)
        return target, scheme, None if target else f"scheme {scheme_name} builds no app target"
    name = project.name.lower()

    def rank(target):
        launching = [s for s in schemes if s.launch_target and s.launch_target[0] == target.name]
        return (0 if launching else 1, 0 if target.name.lower() in (name, name + "-ios", name + " ios") else 1, 0 if any(s.name == target.name for s in launching) else 1, target.name)

    if not candidates:
        return None, None, "no app target"
    target = sorted(candidates, key=rank)[0]
    scheme = next((s for s in schemes if s.launch_target and s.launch_target[0] == target.name and s.name == target.name), None) or next((s for s in schemes if s.launch_target and s.launch_target[0] == target.name), None)
    return target, scheme, None


def embedded_extensions(project, app_target):
    by_name = {t.name: t for t in project.targets()}
    result = []
    pending = list(app_target.dependencies)
    seen = set()
    while pending:
        name = pending.pop()
        if name in seen or name not in by_name:
            continue
        seen.add(name)
        target = by_name[name]
        if target.is_extension:
            result.append(target)
            pending.extend(target.dependencies)
    return result


def run_source(args, report):
    root = report.root
    projects, workspaces = xcproj.find_containers(root)
    for workspace in workspaces:
        projects += xcproj.workspace_projects(workspace)
    projects = sorted({p for p in projects if os.path.isdir(p)})
    chosen = None
    for path in projects:
        try:
            project = xcproj.Project(path)
        except (OSError, ValueError, xcproj.PlistSyntaxError):
            continue
        target, scheme, problem = pick_app(project, args.scheme)
        if target:
            chosen = (project, target, scheme)
            break
    if not chosen:
        generator = next((name for name in ("project.yml", "project.json", "Project.swift") if os.path.isfile(os.path.join(root, name))), None)
        if generator:
            message = f"Nothing was checked: {generator} generates the Xcode project and no .xcodeproj exists yet. Run xcodegen generate (project.yml/project.json) or tuist generate (Project.swift) first, or check the built app with --ipa."
        else:
            message = "Nothing was checked: no iOS app target was found; pass the folder holding the .xcodeproj, or --scheme."
        report.add("UNVERIFIED", "app target", message)
        return None
    project, target, scheme = chosen
    configuration = args.configuration or (scheme.archive_configuration if scheme and scheme.archive_configuration else None) or ("Release" if "Release" in project.configuration_names else project.default_configuration or "Release")
    app = AppView(project, target, configuration)
    if app.plist_setting and not app.plist and not app.generated:
        report.add("FAIL", "Info.plist", f"INFOPLIST_FILE points at {app.plist_setting}, which is missing or unreadable.", path=app.plist_path)
    extensions = [AppView(project, ext, configuration) for ext in embedded_extensions(project, target)]
    sources = load_sources(source_files(project.dir))
    check_versions(report, app, extensions, args.last_build_number)
    check_launch_screen(report, app)
    check_export_compliance(report, app)
    check_ipad_orientations(report, app)
    check_icon(report, app)
    check_privacy(report, app, sources)
    check_purpose_strings(report, app, sources)
    check_app_store_connect(report)
    return {"project": xcproj.rel(project.path, root), "target": target.name, "scheme": scheme.name if scheme else None, "configuration": configuration, "extensions": [e.target.name for e in extensions]}


class BuiltTarget:
    def __init__(self, name):
        self.name = name


class BuiltApp:
    def __init__(self, info, path, name="app"):
        self.info = info
        self.plist_path = path
        self.generated = False
        self.target = BuiltTarget(name)

    def version(self, plist_key, setting):
        value = self.info.get(plist_key)
        return (str(value) if value is not None else None), value is not None

    def key_present(self, key):
        return key in self.info


def run_ipa(args, report):
    with tempfile.TemporaryDirectory() as temp:
        with zipfile.ZipFile(args.ipa) as archive:
            for member in archive.namelist():
                target = os.path.normpath(os.path.join(temp, member))
                if not target.startswith(os.path.abspath(temp) + os.sep):
                    report.add("FAIL", "ipa", f"Unsafe path in archive: {member}")
                    return None
            archive.extractall(temp)
        payload = os.path.join(temp, "Payload")
        apps = [d for d in sorted(os.listdir(payload)) if d.endswith(".app")] if os.path.isdir(payload) else []
        if not apps:
            report.add("FAIL", "ipa", "The IPA has no Payload/*.app.", "ITMS-90167")
            return None
        app_dir = os.path.join(payload, apps[0])
        info = read_plist_file(os.path.join(app_dir, "Info.plist"))
        if info is None:
            report.add("FAIL", "Info.plist", "The app has no readable Info.plist.")
            return None
        app = BuiltApp(info, None)
        extensions = []
        plugins = os.path.join(app_dir, "PlugIns")
        if os.path.isdir(plugins):
            for name in sorted(os.listdir(plugins)):
                ext_info = read_plist_file(os.path.join(plugins, name, "Info.plist"))
                if ext_info is not None:
                    extensions.append(BuiltApp(ext_info, None, name))
        check_versions(report, app, extensions, args.last_build_number)
        check_launch_screen(report, app)
        check_export_compliance(report, app)
        if os.path.isfile(os.path.join(app_dir, "PrivacyInfo.xcprivacy")):
            report.add("OK", "privacy manifest", "PrivacyInfo.xcprivacy is inside the .app.")
        else:
            report.add("FAIL", "privacy manifest", "PrivacyInfo.xcprivacy is not inside the built .app.", "ITMS-91053", fix="Add PrivacyInfo.xcprivacy to the app target's Copy Bundle Resources.")
        if os.path.isfile(os.path.join(app_dir, "Assets.car")):
            report.add("UNVERIFIED", "app icon", "The icon is compiled into Assets.car, which this script cannot read; check the source asset catalog instead.")
        if args.project and os.path.isdir(args.project):
            sources = load_sources(source_files(os.path.abspath(args.project)))
            check_purpose_strings(report, app, sources)
        check_app_store_connect(report)
        return {"ipa": args.ipa, "app": apps[0]}


def render(report, context, verdict):
    lines = []
    if context:
        lines.append("testflight-preflight: " + ", ".join(f"{k} {v}" for k, v in context.items() if v and k != "extensions"))
    for item in report.findings:
        if item["status"] == "OK":
            continue
        where = ""
        if item.get("file"):
            where = " " + item["file"] + (f":{item['line']}" if item.get("line") else "")
        code = f" [{item['code']}]" if item.get("code") else ""
        lines.append(f"{item['status']}{code} {item['check']}{where}: {item['message']}")
        if item.get("fix"):
            lines.append(f"  fix: {item['fix']}")
    fails = report.count("FAIL")
    lines.append(f"{verdict}: {fails} FAIL, {report.count('WARN')} WARN, {report.count('UNVERIFIED')} UNVERIFIED, {report.count('OK')} OK")
    if platform.system() != "Darwin":
        lines.append(MAC_LINE)
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description="Find App Store Connect upload and review problems before uploading.")
    parser.add_argument("project", nargs="?", default=".")
    parser.add_argument("--scheme")
    parser.add_argument("--configuration")
    parser.add_argument("--ipa")
    parser.add_argument("--last-build-number")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    root = os.path.abspath(args.project)
    if not args.ipa and not os.path.isdir(root):
        print(f"not a folder: {args.project}", file=sys.stderr)
        return 2
    report = Report(root)
    try:
        context = run_ipa(args, report) if args.ipa else run_source(args, report)
    except (OSError, zipfile.BadZipFile) as error:
        print(f"could not read input: {error}", file=sys.stderr)
        return 2
    fails = report.count("FAIL")
    verdict = "FAIL" if fails else "PASS" if context else "UNVERIFIED"
    if args.json:
        print(json.dumps({"verdict": verdict, "context": context, "findings": report.findings}, indent=2))
    else:
        print(render(report, context, verdict))
    return 1 if fails else 0 if context else 2


if __name__ == "__main__":
    sys.exit(main())
