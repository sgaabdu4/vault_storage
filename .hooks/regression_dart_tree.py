"""What the pre-fix tree of a Dart regression test needs from the checkout: package files and generated code (#1474)."""

import json
import re
import subprocess
from collections.abc import Callable, Iterator
from pathlib import Path, PurePosixPath
from urllib.parse import unquote

from dart_test_report import start_error
from process_group import run_in_group
from regression_commands import git_env, test_env
from tool_setup import managed_command

type Copy = Callable[[str], None]

PACKAGE_FILES = ("package_config.json", "package_graph.json")


def _git_files(checkout: Path, *args: str) -> list[str]:
    done = subprocess.run(
        ["git", "-c", "core.quotepath=off", "ls-files", "-z", *args],
        cwd=checkout,
        env=git_env(),
        capture_output=True,
        text=True,
        errors="replace",
        check=False,
    )
    return [n for n in done.stdout.split("\0") if n] if done.returncode == 0 else []


def _same_l10n(root: Path, tree: Path, folder: PurePosixPath) -> bool:
    import yaml

    from dart_boundaries import localization_arbs, localization_template
    from ship_actions import _same_bytes

    config = (folder / "l10n.yaml").as_posix()
    options = yaml.safe_load(_read(root / config))
    template = localization_template(options)
    ours = localization_arbs(root / folder, options)
    theirs = localization_arbs(tree / folder, options)
    return (
        _same_bytes(root / config, tree / config)
        and template is not None
        and _same_bytes(root / folder / template, tree / folder / template)
        and [arb.name for arb in ours] == [arb.name for arb in theirs]
        and all(map(_same_bytes, ours, theirs))
    )


def _generate(
    name: str, cmd: list[str], tree: Path, cwd: Path, timeout: float
) -> str | None:
    try:
        done = run_in_group(
            cmd,
            cwd=cwd,
            env=test_env(tree),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=timeout,
            errors="replace",
        )
    except subprocess.TimeoutExpired:
        return f"{name} did not finish within {timeout:.0f} s"
    except OSError as error:
        return f"{name} could not start: {error}"
    if not done.returncode:
        return None
    reason = start_error(done.stdout or "") or "no output"
    return f"{name} failed (exit {done.returncode}): {reason}"


def _build_runner(
    root: Path, tree: Path, home: PurePosixPath, outputs: list[str]
) -> list[str] | str:
    top, current = tree.resolve(), (tree / home).resolve()
    while not (current / ".dart_tool/package_config.json").is_file():
        if current == top:
            return f"`{home}` has no `.dart_tool/package_config.json`"
        current = current.parent
    config = current / ".dart_tool/package_config.json"
    try:
        packages = json.loads(config.read_text())["packages"]
        uri = next(p["rootUri"] for p in packages if p["name"] == "build_runner")
    except (OSError, ValueError, LookupError, TypeError, StopIteration):
        uri = None
    if not isinstance(uri, str):
        return f"`{config.relative_to(top)}` has no build_runner"
    folder = config.parent / unquote(uri.removeprefix("file://"))
    filters = [f"--build-filter={PurePosixPath(o).relative_to(home)}" for o in outputs]
    script = folder / "bin/build_runner.dart"
    dart = managed_command(["dart"], root / home)
    return [*dart, f"--packages={config}", str(script), "build", *filters]


def _read(path: Path) -> str:
    try:
        return path.read_text(errors="replace")
    except OSError:
        return ""


def _home(tree: Path, path: PurePosixPath) -> PurePosixPath:
    return next(
        (p for p in path.parents if (tree / p / "pubspec.yaml").is_file()),
        PurePosixPath(),
    )


def _is_part(directive: re.Match[str]) -> bool:
    return directive.group(0).lstrip().startswith("part")


def _part_of(directive: re.Match[str]) -> bool:
    return _is_part(directive) and not directive.group(1).strip().startswith(("'", '"'))


def _links(
    tree: Path, present: list[str]
) -> tuple[dict[str, str], dict[str, list[str]], dict[str, set[str]]]:
    """Each missing output that a Dart file of the tree takes as a part, with that file; the project files that each such file imports, exports or takes as a part that the tree holds; and the files that each file only exports."""
    from ship_actions import DIRECTIVE, PACKAGE_NAME, QUOTED, dart_target

    names: dict[PurePosixPath, tuple[str, str] | None] = {}
    needs: dict[str, str] = {}
    uses: dict[str, list[str]] = {}
    shown: dict[str, set[str]] = {}
    for rel in present:
        path = PurePosixPath(rel)
        home = _home(tree, path)
        if home not in names:
            hit = PACKAGE_NAME.search(_read(tree / home / "pubspec.yaml"))
            names[home] = (home.as_posix(), hit.group(1)) if hit else None
        found: dict[str, list[str]] = {"part": [], "import": [], "export": []}
        for directive in DIRECTIVE.finditer(_read(tree / rel)):
            if _part_of(directive):
                continue
            kind = directive.group(0).split()[0]
            for uri in QUOTED.findall(directive.group(1)):
                if target := dart_target(uri, path.parent.as_posix(), names[home]):
                    found[kind].append(target)
        held = [part for part in found["part"] if (tree / part).exists()]
        needs.update((part, rel) for part in found["part"] if part not in held)
        uses[rel] = [*found["import"], *found["export"], *held]
        shown[rel] = set(found["export"]).difference(found["import"])
    return needs, uses, shown


def _reached(source: str, uses: dict[str, list[str]]) -> Iterator[str]:
    """The source, then each project file that it reaches through `uses`, to the end."""
    order, seen = [source], {source}
    for rel in order:
        yield rel
        for name in uses.get(rel, ()):
            if name not in seen:
                seen.add(name)
                order.append(name)


def _copyable(
    root: Path, tree: Path, rel: str, sources: Iterator[str], equal: dict[str, bool]
) -> bool:
    """The checkout's output is a part of its source, and its package's build settings and each file in `sources` are the same in both; `equal` keeps each file's answer."""
    from ship_actions import _same_bytes

    def same(name: str) -> bool:
        if name not in equal:
            equal[name] = _same_bytes(root / name, tree / name) or not (
                (root / name).exists() or (tree / name).exists()
            )
        return equal[name]

    home = _home(tree, PurePosixPath(rel))
    settings = [(home / name).as_posix() for name in ("pubspec.yaml", "build.yaml")]
    return (
        _is_part_file(root / rel)
        and all(map(same, settings))
        and all(map(same, sources))
    )


def _nested(tree: Path, own: PurePosixPath, rel: str) -> bool:
    home = _home(tree, PurePosixPath(rel))
    return home != own and home.is_relative_to(own)


def _unnamed(
    root: Path,
    path: PurePosixPath,
    home: PurePosixPath,
    links: tuple[set[str], dict[str, set[str]]],
) -> bool | None:
    """False when `<stem>.dart` of the tree drives the output, True when no file of the tree or the checkout drives it, None when it is skipped: under a dot folder, or its source came with the fix. A file that only exports the output does not drive it."""
    if _dots(path) < 2:
        return None if _dotted(path, home) else True
    known, shown = links
    stem = (path.parent / f"{path.name.partition('.')[0]}.dart").as_posix()
    if stem in known and path.as_posix() not in shown.get(stem, ()):
        return False
    if stem not in known and (root / stem).exists():
        return None
    return None if _dotted(path, home) else True


def _dotted(path: PurePosixPath, home: PurePosixPath) -> bool:
    return any(part.startswith(".") for part in path.relative_to(home).parent.parts)


def _dots(path: PurePosixPath) -> int:
    return path.name.lstrip(".").count(".")


def _is_part_file(path: Path) -> bool:
    from ship_actions import DIRECTIVE

    return any(map(_part_of, DIRECTIVE.finditer(_read(path))))


def _written(
    root: Path, home: PurePosixPath, graphs: dict[PurePosixPath, set[str] | None]
) -> set[str] | None:
    """The files that build_runner last wrote into the source of the checkout's package at `home`, from its asset graph; None when the graph is missing or has another shape."""
    if home not in graphs:
        found: set[str] = set()
        written: set[str] | None = found
        try:
            graph = json.loads(_read(root / home / ".dart_tool/build/asset_graph.json"))
            ids, state = graph["ids"], graph["buildState"]
            results = dict(zip(state[0::2], state[1::2], strict=True))
            for key in ("buildStepResults", "postProcessResults"):
                for step in results[key][1::2]:
                    fields = dict(zip(step[0::2], step[1::2], strict=True))
                    if fields["inArtifactTree"] is False:
                        found.update(
                            (home / ids[n].partition("|")[2]).as_posix()
                            for n in fields["outputs"]
                        )
        except (ValueError, LookupError, TypeError, AttributeError):
            written = None
        graphs[home] = written
    return graphs[home]


def _ignored_outputs(
    root: Path,
    tree: Path,
    own: PurePosixPath,
    links: tuple[dict[str, str], dict[str, set[str]]],
    known: set[str],
    copy: Copy,
    deferred: list[str],
) -> tuple[
    dict[PurePosixPath, bool], dict[PurePosixPath, list[str]], set[str], set[str]
]:
    """Copy each ignored gen-l10n output whose files match, and each one-dot file that a readable build record does not list; return each gen-l10n folder with whether it matches, the outputs that no `part` line names to make in each package, those of them with no `<stem>.dart` in the tree or the checkout, which another tool may have written, and those of them that no readable build record lists, which the tree gets as a copy when no build writes them."""
    from generated_marks import (
        LocalizationOutput,
        default_localization_output,
        localization_output,
    )

    mains: dict[Path, LocalizationOutput] = {}
    l10n: dict[PurePosixPath, bool] = {}
    make: dict[PurePosixPath, list[str]] = {}
    loose: set[str] = set()
    inputs: set[str] = set()
    graphs: dict[PurePosixPath, set[str] | None] = {}
    sets = (loose, inputs, deferred)
    needs, shown = links
    pattern = (own / "*.dart").as_posix()
    ignored = ("--others", "--ignored", "--exclude-standard", "--", pattern)
    for rel in _git_files(root, *ignored):
        path = PurePosixPath(rel)
        if (tree / rel).exists() or rel in needs or _nested(tree, own, rel):
            continue
        package = localization_output(root, rel, mains)
        if package is not None:
            folder = PurePosixPath(package.relative_to(root).as_posix())
            if not (tree / folder / "l10n.yaml").is_file():
                continue
            if folder not in l10n:
                l10n[folder] = _same_l10n(root, tree, folder)
            if l10n[folder]:
                copy(rel)
            continue
        home = _home(tree, path)
        unnamed = _unnamed(root, path, home, (known, shown))
        if unnamed is None or default_localization_output(root, rel):
            continue
        if unnamed and not _undriven(
            root, rel, _decided(root, tree, path, home, graphs), copy, sets
        ):
            continue
        make.setdefault(home, []).append(rel)
    return l10n, make, loose, inputs


def _decided(
    root: Path,
    tree: Path,
    path: PurePosixPath,
    home: PurePosixPath,
    graphs: dict[PurePosixPath, set[str] | None],
) -> set[str] | None:
    """What the build record lists for the package of `path`; with no readable record, nothing for a one-dot file of a package that uses no builder, else None."""
    written = _written(root, home, graphs)
    if written is None and _dots(path) < 2 and not _uses_builder(root, tree, home):
        return set()
    return written


def _undriven(
    root: Path,
    rel: str,
    written: set[str] | None,
    copy: Copy,
    sets: tuple[set[str], set[str], list[str]],
) -> bool:
    """Copy a one-dot library that no file drives and that a readable build record does not list, and give False; keep a one-dot library with no readable record for a build that only a test that needs it starts, and give False; skip a one-dot part that no readable record lists, and give False; else add the file to the outputs that need a full build, and to the inputs when it is a library that no readable record lists, and give True. A file that starts with `part of` is a part, never an input."""
    loose, inputs, deferred = sets
    listed = written is not None and rel in written
    library = not listed and not _is_part_file(root / rel)
    if _dots(PurePosixPath(rel)) < 2 and not listed:
        if library and written is not None:
            copy(rel)
        elif library:
            deferred.append(rel)
        return False
    loose.add(rel)
    if library:
        inputs.add(rel)
    return True


def _copy_missing(tree: Path, rels: set[str], copy: Copy) -> None:
    for rel in sorted(rels):
        if not (tree / rel).exists():
            copy(rel)


def _build(
    root: Path,
    tree: Path,
    home: PurePosixPath,
    outputs: list[str],
    present: list[str],
    timeout: float,
    needed: bool,
) -> str | None:
    """Run build_runner for `outputs` of the package at `home`, or for the whole package when `outputs` is empty, and put back each output of the tree that it deletes; a package with no build_runner is refused only when an output is `needed`."""
    cmd = _build_runner(root, tree, home, sorted(outputs))
    if isinstance(cmd, str):
        return cmd if needed else None
    held = {
        rel: (tree / rel).read_bytes()
        for rel in present
        if PurePosixPath(rel).is_relative_to(home) and (tree / rel).is_file()
    }
    problem = _generate("build_runner", cmd, tree, tree / home, timeout)
    for rel, data in held.items():
        if not (tree / rel).exists():
            (tree / rel).parent.mkdir(parents=True, exist_ok=True)
            (tree / rel).write_bytes(data)
    return problem


def prepare_generated(
    root: Path,
    tree: Path,
    pkg: str,
    timeout: float,
    copy: Copy,
    copies: tuple[list[str], list[str]],
    deferred: list[str],
) -> str | None:
    """Copy each ignored generated Dart file of `pkg` whose source matches the tree's, and each ignored Dart file that no generator writes, and make the rest; return why the tree cannot be made. The first list of `copies` gets every copied file, the second gets them only when Dart sources differ; `deferred` gets each file that waits for `build_deferred`."""
    own = PurePosixPath(pkg)
    present = _present(tree, own)
    needs, uses, shown = _links(tree, present)
    copied: list[str] = []

    def copy_listed(rel: str) -> None:
        copy(rel)
        copied.append(rel)

    l10n, make, loose, inputs = _ignored_outputs(
        root, tree, own, (needs, shown), set(present), copy_listed, deferred
    )
    parts: list[str] = []
    equal: dict[str, bool] = {}
    unheld = {rel for rel in needs if not (root / rel).exists()}
    for rel, source in needs.items():
        if _copyable(root, tree, rel, _reached(source, uses), equal):
            parts.append(rel)
        else:
            make.setdefault(_home(tree, PurePosixPath(rel)), []).append(rel)
    for folder in (folder for folder, same in l10n.items() if not same):
        cmd = [*managed_command(["flutter"], root / folder), "gen-l10n"]
        if problem := _generate("flutter gen-l10n", cmd, tree, tree / folder, timeout):
            return problem
    for home, outputs in sorted(make.items()):
        needed = not (loose | unheld).issuperset(outputs)
        named = [] if loose.intersection(outputs) else outputs
        if problem := _build(root, tree, home, named, present, timeout, needed):
            return problem
    _copy_missing(tree, inputs, copy_listed)
    for rel in parts:
        copy(rel)
    copied.extend(parts)
    _record(root, tree, present, copied, copies)
    return None


def _present(tree: Path, own: PurePosixPath) -> list[str]:
    listed = _git_files(tree, "--cached", "--others", "--", (own / "*.dart").as_posix())
    return [rel for rel in listed if not _nested(tree, own, rel)]


def _record(
    root: Path,
    tree: Path,
    present: list[str],
    copied: list[str],
    copies: tuple[list[str], list[str]],
) -> None:
    from ship_actions import _same_bytes

    every, stale = copies
    every.extend(copied)
    if copied and not all(_same_bytes(root / rel, tree / rel) for rel in present):
        stale.extend(copied)


def _uses_builder(root: Path, tree: Path, home: PurePosixPath) -> bool:
    """The package's own pubspec in the checkout or the tree names build_runner or puts the package in a pub workspace, whose build another pubspec can drive; a python3 without PyYAML or a pubspec it cannot read counts as yes, so no file is copied at once."""
    try:
        import yaml
    except ImportError:
        return True
    for checkout in (root, tree):
        try:
            spec = yaml.safe_load(_read(checkout / home / "pubspec.yaml"))
        except yaml.YAMLError:
            return True
        if isinstance(spec, dict) and (
            spec.get("resolution") == "workspace" or "workspace" in spec
        ):
            return True
        lists = (
            (spec.get(k) for k in ("dependencies", "dev_dependencies"))
            if isinstance(spec, dict)
            else ()
        )
        if any(isinstance(names, dict) and "build_runner" in names for names in lists):
            return True
    return False


def named(problem: str, pkg: str, rels: list[str]) -> bool:
    """A launch refusal names one of `rels` by its path in the package."""
    own = PurePosixPath(pkg)
    return any(f"'{PurePosixPath(rel).relative_to(own)}'" in problem for rel in rels)


def build_deferred(
    root: Path,
    tree: Path,
    pkg: str,
    deferred: list[str],
    timeout: float,
    copies: tuple[list[str], list[str]],
    copy: Copy,
) -> str | None:
    """Run the one full build that the files of `deferred` wait for, then copy each one that is still missing; return why the build failed, with nothing copied."""
    own = PurePosixPath(pkg)
    present = _present(tree, own)
    for home in sorted({_home(tree, PurePosixPath(rel)) for rel in deferred}):
        if problem := _build(root, tree, home, [], present, timeout, True):
            return problem
    copied = [rel for rel in deferred if not (tree / rel).exists()]
    for rel in copied:
        copy(rel)
    _record(root, tree, present, copied, copies)
    return None


def copy_package_config(
    root: Path, root_pkg: Path, copy: Copy, names: tuple[str, ...] = PACKAGE_FILES
) -> None:
    root_resolved = root.resolve()
    current = root_pkg.resolve()
    while True:
        if (current / ".dart_tool/package_config.json").is_file():
            for name in names:
                path = current / ".dart_tool" / name
                copy(path.relative_to(root_resolved).as_posix())
            return
        if current == root_resolved or current == current.parent:
            return
        current = current.parent
