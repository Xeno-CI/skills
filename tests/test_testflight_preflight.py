import json
import os
import plistlib
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "skills", "testflight-preflight", "scripts", "preflight.py")


def write(path, content):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    mode = "wb" if isinstance(content, bytes) else "w"
    with open(path, mode) as handle:
        handle.write(content)


def png(width, height, color_type, alpha=255):
    channels = 4 if color_type == 6 else 3
    pixel = bytes([10, 20, 30] + ([alpha] if channels == 4 else []))
    raw = b"".join(b"\x00" + pixel * width for _ in range(height))

    def chunk(kind, body):
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF)

    header = struct.pack(">IIBBBBB", width, height, 8, color_type, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")


def make_app(root, info_extra=None, source="", icon=None, privacy_types=None, app_settings=None):
    info = {"CFBundleShortVersionString": "$(MARKETING_VERSION)", "CFBundleVersion": "$(CURRENT_PROJECT_VERSION)", "UILaunchScreen": {}, "ITSAppUsesNonExemptEncryption": False}
    info.update(info_extra or {})
    write(os.path.join(root, "Demo", "Info.plist"), plistlib.dumps(info).decode())
    write(os.path.join(root, "Demo", "App.swift"), source)
    write(os.path.join(root, "Demo", "Assets.xcassets", "AppIcon.appiconset", "Contents.json"), json.dumps({"images": [{"filename": "icon.png", "idiom": "universal", "platform": "ios", "size": "1024x1024"}]}))
    write(os.path.join(root, "Demo", "Assets.xcassets", "AppIcon.appiconset", "icon.png"), icon if icon is not None else png(1024, 1024, 2))
    if privacy_types is not None:
        manifest = {"NSPrivacyTracking": False, "NSPrivacyAccessedAPITypes": [{"NSPrivacyAccessedAPIType": t, "NSPrivacyAccessedAPITypeReasons": ["CA92.1"]} for t in privacy_types]}
        write(os.path.join(root, "Demo", "PrivacyInfo.xcprivacy"), plistlib.dumps(manifest).decode())
    settings = {"PRODUCT_BUNDLE_IDENTIFIER": "com.example.demo", "INFOPLIST_FILE": "Demo/Info.plist", "MARKETING_VERSION": "1.2", "CURRENT_PROJECT_VERSION": "7", "SDKROOT": "iphoneos", "ASSETCATALOG_COMPILER_APPICON_NAME": "AppIcon", "TARGETED_DEVICE_FAMILY": "1"}
    settings.update(app_settings or {})
    objects = {
        "proj": {"isa": "PBXProject", "targets": ["app"], "buildConfigurationList": "pcl", "mainGroup": "main"},
        "main": {"isa": "PBXGroup", "children": [], "sourceTree": "<group>"},
        "pcl": {"isa": "XCConfigurationList", "buildConfigurations": ["pcfg"], "defaultConfigurationName": "Release"},
        "pcfg": {"isa": "XCBuildConfiguration", "name": "Release", "buildSettings": {}},
        "app": {"isa": "PBXNativeTarget", "name": "Demo", "productType": "com.apple.product-type.application", "productName": "Demo", "buildConfigurationList": "acl", "dependencies": []},
        "acl": {"isa": "XCConfigurationList", "buildConfigurations": ["acfg"]},
        "acfg": {"isa": "XCBuildConfiguration", "name": "Release", "buildSettings": settings},
    }
    write(os.path.join(root, "Demo.xcodeproj", "project.pbxproj"), plistlib.dumps({"objectVersion": "56", "objects": objects, "rootObject": "proj"}).decode())


def run(root, *extra):
    result = subprocess.run([sys.executable, SCRIPT, root, "--json", *extra], capture_output=True, text=True, timeout=120)
    return result.returncode, json.loads(result.stdout)


def statuses(report, check):
    return [f["status"] for f in report["findings"] if f["check"] == check]


class PreflightTest(unittest.TestCase):
    def test_xcodegen_folder_without_project_is_unverified_not_pass(self):
        with tempfile.TemporaryDirectory() as root:
            write(os.path.join(root, "project.yml"), "name: Demo\n")
            write(os.path.join(root, "App", "App.swift"), "@AppStorage(\"k\") var k = \"\"\n")
            code, report = run(root)
            self.assertEqual(code, 2)
            self.assertEqual(report["verdict"], "UNVERIFIED")
            self.assertIn("xcodegen generate", report["findings"][0]["message"])

    def test_clean_app_passes(self):
        with tempfile.TemporaryDirectory() as root:
            make_app(root, source="let defaults = UserDefaults.standard\n", privacy_types=["NSPrivacyAccessedAPICategoryUserDefaults"])
            code, report = run(root)
            self.assertEqual(code, 0)
            self.assertEqual(report["verdict"], "PASS")
            self.assertEqual(report["context"]["target"], "Demo")

    def test_missing_camera_purpose_string_fails_at_the_call(self):
        with tempfile.TemporaryDirectory() as root:
            make_app(root, source="import UIKit\n\nfunc open(picker: UIImagePickerController) {\n    picker.sourceType = .camera\n}\n", privacy_types=[])
            code, report = run(root)
            self.assertEqual(code, 1)
            failing = [f for f in report["findings"] if f["check"] == "purpose string" and f["status"] == "FAIL"]
            self.assertEqual(len(failing), 1)
            self.assertEqual(failing[0]["line"], 4)
            self.assertEqual(failing[0]["code"], "ITMS-90683")

    def test_commented_out_api_is_not_reported(self):
        with tempfile.TemporaryDirectory() as root:
            make_app(root, source="// picker.sourceType = .camera\n", privacy_types=[])
            _, report = run(root)
            self.assertNotIn("FAIL", statuses(report, "purpose string"))

    def test_required_reason_api_without_declaration_fails(self):
        with tempfile.TemporaryDirectory() as root:
            make_app(root, source="let uptime = ProcessInfo.processInfo.systemUptime\n", privacy_types=["NSPrivacyAccessedAPICategoryUserDefaults"])
            _, report = run(root)
            failing = [f for f in report["findings"] if f["check"] == "required reason API" and f["status"] == "FAIL"]
            self.assertEqual([f["code"] for f in failing], ["ITMS-91053"])

    def test_transparent_icon_fails_and_opaque_alpha_only_warns(self):
        with tempfile.TemporaryDirectory() as root:
            make_app(root, icon=png(1024, 1024, 6, alpha=0), privacy_types=[])
            _, report = run(root)
            self.assertIn("FAIL", statuses(report, "app icon"))
        with tempfile.TemporaryDirectory() as root:
            make_app(root, icon=png(1024, 1024, 6, alpha=255), privacy_types=[])
            _, report = run(root)
            self.assertEqual(statuses(report, "app icon"), ["WARN"])

    def test_build_number_must_exceed_last_upload(self):
        with tempfile.TemporaryDirectory() as root:
            make_app(root, privacy_types=[])
            _, report = run(root, "--last-build-number", "7")
            self.assertTrue(any(f["code"] == "ITMS-90189" for f in report["findings"] if f.get("code")))

    def test_unresolved_version_is_unverified_not_fail(self):
        with tempfile.TemporaryDirectory() as root:
            make_app(root, privacy_types=[], app_settings={"CURRENT_PROJECT_VERSION": "$(CI_BUILD_NUMBER)"})
            _, report = run(root)
            self.assertEqual(statuses(report, "build number"), ["UNVERIFIED"])

    def test_missing_launch_screen_fails(self):
        with tempfile.TemporaryDirectory() as root:
            make_app(root, privacy_types=[])
            info_path = os.path.join(root, "Demo", "Info.plist")
            with open(info_path, "rb") as handle:
                info = plistlib.load(handle)
            del info["UILaunchScreen"]
            write(info_path, plistlib.dumps(info).decode())
            _, report = run(root)
            self.assertEqual(statuses(report, "launch screen"), ["FAIL"])


if __name__ == "__main__":
    unittest.main()
