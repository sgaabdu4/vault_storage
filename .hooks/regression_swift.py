"""SwiftPM and Xcode single-test command building and pbxproj test-source syncing (#1106)."""

from __future__ import annotations

import os
import re
import shlex
from collections.abc import Callable, Mapping
from pathlib import Path, PurePosixPath
from typing import Literal

from gate_config import Gate
from regression_shell import (
    apply_shell_export,
    assign_expanded,
    expand_shell_value,
    is_shell_wrapper,
    split_env_prefix_full,
)
from tool_setup import managed_command

XCODEBUILD_TEST = re.compile(r"\bxcodebuild\b([^;\n]*?)\btest\b")
XCODE_RESULT_FLAG = re.compile(r"\s+-resultBundlePath\s+(?:'[^']*'|\"[^\"]*\"|\S+)")
XCODE_COV_FLAG = re.compile(r"\s+-enableCodeCoverage\s+\S+")
XCODE_WS_FLAG = re.compile(r"(-(?:workspace|project))\s+('[^']*'|\"[^\"]*\"|\S+)")
XCODE_RM_CMD = re.compile(
    r"(?<![\w/.-])rm\s+(?:-[A-Za-z]+\s+)+(?:'[^']*'|\"[^\"]*\"|\S+)"
)
XCODE_RESULT_BUNDLE = ".hard-eng-red.xcresult"
SPM_TEST_TARGET = re.compile(r"\.testTarget\s*\(")
SPM_NAME = re.compile(r'\bname\s*:\s*"([^"]+)"')
SPM_PATH = re.compile(r'\bpath\s*:\s*"([^"]+)"')
PBX_OBJ_START = re.compile(r"([0-9A-Za-z_]{4,})\s*(?:/\*[^*]*\*/\s*)?=\s*\{")
PBX_PATH = re.compile(r'\bpath\s*=\s*(?:"([^"]+)"|([^;}\s]+))')
PBX_FILE_REF_ID = re.compile(r"\bfileRef\s*=\s*([0-9A-Za-z_]{4,})")
PBX_FILES_LIST = re.compile(r"\bfiles\s*=\s*\(([^)]*)\)")
PBX_CHILDREN = re.compile(r"\bchildren\s*=\s*\(([^)]*)\)")
PBX_PHASES_LIST = re.compile(r"\bbuildPhases\s*=\s*\(([^)]*)\)")
PBX_SYNC_LIST = re.compile(r"\bfileSystemSynchronizedGroups\s*=\s*\(([^)]*)\)")
PBX_EXCEPTIONS_LIST = re.compile(r"\bexceptions\s*=\s*\(([^)]*)\)")
PBX_MEMBERSHIP_LIST = re.compile(r"\bmembershipExceptions\s*=\s*\(([^)]*)\)")
PBX_EXC_TARGET = re.compile(r"\btarget\s*=\s*([0-9A-Za-z_]{4,})")
PBX_BLOCK_COMMENT = re.compile(r"/\*[\s\S]*?\*/")
PBX_NAME = re.compile(r'\bname\s*=\s*(?:"([^"]+)"|([^;}\s]+))')
PBX_IDS = re.compile(r"\b([0-9A-Za-z_]{4,})\b")


def _scan_balanced(
    text: str, open_pos: int, open_ch: str, close_ch: str
) -> tuple[int, str] | None:
    depth, i, n = 1, open_pos, len(text)
    top: list[str] = []
    while i < n and depth > 0:
        ch = text[i]
        if ch == '"':
            i += 1
            while i < n and text[i] != '"':
                i += 2 if text[i] == "\\" else 1
        elif text.startswith("/*", i):
            end = text.find("*/", i + 2)
            i = n if end < 0 else end + 1
        elif ch == open_ch:
            depth += 1
        elif ch == close_ch:
            depth -= 1
            if depth == 0:
                return i, "".join(top)
        elif depth == 1:
            top.append(ch)
        i += 1
    return None


def _pbx_blocks(text: str, isa: str) -> list[tuple[str, str, int, int]]:
    out: list[tuple[str, str, int, int]] = []
    isa_pat = re.compile(rf"\bisa\s*=\s*{re.escape(isa)}\s*;")
    for m in PBX_OBJ_START.finditer(text):
        res = _scan_balanced(text, m.end(), "{", "}")
        if res is not None and isa_pat.search(res[1]):
            close = res[0]
            out.append((m.group(1), text[m.start() : close + 1], m.start(), close + 1))
    return out


def _swift_declaring_class(file: Path, test_name: str) -> str | None:
    if not file.is_file():
        return None
    stack: list[tuple[int, str]] = []
    depth = 0
    for line in file.read_text(errors="replace").splitlines():
        stripped = line.strip()
        for kw in ("class ", "struct ", "actor ", "extension "):
            if kw in stripped:
                after = stripped.partition(kw)[2].strip()
                ident = (
                    after.split(":", 1)[0]
                    .split("{", 1)[0]
                    .split("(", 1)[0]
                    .split(" where ", 1)[0]
                    .strip()
                )
                if ident.isidentifier():
                    stack.append((depth, ident))
        if f"func {test_name}(" in stripped or f"func {test_name} (" in stripped:
            return stack[-1][1] if stack else None
        depth += stripped.count("{") - stripped.count("}")
        while stack and depth <= stack[-1][0]:
            stack.pop()
    return None


def _strip_xcode_coverage(tokens: list[str]) -> list[str]:
    out: list[str] = []
    skip = False
    for tok in tokens:
        if skip:
            skip = False
        elif tok in {"-enableCodeCoverage", "-resultBundlePath"}:
            skip = True
        else:
            out.append(tok)
    return out


def _group_parents(text: str) -> tuple[dict[str, str], dict[str, str]]:
    group_path: dict[str, str] = {}
    parent_of: dict[str, str] = {}
    for gid, block, _, _ in _pbx_blocks(text, "PBXGroup"):
        if pm := PBX_PATH.search(block):
            group_path[gid] = (pm.group(1) or pm.group(2) or "").strip("/")
        if ch := PBX_CHILDREN.search(block):
            for cid in PBX_IDS.findall(ch.group(1)):
                parent_of[cid] = gid
    return group_path, parent_of


def _resolved_ref_path(
    fid: str, raw: str, group_path: dict[str, str], parent_of: dict[str, str]
) -> str:
    parts = [raw.strip("/")]
    cur = parent_of.get(fid)
    seen: set[str] = set()
    while cur and cur not in seen:
        seen.add(cur)
        if gp := group_path.get(cur):
            parts.append(gp)
        cur = parent_of.get(cur)
    return "/".join(reversed([p for p in parts if p]))


def _sync_exceptions(text: str) -> dict[str, tuple[str, set[str]]]:
    found: dict[str, tuple[str, set[str]]] = {}
    for eid, block, _, _ in _pbx_blocks(
        text, "PBXFileSystemSynchronizedBuildFileExceptionSet"
    ):
        tm, mm = PBX_EXC_TARGET.search(block), PBX_MEMBERSHIP_LIST.search(block)
        if not tm or not mm:
            continue
        cleaned = PBX_BLOCK_COMMENT.sub("", mm.group(1))
        members = {
            part.strip().strip('"').strip("/")
            for part in cleaned.split(",")
            if part.strip().strip('"').strip("/")
        }
        found[eid] = (tm.group(1), members)
    return found


def _sync_groups(
    text: str, rel_test: str, group_path: dict[str, str], parent_of: dict[str, str]
) -> dict[str, tuple[str, set[str]]]:
    matched: dict[str, tuple[str, set[str]]] = {}
    for gid, block, _, _ in _pbx_blocks(text, "PBXFileSystemSynchronizedRootGroup"):
        path_m = PBX_PATH.search(block)
        if not path_m:
            continue
        raw = path_m.group(1) or path_m.group(2) or ""
        full = _resolved_ref_path(gid, raw, group_path, parent_of)
        if not full or not (rel_test == full or rel_test.startswith(f"{full}/")):
            continue
        rel_inside = rel_test.removeprefix(f"{full}/") if rel_test != full else ""
        ex_m = PBX_EXCEPTIONS_LIST.search(block)
        ex_ids = set(PBX_IDS.findall(ex_m.group(1))) if ex_m else set()
        matched[gid] = (rel_inside, ex_ids)
    return matched


def _phases_for_refs(text: str, refs: set[str]) -> set[str]:
    if not refs:
        return set()
    build_ids = {
        bid
        for bid, block, _, _ in _pbx_blocks(text, "PBXBuildFile")
        if (fr := PBX_FILE_REF_ID.search(block)) and fr.group(1) in refs
    }
    if not build_ids:
        return set()
    return {
        pid
        for pid, block, _, _ in _pbx_blocks(text, "PBXSourcesBuildPhase")
        if (fl := PBX_FILES_LIST.search(block))
        and bool(set(PBX_IDS.findall(fl.group(1))) & build_ids)
    }


def _target_in_sync(
    tid: str,
    target_syncs: set[str],
    sync_groups: dict[str, tuple[str, set[str]]],
    sync_excs: dict[str, tuple[str, set[str]]],
) -> bool:
    for gid, (rel_inside, ex_ids) in sync_groups.items():
        exc_paths = {
            path
            for eid in ex_ids
            if eid in sync_excs and sync_excs[eid][0] == tid
            for path in sync_excs[eid][1]
        }
        if gid in target_syncs:
            if rel_inside not in exc_paths:
                return True
        elif rel_inside in exc_paths:
            return True
    return False


def _file_ref_phases(
    text: str, rel_test: str, group_path: dict[str, str], parent_of: dict[str, str]
) -> set[str]:
    exact_refs: set[str] = set()
    for fid, block, _, _ in _pbx_blocks(text, "PBXFileReference"):
        path_m = PBX_PATH.search(block)
        if not path_m:
            continue
        raw = path_m.group(1) or path_m.group(2) or ""
        if _resolved_ref_path(fid, raw, group_path, parent_of) == rel_test:
            exact_refs.add(fid)
    return _phases_for_refs(text, exact_refs)


def _pbxproj_target(text: str, rel_test: str) -> str | None:
    group_path, parent_of = _group_parents(text)
    sync_groups = _sync_groups(text, rel_test, group_path, parent_of)
    sync_excs: dict[str, tuple[str, set[str]]] = (
        _sync_exceptions(text) if sync_groups else {}
    )
    exact_phases = _file_ref_phases(text, rel_test, group_path, parent_of)
    if not exact_phases and not sync_groups:
        return None
    fallback: str | None = None
    for tid, block, _, _ in _pbx_blocks(text, "PBXNativeTarget"):
        ph, sg, nm = (
            PBX_PHASES_LIST.search(block),
            PBX_SYNC_LIST.search(block),
            PBX_NAME.search(block),
        )
        if not nm:
            continue
        phases = set(PBX_IDS.findall(ph.group(1))) if ph else set()
        t_syncs = set(PBX_IDS.findall(sg.group(1))) if sg else set()
        if not (
            (phases & exact_phases)
            or _target_in_sync(tid, t_syncs, sync_groups, sync_excs)
        ):
            continue
        name = nm.group(1) or nm.group(2)
        if "unit-test" in block or "ui-testing" in block:
            return name
        fallback = fallback or name
    return fallback


def _xcode_target_for(
    root_pkg: Path,
    work_pkg: Path,
    rel_test: str,
    *,
    live_cwd: Path | None = None,
    work_cwd: Path | None = None,
) -> str:
    candidates: list[tuple[Path, str]] = []
    for folder, base in (
        (work_cwd, work_pkg),
        (live_cwd, root_pkg),
        (work_pkg, work_pkg),
        (root_pkg, root_pkg),
    ):
        if folder is None or not folder.is_dir():
            continue
        rel = rel_test
        if folder.resolve() != base.resolve() and folder.resolve().is_relative_to(
            base.resolve()
        ):
            sub = folder.resolve().relative_to(base.resolve()).as_posix().strip("/")
            if rel.startswith(f"{sub}/"):
                rel = rel.removeprefix(f"{sub}/")
        candidates.append((folder, rel))
    for folder, rel in candidates:
        for proj in sorted(folder.glob("*.xcodeproj")):
            pbx = proj / "project.pbxproj"
            if pbx.is_file() and (
                found := _pbxproj_target(pbx.read_text(errors="replace"), rel)
            ):
                return found
    return PurePosixPath(candidates[0][1] if candidates else rel_test).parts[0]


def _remap_xcode_path(
    raw: str,
    live_cwd: Path,
    work_cwd: Path,
    root_pkg: Path,
    work_pkg: Path,
    repo_root: Path | None,
) -> str:
    cand = (Path(raw) if Path(raw).is_absolute() else live_cwd / raw).resolve()
    work_res = work_cwd.resolve()
    if cand.is_relative_to(work_res):
        return cand.relative_to(work_res).as_posix()
    live_res = live_cwd.resolve()
    if cand.is_relative_to(live_res):
        return cand.relative_to(live_res).as_posix()
    pkg_res = root_pkg.resolve()
    if cand.is_relative_to(pkg_res):
        return os.path.relpath(work_pkg.resolve() / cand.relative_to(pkg_res), work_res)
    if repo_root is not None and cand.is_relative_to(repo_root.resolve()):
        rel = cand.relative_to(repo_root.resolve())
        work_root = work_pkg.resolve()
        for _ in pkg_res.relative_to(repo_root.resolve()).parts:
            work_root = work_root.parent
        return str(work_root / rel)
    return raw


def _detached_cwd(root_pkg: Path, work_pkg: Path, live_cwd: Path) -> Path:
    pkg_res, cwd_res = root_pkg.resolve(), live_cwd.resolve()
    if cwd_res != pkg_res and cwd_res.is_relative_to(pkg_res):
        return work_pkg / cwd_res.relative_to(pkg_res)
    return work_pkg


def _xcode_command(
    cmd: list[str],
    selector: str,
    is_shell: Callable[[list[str]], bool],
    segments: Callable[[list[str]], list[list[str]]],
    root_pkg: Path,
    work_pkg: Path,
    repo_root: Path | None,
    sw_env: Mapping[str, str],
    bundle_path: str,
) -> tuple[list[str], Path, dict[str, str]] | None:
    bundle_args = ["-resultBundlePath", bundle_path]
    work_root = _detached_root(root_pkg, work_pkg, repo_root)
    if is_shell(cmd):
        script = cmd[2]
        for cut in (
            "; xcrun xcresulttool",
            "; xcrun xccov",
            "&& xcrun xcresulttool",
            "&& xcrun xccov",
        ):
            script = script.split(cut, 1)[0]
        script = XCODE_RM_CMD.sub(":", script)
        script = XCODE_COV_FLAG.sub("", script)
        script = XCODE_RESULT_FLAG.sub("", script)
        ctx = _swift_tool_context(
            cmd, segments, "xcodebuild", work_pkg, work_root, env_base=sw_env
        )
        work_cwd = ctx[1] if ctx is not None else work_pkg
        seg_env = ctx[2] if ctx is not None else {}
        live_cwd = (
            root_pkg / work_cwd.resolve().relative_to(work_pkg.resolve())
            if work_cwd.resolve() != work_pkg.resolve()
            and work_cwd.resolve().is_relative_to(work_pkg.resolve())
            else root_pkg
        )
        lookup = {**sw_env, **seg_env}

        def _remap_ws(m: re.Match[str]) -> str:
            flag, raw_tok = m.group(1), m.group(2)
            unq = (
                raw_tok[1:-1] if len(raw_tok) >= 2 and raw_tok[0] in "'\"" else raw_tok
            )
            exp = expand_shell_value(unq, work_cwd, lookup, work_root)
            mapped = _remap_xcode_path(
                exp, live_cwd, work_cwd, root_pkg, work_pkg, repo_root
            )
            return f"{flag} {shlex.quote(mapped)}" if mapped != unq else m.group(0)

        script = XCODE_WS_FLAG.sub(_remap_ws, script)
        added = f"-resultBundlePath {shlex.quote(bundle_path)} {shlex.quote(selector)}"
        if not XCODEBUILD_TEST.search(script):
            return None
        script = XCODEBUILD_TEST.sub(
            lambda m: f"xcodebuild{m.group(1)}test {added}", script, count=1
        )
        return [cmd[0], cmd[1], script, *cmd[3:]], work_pkg, {}
    cleaned = _strip_xcode_coverage(cmd)
    for i, tok in enumerate(cleaned):
        if tok in {"-workspace", "-project"} and i + 1 < len(cleaned):
            cleaned[i + 1] = _remap_xcode_path(
                cleaned[i + 1], root_pkg, work_pkg, root_pkg, work_pkg, repo_root
            )
    if "test" in cleaned:
        at = cleaned.index("test") + 1
        return [*cleaned[:at], *bundle_args, selector, *cleaned[at:]], work_pkg, {}
    return None


def _insert_ids_in_blocks(
    text: str,
    isa: str,
    list_re: re.Pattern[str],
    owner_map: dict[str, set[str]],
    wanted_ids: set[str],
) -> str:
    out = text
    for owner_id, members in owner_map.items():
        new_ids = [mid for mid in sorted(wanted_ids) if mid in members]
        if not new_ids:
            continue
        for oid, blk, start, end in _pbx_blocks(out, isa):
            if oid == owner_id and (fl := list_re.search(blk)):
                inserted = "\n" + "".join(f"\t\t\t{mid},\n" for mid in new_ids)
                out = (
                    out[:start]
                    + blk[: fl.start(1)]
                    + inserted
                    + blk[fl.start(1) :]
                    + out[end:]
                )
                break
    return out


def _filter_group_block(block: str, allowed_ids: set[str], pre_text: str) -> str:
    ch = PBX_CHILDREN.search(block)
    if not ch:
        return block
    kept = [
        line
        for line in ch.group(1).splitlines(keepends=True)
        if not (ids := PBX_IDS.findall(line))
        or ids[0] in allowed_ids
        or ids[0] in pre_text
    ]
    return block[: ch.start(1)] + "".join(kept) + block[ch.end(1) :]


def _group_sync_plan(
    head_text: str, pre_text: str, file_refs: set[str]
) -> tuple[dict[str, str], dict[str, set[str]]]:
    head_groups = {
        gid: (block, set(PBX_IDS.findall(ch.group(1))))
        for gid, block, _, _ in _pbx_blocks(head_text, "PBXGroup")
        if (ch := PBX_CHILDREN.search(block))
    }
    pre_group_ids = {gid for gid, _, _, _ in _pbx_blocks(pre_text, "PBXGroup")}
    new_groups: dict[str, str] = {}
    parent_adds: dict[str, set[str]] = {}
    frontier = set(file_refs)
    while frontier:
        next_frontier: set[str] = set()
        for gid, (block, children) in head_groups.items():
            hit = frontier & children
            if not hit:
                continue
            if gid in pre_group_ids:
                parent_adds.setdefault(gid, set()).update(hit)
            elif gid not in new_groups:
                new_groups[gid] = block
                next_frontier.add(gid)
        frontier = next_frontier
    allowed = file_refs | set(new_groups)
    filtered = {
        gid: _filter_group_block(block, allowed, pre_text)
        for gid, block in new_groups.items()
    }
    return filtered, parent_adds


def _insert_pbx_entries(
    pre_text: str,
    file_refs: dict[str, str],
    build_lines: dict[str, str],
    phase_builds: dict[str, set[str]],
    new_groups: dict[str, str],
    parent_adds: dict[str, set[str]],
) -> str:
    out = pre_text
    for marker, entries in (
        ("/* End PBXFileReference section */", file_refs),
        ("/* End PBXBuildFile section */", build_lines),
        ("/* End PBXGroup section */", new_groups),
    ):
        if entries and marker in out:
            out = out.replace(
                marker, "".join(f"\t\t{ln}\n" for ln in entries.values()) + marker, 1
            )
    out = _insert_ids_in_blocks(
        out, "PBXSourcesBuildPhase", PBX_FILES_LIST, phase_builds, set(build_lines)
    )
    return _insert_ids_in_blocks(
        out,
        "PBXGroup",
        PBX_CHILDREN,
        parent_adds,
        set(file_refs) | set(new_groups),
    )


def _sync_one_pbxproj(
    head_text: str, pre_text: str, rel_swifts: set[str]
) -> str | None:
    test_phases = {
        pid
        for _, block, _, _ in _pbx_blocks(head_text, "PBXNativeTarget")
        if ("unit-test" in block or "ui-testing" in block)
        and (ph := PBX_PHASES_LIST.search(block))
        for pid in PBX_IDS.findall(ph.group(1))
    }
    phase_builds = {
        pid: set(PBX_IDS.findall(fl.group(1)))
        for pid, block, _, _ in _pbx_blocks(head_text, "PBXSourcesBuildPhase")
        if pid in test_phases and (fl := PBX_FILES_LIST.search(block))
    }
    group_path, parent_of = _group_parents(head_text)
    file_refs: dict[str, str] = {}
    for fid, block, _, _ in _pbx_blocks(head_text, "PBXFileReference"):
        if fid in pre_text or not (pm := PBX_PATH.search(block)):
            continue
        raw = pm.group(1) or pm.group(2) or ""
        full = _resolved_ref_path(fid, raw, group_path, parent_of)
        if full in rel_swifts or raw in rel_swifts:
            file_refs[fid] = block
    build_lines = {
        bid: block
        for bid, block, _, _ in _pbx_blocks(head_text, "PBXBuildFile")
        if bid not in pre_text
        and (fr := PBX_FILE_REF_ID.search(block))
        and fr.group(1) in file_refs
    }
    if not build_lines:
        return None
    new_groups, parent_adds = _group_sync_plan(head_text, pre_text, set(file_refs))
    return _insert_pbx_entries(
        pre_text, file_refs, build_lines, phase_builds, new_groups, parent_adds
    )


def _safe_pbx_file(tree_res: Path, pbx: Path) -> bool:
    if pbx.is_symlink():
        return False
    cur = pbx.parent
    while cur != tree_res and cur != cur.parent:
        if cur.is_symlink():
            return False
        cur = cur.parent
    try:
        return pbx.resolve().is_relative_to(tree_res)
    except OSError:
        return False


XCWORKSPACE_REF = re.compile(
    r'location\s*=\s*"(?:group|container|self):([^"]+\.xcodeproj)"'
)


def _workspace_pbx_paths(ws_path: Path) -> set[Path]:
    data = ws_path / "contents.xcworkspacedata"
    if not data.is_file():
        return set()
    base = ws_path.parent
    return {
        pbx
        for rel in XCWORKSPACE_REF.findall(data.read_text(errors="replace"))
        if (pbx := (base / rel / "project.pbxproj").resolve()).is_file()
    }


def xcode_pbx_paths(
    work_pkg: Path,
    gate: Gate,
    segments: Callable[[list[str]], list[list[str]]],
    *,
    repo_root: Path | None = None,
) -> set[Path]:
    """Return the exact detached `project.pbxproj` path(s) built by an `xcodebuild` gate."""
    ctx = _swift_tool_context(
        gate["command"], segments, "xcodebuild", work_pkg, repo_root
    )
    if ctx is None:
        return {
            p.resolve()
            for p in work_pkg.glob("*.xcodeproj/project.pbxproj")
            if p.is_file()
        }
    toks, exec_cwd, seg_env = ctx
    lookup = {**os.environ, **seg_env}
    found: set[Path] = set()
    explicit = False
    for i, tok in enumerate(toks):
        if tok not in {"-project", "-workspace"} or i + 1 >= len(toks):
            continue
        explicit = True
        raw = expand_shell_value(toks[i + 1], exec_cwd, lookup, repo_root)
        target = Path(raw) if Path(raw).is_absolute() else exec_cwd / raw
        if tok == "-project":
            pbx = target / "project.pbxproj"
            if pbx.is_file():
                found.add(pbx.resolve())
        else:
            found.update(_workspace_pbx_paths(target))
    if explicit or found:
        return found
    return {
        p.resolve() for p in exec_cwd.glob("*.xcodeproj/project.pbxproj") if p.is_file()
    }


def sync_xcode_test_sources(
    root: Path,
    tree: Path,
    overlaid: set[str],
    all_fixed: set[str],
    pbx_paths: set[Path] | None = None,
) -> None:
    """Carry newly added test-target Swift source entries and ancestor PBXGroups from HEAD's pbxproj into the pre-fix tree."""
    swifts = {p for p in overlaid if p.endswith(".swift") and p not in all_fixed}
    if not swifts:
        return
    root_res, tree_res = root.resolve(), tree.resolve()
    candidates = (
        sorted(pbx_paths)
        if pbx_paths is not None
        else sorted(tree_res.rglob("*.xcodeproj/project.pbxproj"))
    )
    for pbx in candidates:
        if not _safe_pbx_file(tree_res, pbx):
            continue
        rel_pbx = pbx.relative_to(tree_res).as_posix()
        head_pbx = root_res / rel_pbx
        if (
            rel_pbx in all_fixed
            or not head_pbx.is_file()
            or not _safe_pbx_file(root_res, head_pbx)
        ):
            continue
        pkg_rel = pbx.parent.parent.relative_to(tree_res).as_posix()
        local = {
            s if pkg_rel == "." else s.removeprefix(f"{pkg_rel}/")
            for s in swifts
            if pkg_rel == "." or s.startswith(f"{pkg_rel}/")
        }
        updated = _sync_one_pbxproj(
            head_pbx.read_text(errors="replace"),
            pbx.read_text(errors="replace"),
            local,
        )
        if updated is not None:
            pbx.write_text(updated)


def _balanced_call_body(text: str, open_pos: int) -> str:
    res = _scan_balanced(text, open_pos, "(", ")")
    return text[open_pos : res[0]] if res is not None else text[open_pos:]


def _swift_package_target(root_pkg: Path, work_pkg: Path, rel_test: str) -> str | None:
    best: tuple[int, str] | None = None
    for folder in (work_pkg, root_pkg):
        manifest = folder / "Package.swift"
        if not manifest.is_file():
            continue
        text = manifest.read_text(errors="replace")
        for match in SPM_TEST_TARGET.finditer(text):
            body = _balanced_call_body(text, match.end())
            nm = SPM_NAME.search(body)
            if not nm:
                continue
            target = nm.group(1)
            pm = SPM_PATH.search(body)
            base = (pm.group(1) if pm else f"Tests/{target}").strip("/")
            if rel_test == base or rel_test.startswith(f"{base}/"):
                cand = (len(base), target)
                if best is None or cand > best:
                    best = cand
        if best is not None:
            return best[1]
    parts = PurePosixPath(rel_test).parts
    return parts[1] if len(parts) >= 3 and parts[0] == "Tests" else None


def _swift_package_path(seg: list[str]) -> str | None:
    for i, tok in enumerate(seg):
        if tok == "--package-path" and i + 1 < len(seg):
            return seg[i + 1]
        if tok.startswith("--package-path="):
            return tok.partition("=")[2]
    return None


def prepare_swiftpm(root_pkg: Path, work_pkg: Path, pkg_arg: str | None) -> None:
    """Reuse provisioned SwiftPM checkouts and workspace state offline in `work_pkg`."""
    import shutil

    src = root_pkg / pkg_arg if pkg_arg else root_pkg
    dst = work_pkg / pkg_arg if pkg_arg else work_pkg
    if src.resolve() == dst.resolve():
        return
    src_build = src / ".build"
    dst_build = dst / ".build"
    if (src_build / "checkouts").is_dir():
        dst_build.mkdir(parents=True, exist_ok=True)
        for sub in ("checkouts", "repositories"):
            s_dir, d_dir = src_build / sub, dst_build / sub
            if s_dir.is_dir() and not d_dir.exists():
                shutil.copytree(s_dir, d_dir, symlinks=True)
        ws = src_build / "workspace-state.json"
        if ws.is_file():
            text = ws.read_text(errors="replace")
            src_res, dst_res = str(src.resolve()), str(dst.resolve())
            text = text.replace(src_res, dst_res).replace(str(src), str(dst))
            (dst_build / "workspace-state.json").write_text(text)
    src_res_file, dst_res_file = src / "Package.resolved", dst / "Package.resolved"
    if (
        src_res_file.is_file()
        and dst_res_file.is_file()
        and src_res_file.read_bytes() != dst_res_file.read_bytes()
    ):
        shutil.copy2(src_res_file, dst_res_file)


def _detached_root(
    root_pkg: Path, work_pkg: Path, repo_root: Path | None
) -> Path | None:
    if repo_root is None:
        return None
    pkg_res, root_res = root_pkg.resolve(), repo_root.resolve()
    if not pkg_res.is_relative_to(root_res):
        return None
    work_root = work_pkg.resolve()
    for _ in pkg_res.relative_to(root_res).parts:
        work_root = work_root.parent
    return work_root


def _swift_configuration(seg: list[str]) -> str | None:
    for i, tok in enumerate(seg):
        if tok in {"--configuration", "-c"} and i + 1 < len(seg):
            return seg[i + 1]
        if tok.startswith(("--configuration=", "-c=")):
            return tok.partition("=")[2]
    return None


SWIFT_TOP_VALUE = frozenset(
    {"--package-path", "--scratch-path", "--build-path", "-c", "--configuration"}
)


def _is_swift_test_toks(toks: list[str]) -> bool:
    if not toks or Path(toks[0]).name != "swift":
        return False
    i = 1
    while i < len(toks) and toks[i].startswith("-"):
        i += 2 if toks[i] in SWIFT_TOP_VALUE else 1
    return i < len(toks) and toks[i] == "test"


def _swift_tool_context(
    cmd: list[str],
    segments: Callable[[list[str]], list[list[str]]],
    kind: Literal["swift-test", "xcodebuild"],
    base_dir: Path,
    repo_root: Path | None,
    *,
    env_base: Mapping[str, str] | None = None,
) -> tuple[list[str], Path, dict[str, str]] | None:
    """Resolve the `swift test` or `xcodebuild test` invocation tokens, working dir, and shell env."""
    env = os.environ if env_base is None else env_base
    exec_cwd = base_dir.resolve()
    shell_env: dict[str, str] = {}
    for seg in segments(cmd):
        pref, unsets, toks = split_env_prefix_full(seg)
        if not toks:
            assign_expanded(shell_env, pref, exec_cwd, env, repo_root)
            continue
        if toks[0] == "export":
            apply_shell_export(shell_env, toks, exec_cwd, env, repo_root)
            continue
        if toks[0] == "cd" and len(toks) >= 2:
            raw_dir = expand_shell_value(
                toks[1], exec_cwd, {**env, **shell_env}, repo_root
            )
            exec_cwd = (
                Path(raw_dir) if Path(raw_dir).is_absolute() else exec_cwd / raw_dir
            ).resolve()
            continue
        matched = (
            _is_swift_test_toks(toks)
            if kind == "swift-test"
            else (any(Path(t).name == "xcodebuild" for t in toks) and "test" in toks)
        )
        if matched:
            seg_env = {k: v for k, v in shell_env.items() if k not in unsets}
            assign_expanded(seg_env, pref, exec_cwd, env, repo_root)
            return toks, exec_cwd, seg_env
    return None


def resolve_xcode_bundle(
    cmd: list[str],
    segments: Callable[[list[str]], list[list[str]]],
    root_pkg: Path,
    repo_root: Path | None,
) -> tuple[Path, Path] | None:
    """Resolve `(bundle_path, exec_cwd)` for an `xcodebuild test` gate in its invocation cwd/env."""
    ctx = _swift_tool_context(cmd, segments, "xcodebuild", root_pkg, repo_root)
    if ctx is None:
        return None
    toks, exec_cwd, seg_env = ctx
    raw: str | None = None
    for i, tok in enumerate(toks):
        if tok == "-resultBundlePath" and i + 1 < len(toks):
            raw = toks[i + 1]
            break
    if not raw:
        return None
    expanded = (
        expand_shell_value(raw, exec_cwd, {**os.environ, **seg_env}, repo_root)
        if is_shell_wrapper(cmd)
        else raw
    )
    bundle = Path(expanded) if Path(expanded).is_absolute() else exec_cwd / expanded
    return bundle, exec_cwd


def _resolve_swift_pkg_arg(
    gate: Gate,
    raw_arg: str | None,
    exec_cwd: Path,
    seg_env: Mapping[str, str],
    root_pkg: Path | None,
    repo_root: Path | None,
) -> str | None:
    pkg_res = root_pkg.resolve() if root_pkg is not None else exec_cwd
    if not raw_arg:
        if exec_cwd != pkg_res and exec_cwd.is_relative_to(pkg_res):
            return exec_cwd.relative_to(pkg_res).as_posix()
        return None
    expanded = (
        expand_shell_value(raw_arg, exec_cwd, {**os.environ, **seg_env}, repo_root)
        if is_shell_wrapper(gate["command"])
        else raw_arg
    )
    if root_pkg is None:
        return expanded
    cand = (
        Path(expanded) if Path(expanded).is_absolute() else exec_cwd / expanded
    ).resolve()
    if cand == pkg_res:
        return None
    if cand.is_relative_to(pkg_res):
        return cand.relative_to(pkg_res).as_posix()
    if repo_root is not None and cand.is_relative_to(repo_root.resolve()):
        return os.path.relpath(cand, pkg_res).replace("\\", "/")
    return expanded


def swift_package_rel(
    gate: Gate,
    segments: Callable[[list[str]], list[list[str]]],
    *,
    root_pkg: Path | None = None,
    repo_root: Path | None = None,
) -> str | None:
    """Return package-root-relative SwiftPM directory from `--package-path` or `cd`, if any."""
    ctx = _swift_tool_context(
        gate["command"], segments, "swift-test", root_pkg or Path("."), repo_root
    )
    if ctx is None:
        return None
    toks, exec_cwd, seg_env = ctx
    return _resolve_swift_pkg_arg(
        gate, _swift_package_path(toks), exec_cwd, seg_env, root_pkg, repo_root
    )


def swift_command(
    root_pkg: Path,
    work_pkg: Path,
    gate: Gate,
    rel_test: str,
    test_name: str,
    *,
    is_shell: Callable[[list[str]], bool],
    segments: Callable[[list[str]], list[list[str]]],
    repo_root: Path | None = None,
    sw_env: Mapping[str, str] | None = None,
    tree: Path | None = None,
    scratch: Path | None = None,
) -> tuple[list[str], Path, dict[str, str]] | None:
    """Build `(command, work_cwd, seg_env)` for a single `xcodebuild` or `swift test` target."""
    cmd = gate["command"]
    joined = " ".join(cmd)
    src = (
        work_pkg / rel_test if (work_pkg / rel_test).is_file() else root_pkg / rel_test
    )
    cls = _swift_declaring_class(src, test_name)
    env = os.environ if sw_env is None else sw_env
    if "xcodebuild" in joined:
        live_ctx = _swift_tool_context(cmd, segments, "xcodebuild", root_pkg, repo_root)
        live_cwd = live_ctx[1] if live_ctx is not None else root_pkg
        work_cwd = _detached_cwd(root_pkg, work_pkg, live_cwd)
        target = _xcode_target_for(
            root_pkg, work_pkg, rel_test, live_cwd=live_cwd, work_cwd=work_cwd
        )
        cls_name = cls or PurePosixPath(rel_test).stem
        bundle_path = (
            str((scratch or tree.resolve().parent) / XCODE_RESULT_BUNDLE)
            if tree is not None
            else XCODE_RESULT_BUNDLE
        )
        return _xcode_command(
            cmd,
            f"-only-testing:{target}/{cls_name}/{test_name}",
            is_shell,
            segments,
            root_pkg,
            work_pkg,
            repo_root,
            env,
            bundle_path,
        )
    ctx = _swift_tool_context(cmd, segments, "swift-test", root_pkg, repo_root)
    if ctx is None:
        return None
    swift_seg, exec_cwd, seg_env = ctx
    raw_pkg = _swift_package_path(swift_seg)
    pkg_arg = _resolve_swift_pkg_arg(
        gate, raw_pkg, exec_cwd, seg_env, root_pkg, repo_root
    )
    work_cwd = _detached_cwd(root_pkg, work_pkg, exec_cwd)
    pkg_flags = ["--package-path", pkg_arg] if raw_pkg and pkg_arg else []
    raw_cfg = _swift_configuration(swift_seg)
    cfg = (
        expand_shell_value(raw_cfg, exec_cwd, {**env, **seg_env}, repo_root)
        if raw_cfg and is_shell(cmd)
        else raw_cfg
    )
    cfg_flags = ["--configuration", cfg] if cfg else []
    spm_root = root_pkg / pkg_arg if pkg_arg else root_pkg
    spm_work = work_pkg / pkg_arg if pkg_arg else work_pkg
    spm_rel = rel_test
    if pkg_arg:
        prefix = pkg_arg.strip("/") + "/"
        if spm_rel.startswith(prefix):
            spm_rel = spm_rel.removeprefix(prefix)
    module = _swift_package_target(spm_root, spm_work, spm_rel)
    if module is not None:
        flt = (
            rf"^{re.escape(module)}\.{re.escape(cls)}/{re.escape(test_name)}(\(\))?$"
            if cls is not None
            else rf"^{re.escape(module)}[./]{re.escape(test_name)}(\(\))?$"
        )
    else:
        flt = (
            rf"(^|\.){re.escape(cls)}/{re.escape(test_name)}(\(\))?$"
            if cls is not None
            else rf"(^|\.|/){re.escape(test_name)}(\(\))?$"
        )
    argv = [
        *managed_command(["swift"], root_pkg),
        "test",
        *pkg_flags,
        *cfg_flags,
        "--skip-update",
        "--disable-automatic-resolution",
        "--filter",
        flt,
    ]
    return argv, (work_pkg if pkg_flags else work_cwd), seg_env
