"""Review and traverse explicit package-impact dependencies."""

from __future__ import annotations

import json
from collections import deque
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

    from gate_config import Gate, GateConfig, Group

SOURCE_SUFFIXES = {
    "python": {".py"},
    "javascript": {".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".mts", ".cts"},
    "dart": {".dart"},
    "swift": {".swift"},
    "deno": {".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".mts", ".cts"},
}


def owner_language(by_path: dict[str, Group], name: str) -> str | None:
    matches = [path for path in by_path if Path(name).is_relative_to(path)]
    return by_path[max(matches, key=len)].get("language") if matches else None


def inside(group: Group, folder: Group) -> bool:
    path, parent = PurePosixPath(group["path"]), PurePosixPath(folder["path"])
    return path == parent or parent in path.parents


def related(first: Group, second: Group, reach: dict[str, set[str]]) -> bool:
    return (
        inside(first, second)
        or inside(second, first)
        or second["path"] in reach.get(first["path"], ())
        or first["path"] in reach.get(second["path"], ())
    )


def service_grants(
    root: Path,
    group: Group,
    context: tuple[Path, str, dict[tuple[Path, str], Group]] | None = None,
    shared: Sequence[Gate] | None = None,
    shared_roles: set[str] | None = None,
    deno_roles: set[str] | None = None,
) -> dict[str, list[Gate]]:
    """Validation grants each role from actual gates. Selected groups keep the same gates."""
    from project_files import KEPT

    key = ("service grants", str(root), group["path"], group.get("language", ""))
    cache = KEPT.get("references", {})
    if context is None:
        saved = cache.get(key)
        if isinstance(saved, dict):
            return saved
        return {
            "lockfiles": [
                gate for gate in group["checks"] if gate.get("role") == "lockfiles"
            ]
        }
    from project_setup import workspace_matches, workspace_members
    from swift_setup import parent_groups

    directory, language, by_directory = context
    sources = [group]
    if language == "deno":
        from deno_setup import deno_workspace_matches

        matcher = deno_workspace_matches
        shared_roles = deno_roles if directory == root else None
        shared = [
            gate
            for gate in shared or ()
            if directory == root and gate["command"][:1] == ["deno"]
        ]
    else:
        matcher = workspace_matches
    for owner in directory.parents:
        parent = by_directory.get((owner, language))
        if parent is not None and matcher(
            str(directory.relative_to(owner)), workspace_members(owner, language)
        ):
            sources.append(parent)
    if language == "swift":
        sources.extend(parent_groups(directory, by_directory))
    grants: dict[str, list[Gate]] = {role: [] for role in shared_roles or ()}
    for provider in sources:
        for gate in provider["checks"]:
            grants.setdefault(gate.get("role", ""), []).append(gate)
    for gate in shared or ():
        grants.setdefault(gate.get("role", ""), []).append(gate)
    cache[key] = grants
    return grants


def gate_failed(group: Group, gate: Gate, failed: set[str]) -> bool:
    from gate_times import gate_key
    from project_files import KEPT

    recorded = KEPT.get("references", {}).get(("failed gates",))
    if isinstance(recorded, list):
        return any(group is owner and gate is broken for owner, broken in recorded)
    return gate_key(group, gate, None) in failed


def failed_locks(root: Path, groups: list[Group], failed: set[str]) -> set[str]:
    from process_group import install_key

    if not failed:
        return set()
    broken = {
        id(gate)
        for group in groups
        for gate in group["checks"]
        if gate.get("role") == "lockfiles" and gate_failed(group, gate, failed)
    }
    return {
        install_key(group)
        for group in groups
        if broken
        and any(
            id(gate) in broken
            for gate in service_grants(root, group).get("lockfiles", ())
        )
    }


def setup_block(
    group: Group, gate: Gate, installs: Mapping[str, bool] | None, locks: set[str]
) -> str | None:
    import run_recap
    from process_group import INSTALL_ROLES, install_key

    key = install_key(group)
    if key in locks:
        return run_recap.LOCKFILE
    if installs is None or installs.get(key) is True:
        return None
    if key in installs or any(g.get("role") in INSTALL_ROLES for g in group["checks"]):
        return run_recap.blocked("install", group, gate)
    return None


def independent_tests(
    root: Path | None,
    ordered: list[tuple[Group, Gate]],
    lock: Gate,
    waiting: list[int],
    finished: set[int],
) -> list[int]:
    import os

    if root is not None and not os.environ.get("HARD_ENG_PUSH_REF"):
        kept = [
            i
            for i in waiting
            if ordered[i][1].get("role") in {"lockfiles", "generated", "tests"}
            and all(
                gate is not lock
                for gate in service_grants(root, ordered[i][0]).get("lockfiles", ())
            )
        ]
        from gate_schedule import CI_LEAVES

        # With suites left to CI no tests gate waits here, and a proof still needs the other installs.
        if kept and (
            CI_LEAVES.is_set()
            or any(ordered[i][1].get("role") == "tests" for i in kept)
        ):
            if CI_LEAVES.is_set() and len(kept) < len(waiting):
                print(
                    "Dependency setup failed; of the remaining checks only the other installs and code generation run."
                )
            finished.update(set(waiting).difference(kept))
            return kept
    print("Dependency setup failed; remaining checks were not run.")
    return []


def child_groups(group: Group, role: str | None, groups: list[Group]) -> list[Group]:
    """Groups below this one in its language that have a gate of the same role."""
    return [
        child
        for child in groups
        if child["path"] != group["path"]
        and (group["path"] == "." or Path(child["path"]).is_relative_to(group["path"]))
        and child.get("language") == group.get("language")
        and any(check.get("role") == role for check in child["checks"])
    ]


def nested_package_patterns(
    group: Group, groups: list[Group], role: str = "types"
) -> frozenset[str]:
    children = list(child_groups(group, role, groups))
    if group.get("language") == "javascript" and role == "dead-code-duplicates":
        children.extend(
            child
            for child in groups
            if child["path"] != group["path"]
            and child.get("language") == "deno"
            and (
                group["path"] == "."
                or Path(child["path"]).is_relative_to(group["path"])
            )
        )
    return frozenset(
        f"{PurePosixPath(child['path']).relative_to(group['path'])}/**"
        for child in children
    )


def impact_inputs(group: Group) -> list[PurePosixPath]:
    inputs = group.get("impact_inputs", [])
    if not isinstance(inputs, list) or any(
        not isinstance(value, str)
        or not value.strip()
        or value.strip("./") == ""
        or PurePosixPath(value).is_absolute()
        or PureWindowsPath(value).drive
        or ".." in PurePosixPath(value).parts
        or any(mark in value for mark in "*?[]\\")
        for value in inputs
    ):
        raise ValueError(
            "impact_inputs must list explicit repository-relative files or directory "
            "prefixes without globs or parent traversal"
        )
    return [PurePosixPath(value) for value in inputs]


NON_JS_LANGUAGES = frozenset({"python", "dart", "swift", "deno", "rust"})


def _duplicate_items(items: list[str]) -> list[str]:
    seen: set[str] = set()
    duplicates: list[str] = []
    for item in items:
        if item in seen and item not in duplicates:
            duplicates.append(item)
        seen.add(item)
    return duplicates


def _validate_group_depends_on(group: Group, known_paths: set[str]) -> str | None:
    path = group["path"]
    deps = group["depends_on"]
    if not isinstance(deps, list) or not all(isinstance(dep, str) for dep in deps):
        return f"{path}: `depends_on` must be a list of package paths"
    if path in deps:
        return (
            f"{path}: `depends_on` cannot list itself (`{path}`); "
            f"remove `{path}` from `depends_on`"
        )
    if duplicates := _duplicate_items(deps):
        listed = ", ".join(f"`{dep}`" for dep in duplicates)
        return (
            f"{path}: duplicate entries in `depends_on`: {listed}; "
            "list each dependency once"
        )
    if unknown := [dep for dep in deps if dep not in known_paths]:
        listed = ", ".join(f"`{dep}`" for dep in unknown)
        return (
            f"{path}: unknown `depends_on` target: {listed}; "
            "list only declared package paths in hard-eng.gates.json"
        )
    return None


def _validate_declared_depends_on(packages: list[Group]) -> str | None:
    known_paths = {
        group["path"]
        for group in packages
        if isinstance(group, dict) and isinstance(group.get("path"), str)
    }
    for group in packages:
        if (
            isinstance(group, dict)
            and "depends_on" in group
            and (problem := _validate_group_depends_on(group, known_paths))
        ):
            return problem
    return None


def _pop_scc(
    root: str,
    stack: list[str],
    on_stack: set[str],
    component_id: int,
    scc_of: dict[str, int],
) -> list[str]:
    members: list[str] = []
    while True:
        member = stack.pop()
        on_stack.remove(member)
        scc_of[member] = component_id
        members.append(member)
        if member == root:
            return members


def _tarjan_visit(
    start: str,
    edges: dict[str, list[str]],
    index: dict[str, int],
    lowlink: dict[str, int],
    stack: list[str],
    on_stack: set[str],
    scc_of: dict[str, int],
    components: list[list[str]],
) -> None:
    index[start] = lowlink[start] = len(index)
    stack.append(start)
    on_stack.add(start)
    frames: list[tuple[str, list[str], int]] = [(start, edges.get(start, []), 0)]
    while frames:
        node, neighbors, pos = frames[-1]
        if pos < len(neighbors):
            frames[-1] = (node, neighbors, pos + 1)
            nxt = neighbors[pos]
            if nxt not in index:
                index[nxt] = lowlink[nxt] = len(index)
                stack.append(nxt)
                on_stack.add(nxt)
                frames.append((nxt, edges.get(nxt, []), 0))
            elif nxt in on_stack and index[nxt] < lowlink[node]:
                lowlink[node] = index[nxt]
        else:
            frames.pop()
            if frames:
                parent = frames[-1][0]
                lowlink[parent] = min(lowlink[parent], lowlink[node])
            if lowlink[node] == index[node]:
                components.append(
                    _pop_scc(node, stack, on_stack, len(components), scc_of)
                )


def _tarjan_sccs(
    edges: dict[str, list[str]],
) -> tuple[dict[str, int], list[list[str]]]:
    """Iterative Tarjan strongly connected components in O(V + E) time."""
    index: dict[str, int] = {}
    lowlink: dict[str, int] = {}
    stack: list[str] = []
    on_stack: set[str] = set()
    scc_of: dict[str, int] = {}
    components: list[list[str]] = []
    for node in edges:
        if node not in index:
            _tarjan_visit(
                node, edges, index, lowlink, stack, on_stack, scc_of, components
            )
    return scc_of, components


def _non_js_cycle_guidance(packages: list[Group]) -> str | None:
    languages_by_path: dict[str, set[str | None]] = {}
    edges: dict[str, list[str]] = {}
    for group in packages:
        path = group["path"]
        languages_by_path.setdefault(path, set()).add(group.get("language"))
        edges.setdefault(path, []).extend(group["depends_on"])
    non_js = {
        path
        for path, languages in languages_by_path.items()
        if languages and languages <= NON_JS_LANGUAGES
    }
    if len(non_js) < 2:
        return None
    non_js_edges = {
        path: list(dict.fromkeys(dep for dep in edges.get(path, ()) if dep in non_js))
        for path in non_js
    }
    _, components = _tarjan_sccs(non_js_edges)
    cycled = sorted(
        member
        for component in components
        if len(component) >= 2
        for member in component
    )
    if not cycled:
        return None
    return (
        "Non-JavaScript packages cannot form a `depends_on` cycle: "
        + ", ".join(f"`{path}`" for path in cycled)
        + ". Break the cycle by replacing a reverse edge with `impact_inputs` "
        "naming the shared files."
    )


def _outside_cycle_guidance(packages: list[Group]) -> str | None:
    edges: dict[str, list[str]] = {}
    for group in packages:
        edges.setdefault(group["path"], []).extend(group["depends_on"])
    scc_of, components = _tarjan_sccs(edges)
    cycled_sccs = {
        component_id
        for component_id, component in enumerate(components)
        if len(component) >= 2
    }
    if not cycled_sccs:
        return None
    entries = [
        f"`{group['path']}` -> `{dependency}`"
        for group in packages
        for dependency in group["depends_on"]
        if (dep_scc := scc_of.get(dependency)) in cycled_sccs
        and scc_of.get(group["path"]) != dep_scc
    ]
    if not entries:
        return None
    return (
        "These packages depend on a member of a dependency cycle they are not "
        "part of, so every change in that cycle checks them: "
        + ", ".join(entries)
        + ". Replace each edge with `impact_inputs` naming the files the package "
        "reads from that member."
    )


def dependency_review_guidance(packages: list[Group]) -> str | None:
    if len(packages) >= 2:
        missing = [group["path"] for group in packages if "depends_on" not in group]
        if missing:
            return (
                "Review `depends_on` in hard-eng.gates.json for "
                + ", ".join(missing)
                + "; list direct internal dependencies, including root "
                "packages that supply shared lockfiles or tools. Use [] only after "
                "review confirms none."
            )
    if declared_problem := _validate_declared_depends_on(packages):
        return declared_problem
    if len(packages) < 2:
        return None
    return _non_js_cycle_guidance(packages) or _outside_cycle_guidance(packages)


def _walk_edges(edges: dict[str, set[str]], direct: Iterable[str]) -> set[str]:
    seen: set[str] = set()
    pending = list(direct)
    while pending:
        if (node := pending.pop()) not in seen:
            seen.add(node)
            pending.extend(edges.get(node, ()))
    return seen


def _reachable_edges(edges: dict[str, set[str]]) -> dict[str, set[str]]:
    return {start: _walk_edges(edges, direct) for start, direct in edges.items()}


def _package_edges(packages: list[Group]) -> dict[str, set[str]]:
    edges: dict[str, set[str]] = {}
    for group in packages:
        edges.setdefault(group["path"], set()).update(group["depends_on"])
    return edges


def reachable(packages: list[Group]) -> dict[str, set[str]]:
    return _reachable_edges(_package_edges(packages))


def reachable_from(packages: list[Group], direct: Sequence[str]) -> set[str]:
    return _walk_edges(_package_edges(packages), direct) if direct else set()


def expand_dependents(
    packages: list[Group], by_path: dict[str, Group], selected: set[str]
) -> set[str]:
    dependents: dict[str, list[str]] = {name: [] for name in by_path}
    for group in packages:
        for dependency in group["depends_on"]:
            if dependency not in by_path:
                raise ValueError(f"Unknown package dependency: {dependency}")
            dependents[dependency].append(group["path"])
    pending = deque(selected)
    while pending:
        for dependent in dependents[pending.popleft()]:
            if dependent not in selected:
                selected.add(dependent)
                pending.append(dependent)
    return selected


def cycle_members(
    packages: list[Group], by_path: dict[str, Group], selected: set[str]
) -> set[str]:
    """Selected packages plus the ones they share a cycle with, as Fallow coverage needs."""
    if any("depends_on" not in group for group in packages):
        return selected
    reached = expand_dependents(packages, by_path, set(selected))
    return {
        path
        for path in reached
        if selected & expand_dependents(packages, by_path, {path})
    }


def is_workflow(name: str) -> bool:
    if ".github" not in name:
        return False
    path = PurePosixPath(name)
    return path.parent == PurePosixPath(".github/workflows") and path.suffix in {
        ".yml",
        ".yaml",
    }


DOCS_ROLES = frozenset(("secrets-files", "secrets-history", "workflows", "ci-security"))


def shared_only(shared: Group, names: set[str]) -> Group:
    """No package reads the change; workflow edits still need workflow linting."""
    roles = {"secrets-files", "secrets-history"}
    if any(name.startswith(".github/workflows/") for name in names):
        print("No package reads this change; running workflow and secret checks.")
        roles |= DOCS_ROLES
    else:
        print("No package reads this change; running the secret scan only.")
    checks = [gate for gate in shared["checks"] if gate.get("role") in roles]
    return {**shared, "checks": checks}


def started_tool(command: list[str]) -> str:
    """The tool a command starts: the first word of an `sh -c` or `bash -c` script, read as the shell reads it, and `bun` for `bunx`."""
    name = Path(command[0]).name
    if name in {"sh", "bash"} and command[1:2] == ["-c"] and command[2:3]:
        import shlex

        script = command[2].replace("\\\r\n", "").replace("\\\n", "")
        lexer = shlex.shlex(script, posix=True, punctuation_chars=True)
        try:
            first = next(iter(lexer), name)
        except ValueError:
            first = name
        name = Path(first).name
    return "bun" if name == "bunx" else name


def shared_for(
    root: Path, groups: list[Group], names: set[str], base: str
) -> list[Group]:
    """No package reads the change: documentation, and a debt record whose shared gate lines did not change, keep the secret scan alone; any other file runs every shared check, after each package install whose first word names a tool that a shared check starts, directly or through `sh -c`, `bash -c`, `bunx` or `bun x`, so a shared `uv run` finds what `uv sync` installs; an install that starts through a shell matches nothing."""
    from debt import shared_names
    from plans import is_documentation, is_plan_capture, plan_folders

    folders = plan_folders(root)
    if all(
        is_documentation(Path(name))
        or is_plan_capture(name, folders)
        or is_workflow(name)
        for name in shared_names(root, base, names)
    ):
        return [shared_only(groups[-1], names)]
    print("No package reads this change; running the shared checks.")
    tools = {started_tool(gate["command"]) for gate in groups[-1]["checks"]}
    tools -= {"sh", "bash"}
    installs: list[Group] = [
        {**group, "checks": setup}
        for group in groups[:-1]
        if (
            setup := [
                gate
                for gate in group["checks"]
                if gate.get("role") == "lockfiles"
                and Path(gate["command"][0]).name in tools
            ]
        )
    ]
    return [*installs, groups[-1]]


def gate_entries(text: str | None) -> tuple[dict[str, str], list[tuple[str, str]]]:
    """Each setting and each package entry of a gates file, as text that ignores key order."""
    from gate_config import parse_config

    config = parse_config(text or "", require_impact_review=False)
    settings = {
        key: json.dumps(value, sort_keys=True)
        for key, value in config.items()
        if key != "packages"
    }
    return settings, [
        (f"{group['path']}", json.dumps(group, sort_keys=True))
        for group in config["packages"]
    ]


def changed_entries(root: Path, base: str) -> set[str] | str:
    """The packages whose own gates file entries changed, or why every package must be checked."""
    from gate_config import GateConfig
    from project_files import git_file, kept_text

    name = "hard-eng.gates.json"
    unreadable = (KeyError, OSError, TypeError, ValueError)
    try:
        settings_before, before = gate_entries(git_file(root, base, name))
    except unreadable:
        return f"{name} cannot be read at the base."
    try:
        settings, after = gate_entries(kept_text(root / name))
    except unreadable:
        return f"{name} cannot be read."
    keys = settings_before.keys() | settings.keys()
    if moved := [k for k in keys if settings_before.get(k) != settings.get(k)]:
        return f"{name} changes a setting of every package: {', '.join(sorted(moved))}."
    if unknown := keys - GateConfig.__annotations__.keys():
        return f"{name} holds a setting with no package scope: {', '.join(sorted(unknown))}."
    old, new = dict(before), dict(after)
    if gone := old.keys() - new.keys():
        return f"{name} no longer lists {', '.join(sorted(gone))}."
    changed = {path for path, entry in after if old.get(path) != entry}
    same_order = [path for path, _ in after if path in old] == [p for p, _ in before]
    if not changed or not same_order or len(new) != len(after):
        return f"{name} changes how every package is checked."
    return changed


def readers_above(by_path: dict[str, Group], name: str, nearest: str) -> set[str]:
    """A file of another language than its group is also read by the nearest group above it of its own."""
    suffix = Path(name).suffix
    nearest_language = by_path[nearest].get("language")
    if nearest_language and suffix in SOURCE_SUFFIXES.get(nearest_language, ()):
        return set()
    languages = {key for key, kinds in SOURCE_SUFFIXES.items() if suffix in kinds}
    if not languages or nearest_language in languages:
        return set()
    above = [
        path
        for path, group in by_path.items()
        if group.get("language") in languages
        and path != nearest
        and Path(nearest).is_relative_to(path)
    ]
    return {max(above, key=len)} if above else set()


def biome_children(
    root: Path,
    group: Group,
    gate: Gate,
    groups: list[Group],
    all_groups: list[Group] | None = None,
) -> tuple[Path, ...]:
    command = gate["command"]
    language = group.get("language")
    if language == "deno" and gate.get("role") == "typing-style":
        base = (root / group["path"]).resolve()
        return tuple(
            root / child["path"]
            for child in (groups if all_groups is None else all_groups)
            if child["path"] != group["path"]
            and child.get("language") in {"deno", "javascript"}
            and (root / child["path"]).resolve().is_relative_to(base)
        )
    if (
        language != "javascript"
        or gate.get("role") not in {"format-lint", "focused-tests", "typing-style"}
        or gate.get("report")
        or command[:2] not in (["biome", "ci"], ["biome", "lint"])
        or "." not in command
        or any(
            arg not in {".", "--error-on-warnings"} and not arg.startswith("--only=")
            for arg in command[2:]
        )
    ):
        return ()
    base = (root / group["path"]).resolve()
    js_children = (
        [
            root / child["path"]
            for child in child_groups(group, gate.get("role"), groups)
            if any(
                check.get("role") == gate.get("role") and check["command"] == command
                for check in child["checks"]
            )
        ]
        if group["path"] == "."
        else []
    )
    deno_children = [
        root / child["path"]
        for child in (groups if all_groups is None else all_groups)
        if child["path"] != group["path"]
        and child.get("language") == "deno"
        and (root / child["path"]).resolve().is_relative_to(base)
    ]
    return tuple(dict.fromkeys((*js_children, *deno_children)))


def require_shared_roles(
    root: Path, config: GateConfig, files: list[Path], secrets: bool
) -> set[str]:
    """Files decide the mandatory shared roles; a gate that names a role's tool fills it."""
    from gate_config import has_workflows, require_roles
    from project_setup import (
        is_deployment_file,
        project_shell_scripts,
        require_listed_shell_scripts,
    )
    from tool_setup import ROLE_TOOLS, require_role_tool

    required = {"secrets-files", "secrets-history"} if secrets else set()
    if has_workflows(root, files):
        required.update({"workflows", "ci-security"})
    if next(project_shell_scripts(root, files), None) is not None:
        required.add("shell")
    if any(is_deployment_file(path) for path in files):
        required.add("deployment")
    roles = {gate.get("role", "") for gate in config["shared"]}
    for gate in config["shared"]:
        command = gate["command"]
        require_role_tool("shared", gate, command)
        roles.update(
            role
            for role, tool in ROLE_TOOLS["shared"].items()
            if Path(command[0]).name == tool[0]
        )
        if Path(command[0]).name == "trivy" and "config" in command[1:]:
            roles.add("deployment")
    require_roles("shared", required, roles)
    require_listed_shell_scripts(root, files, config["shared"])
    return roles
