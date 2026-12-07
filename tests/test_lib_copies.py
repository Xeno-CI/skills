import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "lib"))

import xcproj


class SharedParserCopiesTest(unittest.TestCase):
    def test_every_skill_carries_the_same_parser(self):
        with open(os.path.join(ROOT, "lib", "xcproj.py"), "rb") as handle:
            source = handle.read()
        skills = os.path.join(ROOT, "skills")
        checked = 0
        for name in sorted(os.listdir(skills)):
            copy = os.path.join(skills, name, "scripts", "xcproj.py")
            if os.path.isfile(copy):
                with open(copy, "rb") as handle:
                    self.assertEqual(handle.read(), source, f"{name} has a stale xcproj.py; run python3 tools/sync_lib.py")
                checked += 1
        self.assertGreater(checked, 0)


class OpenStepParserTest(unittest.TestCase):
    def test_parses_quoted_values_comments_and_nesting(self):
        text = '// !$*UTF8*$!\n{ a = "x \\"y\\""; /* c */ b = (1, two, ); c = { d = "$(SRCROOT)/e"; }; }'
        data = xcproj.parse_openstep(text)
        self.assertEqual(data["a"], 'x "y"')
        self.assertEqual(data["b"], ["1", "two"])
        self.assertEqual(data["c"]["d"], "$(SRCROOT)/e")

    def test_conditional_setting_prefers_matching_sdk(self):
        settings = {"CODE_SIGN_IDENTITY": "Apple Development", "CODE_SIGN_IDENTITY[sdk=iphoneos*]": "iPhone Distribution"}
        self.assertEqual(xcproj.lookup_setting(settings, "CODE_SIGN_IDENTITY", "iphoneos"), "iPhone Distribution")
        self.assertEqual(xcproj.lookup_setting(settings, "CODE_SIGN_IDENTITY", "iphonesimulator"), "Apple Development")


if __name__ == "__main__":
    unittest.main()
