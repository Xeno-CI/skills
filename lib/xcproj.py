from __future__ import annotations

import os
import plistlib
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from typing import Any, Dict, Iterator, List, Optional, Tuple

SKIP_DIRS = {
    ".git", "Pods", ".build", "DerivedData", "node_modules", "Carthage", ".swiftpm",
    "build", ".gradle", "vendor", ".dart_tool", ".symlinks", "SourcePackages",
}

OBJECT_VERSION_MIN_XCODE = {
    100: "26.3", 77: "16.0", 71: "16.2", 70: "16.0", 63: "15.3", 60: "15.0", 56: "14.0",
    55: "13.0", 54: "12.0", 53: "11.4", 52: "11.0", 51: "10.0", 50: "9.3", 48: "8.0",
    47: "6.3", 46: "3.2", 45: "3.1",
}

APP_PRODUCT_TYPES = {
    "com.apple.product-type.application",
    "com.apple.product-type.application.watchapp2-container",
    "com.apple.product-type.application.messages",
}

EXTENSION_PRODUCT_PREFIXES = (
    "com.apple.product-type.app-extension",
    "com.apple.product-type.extensionkit-extension",
    "com.apple.product-type.watchkit",
    "com.apple.product-type.application.watchapp",
)

TEST_PRODUCT_TYPES = {
    "com.apple.product-type.bundle.unit-test",
    "com.apple.product-type.bundle.ui-testing",
}


class PlistSyntaxError(ValueError):
    pass


_UNQUOTED = re.compile(r"[A-Za-z0-9_$+/:.\-]+")


class _OpenStepParser:
    def __init__(self, text: str) -> None:
        self.text = text
        self.pos = 0

    def _skip(self) -> None:
        text = self.text
        while self.pos < len(text):
            ch = text[self.pos]
            if ch in " \t\r\n":
                self.pos += 1
            elif text.startswith("/*", self.pos):
                end = text.find("*/", self.pos + 2)
                if end < 0:
                    raise PlistSyntaxError("unterminated comment")
                self.pos = end + 2
            elif text.startswith("//", self.pos):
                end = text.find("\n", self.pos)
                self.pos = len(text) if end < 0 else end + 1
            else:
                break

    def _error(self, message: str) -> PlistSyntaxError:
        line = self.text.count("\n", 0, self.pos) + 1
        return PlistSyntaxError(f"{message} at line {line}")

    def parse(self) -> Any:
        self._skip()
        value = self._value()
        self._skip()
        return value

    def _value(self) -> Any:
        self._skip()
        if self.pos >= len(self.text):
            raise self._error("unexpected end of file")
        ch = self.text[self.pos]
        if ch == "{":
            return self._dict()
        if ch == "(":
            return self._array()
        if ch == '"':
            return self._quoted()
        if ch == "<":
            end = self.text.find(">", self.pos)
            if end < 0:
                raise self._error("unterminated data")
            raw = re.sub(r"\s", "", self.text[self.pos + 1:end])
            self.pos = end + 1
            return bytes.fromhex(raw)
        match = _UNQUOTED.match(self.text, self.pos)
        if not match:
            raise self._error(f"unexpected character {ch!r}")
        self.pos = match.end()
        return match.group(0)

    def _dict(self) -> Dict[str, Any]:
        self.pos += 1
        result: Dict[str, Any] = {}
        while True:
            self._skip()
            if self.text.startswith("}", self.pos):
                self.pos += 1
                return result
            key = self._value()
            self._skip()
            if not self.text.startswith("=", self.pos):
                raise self._error("expected '='")
            self.pos += 1
            result[str(key)] = self._value()
            self._skip()
            if self.text.startswith(";", self.pos):
                self.pos += 1
            elif not self.text.startswith("}", self.pos):
                raise self._error("expected ';'")

    def _array(self) -> List[Any]:
        self.pos += 1
        result: List[Any] = []
        while True:
            self._skip()
            if self.text.startswith(")", self.pos):
                self.pos += 1
                return result
            result.append(self._value())
            self._skip()
            if self.text.startswith(",", self.pos):
                self.pos += 1
            elif not self.text.startswith(")", self.pos):
                raise self._error("expected ','")

    _ESCAPES = {"n": "\n", "t": "\t", "r": "\r", '"': '"', "\\": "\\", "'": "'", "0": "\0", "a": "\a", "b": "\b", "f": "\f", "v": "\v"}

    def _quoted(self) -> str:
        self.pos += 1
        out: List[str] = []
        text = self.text
        while True:
            if self.pos >= len(text):
                raise self._error("unterminated string")
            ch = text[self.pos]
            if ch == '"':
                self.pos += 1
                return "".join(out)
            if ch == "\\":
                nxt = text[self.pos + 1:self.pos + 2]
                if nxt in ("U", "u"):
                    out.append(chr(int(text[self.pos + 2:self.pos + 6], 16)))
                    self.pos += 6
                    continue
                out.append(self._ESCAPES.get(nxt, nxt))
                self.pos += 2
                continue
            out.append(ch)
            self.pos += 1


def parse_openstep(text: str) -> Any:
    return _OpenStepParser(text).parse()


def read_plist(path: str) -> Any:
    with open(path, "rb") as handle:
        data = handle.read()
    stripped = data.lstrip()
    if stripped.startswith(b"<?xml") or stripped.startswith(b"<!DOCTYPE") or stripped.startswith(b"<plist") or data.startswith(b"bplist"):
        return plistlib.loads(data)
    return parse_openstep(data.decode("utf-8", errors="replace"))


def walk_files(root: str, names: Optional[set[str]] = None, suffixes: Tuple[str, ...] = (), max_depth: int = 8) -> Iterator[str]:
    root = os.path.abspath(root)
    base_depth = root.rstrip(os.sep).count(os.sep)
    for dirpath, dirnames, filenames in os.walk(root):
        depth = dirpath.count(os.sep) - base_depth
        keep = []
        for d in sorted(dirnames):
            if d in SKIP_DIRS or d.endswith((".xcodeproj", ".xcworkspace", ".xcassets", ".framework", ".xcframework", ".bundle", ".app")):
                if suffixes and d.endswith(suffixes):
                    yield os.path.join(dirpath, d)
                continue
            keep.append(d)
        dirnames[:] = keep if depth < max_depth else []
        for f in sorted(filenames):
            if (names and f in names) or (suffixes and f.endswith(suffixes)):
                yield os.path.join(dirpath, f)


def find_containers(root: str) -> Tuple[List[str], List[str]]:
    projects: List[str] = []
    workspaces: List[str] = []
    for path in walk_files(root, suffixes=(".xcodeproj", ".xcworkspace")):
        if path.endswith(".xcodeproj"):
            projects.append(path)
        elif path.endswith(".xcworkspace"):
            workspaces.append(path)
    return projects, workspaces


def _sdk_condition_matches(condition: str, sdk: str) -> bool:
    for part in condition.split(","):
        key, _, pattern = part.partition("=")
        if key.strip() != "sdk":
            continue
        pattern = pattern.strip()
        if pattern.endswith("*"):
            if not sdk.startswith(pattern[:-1]):
                return False
        elif pattern != sdk:
            return False
    return True


def lookup_setting(settings: Dict[str, Any], key: str, sdk: str = "iphoneos") -> Any:
    best = None
    for name, value in settings.items():
        if name == key and best is None:
            best = value
        elif name.startswith(key + "[") and name.endswith("]"):
            if _sdk_condition_matches(name[len(key) + 1:-1], sdk):
                return value
    return best


def parse_xcconfig(path: str, seen: Optional[set[str]] = None) -> Dict[str, str]:
    seen = seen if seen is not None else set()
    path = os.path.abspath(path)
    if path in seen or not os.path.isfile(path):
        return {}
    seen.add(path)
    result: Dict[str, str] = {}
    with open(path, encoding="utf-8", errors="replace") as handle:
        for raw in handle:
            line = raw.split("//", 1)[0].strip()
            if not line:
                continue
            include = re.match(r'#include\??\s+"([^"]+)"', line)
            if include:
                result.update(parse_xcconfig(os.path.join(os.path.dirname(path), include.group(1)), seen))
                continue
            if "=" not in line:
                continue
            key, _, value = line.partition("=")
            key = key.strip()
            value = value.strip().rstrip(";").strip()
            base = re.sub(r"\[.*\]$", "", key)
            if "$(inherited)" in value and key in result:
                value = value.replace("$(inherited)", result[key])
            elif "$(inherited)" in value and base in result:
                value = value.replace("$(inherited)", result[base])
            result[key] = value
    return result


@dataclass
class Target:
    project: "Project"
    oid: str
    name: str
    product_type: str
    product_name: str
    configs: Dict[str, str]
    dependencies: List[str] = field(default_factory=list)
    package_products: List[str] = field(default_factory=list)

    @property
    def is_app(self) -> bool:
        return self.product_type in APP_PRODUCT_TYPES

    @property
    def is_extension(self) -> bool:
        return self.product_type.startswith(EXTENSION_PRODUCT_PREFIXES)

    @property
    def is_test(self) -> bool:
        return self.product_type in TEST_PRODUCT_TYPES

    def settings(self, configuration: str, sdk: str = "iphoneos") -> "Settings":
        return self.project.target_settings(self, configuration, sdk)


class Settings:
    def __init__(self, layers: List[Tuple[str, Dict[str, Any]]], builtins: Dict[str, str], sdk: str) -> None:
        self.layers = layers
        self.builtins = builtins
        self.sdk = sdk

    def _find(self, key: str, start: int = 0) -> Tuple[Optional[Any], Optional[str], int]:
        for index in range(start, len(self.layers)):
            source, layer = self.layers[index]
            value = lookup_setting(layer, key, self.sdk)
            if value is not None:
                return value, source, index
        if key in self.builtins:
            return self.builtins[key], "default", len(self.layers)
        return None, None, len(self.layers)

    def raw(self, key: str) -> Tuple[Optional[Any], Optional[str]]:
        value, source, _ = self._find(key)
        return value, source

    def get(self, key: str, depth: int = 0, start: int = 0) -> Optional[str]:
        value, _, index = self._find(key, start)
        if value is None:
            return None
        if isinstance(value, list):
            value = " ".join(str(v) for v in value)
        return self.expand(str(value), depth, key, index + 1)

    def source(self, key: str) -> Optional[str]:
        return self.raw(key)[1]

    def expand(self, value: str, depth: int = 0, owner: Optional[str] = None, below: int = 0) -> str:
        if depth > 8:
            return value

        def repl(match: "re.Match[str]") -> str:
            inner = match.group(1) or match.group(2)
            name, _, modifier = inner.partition(":")
            if name == "inherited":
                if owner is None:
                    return ""
                return self.get(owner, depth + 1, below) or ""
            if name == owner:
                sub = self.get(name, depth + 1, below)
            else:
                sub = self.get(name, depth + 1)
            if sub is None:
                return match.group(0)
            if modifier == "rfc1034identifier":
                sub = re.sub(r"[^A-Za-z0-9.\-]", "-", sub)
            elif modifier == "lower":
                sub = sub.lower()
            elif modifier == "upper":
                sub = sub.upper()
            elif modifier == "c99extidentifier":
                sub = re.sub(r"[^A-Za-z0-9_]", "_", sub)
            return sub

        return re.sub(r"\$\(([^)]+)\)|\$\{([^}]+)\}", repl, value).strip()


class Project:
    def __init__(self, path: str) -> None:
        self.path = os.path.abspath(path)
        self.dir = os.path.dirname(self.path)
        self.name = os.path.splitext(os.path.basename(self.path))[0]
        data = read_plist(os.path.join(self.path, "project.pbxproj"))
        self.object_version = int(str(data.get("objectVersion", "0")) or 0)
        self.objects: Dict[str, Dict[str, Any]] = data.get("objects", {})
        self.root = self.objects.get(data.get("rootObject", ""), {})
        self._parents: Optional[Dict[str, str]] = None

    def isa(self, kind: str) -> Iterator[Tuple[str, Dict[str, Any]]]:
        for oid, obj in self.objects.items():
            if obj.get("isa") == kind:
                yield oid, obj

    def _configs(self, list_id: str) -> Dict[str, str]:
        config_list = self.objects.get(list_id, {})
        result = {}
        for cid in config_list.get("buildConfigurations", []):
            result[self.objects.get(cid, {}).get("name", "")] = cid
        return result

    @property
    def configuration_names(self) -> List[str]:
        return list(self._configs(self.root.get("buildConfigurationList", "")).keys())

    @property
    def default_configuration(self) -> Optional[str]:
        return self.objects.get(self.root.get("buildConfigurationList", ""), {}).get("defaultConfigurationName")

    def targets(self) -> List[Target]:
        result = []
        for tid in self.root.get("targets", []):
            obj = self.objects.get(tid, {})
            if obj.get("isa") not in ("PBXNativeTarget", "PBXAggregateTarget", "PBXLegacyTarget"):
                continue
            deps = []
            for did in obj.get("dependencies", []):
                dep = self.objects.get(did, {})
                target = self.objects.get(dep.get("target", ""), {})
                if target.get("name"):
                    deps.append(target["name"])
            packages = []
            for pid in obj.get("packageProductDependencies", []):
                name = self.objects.get(pid, {}).get("productName")
                if name:
                    packages.append(name)
            result.append(Target(
                project=self,
                oid=tid,
                name=obj.get("name", ""),
                product_type=obj.get("productType", ""),
                product_name=obj.get("productName", obj.get("name", "")),
                configs=self._configs(obj.get("buildConfigurationList", "")),
                dependencies=deps,
                package_products=packages,
            ))
        return result

    def target(self, name: str) -> Optional[Target]:
        for t in self.targets():
            if t.name == name:
                return t
        return None

    def _parent_map(self) -> Dict[str, str]:
        if self._parents is None:
            parents: Dict[str, str] = {}
            for oid, obj in self.objects.items():
                for child in obj.get("children", []) or []:
                    parents[child] = oid
            self._parents = parents
        return self._parents

    def file_path(self, oid: str) -> Optional[str]:
        obj = self.objects.get(oid)
        if not obj:
            return None
        parts: List[str] = []
        current = oid
        while current:
            node = self.objects.get(current, {})
            tree = node.get("sourceTree", "<group>")
            path = node.get("path")
            if path:
                parts.append(path)
            if tree == "<absolute>":
                return os.path.join(*reversed(parts)) if parts else None
            if tree == "SOURCE_ROOT":
                break
            if tree not in ("<group>",):
                if tree in ("BUILT_PRODUCTS_DIR", "SDKROOT", "DEVELOPER_DIR"):
                    return None
                break
            current = self._parent_map().get(current, "")
            if current and current == self.root.get("mainGroup"):
                main = self.objects.get(current, {})
                if main.get("path"):
                    parts.append(main["path"])
                break
        base = self.dir
        project_dir = self.root.get("projectDirPath")
        if project_dir:
            base = os.path.join(base, project_dir)
        return os.path.normpath(os.path.join(base, *reversed(parts)))

    def _config_layers(self, config_id: str, label: str) -> List[Tuple[str, Dict[str, Any]]]:
        config = self.objects.get(config_id, {})
        layers: List[Tuple[str, Dict[str, Any]]] = [(label, config.get("buildSettings", {}))]
        base_ref = config.get("baseConfigurationReference")
        anchor = config.get("baseConfigurationReferenceAnchor")
        path = None
        if base_ref:
            path = self.file_path(base_ref)
        elif anchor and config.get("baseConfigurationReferenceRelativePath"):
            folder = self.file_path(anchor)
            if folder:
                path = os.path.join(folder, config["baseConfigurationReferenceRelativePath"])
        if path:
            if os.path.isfile(path):
                layers.append((os.path.relpath(path, self.dir), parse_xcconfig(path)))
            else:
                layers.append((f"missing xcconfig {os.path.relpath(path, self.dir)}", {}))
        return layers

    def target_settings(self, target: Target, configuration: str, sdk: str = "iphoneos") -> Settings:
        layers: List[Tuple[str, Dict[str, Any]]] = []
        tcid = target.configs.get(configuration)
        if tcid:
            layers += self._config_layers(tcid, f"target {target.name} ({configuration})")
        pcid = self._configs(self.root.get("buildConfigurationList", "")).get(configuration)
        if pcid:
            layers += self._config_layers(pcid, f"project {self.name} ({configuration})")
        builtins = {
            "TARGET_NAME": target.name,
            "PRODUCT_NAME": target.name,
            "PROJECT_NAME": self.name,
            "PROJECT_DIR": self.dir,
            "SRCROOT": self.dir,
            "SOURCE_ROOT": self.dir,
            "CONFIGURATION": configuration,
            "EXECUTABLE_NAME": target.product_name,
            "PLATFORM_NAME": sdk,
            "SDKROOT": sdk,
        }
        return Settings(layers, builtins, sdk)

    def swift_packages(self) -> List[Dict[str, str]]:
        result = []
        for pid in self.root.get("packageReferences", []) or []:
            obj = self.objects.get(pid, {})
            if obj.get("isa") == "XCRemoteSwiftPackageReference":
                req = obj.get("requirement", {}) or {}
                rule = req.get("kind", "")
                version = req.get("minimumVersion") or req.get("version") or req.get("branch") or req.get("revision") or ""
                result.append({"kind": "remote", "url": obj.get("repositoryURL", ""), "rule": rule, "version": version})
            elif obj.get("isa") == "XCLocalSwiftPackageReference":
                result.append({"kind": "local", "path": obj.get("relativePath", obj.get("path", ""))})
        return result

    def shared_schemes(self) -> List["Scheme"]:
        return load_schemes(os.path.join(self.path, "xcshareddata", "xcschemes"), self.dir)

    def user_scheme_names(self) -> List[str]:
        names = []
        base = os.path.join(self.path, "xcuserdata")
        if os.path.isdir(base):
            for user in sorted(os.listdir(base)):
                folder = os.path.join(base, user, "xcschemes")
                if os.path.isdir(folder):
                    names += [f[:-9] for f in sorted(os.listdir(folder)) if f.endswith(".xcscheme")]
        return names


@dataclass
class Scheme:
    name: str
    path: str
    build_targets: List[Tuple[str, str]]
    launch_target: Optional[Tuple[str, str]]
    test_targets: List[Tuple[str, str]]
    archive_configuration: Optional[str]
    launch_configuration: Optional[str]
    test_plans: List[str]


def _buildable(elem: Optional[ET.Element], base_dir: str) -> Optional[Tuple[str, str]]:
    if elem is None:
        return None
    ref = elem.find(".//BuildableReference")
    if ref is None:
        return None
    container = ref.get("ReferencedContainer", "")
    if container.startswith("container:"):
        container = os.path.normpath(os.path.join(base_dir, container[len("container:"):]))
    return ref.get("BlueprintName", ""), container


def load_schemes(folder: str, base_dir: str) -> List[Scheme]:
    schemes: List[Scheme] = []
    if not os.path.isdir(folder):
        return schemes
    for fname in sorted(os.listdir(folder)):
        if not fname.endswith(".xcscheme"):
            continue
        path = os.path.join(folder, fname)
        try:
            root = ET.parse(path).getroot()
        except ET.ParseError:
            continue
        builds = []
        for entry in root.findall("./BuildAction/BuildActionEntries/BuildActionEntry"):
            b = _buildable(entry, base_dir)
            if b:
                builds.append(b)
        launch = root.find("./LaunchAction")
        test = root.find("./TestAction")
        tests = []
        plans = []
        if test is not None:
            for testable in test.findall("./Testables/TestableReference"):
                b = _buildable(testable, base_dir)
                if b:
                    tests.append(b)
            for plan in test.findall("./TestPlans/TestPlanReference"):
                plans.append(plan.get("reference", "").replace("container:", ""))
        archive = root.find("./ArchiveAction")
        schemes.append(Scheme(
            name=fname[:-9],
            path=path,
            build_targets=builds,
            launch_target=_buildable(launch.find("./BuildableProductRunnable") if launch is not None else None, base_dir) or _buildable(launch, base_dir),
            test_targets=tests,
            archive_configuration=archive.get("buildConfiguration") if archive is not None else None,
            launch_configuration=launch.get("buildConfiguration") if launch is not None else None,
            test_plans=plans,
        ))
    return schemes


def workspace_projects(workspace: str) -> List[str]:
    data = os.path.join(workspace, "contents.xcworkspacedata")
    if not os.path.isfile(data):
        return []
    base = os.path.dirname(workspace)
    result = []
    try:
        root = ET.parse(data).getroot()
    except ET.ParseError:
        return []

    def walk(elem: ET.Element, prefix: str) -> None:
        for child in elem:
            loc = child.get("location", "")
            kind, _, rel = loc.partition(":")
            if kind == "group":
                path = os.path.join(prefix, rel)
            elif kind == "container":
                path = os.path.join(base, rel)
            elif kind == "absolute":
                path = rel
            elif kind == "self":
                path = os.path.dirname(workspace)
            else:
                path = os.path.join(prefix, rel)
            if child.tag == "Group":
                walk(child, path)
            elif path.endswith(".xcodeproj"):
                result.append(os.path.normpath(path))

    walk(root, base)
    return result


def min_xcode_for_object_version(version: int) -> Optional[str]:
    return OBJECT_VERSION_MIN_XCODE.get(version)


def rel(path: str, root: str) -> str:
    try:
        return os.path.relpath(path, root)
    except ValueError:
        return path


def line_of(path: str, needle: str) -> Optional[int]:
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            for number, line in enumerate(handle, 1):
                if needle in line:
                    return number
    except OSError:
        return None
    return None
