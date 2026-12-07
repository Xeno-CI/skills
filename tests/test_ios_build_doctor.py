import importlib.util
import json
import os
import plistlib
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skills" / "ios-build-doctor" / "scripts"
sys.path.insert(0, str(SCRIPTS))


def load_script(name):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


project_map = load_script("project_map")
diagnose_log = load_script("diagnose_log")

SCHEME = '<Scheme><BuildAction><BuildActionEntries><BuildActionEntry><BuildableReference BlueprintName="Demo" ReferencedContainer="container:Demo.xcodeproj"/></BuildActionEntry></BuildActionEntries></BuildAction><LaunchAction buildConfiguration="Debug"><BuildableProductRunnable><BuildableReference BlueprintName="Demo" ReferencedContainer="container:Demo.xcodeproj"/></BuildableProductRunnable></LaunchAction><ArchiveAction buildConfiguration="Release"/></Scheme>'


def make_project(root, shared=True, info_plist="Demo/Info.plist", object_version="77"):
    settings = {"PRODUCT_BUNDLE_IDENTIFIER": "com.example.demo", "SDKROOT": "iphoneos", "IPHONEOS_DEPLOYMENT_TARGET": "17.0", "INFOPLIST_FILE": info_plist}
    objects = {
        "proj": {"isa": "PBXProject", "targets": ["app"], "buildConfigurationList": "pcl"},
        "pcl": {"isa": "XCConfigurationList", "buildConfigurations": ["pcfg"], "defaultConfigurationName": "Release"},
        "pcfg": {"isa": "XCBuildConfiguration", "name": "Release", "buildSettings": {}},
        "app": {"isa": "PBXNativeTarget", "name": "Demo", "productType": "com.apple.product-type.application", "productName": "Demo", "buildConfigurationList": "acl"},
        "acl": {"isa": "XCConfigurationList", "buildConfigurations": ["acfg"]},
        "acfg": {"isa": "XCBuildConfiguration", "name": "Release", "buildSettings": settings},
    }
    project = root / "Demo.xcodeproj"
    project.mkdir(parents=True)
    (project / "project.pbxproj").write_bytes(plistlib.dumps({"objectVersion": object_version, "objects": objects, "rootObject": "proj"}))
    folder = project / ("xcshareddata" if shared else "xcuserdata/dev.xcuserdatad") / "xcschemes"
    folder.mkdir(parents=True)
    (folder / "Demo.xcscheme").write_text(SCHEME, encoding="utf-8")
    (root / "Demo").mkdir(exist_ok=True)
    (root / "Demo" / "Info.plist").write_bytes(plistlib.dumps({}))


def ids(result, status=None):
    return [f["id"] for f in result["findings"] if status is None or f["status"] == status]


class ProjectMapTests(unittest.TestCase):
    def test_healthy_project_picks_shared_scheme_and_archive_configuration(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            make_project(root)
            result = project_map.mapping(str(root))
            self.assertEqual(result["status"], "OK")
            self.assertEqual(result["app"]["schemes"], ["Demo"])
            self.assertEqual(result["app"]["configuration"], "Release")
            self.assertEqual(result["xcode_needed"]["version"], "16.0")
            self.assertIn("-scheme 'Demo'", result["build_command"])
            json.dumps(result)

    def test_user_only_scheme_fails(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            make_project(root, shared=False)
            result = project_map.mapping(str(root))
            self.assertIn("scheme-not-shared", ids(result, "FAIL"))

    def test_missing_info_plist_fails_with_setting_source(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            make_project(root, info_plist="Demo/Missing-Info.plist")
            result = project_map.mapping(str(root))
            failing = [f for f in result["findings"] if f["id"] == "info-plist-missing"]
            self.assertEqual([f["status"] for f in failing], ["FAIL"])
            self.assertIn("target Demo (Release)", failing[0]["evidence"])

    def test_xcode_pin_older_than_project_format_fails(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            make_project(root)
            (root / ".xcode-version").write_text("15.4\n", encoding="utf-8")
            result = project_map.mapping(str(root))
            self.assertIn("xcode-pin-too-old", ids(result, "FAIL"))

    def test_unknown_object_version_is_a_lower_bound(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            make_project(root, object_version="75")
            result = project_map.mapping(str(root))
            record = result["projects"][0]
            self.assertEqual((record["minimum_xcode"], record["minimum_xcode_exact"]), ("16.0", False))

    def test_podfile_without_pods_needs_install_and_workspace(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            make_project(root)
            (root / "Podfile").write_text("target 'Demo' do\nend\n", encoding="utf-8")
            result = project_map.mapping(str(root))
            self.assertIn("pod install", [s["step"] for s in result["generator_steps"]])
            self.assertIn("podfile-lock-missing", ids(result, "WARN"))
            self.assertIn("-workspace 'Demo.xcworkspace'", result["build_command"])

    def test_asset_catalogs_are_not_mistaken_for_manifests(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            make_project(root)
            os.makedirs(root / "Demo" / "Assets.xcassets" / "AppIcon.appiconset")
            result = project_map.mapping(str(root))
            self.assertEqual(result["generator_steps"], [])

    def test_xcodegen_manifest_without_project_needs_generate(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "project.yml").write_text("name: Demo\n", encoding="utf-8")
            result = project_map.mapping(str(root))
            self.assertIn("xcodegen generate", [s["step"] for s in result["generator_steps"]])
            self.assertIn("no-ios-app", ids(result, "UNVERIFIED"))


class DiagnoseLogTests(unittest.TestCase):
    def test_classifies_compile_and_known_errors_with_line_evidence(self):
        text = "Build started\nSources/App.swift:12:4: error: cannot find type 'Thing' in scope\nSources/Feed.swift:3:8: error: no such module 'MissingKit'\n"
        result = diagnose_log.diagnose(text)
        self.assertEqual(result["status"], "FAIL")
        self.assertEqual(result["findings"][0]["id"], "compile-error")
        self.assertEqual(result["findings"][0]["evidence"]["line"], 2)
        self.assertIn("no-such-module", [item["id"] for item in result["findings"]])

    def test_missing_scheme_lists_shared_schemes(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            make_project(root)
            text = 'xcodebuild: error: The project "Demo.xcodeproj" does not contain a scheme named "Demo-iOS".\n'
            result = diagnose_log.diagnose(text, str(root))
            finding = next(f for f in result["findings"] if f["id"] == "scheme-missing")
            self.assertEqual(finding["available_shared_schemes"], ["Demo"])

    def test_unrecognized_errors_are_unverified(self):
        result = diagnose_log.diagnose("build output\nerror: novel compiler failure\n")
        self.assertEqual(result["status"], "UNVERIFIED")
        self.assertEqual(result["findings"][0]["evidence"], "not recognised; read lines 2..2")


if __name__ == "__main__":
    unittest.main()
