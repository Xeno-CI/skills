import datetime
import importlib.util
import os
import plistlib
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "skills", "ios-signing-check", "scripts", "check_signing.py")
SPEC = importlib.util.spec_from_file_location("check_signing", SCRIPT)
check_signing = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(check_signing)


def write(path, content):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(content)


def project_fixture(root, extension_bundle="com.example.other", team="TEAM123"):
    project = os.path.join(root, "Demo.xcodeproj")
    objects = {
        "proj": {"isa": "PBXProject", "targets": ["app", "ext"], "buildConfigurationList": "pcl"},
        "pcl": {"isa": "XCConfigurationList", "buildConfigurations": ["pcfg"], "defaultConfigurationName": "Release"},
        "pcfg": {"isa": "XCBuildConfiguration", "name": "Release", "buildSettings": {}},
        "app": {"isa": "PBXNativeTarget", "name": "Demo", "productType": "com.apple.product-type.application", "productName": "Demo", "buildConfigurationList": "acfgs", "dependencies": ["depref"]},
        "ext": {"isa": "PBXNativeTarget", "name": "Share", "productType": "com.apple.product-type.app-extension", "productName": "Share", "buildConfigurationList": "ecfgs"},
        "acfgs": {"isa": "XCConfigurationList", "buildConfigurations": ["acfg"]},
        "ecfgs": {"isa": "XCConfigurationList", "buildConfigurations": ["ecfg"]},
        "acfg": {"isa": "XCBuildConfiguration", "name": "Release", "buildSettings": {"PRODUCT_BUNDLE_IDENTIFIER": "com.example.demo", "CODE_SIGN_STYLE": "Automatic", **({"DEVELOPMENT_TEAM": team} if team else {})}},
        "ecfg": {"isa": "XCBuildConfiguration", "name": "Release", "buildSettings": {"PRODUCT_BUNDLE_IDENTIFIER": extension_bundle, "CODE_SIGN_STYLE": "Automatic", **({"DEVELOPMENT_TEAM": team} if team else {})}},
        "depref": {"isa": "PBXTargetDependency", "target": "ext"},
    }
    os.makedirs(project, exist_ok=True)
    with open(os.path.join(project, "project.pbxproj"), "wb") as handle:
        plistlib.dump({"objectVersion": 56, "objects": objects, "rootObject": "proj"}, handle, fmt=plistlib.FMT_XML)
    write(os.path.join(project, "xcshareddata", "xcschemes", "Demo.xcscheme"), '''<Scheme><BuildAction><BuildActionEntries><BuildActionEntry><BuildableReference BlueprintName="Demo" ReferencedContainer="container:Demo.xcodeproj"/></BuildActionEntry></BuildActionEntries></BuildAction><ArchiveAction buildConfiguration="Release"/></Scheme>''')
    return project


def provision(path, expiry, entitlements=None):
    data = {
        "ExpirationDate": expiry,
        "TeamIdentifier": ["TEAM123"],
        "ApplicationIdentifierPrefix": ["TEAM123."],
        "Entitlements": {"application-identifier": "TEAM123.com.example.demo", "get-task-allow": False, **(entitlements or {})},
    }
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as handle:
        handle.write(b"junk" + plistlib.dumps(data, fmt=plistlib.FMT_XML) + b"junk")


class SigningCheckTest(unittest.TestCase):
    def arguments(self, root, profiles=None):
        return type("Args", (), {"directory": root, "scheme": None, "configuration": None, "profile": profiles or [], "profiles_dir": None, "p12": None, "p12_password_env": None})()

    def test_expired_profile_is_fail(self):
        with tempfile.TemporaryDirectory() as root:
            project_fixture(root)
            profile = os.path.join(root, "profile.mobileprovision")
            provision(profile, datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=1))
            result = check_signing.check(self.arguments(root, [profile]))
            self.assertIn("FAIL", {finding["status"] for finding in result["findings"]})
            self.assertTrue(any("has expired" in finding["message"] for finding in result["findings"]))

    def test_missing_profile_entitlement_is_fail(self):
        with tempfile.TemporaryDirectory() as root:
            project_fixture(root)
            project = os.path.join(root, "Demo.xcodeproj")
            write(os.path.join(root, "Demo.entitlements"), plistlib.dumps({"aps-environment": "production"}).decode("utf-8"))
            pbx = os.path.join(project, "project.pbxproj")
            with open(pbx, "rb") as handle:
                data = plistlib.load(handle)
            data["objects"]["acfg"]["buildSettings"]["CODE_SIGN_ENTITLEMENTS"] = "Demo.entitlements"
            with open(pbx, "wb") as handle:
                plistlib.dump(data, handle, fmt=plistlib.FMT_XML)
            profile = os.path.join(root, "profile.mobileprovision")
            provision(profile, datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(days=100))
            result = check_signing.check(self.arguments(root, [profile]))
            self.assertTrue(any(finding["status"] == "FAIL" and "does not grant entitlement aps-environment" in finding["message"] for finding in result["findings"]))

    def test_wrong_extension_prefix_is_fail(self):
        with tempfile.TemporaryDirectory() as root:
            project_fixture(root, "com.example.unrelated.extension")
            result = check_signing.check(self.arguments(root))
            self.assertTrue(any(finding["status"] == "FAIL" and "Extension bundle identifier" in finding["message"] for finding in result["findings"]))

    def test_missing_team_is_fail(self):
        with tempfile.TemporaryDirectory() as root:
            project_fixture(root, team="")
            result = check_signing.check(self.arguments(root))
            self.assertTrue(any(finding["status"] == "FAIL" and "no DEVELOPMENT_TEAM" in finding["message"] for finding in result["findings"]))


if __name__ == "__main__":
    unittest.main()
