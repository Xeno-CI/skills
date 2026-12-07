import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "skills" / "ios-without-mac" / "scripts" / "detect_stack.py"
SPEC = importlib.util.spec_from_file_location("detect_stack", SCRIPT)
detect_stack = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(detect_stack)


class StackDetectionTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def put(self, name, content=""):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return path

    def test_detects_all_manifest_shapes(self):
        fixtures = [
            ("pubspec.yaml", "name: fixture\nflutter:\n  uses-material-design: true\n", "flutter"),
            ("package.json", '{"dependencies":{"react-native":"1"}}', "react-native"),
            ("package.json", '{"dependencies":{"expo":"1","react-native":"1"}}', "expo"),
            ("capacitor.config.json", '{"appId":"com.example.app"}', "capacitor"),
            ("Fixture.csproj", '<Project><PropertyGroup><TargetFramework>net10.0-ios</TargetFramework></PropertyGroup></Project>', "maui"),
            ("iosApp/iosApp.xcodeproj/project.pbxproj", "", "kotlin-multiplatform"),
            ("Fixture.xcodeproj/project.pbxproj", "", "native-ios"),
        ]
        for filename, content, expected in fixtures:
            with self.subTest(expected=expected):
                for child in self.root.iterdir():
                    if child.is_dir():
                        import shutil
                        shutil.rmtree(child)
                    else:
                        child.unlink()
                self.put(filename, content)
                self.assertEqual(detect_stack.detect(self.root)[0], expected)

    def test_steps_cover_requested_table_and_fields(self):
        steps = detect_stack.step_table("flutter")
        self.assertEqual([step["step"] for step in steps], ["create project", "write code", "run on iOS simulator", "run on physical iPhone", "compile iOS binary", "sign", "upload to TestFlight/App Store", "update JS/web bundle over the air"])
        self.assertTrue(all({"needs_macos", "on_this_os", "on_mac", "without_owning_mac"} <= set(step) for step in steps))

    def test_expo_missing_identifier_is_fail(self):
        self.put("package.json", '{"dependencies":{"expo":"1"}}')
        self.put("app.json", '{"expo":{"name":"fixture"}}')
        result = detect_stack.report(self.root)
        self.assertEqual(result["stack"], "expo")
        finding = next(item for item in result["findings"] if item["check"] == "expo_bundle_identifier")
        self.assertEqual((finding["status"], finding["file"]), ("FAIL", "app.json"))

    def test_flutter_runner_above_podfile_platform_warns(self):
        self.put("pubspec.yaml", "name: fixture\nflutter:\n")
        self.put("ios/Podfile", "platform :ios, '13.0'\n")
        self.put("ios/Runner.xcodeproj/project.pbxproj", "IPHONEOS_DEPLOYMENT_TARGET = 14.0;\n")
        finding = next(item for item in detect_stack.report(self.root)["findings"] if item["check"] == "flutter_deployment_target")
        self.assertEqual((finding["status"], finding["line"], finding["related_line"]), ("WARN", "1", "1"))

    def test_expo_modules_with_checked_in_ios_folder_is_react_native(self):
        self.put("package.json", '{"dependencies":{"expo":"1","react-native":"1"}}')
        self.put("app.json", '{"expo":{"scheme":"x"}}')
        self.put("ios/App.xcodeproj/project.pbxproj", "")
        result = detect_stack.report(self.root)
        self.assertEqual(result["stack"], "react-native")
        self.assertFalse([f for f in result["findings"] if f["status"] == "FAIL"])

    def test_dynamic_configs_are_unverified(self):
        self.put("package.json", '{"dependencies":{"expo":"1"}}')
        self.put("app.config.ts", "export default {}\n")
        finding = next(item for item in detect_stack.report(self.root)["findings"] if item["check"] == "expo_bundle_identifier")
        self.assertEqual(finding["status"], "UNVERIFIED")

    def capacitor_project(self, bundle_id):
        import plistlib
        objects = {
            "proj": {"isa": "PBXProject", "targets": ["app"], "buildConfigurationList": "pcl"},
            "pcl": {"isa": "XCConfigurationList", "buildConfigurations": ["pcfg"]},
            "pcfg": {"isa": "XCBuildConfiguration", "name": "Release", "buildSettings": {}},
            "app": {"isa": "PBXNativeTarget", "name": "App", "productType": "com.apple.product-type.application", "buildConfigurationList": "acl"},
            "acl": {"isa": "XCConfigurationList", "buildConfigurations": ["acfg"]},
            "acfg": {"isa": "XCBuildConfiguration", "name": "Release", "buildSettings": {"PRODUCT_BUNDLE_IDENTIFIER": bundle_id}},
        }
        self.put("ios/App/App.xcodeproj/project.pbxproj", plistlib.dumps({"objectVersion": "56", "objects": objects, "rootObject": "proj"}).decode())
        self.put("ios/App/App/Info.plist", "<plist><dict><key>CFBundleIdentifier</key><string>$(PRODUCT_BUNDLE_IDENTIFIER)</string></dict></plist>")

    def test_capacitor_identifier_mismatch_is_fail(self):
        self.put("capacitor.config.ts", "const config = { appId: 'com.example.one', webDir: 'www' };\n")
        self.capacitor_project("com.example.two")
        finding = next(item for item in detect_stack.report(self.root)["findings"] if item["check"] == "capacitor_bundle_identifier")
        self.assertEqual(finding["status"], "FAIL")

    def test_capacitor_identifier_match_is_ok(self):
        self.put("capacitor.config.json", '{"appId":"com.example.one"}')
        self.capacitor_project("com.example.one")
        finding = next(item for item in detect_stack.report(self.root)["findings"] if item["check"] == "capacitor_bundle_identifier")
        self.assertEqual(finding["status"], "OK")

    def test_generated_dependency_directory_is_warning_without_ignore(self):
        self.put("capacitor.config.json", '{"appId":"com.example.app"}')
        (self.root / "node_modules").mkdir()
        finding = next(item for item in detect_stack.report(self.root)["findings"] if item["check"] == "generated_dependencies")
        self.assertEqual((finding["status"], finding["file"]), ("WARN", "node_modules"))

    def test_json_report_is_serializable(self):
        self.put("pubspec.yaml", "name: fixture\nflutter:\n")
        result = detect_stack.report(self.root)
        encoded = json.dumps(result)
        self.assertEqual(json.loads(encoded)["stack"], "flutter")


if __name__ == "__main__":
    unittest.main()
