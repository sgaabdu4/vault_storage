"""The rules for the text of a pull request body."""

from __future__ import annotations

import json
import re
import subprocess
import sys
import threading
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import quote

from closing_words import Closing, closing_problems, pull_closing, unsent_closing
from gate_config import JsonObject, JsonValue
from pr_size import HTML_COMMENT, blank, size_problems
from project_files import GIT_LISTING
from source_scan import private_body_text, split_outside

if TYPE_CHECKING:
    from shipping import ShippingPolicy, _PullRequest

UNDO_LINE = re.compile(r"^[ \t]*Undo:[ \t]*\S", re.MULTILINE)
MERMAID_FENCE = re.compile(
    r"^[ \t]*(`{3,}|~{3,})[ \t]*(\w*)[^\n]*\n?(.*?)(?:^[ \t]*\1[`~]*[ \t]*$|\Z)",
    re.MULTILINE | re.DOTALL,
)
MAX_LABEL_CHARACTERS = 13
FLOW_HEAD = re.compile(r"(?:flowchart|graph)\b(?:[ \t]+(?:TD|TB|BT|RL|LR)\b)?[ \t]*;?")
NON_LABEL_STATEMENT = re.compile(
    r"(?:%%|subgraph\b|end\b|style\b|classDef\b|class\b|linkStyle\b|direction\b"
    r"|click\b|acc(?:Title|Descr)\b|title\b(?![ \t]*[\[({>]))"
)
ENTITY_CODE = re.compile(r"#\w+;")
DASH_LABEL = re.compile(r"(?:--|==|-\.)[ \t]+(.+?)[ \t]+(?:-->|==>|\.->|---|===|-\.-)")
QUOTED_PIPE_LABEL = re.compile(r'\|("[^"\n]*")\|')
PIPE_LABEL = re.compile(r"\|([^|\n]*)\|")
ATTRIBUTE_LABEL = re.compile(
    r"""(\w[\w-]*)@\{[^}\n]*?label:[ \t]*["']([^"'\n]*)["'][^}\n]*\}"""
)
SHAPE_LABEL = re.compile(
    r"(\w[\w-]*)(\(\(\(|\(\[|\[\(|\(\(|\[\[|\{\{|\[[/\\]?|[({>])[ \t]*"
    r'("[^"\n]*"|.*?)[ \t]*(\)\)\)|\]\)|\)\]|\)\)|\]\]|\}\}|[/\\]?\]|[)}])'
)
ACC_BLOCK = re.compile(r"accDescr[ \t]*\{")
CLASS_SUFFIX = re.compile(r":::[\w-]+")
ARROW = re.compile(r"[<>ox]?(?:--+|==+|-\.+)[>ox]?|~~~+|&")
BARE_ID = re.compile(r"\w[\w-]*")
LINE_BREAK = re.compile(r"<br[ \t]*/?>", re.IGNORECASE)
NOT_CHECKED_LINE = re.compile(r"^[ \t]*(?:[-*][ \t]+)?Not checked:(.*)$", re.MULTILINE)
EMPTY_ANSWER = re.compile(r"(?:none|nothing|n/a)?[ \t]*[-—–]*", re.IGNORECASE)
DEPENDENCY_BOTS = frozenset({"dependabot[bot]", "renovate[bot]"})


def _diagrams(body: str) -> list[str]:
    """The text of each Mermaid block that GitHub draws; examples in other fences and comments do not count."""
    text = HTML_COMMENT.sub(blank, body.replace("\r\n", "\n"))
    return [
        fence.group(3)
        for fence in MERMAID_FENCE.finditer(text)
        if fence.group(2).lower() == "mermaid"
    ]


def _flow_statements(block: str) -> list[str]:
    lines = [line.strip() for line in block.split("\n")]
    if lines and lines[0] == "---" and "---" in lines[1:]:
        lines = lines[lines.index("---", 1) + 1 :]
    statements: list[str] = []
    header = False
    closing = ""
    for line in lines:
        if closing:
            closing = "" if closing in line else closing
            continue
        if line.startswith("%%{") and "}%%" not in line:
            closing = "}%%"
        if ACC_BLOCK.match(line) and "}" not in line:
            closing = "}"
        if not line or line.startswith("%%"):
            continue
        if not header:
            head = FLOW_HEAD.match(line)
            if not head:
                return []
            header = True
            line = line[head.end() :]
        statements.extend(split_outside(ENTITY_CODE.sub("\x00", line)))
    return [
        statement.strip()
        for statement in statements
        if statement.strip() and not NON_LABEL_STATEMENT.match(statement.strip())
    ]


def _statement_labels(statement: str, defined: set[str]) -> tuple[list[str], list[str]]:
    """The label texts a statement defines, and the node IDs it only mentions."""
    labels: list[str] = []

    def attribute(match: re.Match[str]) -> str:
        defined.add(match.group(1))
        labels.append(match.group(2).strip())
        return " "

    def node(match: re.Match[str]) -> str:
        defined.add(match.group(1))
        label = match.group(3).strip().strip('"')
        closer = match.group(4)
        if closer in ("/]", "\\]") and match.group(2) not in ("[/", "[\\"):
            label += closer[0]
        labels.append(label)
        return " "

    def edge(match: re.Match[str]) -> str:
        labels.append(match.group(1).strip().strip('"'))
        return " "

    statement = QUOTED_PIPE_LABEL.sub(edge, statement)
    statement = SHAPE_LABEL.sub(node, ATTRIBUTE_LABEL.sub(attribute, statement))
    statement = DASH_LABEL.sub(edge, PIPE_LABEL.sub(edge, statement))
    rest = ARROW.sub(" ", CLASS_SUFFIX.sub(" ", statement))
    return labels, BARE_ID.findall(rest)


def _label_problems(body: str) -> list[str]:
    """Name every flowchart label line over the limit; empty when all fit."""
    found_problems: list[str] = []
    for block in _diagrams(body):
        defined: set[str] = set()
        labels: list[str] = []
        mentioned: list[str] = []
        for statement in _flow_statements(block):
            found, bare = _statement_labels(statement, defined)
            labels += found
            mentioned += bare
        labels += [name for name in mentioned if name not in defined]
        for label in labels:
            for part in LINE_BREAK.split(label):
                shown = part.strip()
                if len(shown) > MAX_LABEL_CHARACTERS:
                    note = (
                        "; each entity code such as #quot; counts as one character"
                        if "\x00" in shown
                        else ""
                    )
                    found_problems.append(
                        f'Mermaid label line "{shown.replace(chr(0), "#;")}" has '
                        f"{len(shown)} characters; the limit is {MAX_LABEL_CHARACTERS}, "
                        "because GitHub cuts longer lines at zoom levels other than 100%. "
                        'Split the label with <br> into shorter lines, such as A["Pull request<br>opened"]'
                        f"{note}"
                    )
    return list(dict.fromkeys(found_problems))


def body_problems(body: str, closing: Closing | None = None) -> list[str]:
    """List every failing PR body rule in one pass; empty when it passes."""
    problems: list[str] = []
    opening = next((line for line in body.splitlines() if line.strip()), "")
    if opening.rstrip() != "## Summary":
        problems.append(
            "PR body must open with a `## Summary` heading and bullets on what "
            "changes for the user"
        )
    if not UNDO_LINE.search(body):
        problems.append(
            "PR body needs a line that starts `Undo:` and lists the undo steps"
        )
    if len(_diagrams(body)) < 2:
        problems.append(
            "PR body needs a `Before and after` part with two or more Mermaid diagrams: "
            "one of the old flow and one of the new flow for each main change, "
            "or two or more of the new flows when no old flow exists"
        )
    problems.extend(_label_problems(body))
    has_not_checked = any(
        not EMPTY_ANSWER.fullmatch(found.strip().rstrip("."))
        for found in NOT_CHECKED_LINE.findall(body)
    )
    if not has_not_checked:
        problems.append(
            "PR body needs a line that starts `Not checked:`, with the answer on that line: "
            "`Not checked: <what no check covered>`, "
            "or `Not checked: None — <reason>`"
        )
    problems.extend(size_problems(body))
    problems.extend(closing_problems(body, *closing) if closing else [])
    problems.extend(private_body_text(body))
    return problems


def body_problem(body: str) -> str | None:
    """Name what a PR body lacks or has too much of; None when it passes."""
    problems = body_problems(body)
    return "\n".join(problems) if problems else None


def _at(value: JsonValue, *keys: str) -> JsonValue:
    for key in keys:
        if not isinstance(value, dict):
            return None
        value = value.get(key)
    return value


def pull_problem(pull: JsonObject, root: Path, number: int) -> str | None:
    """Name what the text of a pull request lacks, as GitHub gives it; None when it passes. CI, `pr-text` and `ship` all call this."""
    from shipping import ShippingError, load_policy
    from update_runner import UPDATE_BRANCH

    head_repo = _at(pull, "head", "repo", "full_name")
    if (
        _at(pull, "head", "ref") == UPDATE_BRANCH
        and head_repo
        and head_repo == _at(pull, "base", "repo", "full_name")
    ):
        return None
    if str(_at(pull, "user", "login") or "") in DEPENDENCY_BOTS:
        return None
    try:
        policy = load_policy(root, required=False)
    except ShippingError:
        policy = None
    if policy is not None and _at(pull, "base", "ref") != policy["base"]:
        return None
    body = str(pull.get("body") or "")
    problems = body_problems(body, pull_closing(pull, root))
    if (
        policy is not None
        and policy["ui_paths"]
        and (
            ui := ui_problem(
                root,
                str(_at(pull, "base", "repo", "full_name") or ""),
                (number, str(_at(pull, "head", "sha") or "")),
                body,
                policy["ui_paths"],
                str(_at(pull, "base", "sha") or ""),
            )
        )
    ):
        problems.append(ui)
    if problems:
        joined = "\n".join(problems)
        return f"{joined}. Edit the PR text; this check runs again on each edit."
    return None


def ready_problem(pull: _PullRequest, root: Path, number: int) -> str | None:
    """The CI text check on a pull request that `ship` has already read."""
    return pull_problem(
        {
            "head": {
                "ref": pull.head_ref,
                "sha": pull.head_sha,
                "repo": {"full_name": pull.head_repository},
            },
            "base": {
                "ref": pull.base_ref,
                "sha": pull.base_sha,
                "repo": {
                    "full_name": pull.base_repository,
                    "default_branch": pull.default_branch,
                },
            },
            "body": pull.body,
        },
        root,
        number,
    )


def event_problem(event_path: str, root: Path = Path()) -> str | None:
    """Name what the text of the PR in a GitHub event file lacks; None when it passes."""
    pull = json.loads(Path(event_path).read_text())["pull_request"]
    return pull_problem(pull, root, pull["number"])


def fetch_pull(root: Path, repository: str, number: int) -> JsonObject:
    from shipping import ShippingError, gh

    pull = json.loads(gh(root, "api", f"repos/{repository}/pulls/{number}"))
    if not isinstance(pull, dict):
        raise ShippingError("the pull request answer is not an object")
    return pull


def _diff_command(env: dict[str, str] | None) -> tuple[str, ...]:
    if env is None:
        return "git", "diff"
    from worktree_guard import guarded_diff_command

    return guarded_diff_command()


def _run(
    root: Path,
    command: list[str],
    env: dict[str, str] | None,
    answers: tuple[int, ...] = (0,),
) -> tuple[int, str, str]:
    """A Git start in `root`: through the guarded runner when `env` is a guarded environment, whose error text is in its refusal."""
    if env is None:
        done = subprocess.run(
            command, cwd=root, capture_output=True, text=True, check=False
        )
        return done.returncode, done.stdout, done.stderr
    from worktree_guard import guarded_run

    return guarded_run(command, root, env, answers=answers)


def _local_changed_files(
    root: Path, base: str, env: dict[str, str] | None
) -> list[dict[str, JsonValue]]:
    """Changed and untracked files against base, shaped like GitHub PR file records."""
    code, listed, error = _run(
        root, [*_diff_command(env), "--name-status", "-M", "-z", base, "--"], env
    )
    if code != 0:
        detail = error.strip() or "git diff failed"
        raise ValueError(
            f"Cannot compare local changes against --base {base!r}: {detail}"
        )
    items: list[dict[str, JsonValue]] = []
    seen: set[str] = set()
    if listed:
        tokens = listed.split("\0")
        idx = 0
        while idx < len(tokens) and tokens[idx]:
            status = tokens[idx]
            idx += 1
            if status.startswith(("R", "C")) and idx + 1 < len(tokens):
                prev, curr = tokens[idx], tokens[idx + 1]
                idx += 2
                items.append(
                    {
                        "filename": curr,
                        "previous_filename": prev,
                        "status": "copied" if status.startswith("C") else "renamed",
                    }
                )
                seen.add(curr)
            elif idx < len(tokens):
                curr = tokens[idx]
                idx += 1
                kind = (
                    "added"
                    if status == "A"
                    else ("removed" if status == "D" else "modified")
                )
                items.append({"filename": curr, "status": kind})
                seen.add(curr)
    code, untracked, _ = _run(
        root, [*GIT_LISTING, "ls-files", "--others", "--exclude-standard", "-z"], env
    )
    if code == 0:
        for name in untracked.split("\0"):
            if name and name not in seen and (root / name).is_file():
                items.append({"filename": name, "status": "added"})
                seen.add(name)
    return items


def _tracked_patch_stats(
    root: Path, base: str, names: list[str], env: dict[str, str] | None
) -> dict[str, bool]:
    if not names:
        return {}
    command = [*_diff_command(env), "--numstat", "--no-renames", "-z", base, "--"]
    code, counted, _ = _run(root, [*command, *names], env)
    if code != 0:
        return {}
    stats: dict[str, bool] = {}
    for entry in counted.split("\0"):
        if not entry:
            continue
        added, removed, path = entry.split("\t", 2)
        stats[path] = added == removed == "-"
    return stats


def _attach_local_patches(
    root: Path,
    base: str,
    items: list[dict[str, JsonValue]],
    patterns: list[str],
    env: dict[str, str] | None,
) -> None:
    from ui_proof import matches

    tracked = [
        str(item["filename"])
        for item in items
        if item.get("status") not in {"removed", "added"}
        and matches(str(item["filename"]), patterns)
    ]
    stats = _tracked_patch_stats(root, base, tracked, env)
    if env is not None:
        unchanged = set(tracked).difference(stats)
        items[:] = [item for item in items if str(item["filename"]) not in unchanged]
    for item in items:
        name = str(item["filename"])
        if item.get("status") == "removed" or not matches(name, patterns):
            continue
        if item.get("status") == "added":
            path = root / name
            if path.is_file():
                raw = path.read_bytes()
                if b"\x00" not in raw[:8192]:
                    text = raw.decode(errors="replace")
                    item["patch"] = "\n".join(f"+{line}" for line in text.splitlines())
            continue
        if stats.get(name):
            continue
        code, patch, _ = _run(root, [*_diff_command(env), base, "--", name], env)
        if code == 0 and patch:
            item["patch"] = patch


def _local_gitlab_context(
    root: Path, env: dict[str, str] | None = None
) -> tuple[str, str | None] | None:
    from forge import detect_forge, gitlab_origin
    from shipping import ShippingError, git

    if detect_forge(root, env) != "gitlab":
        return None
    try:
        if env is None:
            origin_url = git(root, "remote", "get-url", "origin")
        else:
            origin_url = _run(
                root, ["git", "remote", "get-url", "origin"], env, (0, 2)
            )[1]
    except ShippingError:
        return None
    try:
        return gitlab_origin(origin_url.strip())
    except ValueError:
        return None


def _verify_local_base(
    root: Path, base: str, env: dict[str, str] | None = None
) -> str | None:
    command = ["git", "rev-parse", "--verify", "--quiet", base + "^{commit}"]
    code, _, error = _run(root, command, env, (0, 1))
    if code != 0:
        detail = error.strip() or "unknown revision"
        return f"Cannot compare local changes against --base {base!r}: {detail}"
    return None


def _git_out(root: Path, *arguments: str, env: dict[str, str] | None = None) -> str:
    return _run(root, ["git", *arguments], env, (0, 1))[1].strip()


def _release_base(
    root: Path, base: str | None, shipping_base: str, env: dict[str, str] | None = None
) -> bool:
    """Whether `--base` names a branch other than the shipping base from a branch that is not a hotfix: CI's `pr text` and `ship` judge only the text of such a release PR."""
    name = base or shipping_base
    for prefix in ("refs/", "heads/", "remotes/", "origin/"):
        name = name.removeprefix(prefix)
    return (
        name not in (shipping_base, "HEAD")
        and bool(
            _git_out(
                root,
                "for-each-ref",
                "--count=1",
                "--format=%(refname)",
                f"refs/heads/{name}",
                f"refs/remotes/origin/{name}",
                env=env,
            )
        )
        and not _git_out(
            root, "symbolic-ref", "--short", "-q", "HEAD", env=env
        ).startswith("hotfix/")
    )


def load_pr_policy(root: Path, *, guarded: bool) -> ShippingPolicy | None:
    from shipping import load_policy, reading_newer_policy_keys

    if guarded:
        with reading_newer_policy_keys():
            return load_policy(root, required=False, nightly=False)
    return load_policy(root, required=False)


def _local_form_problems(
    root: Path,
    body: str,
    files: list[dict[str, JsonValue]],
    paths: list[str],
    reading: tuple[str, tuple[str, ...], dict[str, str] | None],
    pictures: Path | None,
) -> list[str]:
    from plans import held_text

    ref, before, env = reading

    def form(listed: list[dict[str, JsonValue]]) -> list[str]:
        return _ui_form_problems(
            listed,
            body,
            paths,
            lambda plan: (
                (root / plan).read_text()
                if env is None or (root / plan).is_file()
                else ""
            ),
            gitlab=_local_gitlab_context(root, env),
            pictures=pictures,
            read_before=lambda old_name: [
                held_text(root, reference, old_name, env=env) for reference in before
            ],
            root=root,
        )

    found = form(files)
    if found:
        from local_ui_proof import without_format_only

        try:
            kept = without_format_only(root, ref, None, files, paths, env)
        except ValueError as error:
            from worktree_guard import add_findings

            add_findings(error, found)
            raise
        found = form(kept) if len(kept) < len(files) else found
    return found


def _read_env(env: dict[str, str] | None) -> dict[str, str]:
    from worktree_guard import guarded_git_env

    return env or guarded_git_env()


def _diff_env(root: Path, env: dict[str, str]) -> dict[str, str]:
    from worktree_guard import guarded_diff_env

    return guarded_diff_env(root, env)


def local_body_problems(
    root: Path,
    body: str,
    base: str | None,
    pictures: Path | None,
    *,
    guarded: bool = False,
    env: dict[str, str] | None = None,
    so_far: list[str] | None = None,
) -> list[str]:
    """What CI's text and screen checks find in a body that is not sent yet; a local picture path counts when it exists under `pictures`; a guarded check reads Git with `env`, or a new guarded environment, and `so_far` keeps its findings when it stops early."""
    from shipping import ShippingError

    read_env = _read_env(env) if guarded else None
    problems = [] if so_far is None else so_far
    problems += body_problems(body)
    problems += closing_problems(body, *unsent_closing(root, base, read_env))
    try:
        policy = load_pr_policy(root, guarded=guarded)
    except ShippingError as error:
        if guarded:
            return [*problems, str(error)]
        policy = None
    release = policy is not None and _release_base(root, base, policy["base"], read_env)
    base_error = (
        _verify_local_base(root, base, read_env)
        if base is not None and not release
        else None
    )
    if base_error is not None:
        problems.append(base_error)
    if policy is not None and policy["ui_paths"] and base_error is None and not release:
        from plans import default_branch_point, release_references

        fork = base and _git_out(root, "merge-base", "HEAD", base, env=read_env)
        protected = (policy["base"], read_env) if read_env is not None else None
        point = default_branch_point(root, protected=protected)
        if guarded and not (fork if base else point):
            refs = (
                (base,)
                if base
                else release_references(root, shipping_base=policy["base"])
            )
            if any(
                _git_out(root, "rev-parse", "--verify", "--quiet", ref, env=read_env)
                for ref in refs
            ):
                return [
                    *problems,
                    "Cannot find a common ancestor with the local PR base. Fetch its history, then retry.",
                ]
        ref = fork or base or point or "HEAD"
        try:
            diff_env = None if read_env is None else _diff_env(root, read_env)
            files = _local_changed_files(root, ref, diff_env)
        except ValueError as error:
            if guarded:
                raise
            problems.append(str(error))
        else:
            paths = policy["ui_paths"]
            _attach_local_patches(root, ref, files, paths, diff_env)
            before = tuple(dict.fromkeys(r for r in (ref, point) if r))
            problems += _local_form_problems(
                root, body, files, paths, (ref, before, diff_env), pictures
            )
    return problems


def _local_pr_text(root: Path, body_file: str, base: str | None) -> int:
    body = sys.stdin.read() if body_file == "-" else Path(body_file).read_text()
    pictures = None if body_file == "-" else Path(body_file).resolve().parent
    problems = local_body_problems(root, body, base, pictures)
    if problems:
        joined = "\n".join(problems)
        print(f"Hard Eng: {joined}", file=sys.stderr)
        return 1
    print(f"PASS pr-text: {body_file}")
    return 0


def pr_text_command(
    root: Path,
    pr: str | None = None,
    body_file: str | None = None,
    base: str | None = None,
) -> int:
    """Run the CI text check on a pull request or local body file; 1 with the reason on a fault."""
    if body_file:
        if pr:
            print(
                "Hard Eng: pass either --pr or --body-file, not both", file=sys.stderr
            )
            return 1
        return _local_pr_text(root, body_file, base)
    if not pr:
        print(
            "Hard Eng: pass --pr <URL or number> or --body-file <path>", file=sys.stderr
        )
        return 1
    from forge import detect_forge, is_gitlab_mr_url

    if is_gitlab_mr_url(pr) or (pr.isdecimal() and detect_forge(root) == "gitlab"):
        from gitlab_ship import gitlab_pr_text_command

        return gitlab_pr_text_command(root, pr)
    from shipping import _pr_url, git, origin_repository

    repository = origin_repository(git(root, "remote", "get-url", "origin").strip())
    if pr.isdecimal():
        number = int(pr)
    else:
        owner, name, number = _pr_url(pr)
        if f"{owner}/{name}".lower() != repository.lower():
            print(
                f"Hard Eng: the PR URL repository does not match origin ({repository}); "
                "its policy is the one that this checkout holds",
                file=sys.stderr,
            )
            return 1
    problem = pull_problem(fetch_pull(root, repository, number), root, number)
    if problem:
        print(f"Hard Eng: {problem}", file=sys.stderr)
        return 1
    print(f"PASS pr-text: {repository}#{number}")
    return 0


def _source_texts(
    items: list[tuple[str, str | None]],
    read_file: Callable[[str], str],
) -> dict[str, str | None]:
    from pathlib import PurePosixPath

    from plans import _is_test as is_test_path
    from project_files import parallel_map

    need = [
        name
        for name, patch in items
        if patch is not None
        and not is_test_path(PurePosixPath(name))
        and (
            PurePosixPath(name).suffix.lower() in {".dart", ".swift"}
            or "/*" in patch
            or "*/" in patch
        )
    ]
    unique = list(dict.fromkeys(need))
    if not unique:
        return {}

    def load(name: str) -> str | None:
        try:
            return read_file(name)
        except (OSError, ValueError):
            return None

    return dict(zip(unique, parallel_map(load, unique), strict=True))


def _plan_reference_problems(
    files: list[dict[str, JsonValue]],
    visible: list[str],
    body: str,
    note: bool,
    read_plan: Callable[[str], str],
    read_before: Callable[[str], Sequence[str | None] | str | None] | None,
) -> list[str]:
    from plan_parent import named_parents
    from plan_tests import plan_item_unchanged
    from plans import is_plan_path
    from project_files import parallel_map
    from ui_plan_owner import plans_reference_problem
    from ui_proof import reference_problem

    plan_items = [
        item
        for item in files
        if is_plan_path(Path(str(item["filename"]))) and item.get("status") != "removed"
    ]
    if not plan_items:
        problem = reference_problem("", visible, body, note)
        return [problem] if problem else []

    def load_one(
        item: dict[str, JsonValue],
    ) -> tuple[str, str | None, str | None]:
        plan = str(item["filename"])
        try:
            after = read_plan(plan)
        except (OSError, ValueError) as error:
            return (
                plan,
                None,
                f"The plan {plan} cannot be read at the PR head ({error})",
            )
        if plan_item_unchanged(item, after, read_before, complete_only=True):
            return plan, None, None
        return plan, after, None

    loaded = parallel_map(load_one, plan_items)
    problems = [err for _, _, err in loaded if err is not None]
    texts = {plan: text for plan, text, _ in loaded if text is not None}
    if texts:
        parents = named_parents(texts)
        active = {plan: text for plan, text in texts.items() if plan not in parents}
        problem = (
            plans_reference_problem(active, visible, body, note)
            if active
            else reference_problem("", visible, body, note)
        )
        if problem:
            problems.append(problem)
    elif not problems and (problem := reference_problem("", visible, body, note)):
        problems.append(problem)
    return problems


def _ui_form_problems(
    files: list[dict[str, JsonValue]],
    body: str,
    patterns: list[str],
    read_plan: Callable[[str], str],
    *,
    gitlab: tuple[str, str | None] | None = None,
    read_before: Callable[[str], Sequence[str | None] | str | None] | None = None,
    root: Path,
    pictures: Path | None = None,
) -> list[str]:
    from look import block_problem
    from ship_evidence import (
        UI_APPEARANCE_UNCHANGED,
        after_attachment_count,
        attachment_urls,
    )
    from ui_proof import (
        Change,
        file_names,
        ui_names,
        visible_files,
    )

    problems: list[str] = []
    urls: list[str] = []
    ui_paths = file_names(files, patterns)
    try:
        urls = attachment_urls(body, ui_paths, patterns, gitlab=gitlab, local=pictures)
    except ValueError as error:
        problems.append(str(error))
    after_count = (
        len(urls) // 2
        if urls
        else (after_attachment_count(body, gitlab, pictures) if ui_paths else 0)
    )
    if after_count and (problem := block_problem(body, after_count)):
        problems.append(problem)
    raw_changes = [
        (
            name,
            item["patch"]
            if is_new
            and item.get("status") != "removed"
            and isinstance(item.get("patch"), str)
            else None,
            bool(item.get("previous_filename") or item.get("status") == "renamed"),
        )
        for item in files
        for name, is_new in ui_names(item, patterns)
    ]
    source_texts = _source_texts(
        [(name, patch) for name, patch, _ in raw_changes], read_plan
    )

    def read_optional(path: str) -> str | None:
        try:
            return read_plan(path)
        except (KeyError, OSError, ValueError):
            return None

    changes = [
        Change(name, patch, source_texts.get(name), renamed=renamed)
        for name, patch, renamed in raw_changes
    ]
    visible = visible_files(changes, root, read_optional)
    if not visible:
        return problems
    note = bool(UI_APPEARANCE_UNCHANGED.search(body))
    problems.extend(
        _plan_reference_problems(files, visible, body, note, read_plan, read_before)
    )
    return problems


def _read_remote(root: Path, owner: str, name: str, plan: str, ref: str) -> str:
    from shipping import gh

    endpoint = (
        f"repos/{owner}/{name}/contents/{quote(plan, safe='/')}"
        f"?ref={quote(ref, safe='')}"
    )
    return gh(root, "api", "-H", "Accept: application/vnd.github.raw", endpoint)


def _merge_base_ref(
    root: Path, owner: str, name: str, base_sha: str, head_sha: str
) -> str | None:
    from shipping import gh

    if not head_sha:
        return None
    if head_sha == base_sha:
        return base_sha
    endpoint = (
        f"repos/{owner}/{name}/compare/"
        f"{quote(base_sha, safe='')}...{quote(head_sha, safe='')}"
    )
    try:
        data = json.loads(gh(root, "api", endpoint))
    except (OSError, ValueError):
        return None
    merge_base = _at(data, "merge_base_commit", "sha") if isinstance(data, dict) else ""
    return merge_base if isinstance(merge_base, str) and merge_base else None


def _remote_base_reader(
    root: Path, owner: str, name: str, head_sha: str, base_sha: str
) -> Callable[[str], str | None] | None:
    if not base_sha:
        return None
    lock = threading.Lock()
    resolved: list[str | None] = []

    def _read(plan: str) -> str | None:
        with lock:
            if not resolved:
                resolved.append(_merge_base_ref(root, owner, name, base_sha, head_sha))
            ref = resolved[0]
        if ref is None:
            return None
        try:
            return _read_remote(root, owner, name, plan, ref)
        except (OSError, ValueError):
            return None

    return _read


def ui_problems(
    root: Path,
    repository: str,
    pull: tuple[int, str],
    body: str,
    patterns: list[str],
    base_sha: str = "",
) -> list[str]:
    """List all screen-evidence form faults of a PR that changes a UI file."""
    from shipping import ShippingError
    from ui_proof import changed_files

    owner, _, name = repository.partition("/")
    number, head_sha = pull
    try:
        files = changed_files(root, owner, name, number)
    except ShippingError as error:
        return [f"The list of files that the PR changes is unavailable ({error})"]

    return _ui_form_problems(
        files,
        body,
        patterns,
        lambda plan: _read_remote(root, owner, name, plan, head_sha),
        read_before=_remote_base_reader(root, owner, name, head_sha, base_sha),
        root=root,
    )


def ui_problem(
    root: Path,
    repository: str,
    pull: tuple[int, str],
    body: str,
    patterns: list[str],
    base_sha: str = "",
) -> str | None:
    """The screen-evidence form of a PR that changes a UI file; CI has no captures, so it checks forms only."""
    problems = ui_problems(root, repository, pull, body, patterns, base_sha)
    return "\n".join(problems) if problems else None
