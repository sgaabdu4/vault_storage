"""What `--gate` runs: the one gate that its name picks, with the installs that it needs, and the refusal of a gate that reads coverage: only the whole check runs the tests gates that write it, in their order and with their test filters."""

import io
from contextlib import redirect_stdout
from pathlib import Path, PurePosixPath

import ci_jobs
import gate_config
import process_group
from gate_config import Gate, Group
from gate_schedule import STATIC_RUN, reads_coverage
from process_group import (
    INSTALL_ROLES,
    _is_shared,
    _package_prereq,
    _qualified_gate,
    gate_selector,
)
from reports import quick_groups

PROJECT_FLAGS = {"--project", "--directory", "--cwd", "-C"}
LAUNCHER_SUBCOMMANDS = {"run", "x", "exec"}
LAUNCHER_VALUE_FLAGS = (
    {"--with", "--with-editable", "--with-requirements", "--python", "-p"}
    | {"--group", "--only-group", "--extra", "--package", "--upgrade-package"}
    | {"--refresh-package", "--from", "--env-file", "--config-file"}
)


def refuse_reader(
    root: Path,
    name: str,
    languages: ci_jobs.LanguageFilter,
    mode: tuple[bool, bool, bool],
) -> None:
    """Refuse `--gate` of a gate that reads coverage in this run, with the whole-check command that runs it; the name resolves as the run resolves it, through the language filter, the quick or static selection and the selector, and a name that is not one gate is left to the run's selector. It counts no install as done, so a lockfiles or generated gate with a coverage report is refused even where the quick run would skip it as installed."""
    quick, static, combined = mode
    try:
        config = gate_config.parse_config(
            gate_config.kept_text(root / "hard-eng.gates.json")
        )
        every = gate_config.config_groups(config)
        ci_owned = process_group.leaves_full_check_to_ci(root, quick, False, None, name)
        with redirect_stdout(io.StringIO()):
            chosen = ci_jobs.language_groups(every, languages, config["packages"])
            selection = quick_groups(
                root, chosen, quick, frozenset(), static, ci_owned, combined
            )
        kept = process_group.select_gate(selection, name, None, config["packages"])
    except ValueError:
        return
    for group in kept:
        for gate in group["checks"]:
            if reads_coverage(gate) and not STATIC_RUN.is_set():
                ci = process_group.leaves_full_check_to_ci(root, False, False, None)
                whole = process_group.replay([], ci)
                raise ValueError(
                    f"--gate {group['path']}/{gate['name']} reads the coverage that "
                    "the tests gates of the whole check write, so only the whole "
                    f"check judges it. Run `{whole}`."
                )


def _shared_project_path(hit_gate: Gate) -> PurePosixPath:
    args, index, seen_sub = hit_gate["command"][1:], 0, False
    while index < len(args):
        arg = args[index]
        if arg == "--":
            break
        if not arg.startswith("-"):
            if not seen_sub and arg in LAUNCHER_SUBCOMMANDS:
                seen_sub, index = True, index + 1
                continue
            break
        flag, eq, value = arg.partition("=")
        if flag in PROJECT_FLAGS:
            if eq and value:
                return PurePosixPath(value)
            if not eq and index + 1 < len(args) and args[index + 1]:
                return PurePosixPath(args[index + 1])
            break
        index += 2 if not eq and flag in LAUNCHER_VALUE_FLAGS else 1
    return PurePosixPath(".")


def _transitive_deps(groups: list[Group], hit_group: Group) -> set[str]:
    direct = hit_group.get("depends_on", ())
    if not direct:
        return set()
    from dependency_graph import reachable_from

    return reachable_from([g for g in groups if "depends_on" in g], direct)


def _shared_owner(
    groups: list[Group], tool: str, target: PurePosixPath
) -> PurePosixPath | None:
    if not tool:
        return None
    above = {target, *target.parents}
    found = [
        p
        for g in groups
        if not _is_shared(g)
        and (p := PurePosixPath(g["path"])) in above
        and any(
            c.get("role") == "lockfiles" and Path(c["command"][0]).name == tool
            for c in g["checks"]
        )
    ]
    return max(found, key=lambda p: len(p.parts)) if found else None


def pick_named_gate(
    groups: list[Group], name: str, all_groups: list[Group] | None = None
) -> list[Group]:
    matches: list[tuple[int, Group, Gate]] = [
        (i, g, c)
        for i, g in enumerate(groups)
        for c in g["checks"]
        if name in {c["name"], f"{g['path']}/{c['name']}", _qualified_gate(g, c)}
    ]
    if not matches:
        all_names = ", ".join(
            gate_selector(g, c, groups) for g in groups for c in g["checks"]
        )
        raise ValueError(
            f"Unknown gate: {name}. Available gates: {all_names or 'none'}"
        )
    if len(matches) > 1:
        names = ", ".join(gate_selector(g, c, groups) for _, g, c in matches)
        raise ValueError(
            f"Gate {name} matches multiple gates: {names}; pass one of those selectors."
        )
    hit_i, hit_g, hit_c = matches[0]
    home, is_shared = PurePosixPath(hit_g["path"]), _is_shared(hit_g)
    tool = Path(hit_c["command"][0]).name if is_shared else ""
    tool = "" if tool in {"sh", "bash"} else tool
    owner = (
        _shared_owner(groups, tool, _shared_project_path(hit_c)) if is_shared else None
    )
    deps = (
        set()
        if is_shared or hit_c.get("role") == "lockfiles"
        else _transitive_deps(groups if all_groups is None else all_groups, hit_g)
    )
    result: list[Group] = []
    for i, g in enumerate(groups):
        kept: list[Gate]
        if i == hit_i:
            prereqs = () if hit_c.get("role") == "lockfiles" else INSTALL_ROLES
            kept = [c for c in g["checks"] if c is hit_c or c.get("role") in prereqs]
        elif is_shared:
            kept = (
                [
                    c
                    for c in g["checks"]
                    if c.get("role") == "lockfiles"
                    and Path(c["command"][0]).name == tool
                ]
                if owner is not None
                and not _is_shared(g)
                and PurePosixPath(g["path"]) == owner
                else []
            )
        else:
            kept = [
                c
                for c in g["checks"]
                if _package_prereq(c, g, hit_g, hit_c, home, deps)
            ]
        if kept:
            result.append({**g, "checks": kept})
    return result
