"""Swift groups for the Xcode projects in a Flutter app's ios/ and macos/ folders."""

import json
import os
import re
import shutil
import subprocess
from collections.abc import Iterable
from pathlib import Path
from typing import NamedTuple

from command_words import MANAGERS, PACKAGE_COMMANDS
from gate_config import (
    GateConfig,
    Group,
    package_manifests,
    repository_files,
)
from generated_marks import generated_sources
from project_files import keeping, read_project_file

WHITESPACE_RUN = re.compile(r"\s+")
BLOCK_OR_LINE_COMMENT = re.compile(r"/\*.*?\*/|//[^\n]*", re.DOTALL)
TEMPLATE_SECTION = re.compile(r"\{\{#(\w+)\}\}.*?\{\{/\1\}\}", re.DOTALL)
INVERTED_TEMPLATE_SECTION = re.compile(r"\{\{\^(\w+)\}\}(.*?)\{\{/\1\}\}", re.DOTALL)

PLATFORMS = ("ios", "macos")
NOT_AUTHORED = {"Flutter", "Pods"}
TEST_FLAGS = (
    "-only-testing",
    "-skip-testing",
    "-only-test-configuration",
    "-skip-test-configuration",
    "-testPlan",
)
APPLE_TOOLS = ("xcodebuild", "simctl")
XCODE_MISSING = ("requires Xcode", "active developer directory", "Command Line Tools")
XCRUN_VALUE_FLAGS = frozenset({"--sdk", "-sdk", "--toolchain", "-toolchain"})
TIMEOUT_VALUE_FLAGS = frozenset({"-s", "--signal", "-k", "--kill-after"})
WRAPPER_VALUE_FLAGS = {
    "nice": frozenset({"-n", "--adjustment"}),
    "arch": frozenset({"-d", "-e"}),
    "caffeinate": frozenset({"-t", "-w"}),
}
FIRST_LAUNCH_SECONDS = 120
SERIAL_TESTS = "-parallel-testing-enabled NO"
STARTER_NAMES = {
    "AppDelegate.swift",
    "SceneDelegate.swift",
    "MainFlutterWindow.swift",
    "RunnerTests.swift",
}
# Fingerprints of the released Flutter app templates for the files above.
RELEASED_STARTERS = frozenset(
    {
        "1eff988992eb32b0",
        "25fb1e3fb54302ea",
        "6251df1a8fde5169",
        "6928c708042f490b",
        "815cfc0b59f4cb43",
        "86f43c5b2d1d3c55",
        "968d685a6b01ce2a",
        "9f5a4831570b4f04",
        "a4d2c4a98ede38d7",
        "a73afd9acac29914",
        "bf11566752275639",
        "c0d7b928e905c1bc",
        "d71330b02bace6a0",
        "dfb836aa6951c81d",
        "e5fecc57b992ed4a",
        "f22e19fc036a16ef",
    }
)
TEMPLATE = Path(__file__).resolve().parents[1] / (
    ".agents/skills/he/templates/hard-eng.swift.json"
)


class SwiftProject(NamedTuple):
    sources: list[str]
    tests: list[str]
    pods: bool


def fingerprint(text: str) -> str:
    """The text without comments, whitespace and the plugin-only template sections."""
    import hashlib

    text = INVERTED_TEMPLATE_SECTION.sub(r"\2", text)
    text = TEMPLATE_SECTION.sub("", text)
    text = BLOCK_OR_LINE_COMMENT.sub("", text)
    return hashlib.sha256(WHITESPACE_RUN.sub("", text).encode()).hexdigest()[:16]


def installed_templates() -> frozenset[str]:
    """Fingerprints of the app templates in the installed Flutter SDK, newer than the list."""
    flutter = shutil.which("flutter")
    if flutter is None:
        return frozenset()
    templates = Path(flutter).resolve().parents[1] / "packages/flutter_tools/templates"
    return frozenset(
        fingerprint(path.read_text(errors="replace"))
        for path in templates.glob("app*/*/*/*.swift*")
        if path.name.removesuffix(".tmpl") in STARTER_NAMES
    )


def unchanged_starters(files: Iterable[Path]) -> set[Path]:
    """Swift files that `flutter create` wrote and the project has not changed."""
    known = RELEASED_STARTERS | installed_templates()
    return {
        file
        for file in files
        if file.name == "GeneratedPluginRegistrant.swift"
        or (
            file.name in STARTER_NAMES
            and fingerprint(file.read_text(errors="replace")) in known
        )
    }


def flutter_apps(
    root: Path, files: list[Path], manifests: set[tuple[str, str]] | None = None
) -> list[str]:
    from project_setup import dependency_command

    found = package_manifests(root, files) if manifests is None else manifests
    return sorted(
        path
        for path, language in found
        if language == "dart"
        and dependency_command(root / path, "dart")[0] == "flutter"
    )


def swift_projects(
    root: Path,
    files: list[Path] | None = None,
    names: list[str] | None = None,
    manifests: set[tuple[str, str]] | None = None,
) -> dict[str, SwiftProject]:
    """Platform folders of Flutter apps that hold an Xcode project and authored Swift."""
    files = repository_files(root) if files is None else files
    if names is None:
        names = [str(path.relative_to(root)) for path in files]
    authored = set(names) - generated_sources(root, names)
    found: dict[str, SwiftProject] = {}
    for app in flutter_apps(root, files, manifests):
        for platform in PLATFORMS:
            base = Path(app) / platform
            if str(base / "Runner.xcodeproj/project.pbxproj") not in authored:
                continue
            swift = [
                name
                for name in authored
                if name.endswith(".swift") and Path(name).is_relative_to(base)
            ]
            starters = {
                str(file.relative_to(root))
                for file in unchanged_starters(root / name for name in swift)
            }

            def folders(names: Iterable[str], base: Path = base) -> set[str]:
                return {Path(name).relative_to(base).parts[0] for name in names}

            tests = {
                f for f in folders(swift) if f.removesuffix(".swift").endswith("Tests")
            }
            if sources := sorted(folders(set(swift) - starters) - tests - NOT_AUTHORED):
                found[str(base)] = SwiftProject(
                    sources,
                    sorted(tests),
                    str(base / "Podfile") in authored,
                )
    return found


def swift_group(root: Path, path: str, project: SwiftProject) -> Group:
    package = json.loads(TEMPLATE.read_text())["packages"][0]
    directory = root / path
    expansion = {"Runner": project.sources, "RunnerTests": project.tests}
    package["name"] = package["path"] = path
    package["sources"] = project.sources
    for gate in package["checks"]:
        gate["command"] = [
            value
            for argument in gate["command"]
            for value in (
                [os.path.relpath(root / argument, directory)]
                if argument == ".agents/skills/he/security"
                else expansion.get(argument, [argument])
            )
        ]
    if project.pods:
        package["checks"].insert(
            0,
            {
                "name": "pods-locked",
                "role": "lockfiles",
                "command": [
                    "sh",
                    "-c",
                    'flutter precache --"$(basename "$PWD")" && pod install --deployment',
                ],
            },
        )
    return package


def local_plugin_folders(root: Path, app: Path, path: str) -> list[str]:
    """Native folders of the path dependencies, whose Swift builds into the app."""
    import yaml

    manifest = (
        read_project_file(root / app / "pubspec.yaml", root, yaml.safe_load) or {}
    )
    folders: list[str] = []
    for section in ("dependencies", "dev_dependencies", "dependency_overrides"):
        for value in (manifest.get(section) or {}).values():
            if isinstance(value, dict) and isinstance(value.get("path"), str):
                plugin = Path(os.path.normpath(root / app / value["path"]))
                if plugin.is_relative_to(root):
                    relative = plugin.relative_to(root)
                    folders += [
                        str(relative / Path(path).name),
                        str(relative / "darwin"),
                    ]
    return folders


def watched_inputs(root: Path, app: Path, path: str) -> list[str]:
    """Files whose change can alter the Swift build: dependency files and local plugins."""
    from project_setup import workspace_matches, workspace_members

    files = [app / "pubspec.yaml", app / "pubspec.lock"]
    for owner in app.parents:
        if (root / owner / "pubspec.yaml").is_file() and workspace_matches(
            str(app.relative_to(owner)), workspace_members(root / owner, "dart")
        ):
            files += [owner / "pubspec.yaml", owner / "pubspec.lock"]
    return [*map(str, files), *local_plugin_folders(root, app, path)]


def add_swift_groups(
    root: Path, config: GateConfig, files: list[Path] | None = None
) -> None:
    """Add a group for each Swift platform folder the configuration lacks."""
    projects = swift_projects(root, files)
    stale = {
        group["path"]
        for group in config["packages"]
        if group.get("language") == "swift"
        and Path(group["path"]).name in PLATFORMS
        and str(Path(group["path"])) not in projects
    }
    config["packages"][:] = [g for g in config["packages"] if g["path"] not in stale]
    for group in config["packages"]:
        if "depends_on" in group:
            group["depends_on"] = [d for d in group["depends_on"] if d not in stale]
    declared = {str(Path(group["path"])): group for group in config["packages"]}
    single = len(declared) == 1
    for path, project in projects.items():
        if path in declared:
            continue
        app = Path(path).parent
        parent = declared.get(str(app))
        group = swift_group(root, path, project)
        group["depends_on"] = []
        group["impact_inputs"] = watched_inputs(root, app, path)
        if parent is not None and single:
            parent.setdefault("depends_on", [])
        config["packages"].append(group)


def require_swift_groups(
    root: Path,
    config: GateConfig,
    files: list[Path],
    names: list[str] | None,
    manifests: set[tuple[str, str]],
) -> None:
    declared = {str(Path(group["path"])): group for group in config["packages"]}
    projects = swift_projects(root, files, names, manifests)
    for path, group in declared.items():
        if (
            group.get("language") == "swift"
            and Path(path).name in PLATFORMS
            and path not in projects
        ):
            raise ValueError(
                f"{path}: all of its Swift is Flutter starter code; rerun setup to remove the group"
            )
    if missing := sorted(set(projects) - declared.keys()):
        raise ValueError(
            f"Swift code is missing from gate configuration: {', '.join(missing)}; "
            "rerun setup to add its group"
        )
    for path, project in projects.items():
        if declared[path].get("language") != "swift":
            raise ValueError(
                f"{path}: the group holding Swift code must declare language swift"
            )
        app = Path(path).parent
        group = declared[path]
        stale = set(watched_inputs(root, app, path)) - set(
            group.get("impact_inputs", [])
        )
        if stale and str(app) not in group.get("depends_on", []):
            raise ValueError(
                f"{path}: impact_inputs must list {', '.join(sorted(stale))} "
                "so a change to them selects the Swift checks"
            )
        roles = {gate.get("role") for gate in group["checks"]}
        if project.pods and "lockfiles" not in roles:
            raise ValueError(
                f"{path}: a Podfile needs the pods-locked gate (`pod install --deployment`) "
                "before the tests; add it as a lockfiles check"
            )
        if Path(path).name == "ios" and any(
            "xcodebuild" in script and SERIAL_TESTS not in script
            for script in (
                " ".join(gate["command"])
                for gate in group["checks"]
                if gate.get("role") == "tests"
            )
        ):
            raise ValueError(
                f"{path}: the tests command must pass `{SERIAL_TESTS}` to `xcodebuild "
                "test`, or Xcode starts a new copy of the simulator for each run"
            )
        if folders := unscanned(declared[path], project):
            raise ValueError(
                f"{path}: Swift folders {', '.join(folders)} are outside the group's "
                "sources or its format, duplicate and security commands; add them to each"
            )


def require_first_launch(groups: list[Group], root: Path = Path()) -> None:
    """After an Xcode update each simulator step waits for an admin and says nothing until the first-launch step has run, so a run that holds an Apple gate asks Xcode before its first gate."""
    with keeping("manifests"):
        if not any(
            starts_apple(gate["command"], root / group["path"], scripts=True)
            for group in groups
            for gate in group["checks"]
        ):
            return
    if shutil.which("xcodebuild") is None:
        return
    from process_group import run_in_group

    try:
        done = run_in_group(
            ["xcodebuild", "-checkFirstLaunchStatus"],
            timeout=FIRST_LAUNCH_SECONDS,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
    except subprocess.TimeoutExpired:
        reason = f"it gave no answer in {FIRST_LAUNCH_SECONDS} seconds"
    else:
        if not done.returncode:
            return
        said = " ".join(done.stdout.split())
        if any(words in said for words in XCODE_MISSING):
            return
        reason = f"exit {done.returncode}" + (f": {said}" if said else "")
    raise ValueError(
        "Xcode is not ready for the Apple gates, which would wait with no message, so no gate started. "
        f"`xcodebuild -checkFirstLaunchStatus` says so ({reason}). A person with admin rights "
        "runs `sudo xcodebuild -runFirstLaunch` in a terminal; then run the same command again."
    )


def starts_apple(words: list[str], directory: Path, scripts: bool) -> bool:
    """Whether the command starts `xcodebuild`, or `xcrun` with `xcodebuild` or `simctl`: itself, in the text of a shell's `-c`, or, with `scripts`, in the package script that it runs."""
    looked_for = (*APPLE_TOOLS, *MANAGERS) if scripts else APPLE_TOOLS
    line = " ".join(words)
    if not [name for name in looked_for if name in line]:
        return False
    from command_guard import SHELL_RUNNERS
    from workflow_shell import skip_flags

    program = started(words)
    name = Path(program[0]).name if program else ""
    if name == "xcodebuild":
        return True
    if name == "xcrun":
        at = skip_flags(program, 1, XCRUN_VALUE_FLAGS.__contains__)
        only_finds = {"-f", "--find"} & set(program[1:at])
        return not only_finds and "".join(program[at : at + 1]) in APPLE_TOOLS
    if name in SHELL_RUNNERS:
        text = next(
            (
                program[at + 1]
                for at, flag in enumerate(program[1:-1], 1)
                if flag[:1] == "-" != flag[1:2] and "c" in flag
            ),
            "",
        )
        return shell_starts_apple(text, directory, scripts)
    if scripts and name in MANAGERS:
        return shell_starts_apple(script_text(program, directory), directory, False)
    return False


def shell_starts_apple(text: str, directory: Path, scripts: bool) -> bool:
    from merge_guard import command_segments

    try:
        commands = command_segments(text, fold=False)
    except ValueError:
        return False
    return any(starts_apple(words, directory, scripts) for words in commands)


def started(words: list[str]) -> list[str]:
    """The words from the program on, past shell keywords, assignments and programs that only start another one; `command -v` starts nothing."""
    from workflow_shell import skip_flags, skip_launcher_prefix

    while words:
        if words[0] == "command" and words[1:2] in (["-v"], ["-V"]):
            return []
        rest = skip_launcher_prefix(words)
        name = Path(rest[0]).name if rest else ""
        if name == "timeout":
            words = rest[skip_flags(rest, 1, TIMEOUT_VALUE_FLAGS.__contains__) + 1 :]
        elif name == "mise" and "--" in rest:
            words = rest[rest.index("--") + 1 :]
        elif name in WRAPPER_VALUE_FLAGS:
            words = rest[skip_flags(rest, 1, WRAPPER_VALUE_FLAGS[name].__contains__) :]
        else:
            return rest
    return []


def script_text(words: list[str], directory: Path) -> str:
    """The text of the package script that a package manager's command runs, or nothing."""
    from project_setup import package_directory, project_scripts

    try:
        arguments, folder = package_directory(words, directory)
    except ValueError:
        return ""
    manager = Path(arguments[0]).name
    named = [word for word in arguments[1:] if not word.startswith("-")]
    name = "".join(named[:1])
    if name in {"run", "run-script"}:
        name = "".join(named[1:2])
    elif not (
        (manager != "bun" and name in {"test", "start"})
        or (manager != "npm" and name not in PACKAGE_COMMANDS)
    ):
        return ""
    return str(project_scripts(folder).get(name, ""))


def parent_groups(
    directory: Path, by_directory: dict[tuple[Path, str], Group]
) -> list[Group]:
    """Groups that supply roles to the Swift group in its ios/ or macos/ folder."""
    from project_setup import workspace_matches, workspace_members

    app = directory.parent
    parent = by_directory.get((app, "dart"))
    if directory.name not in PLATFORMS or parent is None:
        return []
    groups = [parent]
    for owner in app.parents:
        workspace = by_directory.get((owner, "dart"))
        if workspace is not None and workspace_matches(
            str(app.relative_to(owner)), workspace_members(owner, "dart")
        ):
            groups.append(workspace)
    return groups


def unscanned(group: Group, project: SwiftProject) -> list[str]:
    scopes = {
        "format-lint": [*project.sources, *project.tests],
        "duplicates": project.sources,
        "security": [*project.sources, *project.tests],
    }
    folders = {name for name in project.sources if name not in group["sources"]}
    for gate in group["checks"]:
        folders |= {
            name
            for name in scopes.get(gate.get("role", ""), [])
            if name not in gate["command"]
        }
    return sorted(folders)


def reject_test_filters(command: list[str]) -> None:
    for flag in TEST_FLAGS:
        if any(flag in argument for argument in command):
            raise ValueError(
                f"Focused test selection is not allowed in the full-suite gate: {flag}"
            )
