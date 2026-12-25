"""Validate required documents and gate configuration before execution."""

import os
import re
import stat
import subprocess
from pathlib import Path
from typing import NotRequired, Required, TypedDict

from dependency_graph import (
    changed_entries,
    cycle_members,
    dependency_review_guidance,
    expand_dependents,
    impact_inputs,
    is_workflow,
    reachable,
    readers_above,
    shared_for,
)
from generated_marks import LISTED, generated_sources, line_counts, listed_with_blobs
from project_files import (
    GIT_LISTING,
    KEPT,
    SOURCE_FILE,
    gate_input_names,
    group_locks,
    keep,
    kept_text,
    left_out,
    parse_project_text,
    project_names,
    read_project_file,
    refuse_ignored_locks,
    sized_source,
)

type JsonValue = (
    str | int | float | bool | None | list[JsonValue] | dict[str, JsonValue]
)
type JsonObject = dict[str, JsonValue]


ALL_ZERO_OBJECT_ID = re.compile(r"0{40}|0{64}")
DEBT_FILE = "hard-eng.debt.json"
WAITING_HEAD = '{\n  "version": 1,\n  "pending": "'
BASE_FIRST = "A fix in tracked files goes on the base branch as its own commit, since the update is built from it."
WAITING_ASK = f"HE-DEBT-SHRINK-ONLY: the Hard Eng update marked {DEBT_FILE} as waiting; run `python3 .hooks/hard-eng.py adopt` and commit the file, which records the old findings and owes nothing in this PR"


def json_file(root: Path, value: object) -> str:
    from json_layout import json_layout, json_text

    return json_text(value, json_layout(root)) + "\n"


Report = TypedDict(
    "Report",
    {"type": str, "path": str, "tests": str, "coverage": str, "stdout": bool},
    total=False,
)
Gate = TypedDict(
    "Gate",
    {
        "name": str,
        "command": list[str],
        "role": NotRequired[str],
        "parallel": NotRequired[bool],
        "writes": NotRequired[bool],
        "report": NotRequired[Report],
        "holds": NotRequired[list[JsonObject]],
        "shards": NotRequired[int],
        "temp_budget_mb": NotRequired[int],
        "part": NotRequired[str],
    },
)
Group = TypedDict(
    "Group",
    {
        "path": str,
        "checks": list[Gate],
        "name": NotRequired[str],
        "language": NotRequired[str],
        "sources": NotRequired[list[str]],
        "depends_on": NotRequired[list[str]],
        "impact_inputs": NotRequired[list[str]],
        "performance_exception": NotRequired[str],
    },
)
GateConfig = TypedDict(
    "GateConfig",
    {
        "packages": Required[list[Group]],
        "shared": Required[list[Gate]],
        "version": int,
        "scan_git_history": bool,
        "shipping": JsonObject,
        "browser": JsonObject,
        "e2e": JsonObject,
        "nightly_e2e": JsonObject,
        "text_walls": JsonObject,
        "file_size_exceptions": dict[str, dict[str, str]],
    },
    total=False,
)

LANGUAGES = {
    "pyproject.toml": "python",
    "package.json": "javascript",
    "pubspec.yaml": "dart",
    "deno.json": "deno",
    "deno.jsonc": "deno",
}
LOCKFILES = {
    "python": ("uv.lock", "poetry.lock"),
    "javascript": ("bun.lock",),
    "dart": ("pubspec.lock",),
    "deno": ("deno.lock",),
}


def package_manifests(root: Path, files: list[Path]) -> set[tuple[str, str]]:
    from deno_setup import filter_deno_manifests

    candidates = [path for path in files if path.name in LANGUAGES]
    generated = generated_sources(
        root, [str(path.relative_to(root)) for path in candidates]
    )
    manifests = filter_deno_manifests(
        [
            path
            for path in candidates
            if ".agents" not in path.relative_to(root).parts
            and str(path.relative_to(root)) not in generated
        ],
        root,
    )
    return {
        (str(path.parent.relative_to(root)), LANGUAGES[path.name])
        for path in manifests
        if not fixture_manifest(root, path, manifests)
    }


def fixture_manifest(root: Path, manifest: Path, manifests: list[Path]) -> bool:
    """Test input: under a test directory, no own lockfile, no declaring workspace."""
    from project_setup import workspace_matches, workspace_members

    directory, language = manifest.parent, LANGUAGES[manifest.name]
    matcher = workspace_matches
    if language == "deno":
        from deno_setup import deno_workspace_matches

        matcher = deno_workspace_matches
    return (
        nonproduction_source(manifest.relative_to(root))
        and not any((directory / name).exists() for name in LOCKFILES[language])
        and not any(
            owner != manifest
            and owner.name == manifest.name
            and directory.is_relative_to(owner.parent)
            and matcher(
                str(directory.relative_to(owner.parent)),
                workspace_members(owner.parent, language),
            )
            for owner in manifests
        )
    )


FILE_TYPE_BITS = 0o170000


def listed_names(root: Path) -> list[str]:
    return listed_with_blobs(root)


def regular_file(path: str | Path) -> bool:
    try:
        return os.lstat(path).st_mode & FILE_TYPE_BITS == stat.S_IFREG
    except OSError:
        return False


def regular_files(
    root: Path, names: list[str] | None = None
) -> tuple[list[Path], list[str]]:
    names = project_names(root, listed_names(root)) if names is None else names
    base = f"{root}/"
    kept = [name for name in names if regular_file(base + name)]
    return [root / name for name in kept], kept


def repository_files(root: Path, names: list[str] | None = None) -> list[Path]:
    return regular_files(root, names)[0]


TEST_FOLDERS = frozenset(
    {"test", "tests", "integration_test", "test_driver", "__tests__"}
)


def performance_suites(command: list[str]) -> list[str]:
    return [argument for argument in command if Path(argument).name == "performance"]


SKIPPED_FOLDERS = TEST_FOLDERS | {"node_modules", "vendor"}
CACHED_ROLES = frozenset({"security", "freshness"})


def cached_role(gate: Gate) -> bool:
    return gate.get("role") in CACHED_ROLES


def nonproduction_source(relative: Path) -> bool:
    return bool(
        SKIPPED_FOLDERS & set(relative.parts)
        or relative.name.startswith("test_")
        or relative.name.endswith("Tests.swift")
        or relative.stem.endswith(("_test", ".test", ".spec"))
        or relative.name.endswith((".d.ts", ".d.mts", ".d.cts"))
    )


def dart_test_support(path: str, language: str | None, packages: list[Group]) -> bool:
    """A parent Dart package's package-root analysis and formatting cover it."""
    return (
        language == "dart"
        and nonproduction_source(Path(path))
        and any(
            group.get("language") == "dart"
            and Path(path) != Path(group["path"])
            and Path(path).is_relative_to(group["path"])
            for group in packages
        )
    )


def validate_file_sizes(
    root: Path,
    exceptions: dict[str, dict[str, str]],
    listed: tuple[list[Path], list[str]] | None = None,
) -> None:
    if not isinstance(exceptions, dict):
        raise TypeError("File-size exceptions must be an object")
    sized = [
        (path, name)
        for path, name in zip(*(listed or regular_files(root)))
        if sized_source(name)
    ]
    names = [name for _, name in sized]
    for name, justification in exceptions.items():
        if (
            name not in names
            or not isinstance(justification, dict)
            or not all(
                isinstance(justification.get(key), str) and justification[key].strip()
                for key in ("reason", "evidence")
            )
        ):
            raise ValueError(
                "File-size exceptions require an exact existing file, reason and evidence"
            )
    skipped = {*generated_sources(root, names), *exceptions}
    kept = [(path, name) for path, name in sized if name not in skipped]
    failures = [
        f"{name}: {lines} lines"
        for name, lines in line_counts(root, kept).items()
        if lines > 1000
    ]
    if failures:
        raise ValueError(
            "HE-FILE-LENGTH: Handwritten files exceed 1000 physical lines: "
            + "; ".join(failures)
            + ". Split the file; or mark each generator output file by its exact path with `<path> linguist-generated=true` in .gitattributes;"
            + " or add a `file_size_exceptions` entry for the exact file, with `reason` and `evidence`, in hard-eng.gates.json"
        )


def validate_shards(gate: Gate) -> None:
    if type(gate.get("writes", False)) is not bool:
        raise ValueError("writes must be true or false")
    count = gate.get("shards", 2)
    if "shards" in gate and not (
        gate.get("role") == "tests" and type(count) is int and 2 <= count <= 16
    ):
        raise ValueError(f"{gate['name']}: shards must be 2 to 16 on a tests gate")
    if "temp_budget_mb" in gate:
        from temp_budget import validate_budget

        validate_budget(gate)


def validate_gate(
    gate: Gate,
    directory: Path,
    report_paths: set[Path],
    language: str | None = None,
    *,
    check_excludes: bool = True,
) -> None:
    if (
        not isinstance(gate, dict)
        or not isinstance(gate.get("name"), str)
        or not gate["name"].strip()
    ):
        raise ValueError("Each check must have a nonempty name")
    if type(gate.get("parallel", False)) is not bool:
        raise ValueError("parallel must be true or false")
    validate_shards(gate)
    report = gate.get("report", {})
    if not isinstance(report, dict):
        raise TypeError("report must be an object")
    for key in ("path", "tests", "coverage"):
        if key in report:
            value = report[key]
            if not isinstance(value, str) or not value:
                raise ValueError("Report paths must be nonempty strings")
            path = (directory / value).resolve()
            if path in report_paths:
                raise ValueError(f"Checks must use distinct report files: {path}")
            report_paths.add(path)
    command = gate.get("command")
    if (
        not isinstance(command, list)
        or not command
        or not all(isinstance(arg, str) for arg in command)
        or not command[0].strip()
    ):
        raise ValueError(
            f"{gate['name']}: command must be a nonempty list starting with an executable"
        )
    if "tool" in gate:
        raise ValueError(
            f"{gate['name']}: put the executable in command; separate tool fields are unsupported"
        )
    from command_words import direct
    from deno_setup import validate_deno_command
    from freshness import validate_gate_holds
    from gitleaks_scan import validate_config_variables, validate_current_files_gate
    from python_dead_code import validate_dead_code_command
    from ruff_settings import validate_ruff_command
    from rust_settings import validate_rust_command

    validate_gate_holds(gate)
    validate_current_files_gate(gate.get("role"), command)
    validate_config_variables(command)
    found = direct(command, directory)
    parts = [found] if found else []
    validate_ruff_command(parts, directory, gate.get("role"))
    validate_rust_command(parts)
    validate_deno_command(command, gate.get("role"), directory, language)
    validate_dead_code_command(
        command, directory, gate.get("role"), check_excludes=check_excludes
    )
    validate_named_output(gate, command, directory, report)


def validate_named_output(
    gate: Gate, command: list[str], directory: Path, report: Report
) -> None:
    from project_setup import validate_command_output

    try:
        validate_command_output(command, directory, report)
    except ValueError as error:
        message = f"gate {gate['name']} (`{' '.join(command)}`): {error}"
        raise ValueError(message) from error


def dart_scan_includes_boundaries(gate: Gate) -> bool:
    command = gate["command"]
    arguments = iter(command[3:])
    options = {
        argument: next(arguments, "") if argument in {"--threshold", "--format"} else ""
        for argument in arguments
    }
    report = gate.get("report", {})
    return (
        gate.get("role") == "dead-code-duplicates"
        and command[:2] == ["dart-decimate", "check"]
        and command[2:3] in (["."], ["./"])
        and options == {"--threshold": "0", "--format": "json", "--strict": ""}
        and report.get("type") == "dart-decimate"
        and report.get("stdout") is True
    )


def initial_base(root: Path) -> str:
    """A new branch compares with its shipping-base merge base, else the empty tree."""
    return initial_point(root)[0]


def initial_point(root: Path) -> tuple[str, bool]:
    """The comparison base of a new branch and whether it is the empty tree."""
    from shipping import git, load_policy

    try:
        policy = load_policy(root, required=False)
        branch = f"refs/remotes/origin/{policy['base']}" if policy else "HEAD"
        merged = git(root, "merge-base", branch, "HEAD").strip()
        if merged != git(root, "rev-parse", "HEAD").strip():
            return merged, False
    except ValueError:
        pass
    return git(root, "hash-object", "-w", "-t", "tree", os.devnull).strip(), True


def changed_files(root: Path, base: str) -> set[str] | None:
    names = keep("listings", ("changed", str(root), base), lambda: _changed(root, base))
    return None if names is None else set(names)


def _changed(root: Path, base: str) -> set[str] | None:
    try:
        if ALL_ZERO_OBJECT_ID.fullmatch(base) or (
            base == "HEAD"
            and subprocess.run(
                ["git", "rev-parse", "--verify", "--quiet", "HEAD"],
                cwd=root,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            ).returncode
            == 1
        ):
            base = initial_base(root)
        tracked = ["git", "diff", "--name-only", "--no-renames", "-z", base, "--"]
        others = [*GIT_LISTING, "ls-files", "--others", "--exclude-standard", "-z"]
        changed = "".join(
            [
                subprocess.check_output([*listing, *left_out()], cwd=root, text=True)
                for listing in (tracked, others)
            ]
        )
    except subprocess.CalledProcessError:
        print("Impact base unavailable; checking all packages.")
        return None
    return set(changed.split("\0")) - {""}


def changed_packages(
    root: Path,
    by_path: dict[str, Group],
    base: str,
    names: set[str],
    *,
    prove_update: bool = False,
) -> set[str] | str:
    """Selected package paths, or why every package must be checked."""
    selected = packages_for(root, base, names, by_path)
    if isinstance(selected, set) or not prove_update or SOURCE_FILE not in names:
        return selected
    from update import installed_update_paths, maybe_installed

    other = {name for name in names if not maybe_installed(name)}
    first: list[str] = []
    narrowed = packages_for(root, base, other, by_path, first)
    if isinstance(narrowed, str):
        return narrowed
    if narrowed == set(by_path):
        return f"the project's own changes reach every package, {first[0]} among them."
    if (names - other) - installed_update_paths(root, base):
        return selected
    print(
        "Hard Eng update in this change matches its verified release; checking the "
        "packages the other changes affect.",
        flush=True,
    )
    return narrowed


def runs_checks(root: Path, base: str, name: str) -> bool:
    """Hard Eng's runner and rules, or CI that runs or ran them."""
    if name.startswith((".hooks/", ".agents/skills/he/")):
        return True
    if not name.startswith((".github/", ".gitlab/")) and name != ".gitlab-ci.yml":
        return False
    blob = f"{base}:{name}"
    text = subprocess.run(
        ["git", "show", blob],
        cwd=root,
        capture_output=True,
        text=True,
        errors="replace",
        check=False,
    ).stdout
    if (root / name).is_file():
        text += (root / name).read_text(errors="replace")
    return not text or "hard-eng.py" in text


def packages_for(
    root: Path,
    base: str,
    names: set[str],
    by_path: dict[str, Group],
    first: list[str] | None = None,
) -> set[str] | str:
    """The packages that these names select, or why it is every package; `first` receives the first name that selects one."""
    from plans import is_documentation, is_plan_capture, plan_folders

    inputs = {path: impact_inputs(group) for path, group in by_path.items()}
    folders = plan_folders(root)
    selected: set[str] = set()
    for name in sorted(names):
        if first is not None and not selected:
            first[:] = [name]
        if runs_checks(root, base, name):
            return f"{name} changes how every package is checked."
        if name == DEBT_FILE:
            from debt import changed_gate_paths

            if (paths := changed_gate_paths(root, base)) is None:
                return f"{name} cannot be read."
            selected.update(paths.intersection(by_path))
            continue
        consumers = {
            path
            for path, prefixes in inputs.items()
            if any(Path(name).is_relative_to(prefix) for prefix in prefixes)
        }
        matches = [path for path in by_path if Path(name).is_relative_to(path)]
        nearest = [max(matches, key=len)] if matches else []
        if name == "hard-eng.gates.json":
            if isinstance(entries := changed_entries(root, base), str):
                return entries
            selected.update(entries, consumers, nearest)
            continue
        language = by_path[nearest[0]].get("language") if nearest else None
        if not consumers and (
            is_documentation(Path(name), language)
            or is_plan_capture(name, folders)
            or name.startswith(".agents/")
            or is_workflow(name)
            or name in {"AGENTS.md", "CLAUDE.md", "AGENTS.override.md"}
        ):
            continue
        if not nearest and not consumers:
            return f"no package owns {name}."
        above = (readers_above(by_path, name, path) for path in nearest)
        selected.update(consumers, nearest, *above)
    return selected


def affected_groups(
    root: Path,
    groups: list[Group],
    base: str | None,
    *,
    prove_update: bool = False,
    dependents: bool = True,
    names: set[str] | None = None,
) -> list[Group]:
    packages = groups[:-1]
    if guidance := dependency_review_guidance(packages):
        raise ValueError(guidance)
    if base is None or not packages:
        return groups
    by_path = {group["path"]: group for group in packages}
    if len(by_path) != len(packages):
        return groups
    names = changed_files(root, base) if names is None else names
    if names is None:
        return groups
    selected = changed_packages(root, by_path, base, names, prove_update=prove_update)
    if isinstance(selected, str):
        print("Checking every package: " + selected)
        return groups
    if not selected:
        return shared_for(root, groups, names, base)
    if not dependents:
        print("Pre-push leaves dependents of changed packages to CI.")
        selected = cycle_members(packages, by_path, selected)
    elif any("depends_on" not in group for group in packages):
        return groups
    else:
        selected = expand_dependents(packages, by_path, selected)
    print("Affected packages and dependents: " + ", ".join(sorted(selected)))
    return selected_services(root, packages, selected) + [groups[-1]]


def selected_services(
    root: Path, packages: list[Group], selected: set[str]
) -> list[Group]:
    """Keep ancestor checks, declared ancestor generators, and nested Dart lockfiles."""
    affected = []
    dart = {
        (root / g["path"]).resolve() for g in packages if g.get("language") == "dart"
    }
    chosen = [(path, (root / path).resolve()) for path in selected]
    links = reachable([g for g in packages if "depends_on" in g])
    for group in packages:
        here, gpath = (root / group["path"]).resolve(), group["path"]
        anc = [p for p, rp in chosen if rp.is_relative_to(here)]
        nested = here in dart and any(
            here.is_relative_to(rp) for _, rp in chosen if rp in dart
        )
        roles = {"lockfiles", "vulnerabilities", "freshness"} if anc else {"lockfiles"}
        if any(gpath in links.get(p, ()) for p in anc):
            roles.add("generated")
        svcs = [gate for gate in group["checks"] if gate.get("role") in roles]
        if gpath in selected:
            affected.append(group)
        elif (anc or nested) and svcs:
            affected.append({**group, "checks": svcs})
    return affected


def validate_performance(group: Group) -> None:
    reason = group.get("performance_exception")
    if "performance_exception" in group and (
        not isinstance(reason, str) or not reason.strip()
    ):
        raise ValueError("performance_exception must be a nonblank reviewed reason")
    suites = [gate for gate in group["checks"] if gate.get("role") == "performance"]
    if group.get("language") and not suites and reason is None:
        raise ValueError(
            f"{group['path']}: HE-PERFORMANCE-SUITE: Missing mandatory performance suite; configure a workload and budget "
            "or a reviewed performance_exception"
        )
    for gate in suites:
        if gate.get("parallel", False):
            raise ValueError("Performance suites must run serially")
        if gate.get("report", {}).get("type") not in {
            "performance-junit",
            "performance-dart",
            "performance-xcode",
            "performance-budget",
            "lighthouse-ci",
        }:
            raise ValueError("Performance suite requires a supported native report")


def validate_group(root: Path, group: Group, report_paths: set[Path]) -> int:
    if (
        not isinstance(group, dict)
        or not isinstance(group.get("path"), str)
        or not isinstance(group.get("checks"), list)
    ):
        raise TypeError("Each gate group must contain a path and checks list")
    directory = (root / group["path"]).resolve()
    if not directory.is_relative_to(root.resolve()) or not directory.is_dir():
        raise ValueError(
            f"Gate directory must exist inside the project: {group['path']}"
        )
    if group.get("language") not in {None, "swift", *LANGUAGES.values()}:
        raise ValueError(f"Unsupported package language: {group.get('language')}")
    impact_inputs(group)
    required = {
        "python": {
            "format",
            "lint",
            "complexity",
            "types",
            "annotations",
            "tests",
            "dead-code",
            "duplicates",
            "dependencies",
        },
        "javascript": {
            "format-lint",
            "focused-tests",
            "types",
            "typing-style",
            "tests",
            "dead-code-duplicates",
        },
        "dart": {"format", "types", "tests", "dead-code-duplicates", "boundaries"},
        "swift": {"format-lint", "tests", "duplicates"},
        "deno": {
            "format",
            "lint",
            "types",
            "typing-style",
            "tests",
            "duplicates",
        },
    }.get(group.get("language", ""), set())
    roles = {gate.get("role", "") for gate in group["checks"] if isinstance(gate, dict)}
    if group.get("language") == "dart" and any(
        dart_scan_includes_boundaries(gate) for gate in group["checks"]
    ):
        roles.add("boundaries")
    require_roles(group["path"], required, roles)
    scripts: list[list[str]] = []
    if group.get("language") == "javascript":
        from project_setup import gate_script_arguments, javascript_manager

        javascript_manager(directory)
        scripts = [
            gate_script_arguments(group, gate, directory) for gate in group["checks"]
        ]
    from tool_setup import require_role_tool

    for index, gate in enumerate(group["checks"]):
        command = scripts[index] if scripts else gate["command"]
        require_role_tool(group.get("language", ""), gate, command)
        validate_gate(gate, directory, report_paths, group.get("language"))
    validate_performance(group)
    return len(group["checks"])


def require_roles(
    directory: str, required: set[str], roles: set[str], step: str = ""
) -> None:
    if missing := required - roles:
        where = "the `shared` list" if directory == "shared" else f"package {directory}"
        raise ValueError(
            f"{directory}: missing mandatory checks: {', '.join(sorted(missing))}; "
            + (
                step
                or f"add a gate with each role to {where} in hard-eng.gates.json (package "
                "and secret scan roles: the language template in "
                ".agents/skills/he/templates/; other shared roles: "
                ".agents/skills/he/references/gates.md)"
            )
        )


def validate_manifest_groups(
    root: Path, config: GateConfig, manifests: set[tuple[str, str]]
) -> None:
    from project_setup import workspace_members

    declared = {
        (str(Path(group["path"])), group.get("language")): group
        for group in config["packages"]
    }
    if len(declared) != len(config["packages"]):
        raise ValueError("Package path/language pairs must be unique")
    for path, language in manifests:
        if (path, language) in declared:
            continue
        group = declared.get((path, None))
        test_support = dart_test_support(path, language, config["packages"])
        if group is None:
            raise ValueError(
                f"Supported {language} package is missing from gate configuration: {path}"
                + (
                    "; declare a test-support package without language or sources,"
                    " with lockfile and vulnerability checks"
                    if test_support
                    else "; rerun setup to add its group"
                )
            )
        if group.get("sources") or not (
            test_support or workspace_members(root / path, language)
        ):
            raise ValueError(f"{path}: package language must be {language}")


def has_workflows(root: Path, files: list[Path]) -> bool:
    folder = root / ".github/workflows"
    return folder.is_dir() and any(
        path.parent == folder and path.suffix in {".yml", ".yaml"} for path in files
    )


def validate_required_checks(
    root: Path,
    config: GateConfig,
    listed: list[Path] | None = None,
    starting: bool = False,
    relative: list[str] | None = None,
) -> None:
    files = listed or repository_files(root)
    manifests = package_manifests(root, files)
    validate_manifest_groups(root, config, manifests)
    from coverage_sources import require_listed_sources
    from dependency_graph import require_shared_roles
    from swift_setup import require_swift_groups

    require_swift_groups(root, config, files, relative if listed else None, manifests)
    # Session start keeps its speed: `check` alone judges what this round added.
    require_listed_sources(root, config["packages"], files, python_only=starting)
    basic = not config["packages"] and not manifests
    if basic and starting:
        return
    shared_roles = require_shared_roles(root, config, files, secrets=not basic)
    packages, langs = config["packages"], dict(manifests)
    by_directory = {
        (
            (root / g["path"]).resolve(),
            g.get("language") or langs.get(str(Path(g["path"])), ""),
        ): g
        for g in packages
    }
    for group in packages:
        validate_package_services(
            root,
            group,
            by_directory,
            langs,
            shared_roles,
            packages,
            shared=config["shared"],
        )
    if not starting:
        from gate_hygiene import validate_gate_hygiene

        validate_gate_hygiene(root, config, manifests)


def validate_package_services(
    root: Path,
    group: Group,
    by_directory: dict[tuple[Path, str], Group],
    manifests: dict[str, str],
    shared_roles: set[str],
    package_groups: list[Group] | None = None,
    deno_shared_roles: set[str] | None = None,
    shared: list[Gate] | None = None,
) -> None:
    from dependency_graph import service_grants
    from project_setup import dependency_command

    directory = (root / group["path"]).resolve()
    language = group.get("language") or manifests.get(str(Path(group["path"])), "")
    roles = {gate.get("role", "") for gate in group["checks"]}
    grants = service_grants(
        root,
        group,
        (directory, language, by_directory),
        shared,
        shared_roles,
        deno_shared_roles,
    )
    required = {"lockfiles", "vulnerabilities"}
    if language in LANGUAGES.values():
        required.add("freshness")
    require_roles(group["path"], required, set(grants))
    if language == "python":
        dependency_command(directory, language)  # Raises when no lockfile exists.
    if not group.get("language"):
        return
    require_roles(group["path"], {"security"}, roles | shared_roles)
    if language == "python":
        from python_setup import require_imports

        require_imports(directory, group, roles)
    if language == "javascript":
        from fallow_report import owns_package_fallow

        manifest = read_project_file(directory / "package.json")
        if "check:fallow" in manifest.get("scripts", {}) and not any(
            owns_package_fallow(group, gate, manifest["scripts"], package_groups)
            for gate in group["checks"]
        ):
            raise ValueError(
                "Wire check:fallow into this package's gate with a native fallow report; a separate combined scan does not verify that audit"
            )
        dependencies = {
            **(manifest.get("dependencies") or {}),
            **(manifest.get("devDependencies") or {}),
        }
        required = {"react"} if "react" in dependencies else set()
        required.update(
            role
            for script, role in {
                "build": "build",
                "test:integration": "integration",
                "test:ui": "ui",
                "check:generated": "generated",
            }.items()
            if script in manifest.get("scripts", {})
        )
        require_roles(group["path"], required, roles)


def parse_config(
    content: str, *, require_impact_review: bool = True, root: Path | None = None
) -> GateConfig:
    config: GateConfig = parse_project_text(content, "hard-eng.gates.json", root=root)
    if (
        not isinstance(config, dict)
        or not isinstance(config.get("packages"), list)
        or not isinstance(config.get("shared"), list)
    ):
        raise TypeError(
            "Gate configuration must contain packages and shared lists; rerun the Hard Eng installer to regenerate a retired families configuration from the current templates"
        )
    if require_impact_review and (
        guidance := dependency_review_guidance(config["packages"])
    ):
        raise ValueError(guidance)
    return config


def load_groups(
    root: Path,
    base: str | None = None,
    *,
    dependents: bool = True,
    starting: bool = False,
    workflow_checked: bool = False,
    all_groups: bool = False,
) -> list[Group]:
    from plans import validate_documents

    validate_documents(root)
    config = parse_config(kept_text(root / "hard-eng.gates.json"), root=root)
    if config.get("scan_git_history", True) is not True:
        raise ValueError(
            "HE-NO-SWITCH-OFF: The Git-history secret scan must stay on: remove scan_git_history from hard-eng.gates.json. Move each history finding to an exact line in the root .gitleaksignore (the full check judges each line), or fix it at its cause; never suppress."
        )
    if "browser" in config:
        from browser import browser_roles

        browser_roles(config)
    if "shipping" in config:
        from ci_jobs import load_checked_policy

        load_checked_policy(root, config, workflow_checked)
    elif (records := KEPT.get("records")) is not None:
        records[("policy", str(root))] = None
    raw = project_names(root, listed_names(root))
    listed, names = regular_files(root, gate_input_names(root, raw, starting=starting))
    LISTED[root] = frozenset(raw), generated_sources(root, names)
    try:
        return checked_groups(
            root, config, listed, base, dependents, starting, names, all_groups
        )
    finally:
        del LISTED[root]


def config_groups(config: GateConfig) -> list[Group]:
    return [*config["packages"], {"path": ".", "checks": config["shared"]}]


def checked_groups(
    root: Path,
    config: GateConfig,
    listed: list[Path],
    base: str | None,
    dependents: bool,
    starting: bool,
    names: list[str],
    all_groups: bool = False,
) -> list[Group]:
    validate_file_sizes(root, config.get("file_size_exceptions", {}), (listed, names))
    groups = config_groups(config)
    report_paths: set[Path] = set()
    count = sum(validate_group(root, group, report_paths) for group in groups)
    refuse_ignored_locks(
        root, group_locks(root, groups), LISTED[root][0], ask_git=False
    )
    if not count:
        raise ValueError("No checks configured; verification cannot pass")
    validate_required_checks(root, config, listed, starting, names)
    from gitleaks_scan import new_commits_command

    for gate in config["shared"]:
        if gate.get("role") == "secrets-history":
            gate["command"] = new_commits_command(gate["command"], base)
    selected = groups
    if not all_groups:
        selected = affected_groups(
            root, groups, base, prove_update=True, dependents=dependents
        )
    if (
        all_groups
        or base is None
        or not any(
            g.get("role") == "freshness" for grp in selected for g in grp["checks"]
        )
    ):
        return selected
    from update_gates import without_freshness_for_update

    return without_freshness_for_update(root, base, selected)
