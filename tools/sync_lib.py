import os
import shutil
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SOURCE = os.path.join(ROOT, "lib", "xcproj.py")


def skill_copies():
    skills = os.path.join(ROOT, "skills")
    for name in sorted(os.listdir(skills)):
        scripts = os.path.join(skills, name, "scripts")
        if os.path.isdir(scripts):
            yield os.path.join(scripts, "xcproj.py")


def main() -> int:
    for target in skill_copies():
        shutil.copyfile(SOURCE, target)
        print(f"synced {os.path.relpath(target, ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
