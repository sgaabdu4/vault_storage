"""Order gates and run the gate chains of separate packages at the same time."""

import io
import os
import posixpath
import re
import sys
import threading
from collections.abc import Callable, Iterable
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from pathlib import Path, PurePosixPath
from typing import NamedTuple, TextIO, override

from dependency_graph import independent_tests, inside, reachable, related
from gate_config import Gate, Group
from process_group import STOPPED, stop_groups

Check = tuple[Group, Gate]
GIB = 1024**3
BYTES_PER_SERIAL_GATE = 6 * GIB
BYTES_PER_SEMGREP_JOB = GIB // 2
MAX_SEMGREP_JOBS = 6
UNKNOWN_MEMORY_SEMGREP_JOBS = 2
UNKNOWN_MEMORY_SERIAL_BUDGET = 2
UNKNOWN_MEMORY_BUDGET_BYTES = UNKNOWN_MEMORY_SERIAL_BUDGET * BYTES_PER_SERIAL_GATE
CGROUP_UNLIMITED = 1 << 60
PROC_MEMINFO = Path("/proc/meminfo")
PROC_CGROUP = Path("/proc/self/cgroup")
PROC_MOUNTINFO = Path("/proc/self/mountinfo")
CGROUP_ROOT = Path("/sys/fs/cgroup")
MOUNTINFO_ESCAPE = re.compile(r"\\([0-7]{3})")

SCAN_ROLES = frozenset(
    {
        "secrets-files",
        "secrets-history",
        "security",
        "vulnerabilities",
        "freshness",
        "workflows",
        "ci-security",
        "shell",
    }
)
QUICK_ROLES = frozenset(
    {
        "format",
        "lint",
        "format-lint",
        "shipped-format",
        "types",
        "annotations",
        "typing-style",
        "imports",
        "focused-tests",
        "secrets-files",
    }
)
CI_OWNED_ROLES = frozenset({"tests", "security", "performance"})


class CiLeaves(threading.Event):
    owed: tuple[str, ...] = ()

    def owe(self, names: Iterable[str]) -> tuple[str, ...]:
        self.owed = tuple(dict.fromkeys(names))
        return self.owed


CI_LEAVES = CiLeaves()


class NoCoverage(threading.Event):
    """Set for a static check; also true on the thread of a coverage-free preview (#1048): neither run has measured coverage."""

    preview = threading.local()

    def previewing(self) -> bool:
        return getattr(self.preview, "on", False)

    @override
    def is_set(self) -> bool:
        return super().is_set() or self.previewing()


STATIC_RUN = NoCoverage()
STATIC_ROLES = frozenset(
    {
        "complexity",
        "dead-code",
        "duplicates",
        "dead-code-duplicates",
        "dependencies",
        "types-lint",
        "react",
        "security",
    }
)
READ_ONLY_ROLES = (
    QUICK_ROLES
    | SCAN_ROLES
    | STATIC_ROLES
    | {
        "tests",
        "performance",
        "deployment",
        "container-vulnerabilities",
        "boundaries",
        "project-typecheck",
        "project-types",
        "project-annotations",
        "project-typing-style",
    }
)
METADATA_SCAN_ROLES = frozenset(
    {"secrets-history", "vulnerabilities", "freshness", "workflows", "ci-security"}
)


def parallel_gate(gate: Gate) -> bool:
    """True when a gate declared itself safe to run in parallel."""
    return gate.get("parallel", False) is True


def early_scan(gate: Gate) -> bool:
    return gate.get("role") in SCAN_ROLES and parallel_gate(gate) and not writes(gate)


def writes(gate: Gate) -> bool:
    return (
        gate["writes"] if "writes" in gate else gate.get("role") not in READ_ONLY_ROLES
    )


def timed(gate: Gate) -> bool:
    return gate.get("role") == "performance"


def stays_after(item: Check, earlier: Check) -> bool:
    """A writer may read the results of readers inside its folder."""
    (group, _gate), (other, before) = item, earlier
    return writes(before) or inside(other, group)


def _metadata_vs_build(first: Gate, second: Gate) -> bool:
    roles = {first.get("role"), second.get("role")}
    return "build" in roles and bool(roles & METADATA_SCAN_ROLES)


def _disturbs_scan(writer: Check, scan: Check, reach: dict[str, set[str]]) -> bool:
    (wg, wgate), (sg, sgate) = writer, scan
    return (
        writes(wgate)
        and related(wg, sg, reach)
        and not _metadata_vs_build(wgate, sgate)
    )


def _insert_writer(order: list[Check], item: Check, links: dict[str, set[str]]) -> None:
    p, cap = item[0]["path"], None
    if item[1].get("role") == "generated":
        cap = next(
            (
                i
                for i, (g, _) in enumerate(order)
                if p != g["path"]
                and inside(g, item[0])
                and p in links.get(g["path"], ())
            ),
            None,
        )
    own = [o for o in order[cap:] if o[0]["path"] == p] if cap is not None else []
    if cap is not None:
        order[cap:] = [o for o in order[cap:] if o[0]["path"] != p]
    after = [i + 1 for i, o in enumerate(order[:cap]) if stays_after(item, o)]
    pos = max(after, default=0)
    order[pos:pos] = [*own, item]


def gate_order(
    checks: list[Check], reach: dict[str, set[str]] | None = None
) -> list[Check]:
    """Setup first; writers as early as what they read allows; scans once disturbing
    writers and overlapping report cleaners finish; other readers; performance last."""
    links = reach or {}
    setup = [item for item in checks if item[1].get("role") == "lockfiles"]
    perf = [x for x in checks if timed(x[1]) and x[1].get("role") != "lockfiles"]
    scans = [item for item in checks if early_scan(item[1])]
    order: list[Check] = []
    for item in checks:
        if item[1].get("role") == "lockfiles" or timed(item[1]) or early_scan(item[1]):
            continue
        if writes(item[1]):
            _insert_writer(order, item, links)
        else:
            order.append(item)
    buckets: dict[int, list[Check]] = {}
    for item in scans:
        pos = max(
            (
                i + 1
                for i, other in enumerate(order)
                if _disturbs_scan(other, item, links) or _cleared_by(item, other)
            ),
            default=0,
        )
        buckets.setdefault(pos, []).append(item)
    merged = [x for i, item in enumerate(order) for x in (*buckets.get(i, ()), item)]
    return setup + merged + buckets.get(len(order), []) + perf


def clears_reports(group: Group, gate: Gate) -> bool:
    """JavaScript test runners clear coverage/, where other gates in the folder write."""
    return group.get("language") == "javascript" and gate.get("role") == "tests"


def _report_paths(group: Group, gate: Gate) -> list[PurePosixPath]:
    report = gate.get("report")
    if not isinstance(report, dict):
        return []
    return [
        PurePosixPath(posixpath.normpath(posixpath.join(group["path"], value)))
        for key in ("path", "tests", "coverage")
        if isinstance(value := report.get(key), str)
    ]


def _clear_dirs(group: Group, gate: Gate) -> set[PurePosixPath]:
    js_dir = PurePosixPath(group["path"])
    dirs = {js_dir / "coverage"}
    for report in _report_paths(group, gate):
        if report.parent != js_dir:
            dirs.add(report.parent)
    return dirs


def _command_paths(group: Group, gate: Gate) -> list[PurePosixPath]:
    paths: list[PurePosixPath] = []
    for token in gate.get("command", ()):
        candidate = token.partition("=")[2] if token.startswith("-") else token
        if not candidate or "://" in candidate:
            continue
        parts = (
            (candidate, candidate.partition(":")[2])
            if ":" in candidate
            else (candidate,)
        )
        for part in parts:
            if part and not part.startswith(("-", "/")):
                paths.append(
                    PurePosixPath(
                        posixpath.normpath(posixpath.join(group["path"], part))
                    )
                )
    return paths


def _cleared_by(item: Check, cleaner: Check) -> bool:
    (group, gate), (js_group, js_gate) = item, cleaner
    if not clears_reports(js_group, js_gate):
        return False
    dirs = _clear_dirs(js_group, js_gate)
    touched = _report_paths(group, gate) + _command_paths(group, gate)
    return any(path.is_relative_to(folder) for path in touched for folder in dirs)


def reads_coverage(gate: Gate) -> bool:
    """A Fallow or dart-decimate gate reads the coverage that the tests gate writes; a boundary scan of dart-decimate reads none."""
    kind = gate["report"].get("type") if "report" in gate else None
    return kind == "fallow" or (
        kind == "dart-decimate" and ("role" not in gate or gate["role"] != "boundaries")
    )


def needs_coverage(gate: Gate, root: Path, directory: Path) -> bool:
    """A coverage reader that cannot run without the file the tests gate writes: Dart Decimate, or a Fallow gate that `--static` cannot run as one native command without coverage."""
    if gate.get("report", {}).get("type") == "fallow":
        from fallow_settings import names_coverage

        return names_coverage(gate["command"], root, directory)
    return reads_coverage(gate)


def leave_out(
    groups: list[Group], leaves: Callable[[Group, Gate], bool]
) -> tuple[list[Group], list[tuple[Group, Gate]]]:
    """The groups without the gates that `leaves` matches, and those gates."""
    left: list[tuple[Group, Gate]] = []
    kept: list[Group] = []
    for group in groups:
        stays = []
        for gate in group["checks"]:
            if leaves(group, gate):
                left.append((group, gate))
            else:
                stays.append(gate)
        kept.append({**group, "checks": stays})
    return kept, left


def left_to_ci(gate: Gate) -> bool:
    """A heavy gate, or a gate that reads the coverage the tests gate writes."""
    return gate.get("role") in CI_OWNED_ROLES or reads_coverage(gate)


def runs_here(gate: Gate) -> bool:
    return not (CI_LEAVES.is_set() and left_to_ci(gate))


def waits(earlier: Check, later: Check, reach: dict[str, set[str]]) -> bool:
    """Setup and performance suites run alone; serial gates of a package keep their
    order; a writer keeps its order against related packages, except between two
    parallel gates, which were declared independent."""
    (first, a), (second, b) = earlier, later
    if {a.get("role"), b.get("role")} & {"lockfiles", "performance"}:
        return True
    parallel = parallel_gate(a), parallel_gate(b)
    if first is second and not any(parallel):
        return True
    ordered = early_scan(a) or early_scan(b) or not all(parallel)
    if (
        (writes(a) or writes(b))
        and ordered
        and related(first, second, reach)
        and not _metadata_vs_build(a, b)
    ):
        return True
    if _cleared_by(later, earlier) or _cleared_by(earlier, later):
        return True
    return feeds(earlier, later, reach)


def feeds(earlier: Check, later: Check, reach: dict[str, set[str]]) -> bool:
    """The later gate reads what the earlier one writes: coverage from the tests gate of its own path or of a reached package."""
    (first, a), (second, b) = earlier, later
    return (
        reads_coverage(b)
        and a.get("role") == "tests"
        and (
            first["path"] == second["path"]
            or first["path"] in reach.get(second["path"], ())
        )
    )


def blocked_by(ordered: list[Check], index: int, failed: set[int]) -> str | None:
    """A coverage reader cannot read coverage that a failed test gate never wrote."""
    if not reads_coverage(ordered[index][1]):
        return None
    for earlier in sorted(failed):
        group, gate = ordered[earlier]
        if gate.get("role") == "tests":
            return f"{group['path']}/{gate['name']}"
    return None


def start(
    run: Callable[[Group, Gate], bool], source: str | None
) -> Callable[[Group, Gate], bool]:
    if source is None:
        return run

    def blocked(group: Group, gate: Gate) -> bool:
        print(
            f"BLOCKED {gate['name']}: it reads the coverage of {source}, which failed"
        )
        from fallow_settings import run_preview

        run_preview(run, group, gate, source)
        return True

    return blocked


def _parse_decimal_int(path: Path) -> int | None:
    try:
        text = path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return None
    return int(text) if text.isascii() and text.isdecimal() else None


def _parse_meminfo_bytes(rest: str) -> int | None:
    parts = rest.split()
    if (
        not parts
        or len(parts) > 2
        or not parts[0].isascii()
        or not parts[0].isdecimal()
    ):
        return None
    amount = int(parts[0])
    unit = parts[1].lower() if len(parts) == 2 else ""
    if unit == "kb":
        return amount * 1024
    return amount if not unit else None


def _read_meminfo(path: Path) -> int | None:
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    available: int | None = None
    total: int | None = None
    for line in lines:
        key, sep, rest = line.partition(":")
        if not sep:
            continue
        if key == "MemAvailable" and available is None:
            available = _parse_meminfo_bytes(rest)
        elif key == "MemTotal" and total is None:
            parsed = _parse_meminfo_bytes(rest)
            if parsed and parsed > 0:
                total = parsed
    if available is not None and (available > 0 or total is not None):
        return available
    return total


def _cgroup_paths(proc_cgroup: Path) -> tuple[str, str]:
    try:
        lines = proc_cgroup.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return "", ""
    v2_rel = ""
    v1_rel = ""
    for line in lines:
        parts = line.rstrip("\r\n").split(":", 2)
        if len(parts) != 3:
            continue
        _, controllers, rel = parts
        if not controllers and not v2_rel:
            v2_rel = rel
        elif "memory" in controllers.split(",") and not v1_rel:
            v1_rel = rel
    return v2_rel, v1_rel


def _unescape_mountinfo(field: str) -> str:
    return MOUNTINFO_ESCAPE.sub(lambda match: chr(int(match.group(1), 8)), field)


def _path_segments(raw: str) -> list[str] | None:
    parts = [part for part in raw.strip("/").split("/") if part]
    return None if any(part in {".", ".."} for part in parts) else parts


def _cgroup_mounts(
    mountinfo: Path,
) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    try:
        lines = mountinfo.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return [], []
    v2: list[tuple[str, str]] = []
    v1: list[tuple[str, str]] = []
    for line in lines:
        fields = line.split()
        if "-" not in fields:
            continue
        sep = fields.index("-")
        if sep < 5 or len(fields) < sep + 4:
            continue
        entry = (_unescape_mountinfo(fields[3]), _unescape_mountinfo(fields[4]))
        fs_type = fields[sep + 1]
        if fs_type == "cgroup2":
            v2.append(entry)
        elif fs_type == "cgroup" and "memory" in fields[sep + 3].split(","):
            v1.append(entry)
    return v2, v1


def _relative_to_mount(rel: str, mount_root: str) -> str | None:
    rel_parts = _path_segments(rel)
    root_parts = _path_segments(mount_root)
    if (
        rel_parts is None
        or root_parts is None
        or rel_parts[: len(root_parts)] != root_parts
    ):
        return None
    return "/" + "/".join(rel_parts[len(root_parts) :])


def _cgroup_targets(
    default_base: Path,
    rel: str,
    mounts: list[tuple[str, str]],
    cgroup_root: Path,
) -> list[tuple[Path, str]]:
    targets: list[tuple[Path, str]] = []
    for mount_root, mount_point in mounts:
        sub_rel = _relative_to_mount(rel, mount_root)
        if sub_rel is None:
            continue
        mounted = Path(mount_point)
        base = (
            mounted
            if cgroup_root == Path("/sys/fs/cgroup")
            or mounted.is_relative_to(cgroup_root)
            else default_base
        )
        targets.append((base, sub_rel))
    return targets or [(default_base, rel)]


def _is_readable_dir(path: Path) -> bool:
    try:
        return path.is_dir()
    except OSError:
        return False


def _cgroup_folders(
    default_base: Path,
    rel: str,
    mounts: list[tuple[str, str]],
    cgroup_root: Path,
) -> list[Path]:
    folders: list[Path] = []
    for base, sub_rel in _cgroup_targets(default_base, rel, mounts, cgroup_root):
        if _is_readable_dir(base):
            folders.extend(_cgroup_ancestors(base, sub_rel))
    return list(dict.fromkeys(folders))


def _cgroup_ancestors(base: Path, rel: str) -> list[Path]:
    parts = _path_segments(rel)
    if not parts:
        return [base]
    chain = [base]
    current = base
    for part in parts:
        current = current / part
        chain.append(current)
    chain.reverse()
    return chain


def _read_stat_key(path: Path, keys: tuple[str, ...]) -> int | None:
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    found: dict[str, int] = {}
    for line in lines:
        parts = line.split()
        if (
            len(parts) == 2
            and parts[0] in keys
            and parts[1].isascii()
            and parts[1].isdecimal()
        ):
            found[parts[0]] = int(parts[1])
    for key in keys:
        if key in found:
            return found[key]
    return None


def _cgroup_dir_available(
    folder: Path, limit_file: str, usage_file: str, stat_keys: tuple[str, ...]
) -> int | None:
    limit = _parse_decimal_int(folder / limit_file)
    if limit is None or limit <= 0 or limit >= CGROUP_UNLIMITED:
        return None
    usage = _parse_decimal_int(folder / usage_file)
    reclaimable = _read_stat_key(folder / "memory.stat", stat_keys)
    if usage is None or reclaimable is None:
        return limit
    return max(0, limit - max(0, usage - reclaimable))


def _read_cgroup_memory(
    cgroup_root: Path, proc_cgroup: Path, proc_mountinfo: Path | None = PROC_MOUNTINFO
) -> int | None:
    v2_mounts, v1_mounts = (
        _cgroup_mounts(proc_mountinfo) if proc_mountinfo is not None else ([], [])
    )
    if not _is_readable_dir(cgroup_root) and not (
        cgroup_root == Path("/sys/fs/cgroup") and (v2_mounts or v1_mounts)
    ):
        return None
    v2_rel, v1_rel = _cgroup_paths(proc_cgroup)
    v2_files = ("memory.max", "memory.current", ("inactive_file",))
    v1_files = (
        "memory.limit_in_bytes",
        "memory.usage_in_bytes",
        ("total_inactive_file", "inactive_file"),
    )
    limits = [
        value
        for base, rel, mounts, files in (
            (cgroup_root, v2_rel, v2_mounts, v2_files),
            (cgroup_root / "memory", v1_rel, v1_mounts, v1_files),
        )
        for folder in _cgroup_folders(base, rel, mounts, cgroup_root)
        if (value := _cgroup_dir_available(folder, *files)) is not None
    ]
    return min(limits) if limits else None


def _sysconf_memory_bytes() -> int | None:
    if not hasattr(os, "sysconf"):
        return None
    try:
        page_size = os.sysconf("SC_PAGE_SIZE")
        phys_pages = os.sysconf("SC_PHYS_PAGES")
    except (OSError, ValueError):
        return None
    if page_size <= 0 or phys_pages <= 0:
        return None
    return page_size * phys_pages


def available_memory_bytes(
    meminfo: Path | None = None,
    cgroup_root: Path | None = None,
    proc_cgroup: Path | None = None,
    mountinfo: Path | None = None,
) -> int | None:
    """Return available memory in bytes via Linux procfs/cgroups or POSIX sysconf."""
    meminfo_path = PROC_MEMINFO if meminfo is None else meminfo
    cg_root = CGROUP_ROOT if cgroup_root is None else cgroup_root
    cg_proc = PROC_CGROUP if proc_cgroup is None else proc_cgroup
    cg_mount = (
        mountinfo
        if mountinfo is not None
        else (None if cgroup_root is not None else PROC_MOUNTINFO)
    )
    candidates = [
        value
        for value in (
            _read_meminfo(meminfo_path),
            _read_cgroup_memory(cg_root, cg_proc, cg_mount),
        )
        if value is not None
    ]
    if candidates:
        return min(candidates)
    if (
        meminfo is not None
        or cgroup_root is not None
        or meminfo_path != Path("/proc/meminfo")
        or cg_root != Path("/sys/fs/cgroup")
        or sys.platform.startswith("linux")
    ):
        return None
    return _sysconf_memory_bytes()


def semgrep_job_budget(cpus: int, memory_bytes: int | None) -> int:
    """Return Semgrep worker count bounded by CPU cores and half of available memory."""
    cpu_cap = max(2, min(max(1, cpus), MAX_SEMGREP_JOBS))
    if memory_bytes is None:
        return UNKNOWN_MEMORY_SEMGREP_JOBS
    return max(1, min(cpu_cap, (memory_bytes // 2) // BYTES_PER_SEMGREP_JOB))


def _parse_positive_int(raw: str) -> int | None:
    return int(raw) if raw.isascii() and raw.isdecimal() and int(raw) > 0 else None


def _semgrep_job_token(
    command: list[str], index: int, default_jobs: int
) -> tuple[int | None, int]:
    part = command[index]
    if part in {"--jobs", "-j"} and index + 1 < len(command):
        raw = command[index + 1]
        return (
            default_jobs
            if part == "--jobs" and raw == "2"
            else _parse_positive_int(raw),
            index + 2,
        )
    if part.startswith("--jobs="):
        return (
            default_jobs if part == "--jobs=2" else _parse_positive_int(part[7:]),
            index + 1,
        )
    if part.startswith("-j") and len(part) > 2:
        return _parse_positive_int(part[2:]), index + 1
    return None, index + 1


def _is_semgrep_token(token: str) -> bool:
    return (
        "*" not in token
        and "?" not in token
        and Path(token).name.split("@")[0] == "semgrep"
    )


def _semgrep_executable_index(command: list[str]) -> int | None:
    if not command:
        return None
    if _is_semgrep_token(command[0]):
        return 0
    if len(command) > 1 and command[0] == "uvx" and _is_semgrep_token(command[1]):
        return 1
    stop = command.index("--") if "--" in command else len(command)
    for index in range(1, stop - 1):
        if _is_semgrep_token(command[index]) and command[index + 1] == "scan":
            return index
    if stop < len(command):
        pos = stop + 1
        while pos < len(command) and "=" in command[pos]:
            pos += 1
        if pos < len(command) and _is_semgrep_token(command[pos]):
            return pos
    return None


def semgrep_args_start(command: list[str]) -> int:
    exe = _semgrep_executable_index(command)
    if exe is None:
        return 0
    if exe + 1 < len(command) and command[exe + 1] == "scan":
        return exe + 2
    return exe + 1


def _semgrep_command_jobs(command: list[str], default_jobs: int) -> int:
    jobs = default_jobs
    index = semgrep_args_start(command)
    while index < len(command) and command[index] != "--":
        parsed, index = _semgrep_job_token(command, index, default_jobs)
        if parsed is not None:
            jobs = parsed
    return jobs


def booked(peak: int | None, flat: int) -> int:
    """Memory to reserve: the flat share with no measured `peak`; with one, the peak plus
    a margin, never above the flat share while the peak fits in it."""
    if peak is None:
        return flat
    from gate_memory import booking

    return min(booking(peak), max(flat, peak))


def gate_memory_bytes(
    gate: Gate, default_semgrep_jobs: int | None = None, peak: int | None = None
) -> int:
    """Memory reserved by a running gate; lightweight parallel gates reserve 0."""
    if not parallel_gate(gate):
        return booked(peak, BYTES_PER_SERIAL_GATE)
    if gate.get("role") == "security":
        base_jobs = (
            MAX_SEMGREP_JOBS if default_semgrep_jobs is None else default_semgrep_jobs
        )
        jobs = _semgrep_command_jobs(gate.get("command", []), base_jobs)
        return booked(peak, jobs * BYTES_PER_SEMGREP_JOB)
    return 0


def serial_budget(workers: int, memory_bytes: int | None) -> int:
    """Return max concurrent serial gates bounded by CPU cores and available memory."""
    cpu_count = max(1, workers)
    cpu_budget = max(2, min(8, cpu_count // 2))
    if memory_bytes is None:
        return min(cpu_count, cpu_budget, UNKNOWN_MEMORY_SERIAL_BUDGET)
    return max(1, min(cpu_count, cpu_budget, memory_bytes // BYTES_PER_SERIAL_GATE))


def cpu_serial_budget(workers: int) -> int:
    """Serial gates the CPU allows; the booking sum limits them by memory."""
    cpu_count = max(1, workers)
    return min(cpu_count, max(2, min(8, cpu_count // 2)))


def _can_admit(
    gate: Gate,
    serial: int,
    budget: int,
    reserved: int,
    memory_limit: int,
    cost: int,
) -> bool:
    if not parallel_gate(gate) and serial >= budget:
        return False
    return cost == 0 or reserved == 0 or reserved + cost <= memory_limit


def grows_into(running: list[tuple[int | None, int | None]]) -> int:
    """Bytes that the running measured gates may still take: their recorded peak less
    the size they have now; a gate not yet sampled has taken none."""
    return sum(max(0, peak - (now or 0)) for peak, now in running if peak is not None)


def fits_now(cost: int, growth: int) -> bool:
    """True when `cost` fits in the memory available now, less the growth to come."""
    available = available_memory_bytes()
    return available is None or cost <= available - growth


class Plan(NamedTuple):
    ordered: list[Check]
    needs: list[set[int]]
    peaks: list[int | None]
    workers: int
    budget: int
    memory_limit: int
    costs: list[int]


def make_plan(
    checks: list[Check],
    packages: list[Group],
    peaks: Callable[[Group, Gate], int | None] | None,
) -> Plan:
    reach = reachable([group for group in packages if "depends_on" in group])
    ordered = gate_order(checks, reach)
    needs = [
        {i for i in range(index) if waits(ordered[i], item, reach)}
        for index, item in enumerate(ordered)
    ]
    recorded = [None if peaks is None else peaks(g, x) for g, x in ordered]
    workers = os.cpu_count() or 2
    memory_bytes = available_memory_bytes()
    budget = (
        serial_budget(workers, memory_bytes)
        if memory_bytes is None
        else cpu_serial_budget(workers)
    )
    jobs = semgrep_job_budget(workers, memory_bytes)
    return Plan(
        ordered,
        needs,
        recorded,
        workers,
        budget,
        UNKNOWN_MEMORY_BUDGET_BYTES if memory_bytes is None else memory_bytes,
        [
            gate_memory_bytes(gate, jobs, peak)
            for (_group, gate), peak in zip(ordered, recorded, strict=True)
        ],
    )


def admissions(
    plan: Plan,
    waiting: list[int],
    running: list[int],
    finished: set[int],
    observed: Callable[[Group, Gate], int | None] | None,
) -> list[int]:
    """The waiting gates to start now, in their configured order. A measured gate also
    needs to fit in the memory available now, less what the running measured gates may
    still take."""
    serial = sum(not parallel_gate(plan.ordered[i][1]) for i in running)
    reserved = sum(plan.costs[i] for i in running)
    growth: int | None = None
    started: list[int] = []
    for index in waiting:
        if len(running) + len(started) == plan.workers:
            break
        gate = plan.ordered[index][1]
        cost = plan.costs[index]
        if not plan.needs[index] <= finished or not _can_admit(
            gate, serial, plan.budget, reserved, plan.memory_limit, cost
        ):
            continue
        peak = plan.peaks[index]
        if peak is not None and reserved and observed is not None:
            if growth is None:
                growth = grows_into(
                    [
                        (plan.peaks[i], observed(*plan.ordered[i]))
                        for i in [*running, *started]
                    ]
                )
            if not fits_now(cost, growth):
                continue
            growth += peak
        serial += not parallel_gate(gate)
        reserved += cost
        started.append(index)
    return started


def action_for(
    run: Callable[[Group, Gate], bool],
    plan: Plan,
    index: int,
    finished: set[int],
    broken: set[int],
    same: Callable[[Group, Gate, Gate], bool] | None,
    on_reused_failure: Callable[[Group, Gate], None] | None = None,
) -> Callable[[Group, Gate], bool]:
    """What to run for the gate at `index`: itself, a notice that it is blocked, or
    the result of its finished strict twin."""
    action = start(run, blocked_by(plan.ordered, index, plan.needs[index] & broken))
    if same is None:
        return action
    from compiler_twin import reusing, twin_of

    twin = twin_of(plan.ordered, index)
    if twin is None or twin not in finished:
        return action
    return reusing(
        action, plan.ordered[twin][1], twin in broken, same, on_reused_failure
    )


class WholeLines(io.TextIOBase):
    """Stdout while gates run at once: `print` writes a text and its newline apart, so each thread's text waits for its newline and the target gets whole lines only."""

    def __init__(self, target: TextIO) -> None:
        self.target = target
        self.held: dict[int, str] = {}

    @override
    def write(self, s: str, /) -> int:
        thread = threading.get_ident()
        text = self.held.get(thread, "") + s
        cut = text.rfind("\n") + 1
        self.held[thread] = text[cut:]
        if cut:
            self.target.write(text[:cut])
        return len(s)

    @override
    def flush(self) -> None:
        self.target.flush()


def run_checks(
    checks: list[Check],
    run: Callable[[Group, Gate], bool],
    packages: list[Group],
    peaks: Callable[[Group, Gate], int | None] | None = None,
    observed: Callable[[Group, Gate], int | None] | None = None,
    same: Callable[[Group, Gate, Gate], bool] | None = None,
    on_reused_failure: Callable[[Group, Gate], None] | None = None,
    report_root: Path | None = None,
) -> bool | None:
    """Start each gate once the gates it waits for finish, in their configured order;
    heavy serial gates and security scans share a memory budget bounded by CPU cores
    and available memory, each booked by its recorded peak when `peaks` has one.
    `observed` gives the size a running gate has now. A project compiler check that
    repeats a finished strict check reports its result when `same` agrees. None when
    dependency setup failed."""
    plan = make_plan(checks, packages, peaks)
    ordered = plan.ordered
    waiting = list(range(len(ordered)))
    running: dict[Future[bool], int] = {}
    finished: set[int] = set()
    broken: set[int] = set()
    failed: bool | None = False
    sys.stdout = shown = WholeLines(sys.stdout)
    try:
        with ThreadPoolExecutor(max_workers=plan.workers) as pool:
            try:
                while waiting or running:
                    for index in admissions(
                        plan, waiting, list(running.values()), finished, observed
                    ):
                        group, gate = ordered[index]
                        waiting.remove(index)
                        action = action_for(
                            run, plan, index, finished, broken, same, on_reused_failure
                        )
                        running[pool.submit(action, group, gate)] = index
                    done, _ = wait(running, return_when=FIRST_COMPLETED)
                    for future in done:
                        index = running.pop(future)
                        finished.add(index)
                        if future.result():
                            failed = True if failed is not None else None
                            broken.add(index)
                            if report_root is not None:
                                from project_files import keep

                                keep("references", ("failed gates",), list).append(
                                    ordered[index]
                                )
                            if ordered[index][1].get("role") == "lockfiles":
                                failed = None
                                waiting = independent_tests(
                                    report_root,
                                    ordered,
                                    ordered[index][1],
                                    waiting,
                                    finished,
                                )
            except BaseException:
                stop_groups()
                raise
    finally:
        sys.stdout = shown.target
        if left := "".join(f"{text}\n" for text in shown.held.values() if text):
            shown.target.write(left)
        STOPPED.clear()
    return failed
