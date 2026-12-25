"""CI jobs for a project with Swift: Linux checks, macOS Swift checks and one required check."""

import os
import re
import subprocess
import sys
from argparse import ArgumentParser, ArgumentTypeError, Namespace
from collections.abc import Callable, Mapping
from contextlib import redirect_stdout, suppress
from pathlib import Path, PurePosixPath
from typing import NamedTuple

from gate_config import LANGUAGES, GateConfig, Group

JOB_BOUNDARY = re.compile(r"(?m)^(?=  [A-Za-z0-9_-]+:\n)")
CHECK_BASE_COMMAND = re.compile(
    r'(\.hooks/hard-eng\.py (?:impact|check) --base "\$BASE_SHA")'
)

FILTER_LANGUAGES = sorted({*LANGUAGES.values(), "swift"})


class LanguageFilter(NamedTuple):
    only: tuple[str, ...] = ()
    skip: tuple[str, ...] = ()


def add_language_filters(parser: ArgumentParser) -> ArgumentParser:
    exclusive = parser.add_mutually_exclusive_group()
    for flag, help_text in (
        ("only", "Run only the groups of this language and their dependency installs"),
        ("skip", "Skip the groups of this language"),
    ):
        exclusive.add_argument(
            f"--{flag}-language",
            action="append",
            choices=FILTER_LANGUAGES,
            default=[],
            help=help_text,
        )
    return parser


def shard_value(value: str) -> str:
    if value in ("rest", "merge"):
        return value
    if value.isascii() and value.isdecimal() and int(value) > 0:
        return str(int(value))
    raise ArgumentTypeError("--shard takes a shard number, rest or merge")


def add_shard_option(parser: ArgumentParser) -> ArgumentParser:
    parser.add_argument(
        "--shard",
        type=shard_value,
        help="Run test shard N, the gates outside the shards (rest), or merge the shard reports (merge)",
    )
    return parser


def add_text_commands(add_parser: Callable[..., ArgumentParser]) -> None:
    walls = add_parser(
        "text-walls",
        help="List screen text blocks over the caps, or judge server strings with --stdin",
    )
    walls.add_argument("paths", nargs="*")
    walls.add_argument("--stdin", action="store_true")
    add_parser(
        "ui-library", help="Write UI-LIBRARY.md from the ui_library folders"
    ).add_argument("--write", action="store_true", required=True)
    e2e_cleanup = add_parser(
        "e2e-cleanup", help="Check that no tagged E2E leftovers remain"
    )
    e2e_cleanup.add_argument("--run-id", default=None)
    e2e_tag = add_parser("e2e-tag", help="Print a run-scoped tag for E2E-created rows")
    e2e_tag.add_argument("--run-id", default=None)
    pr_text = add_parser("pr-text", help="Run the CI PR text check on a PR or file")
    pr_text.add_argument("--pr", help="PR URL or number")
    pr_text.add_argument(
        "--body-file", help="Check a local PR body file without GitHub"
    )
    pr_text.add_argument("--base", help="Git comparison base for --body-file")
    bloat = add_parser(
        "bloat-audit",
        help="List ranked test-only modules, thin wrappers and pass-through review candidates",
    )
    bloat.add_argument("paths", nargs="*")
    bloat.add_argument("--limit", type=int, default=25)
    bloat.add_argument("--json", action="store_true", dest="as_json")
    audit = add_parser(
        "bug-audit",
        help="Rank surviving bug-fix files that lack property-based tests",
    )
    audit.add_argument("--since", help="Only inspect commits after this Git ref")
    audit.add_argument(
        "--limit",
        type=int,
        default=50,
        help="Maximum bug-fix commits to inspect (default: 50)",
    )
    audit.add_argument(
        "--json",
        dest="as_json",
        action="store_true",
        help="Print machine-readable JSON output",
    )
    add_parser(
        "env-config",
        help="Check modular per-environment config, secret hygiene, and config owners (HE-ENV-CONFIG)",
    )
    stack = add_parser(
        "local-stack",
        help="Check the running local backend against environments/local.json, tell CI whether a change needs it, or write the missing start script and CI job (HE-ENV-CONFIG)",
    )
    stack.add_argument("action", choices=["smoke", "changed", "write"])
    stack.add_argument("--base", help="Git base for `changed`")
    stack.add_argument(
        "--supabase-status", help="Output of `supabase status -o json`; - reads stdin"
    )


def add_scope_options(checks: ArgumentParser) -> None:
    checks.add_argument(
        "--without-dependents",
        action="store_true",
        help="Check changed packages only; CI checks their dependents",
    )
    checks.add_argument(
        "--related-tests",
        action="store_true",
        help="Run only JavaScript tests related to the change; CI runs them all",
    )
    checks.add_argument(
        "--quick",
        action="store_true",
        help="Run only format, lint, types and the file secret scan; the Stop hook uses it",
    )
    checks.add_argument(
        "--static",
        action="store_true",
        help="Run only the read-only analyzer checks (complexity, dead code, duplicates, dependencies, React, security) of the changed packages, with no tests and no check that needs their coverage",
    )
    checks.add_argument(
        "--full",
        action="store_true",
        help="Run every gate here, also the tests, security and performance gates that CI runs when the remote base leaves the full check to CI",
    )
    checks.add_argument(
        "--gate",
        help="Run only the named gate (`<name>` or `<path>/<name>`) and its prerequisite installs",
    )
    checks.add_argument(
        "--commit-secrets",
        action="store_true",
        help="Run only the secret scan of the commits since --base, the plan checks and the changed-line text rules; pre-push uses it when CI runs the full check",
    )


NO_LANGUAGES = LanguageFilter()


def language_filter(args: Namespace) -> LanguageFilter:
    return LanguageFilter(tuple(args.only_language), tuple(args.skip_language))


def language_groups(
    groups: list[Group],
    languages: LanguageFilter,
    all_groups: list[Group] | None = None,
) -> list[Group]:
    """Groups of the chosen languages; `only` keeps ancestor lockfiles and declared ancestor generated gates."""
    only, skip = languages
    if not only and not skip:
        return groups

    def chosen(g: Group) -> bool:
        return g.get("language") not in skip and (not only or g.get("language") in only)

    selected = [(g["path"], PurePosixPath(g["path"])) for g in groups if chosen(g)]
    links: dict[str, set[str]] = {}
    if only and any("depends_on" in g for g in (all_groups or groups)):
        from dependency_graph import reachable

        links = reachable([g for g in (all_groups or groups) if "depends_on" in g])
    result: list[Group] = []
    for group in groups:
        if chosen(group):
            result.append(group)
        elif only:
            folder, gpath = PurePosixPath(group["path"]), group["path"]
            anc = [c for c, p in selected if folder in p.parents]
            roles = {"lockfiles"} if anc else set()
            if group.get("language") and any(gpath in links.get(c, ()) for c in anc):
                roles.add("generated")
            if installs := [g for g in group["checks"] if g.get("role") in roles]:
                result.append({**group, "checks": installs})
    print(f"Language filter: checking {', '.join(g['path'] for g in result) or 'none'}")
    return result


def has_swift(groups: list[Group]) -> bool:
    return any(group.get("language") == "swift" for group in groups)


def impact_runner(groups: list[Group]) -> str:
    """Xcode runs on macOS; every other selection stays on Linux."""
    return "macos-latest" if has_swift(groups) else "ubuntu-latest"


EXACT_VERSION = re.compile(r"\d+\.\d+\.\d+")


def bootstrap_bun(tools: list[str]) -> str | None:
    """An exact Bun version lets a runner's installed or cached Bun serve setup-bun."""
    pinned = next((tool[4:] for tool in tools if tool.startswith("bun@")), "")
    if EXACT_VERSION.fullmatch(pinned):
        return pinned
    if os.environ.get("GITHUB_ACTIONS") != "true":
        return None
    from tool_setup import TOOL_VERSIONS

    return TOOL_VERSIONS["bun"]


def _print_impact_tools(
    root: Path, needed: list[Group], tools: list[str], is_shard: bool
) -> None:
    print("tools=" + " ".join(tools))
    if not is_shard:
        from tool_setup import required_native_packages

        if native := required_native_packages(root, needed):
            print("native_tools=" + " ".join(native))


def impact_outputs(
    root: Path,
    base: str,
    proven: Callable[..., bool],
    languages: LanguageFilter,
    shard: str | None = None,
) -> int:
    """Tell CI the runner, the tools and whether Swift is affected, before tools exist."""
    from ci_mise_cache import mise_store_kept, proven_outputs
    from ci_setup import impact_tools, push_base, require_ci_base
    from dependency_graph import DOCS_ROLES
    from gate_config import affected_groups, config_groups, parse_config
    from gate_times import STORE_VARIABLE
    from project_files import KEPT, keeping

    require_ci_base(base, root)
    base = push_base(root, base) or base
    done = carried = history = False
    kept_store = bool(os.environ.get(STORE_VARIABLE))
    mise_kept = mise_store_kept()
    is_shard = str(shard).isdecimal() or bool(os.environ.get("CI_NODE_INDEX"))
    skip_carry = (
        is_shard
        or os.environ.get("GITHUB_JOB") in {"impact", "local-stack"}
        or os.environ.get("CI_JOB_NAME") == "local-stack"
    )
    with (
        redirect_stdout(sys.stderr),
        suppress(OSError, subprocess.SubprocessError),
        keeping("references", "listings"),
    ):
        done = proven(base, judge=None)
        history = ("release", str(root)) in KEPT["references"] and not is_shard
        if done and not is_shard:
            from debt_change import judged_update

            done = not judged_update(root, base)
        if done and not kept_store and not skip_carry:
            from ci_usage import carry_proven_cache

            carried = carry_proven_cache(root)
    if kept_store:
        print("gate_store=kept")
    if mise_kept:
        print("mise_store=kept")
    if done:
        if shard is not None and shard.isdecimal():
            from shards import mark_shard

            mark_shard(root, shard, True)
        apple, tail = proven_outputs(
            root, base, shard, languages, carried, mise_kept, is_shard, skip_carry
        )
        print(
            f"docs_only=true\nproven={'false' if history else 'true'}\nrunner="
            + impact_runner([])
            + f"\napple={str(apple).lower()}"
            + tail
        )
        return 0
    config = parse_config((root / "hard-eng.gates.json").read_text())
    groups = config_groups(config)
    with redirect_stdout(sys.stderr), keeping("listings"):
        selected = affected_groups(root, groups, base)
        needed = language_groups(selected, languages)
        if shard is not None:
            from shards import shard_groups

            needed = shard_groups(needed, shard)
        tools = impact_tools(root, needed, groups, base)
    docs_only = (
        bool(config["packages"])
        and len(selected) == 1
        and all(gate.get("role") in DOCS_ROLES for gate in selected[0]["checks"])
    )
    print(f"docs_only={str(docs_only).lower()}")
    _print_impact_tools(root, needed, tools, is_shard)
    print("runner=" + impact_runner(selected))
    print(f"apple={str(has_swift(selected)).lower()}")
    if bun := bootstrap_bun(tools):
        print(f"bun={bun}")
    return 0


STORE_SKIP = "steps.impact.outputs.gate_store != 'kept'"
BASE_CACHE_CLAUSE = "steps.impact.outputs.base_cache == 'true'"
PERMISSIONS = "  pull-requests: read # Find the merged PR whose passed checks cover a base-branch push.\n"


def already_grouped(expr: str) -> bool:
    if not (expr.startswith("(") and expr.endswith(")")):
        return False
    depth = 0
    for index, char in enumerate(expr):
        depth += (char == "(") - (char == ")")
        if depth == 0 and index < len(expr) - 1:
            return False
    return depth == 0


def with_store_skip(text: str, *, add_base_cache: bool = False) -> str:
    """Each record step, as the project has it, also skips when `impact` reports a kept gate store; when `add_base_cache` is set, Save steps also run on carried base caches in the same YAML pass."""
    import yaml

    from shards import RECORD_STEP, SAVE_STEP, SHARE_STEP

    save_name = SAVE_STEP.partition("name: ")[2].strip()
    names = {
        step.partition("name: ")[2].strip()
        for step in (RECORD_STEP, SAVE_STEP, SHARE_STEP)
    }
    try:
        root = yaml.compose(text)
    except yaml.YAMLError:
        return text
    nodes: list[yaml.Node] = [root] if root else []
    edits: list[tuple[int, int, str]] = []
    while nodes:
        node = nodes.pop()
        if isinstance(node, yaml.SequenceNode):
            nodes.extend(node.value)
        elif isinstance(node, yaml.MappingNode):
            nodes.extend(value for _, value in node.value)
            pairs = {
                key.value: (key, value)
                for key, value in node.value
                if isinstance(key, yaml.ScalarNode)
            }
            named = pairs.get("name")
            if not (
                named
                and isinstance(named[1], yaml.ScalarNode)
                and named[1].value in names
            ):
                continue
            want_base = add_base_cache and named[1].value == save_name
            if (found := pairs.get("if")) is None:
                line = text.find("\n", named[1].end_mark.index) + 1 or len(text)
                column = named[0].start_mark.column
                edits.append((line, line, f"{' ' * column}if: {STORE_SKIP}\n"))
            elif isinstance(found[1], yaml.ScalarNode) and (
                STORE_SKIP not in found[1].value
                or (want_base and BASE_CACHE_CLAUSE not in found[1].value)
            ):
                start, end = found[1].start_mark.index, found[1].end_mark.index
                written = joined_condition(
                    text[start:end],
                    found[1].value,
                    found[1].style,
                    add_base_cache=want_base,
                )
                edits.append((start, end, written))
    for start, end, value in sorted(edits, reverse=True):
        text = text[:start] + value + text[end:]
    return text


def joined_condition(
    source: str,
    condition: str,
    style: str | None,
    *,
    add_base_cache: bool = False,
) -> str:
    """The text that replaces a step's condition, `source`, once the kept-store skip (and optional carried base-cache branch) joins it."""
    import json

    condition = condition.strip()
    wrapped = condition.startswith("${{") and condition.endswith("}}")
    inner = condition[3:-2].strip() if wrapped else condition
    has_store = STORE_SKIP in inner
    if add_base_cache and BASE_CACHE_CLAUSE not in inner:
        suffix = f" && {STORE_SKIP}"
        core = inner[: -len(suffix)].strip() if inner.endswith(suffix) else inner
        grouped = core if already_grouped(core) else f"({core})"
        inner = f"({grouped} || {BASE_CACHE_CLAUSE})"
        has_store = False
    joined = (
        inner
        if has_store
        else f"({inner}) && {STORE_SKIP}"
        if "||" in inner and not already_grouped(inner)
        else f"{inner} && {STORE_SKIP}"
    )
    written = f"${{{{ {joined} }}}}" if wrapped else joined
    tail = source[len(source.rstrip()) :]
    return (json.dumps(written) if style else written) + tail


LINUX_RUNNER = "vars.CI_RUNS_ON && fromJSON(vars.CI_RUNS_ON) || 'ubuntu-latest'"
MACOS_RUNNER = (
    "vars.CI_MACOS_RUNS_ON && fromJSON(vars.CI_MACOS_RUNS_ON) || 'macos-latest'"
)
LINUX_HEADER = "    runs-on: ${{ " + LINUX_RUNNER + " }}\n"
MACOS_HEADER = "    runs-on: ${{ " + MACOS_RUNNER + " }}\n"
IMPACT_NAME = "  impact:\n    name: impact\n"
CHECK_NAME = "  hard-eng:\n    name: hard-eng\n"
CHECK_JOB = CHECK_NAME + LINUX_HEADER
CHECKOUT = re.compile(
    r"(?m)^      - uses: actions/checkout@[^\n]*\n(?:        [^\n]*\n)*"
)
IMPACT_BASE = (
    "          BASE_SHA: ${{ inputs.base_sha || github.event.pull_request.base.sha"
    " || github.event.before }}\n"
)
IMPACT_TOKEN = "          GH_TOKEN: ${{ github.token }}\n"
OLD_OUTPUT = "      runner: ${{ steps.impact.outputs.runner }}\n"
OLD_FALLBACK = '|| echo runner=ubuntu-latest >> "$GITHUB_OUTPUT"'
FALLBACK = "|| printf 'runner=ubuntu-latest\\napple=true\\n' >> \"$GITHUB_OUTPUT\""
RUNNER_JOB = (
    IMPACT_NAME
    + LINUX_HEADER
    + "    timeout-minutes: 5\n    outputs:\n"
    + OLD_OUTPUT
    + "      apple: ${{ steps.impact.outputs.apple }}\n    steps:\n%s"
    + "      - name: Choose the runner\n        id: impact\n        env:\n"
    + IMPACT_BASE
    + IMPACT_TOKEN
    + '        run: python3 .hooks/hard-eng.py impact --base "$BASE_SHA" >> "$GITHUB_OUTPUT" '
    + FALLBACK
    + "\n\n"
)
SPLIT_HEADER = (
    "    needs: impact\n    if: ${{ !cancelled() }}\n"
    "    runs-on: ${{ needs.impact.outputs.runner == 'macos-latest' && 'macos-latest' || ("
    + LINUX_RUNNER
    + ") }}\n"
)
LINUX_JOB = "  linux:\n    name: hard-eng-linux\n" + LINUX_HEADER
APPLE_JOB = (
    "  apple:\n    name: hard-eng-apple\n    needs: impact\n"
    "    if: ${{ needs.impact.outputs.apple != 'false' }}\n" + MACOS_HEADER
)
GATE_JOB = (
    CHECK_NAME
    + "    needs: [impact, linux, apple]\n    if: ${{ !cancelled() }}\n"
    + LINUX_HEADER
    + """    timeout-minutes: 5
    steps:
      - name: Require every check job to pass
        env:
          IMPACT: ${{ needs.impact.result }}
          LINUX: ${{ needs.linux.result }}
          APPLE: ${{ needs.apple.result }}
        run: |
          echo "impact: $IMPACT, linux: $LINUX, apple: $APPLE"
          [ "$IMPACT" = success ] && [ "$LINUX" = success ] && { [ "$APPLE" = success ] || [ "$APPLE" = skipped ]; }
"""
)
HOSTED_HEADER = "    runs-on: ubuntu-latest\n"
OLD_RUNNER_HEADER = (
    "    needs: impact\n    if: ${{ !cancelled() }}\n"
    "    runs-on: ${{ needs.impact.outputs.runner || 'macos-latest' }}\n"
)
NEXT_JOB = re.compile(r"(?m)^  [\w-]+:\n")
CHECK_COMMAND = '.hooks/hard-eng.py check --base "$BASE_SHA"'


def with_language(body: str, flag: str) -> str:
    return CHECK_BASE_COMMAND.sub(lambda match: f"{match[1]} {flag}", body)


def migrate_swift_runner(config: GateConfig, content: str) -> str:
    """A project with a Swift group runs only its Swift checks on macOS; Linux runs the rest."""
    if not has_swift(config["packages"]) or "\n  apple:\n" in content:
        return content
    split = "  impact:\n" in content
    header = CHECK_NAME + SPLIT_HEADER if split else CHECK_JOB
    start = content.find(header)
    following = NEXT_JOB.search(content, start + len(header))
    end = len(content) if following is None or start < 0 else following.start()
    checkout = CHECKOUT.search(content)
    head = content[:start]
    if (
        content.count(header) != 1
        or checkout is None
        or CHECK_COMMAND not in content[start:end]
        or (split and (OLD_OUTPUT not in head or OLD_FALLBACK not in head))
    ):
        print(
            "CI runner not added: .github/workflows/hard-eng.yml is customised. "
            "Add the impact, linux and apple jobs from the Hard Eng generator and "
            "make the hard-eng job require them so Swift checks run on macOS only.",
            file=sys.stderr,
        )
        return content
    body = content[start + len(header) : end].rstrip("\n") + "\n\n"
    if split:
        head = head.replace(
            OLD_OUTPUT,
            OLD_OUTPUT + "      apple: ${{ steps.impact.outputs.apple }}\n",
            1,
        ).replace(OLD_FALLBACK, FALLBACK, 1)
    else:
        head += RUNNER_JOB % checkout[0]
    linux = LINUX_JOB + with_language(body, "--skip-language swift")
    apple = APPLE_JOB + with_language(body, "--only-language swift")
    jobs = head + linux + apple + GATE_JOB
    return jobs + "\n" + content[end:] if end < len(content) else jobs


BUN_LATEST = re.compile(
    r"(?m)^(      - uses: oven-sh/setup-bun@[^\n]*\n(?:        if: [^\n]*\n)?        with:\n          bun-version: )latest$"
)


def migrate_bun_version(content: str) -> str:
    """Ask setup-bun for the exact version the impact step resolved, in every job that has that step."""
    from tool_setup import TOOL_VERSIONS

    bun_version = "${{ steps.impact.outputs.bun || '" + TOOL_VERSIONS["bun"] + "' }}"
    jobs = JOB_BOUNDARY.split(content)
    return "".join(
        BUN_LATEST.sub(lambda match: match[1] + bun_version, job)
        if "        id: impact\n" in job
        else job
        for job in jobs
    )


MISE_PACKAGE_LINE = re.compile(
    r'(?m)^( *echo "MISE_PACKAGE=@jdxcode/mise-.*\)@)[^"\n]+(")$'
)
HARD_ENG_CHECK_STEP = re.compile(
    r"(?m)^[^\n]*mise --no-config install [^\n]*&&\n[^\n]*mise --no-config exec [^\n]*"
    r" -- uv run --no-project --with pyyaml python \.hooks/hard-eng\.py check\b[^\n]*"
)
DOCS_ONLY_STEP = re.compile(
    r"(?ms)^ +- name: Run the secret scan for docs-only changes\n.*?(?=^ +- |\Z)"
)
UV_LATEST = re.compile(r"(?<![\w-])uv@latest(?![\w.+-])")
UV_TOOL = re.compile(r"(?<![\w-])uv@[\w.+-]+")
BUN_FALLBACK = re.compile(r"(steps\.impact\.outputs\.bun \|\| ')[^']*(')")


def migrate_tool_pins(content: str) -> str:
    """Hard Eng's own launcher, Bun and docs-only uv lines follow the table; a project's exact uv stays, `uv@latest` takes the pin."""
    from tool_setup import TOOL_VERSIONS as versions

    content = MISE_PACKAGE_LINE.sub(
        lambda found: found[1] + versions["mise"] + found[2], content
    )
    uv = "uv@" + versions["uv"]
    content = HARD_ENG_CHECK_STEP.sub(
        lambda found: UV_LATEST.sub(uv, found[0]), content
    )
    content = DOCS_ONLY_STEP.sub(lambda found: UV_TOOL.sub(uv, found[0]), content)
    return BUN_FALLBACK.sub(
        lambda found: found[1] + versions["bun"] + found[2], content
    )


def migrate_runner_variable(content: str) -> str:
    """Move the generated jobs' hosted runner onto the CI_RUNS_ON variable; a failed impact step stays on Linux."""
    for old, new in (
        (IMPACT_NAME + HOSTED_HEADER, IMPACT_NAME + LINUX_HEADER),
        (CHECK_NAME + HOSTED_HEADER, CHECK_JOB),
        (CHECK_NAME + OLD_RUNNER_HEADER, CHECK_NAME + SPLIT_HEADER),
        (
            '|| echo runner=macos-latest >> "$GITHUB_OUTPUT"',
            '|| echo runner=ubuntu-latest >> "$GITHUB_OUTPUT"',
        ),
    ):
        content = content.replace(old, new, 1)
    return content


def lacks_history_scan(config: Mapping[str, object]) -> bool:
    shared = config.get("shared")
    return config.get("scan_git_history", True) is False or not any(
        isinstance(gate, dict) and gate.get("role") == "secrets-history"
        for gate in (shared if isinstance(shared, list) else [])
    )


def is_sharded(config: Mapping[str, object]) -> bool:
    packages = config.get("packages")
    return any(
        isinstance(gate, dict) and "shards" in gate
        for package in (packages if isinstance(packages, list) else [])
        if isinstance(package, dict)
        for gate in (package.get("checks") or [])
    )


def needs_workflow(gap: str) -> str:
    return f"a workflow that runs `hard-eng.py check` on every pull request: {gap}"


def load_checked_policy(
    root: Path, config: GateConfig, workflow_checked: bool = False
) -> None:
    """Load the shipping policy; leaving the push check to CI needs that CI and a commit secret scan. A run inside the workflow needs no check of the workflow. A policy without the key runs the full check here, and one line says that setup writes it."""
    from shipping import ShippingError, load_policy

    policy = load_policy(root)
    if policy is None:
        return
    shipping = config.get("shipping")
    if (
        policy["pre_push_checks"] == "local"
        and isinstance(shipping, dict)
        and "pre_push_checks" not in shipping
    ):
        print(
            'Hard Eng: shipping pre_push_checks is not set, so the full check runs here. Setup writes "ci" once the project has the Hard Eng CI workflow and the secrets-history gate.',
            file=sys.stderr,
        )
    if policy["pre_push_checks"] != "ci":
        return
    if lacks_history_scan(config):
        raise ShippingError(
            'shipping pre_push_checks "ci" needs the secrets-history gate and '
            "scan_git_history on: pre-push still scans the pushed commits for secrets"
        )
    if not workflow_checked and (gap := ci_check_gap(root, is_sharded(config))):
        raise ShippingError(
            f'shipping pre_push_checks "ci" needs {needs_workflow(gap)}. '
            "Branch protection cannot be read offline, so it is not checked"
        )


PROVEN_GUARD = "steps.impact.outputs.proven != 'true' && "
PAIRED_CONDITION = re.compile(r"([\w.\-]+) != 'true'")


def workflow_jobs(workflow: object) -> dict[object, object]:
    jobs = workflow.get("jobs") if isinstance(workflow, dict) else None
    return jobs if isinstance(jobs, dict) else {}


def workflow_events(workflow: object) -> set[str]:
    triggers = (
        workflow.get("on", workflow.get(True)) if isinstance(workflow, dict) else None
    )
    if isinstance(triggers, str):
        return {triggers}
    return (
        {e for e in triggers if isinstance(e, str)}
        if isinstance(triggers, (list, dict))
        else set()
    )


def pull_request_filters(workflow: object) -> list[str]:
    from workflow_blocking import narrowing_filters

    triggers = (
        workflow.get("on", workflow.get(True)) if isinstance(workflow, dict) else None
    )
    return sorted(narrowing_filters(triggers))


def skips_a_run(node: dict[object, object]) -> str | None:
    """The `if` of a step, or None when it has none or only `${{ !cancelled() }}`."""
    from workflow_blocking import JOB_IF

    condition = node.get("if")
    text = str(condition).strip()
    return None if condition is None or JOB_IF.fullmatch(text) else text


def calling_jobs(workflow: object, called: str) -> list[object]:
    return [
        name
        for name, job in workflow_jobs(workflow).items()
        if isinstance(job, dict) and job.get("uses") == called
    ]


def without_comment(line: str) -> str:
    import shlex

    try:
        return " ".join(shlex.split(line, comments=True))
    except ValueError:
        return ""


def whole_check_arguments(command: str) -> bool:
    """Only --base, --shard and --plan-stage Complete leave the check whole."""
    import shlex

    try:
        words = shlex.split(command)
    except ValueError:
        return False
    stage = (
        words[words.index("--plan-stage") + 1 :][:1]
        if "--plan-stage" in words
        else ["Complete"]
    )
    options = {
        word for word in words[words.index("check") + 1 :] if word.startswith("-")
    }
    return options <= {"--base", "--shard", "--plan-stage"} and stage == ["Complete"]


def check_scope(command: str) -> str:
    """ "" for a check with no --shard, else `rest`, `merge` or `part` (a numbered shard)."""
    import shlex

    try:
        words = shlex.split(command)
    except ValueError:
        return "part"
    if "--shard" not in words[:-1]:
        return ""
    return shard_scope(words[words.index("--shard") + 1])


def shard_scope(shard: str | None) -> str:
    return "" if shard is None else shard if shard in {"rest", "merge"} else "part"


def merging_in_workflow(shard: str | None) -> bool:
    from project_files import is_ci_env

    return shard == "merge" and is_ci_env()


def job_always_runs(name: object, jobs: dict[object, object]) -> bool:
    """A job that no condition, and no `needs` job with one, can skip."""
    from workflow_blocking import skippable_jobs

    return isinstance(jobs.get(name), dict) and name not in skippable_jobs(jobs)


CHAIN_BREAK = re.compile(r"[|;]|(?<!&)&(?!&)")
PRINTED_OR_CONDITIONAL = re.compile(r"^(echo|printf)\b|[|;!]|(?<!&)&(?!&)")


def ends_the_command(rest: str) -> bool:
    """The check is the last command of the run: it ends its line or is followed by `&&` and a command with no pipe, `;` or lone `&`, and no later line follows, so the step takes the check's exit status."""
    line, _, later = rest.partition("\n")
    line = line.strip()
    return not later.strip() and (
        not line or (line.startswith("&&") and not CHAIN_BREAK.search(line))
    )


SHELL_OPEN = {"if", "case", "for", "while", "until"}
SHELL_CLOSE = {"fi", "esac", "done"}
SHELL_BRANCH = {"then", "else", "elif", "do"}
CHAIN_OPERATORS = re.compile(r"[;&|]")
STEP_ENDING = re.compile(
    r"(?<![\w$.-])(?:exit|return)(?![\w-])(?!\s+[1-9]\d*(?![\w$]))"
)
FAILING_EXIT = re.compile(r"exit\s+[1-9]\d*")
BODY_AFTER_KEYWORD = re.compile(r"\b(then|do)\s+\S|\b(fi|done|esac)\b")


def control_lines_only_fail(lines: list[str]) -> bool:
    """Each shell block before the check ends closed and only prints or exits non-zero, so it cannot skip the check with a pass; the generated launcher line is allowed."""
    from workflow_blocking import LAUNCHER, SPACES

    depth = 0
    for line in lines:
        words = line.split()
        if not words or LAUNCHER.fullmatch(SPACES.sub(" ", line.strip())):
            continue
        if words[0] in SHELL_OPEN:
            if BODY_AFTER_KEYWORD.search(line):
                return False
            depth += 1
        elif words[0] in SHELL_CLOSE:
            depth -= 1
        elif words[0] in SHELL_BRANCH:
            if BODY_AFTER_KEYWORD.search(line):
                return False
        elif depth and not (
            (words[0] in {"echo", "printf"} and not CHAIN_OPERATORS.search(line))
            or FAILING_EXIT.fullmatch(line.strip())
        ):
            return False
    return depth == 0


def shell_runs_it(raw: str, text: str, start: int) -> bool:
    """No shell condition, loop or earlier `exit` or `return` that can end the step with success can skip the command, and its line does not only print it."""
    if STEP_ENDING.search(text[:start]):
        return False
    lines = raw.splitlines()
    index = text.count("\n", 0, start)
    if not control_lines_only_fail(lines[: index + 1]):
        return False
    first = lines[index].split()
    if first and first[0] in SHELL_OPEN | SHELL_CLOSE | SHELL_BRANCH:
        return False
    before = text[text.rfind("\n", 0, start) + 1 : start].strip()
    return not PRINTED_OR_CONDITIONAL.search(before)


def step_runs_check(job: object, step: object, scope: str = "") -> bool:
    """The step runs `check` whole, or the one `scope` of its shards, and neither the job, the step nor the shell line turns a failure into a pass."""
    from workflow_blocking import SAFE_FALSE, read_run

    if not isinstance(job, dict) or not isinstance(step, dict):
        return False
    if any(n.get("continue-on-error", False) not in SAFE_FALSE for n in (job, step)):
        return False
    raw, text = read_run(step)
    return any(
        whole_check_arguments(m[0])
        and check_scope(m[0]) == scope
        and ends_the_command(text[m.end() :])
        and shell_runs_it(raw, text, m.start())
        for m in HARD_ENG_CHECK_COMMAND.finditer(text)
    )


def _valid_impact_step(steps: list[object]) -> bool:
    from workflow_blocking import step_hits

    return any(
        isinstance(step, dict)
        and step.get("id") == "impact"
        and ".hooks/hard-eng.py impact " in str(step.get("run", ""))
        and not step_hits(step)
        for step in steps
    )


def _paired_match(
    condition: str, conditions: set[str | None], valid_impact: bool
) -> bool:
    if condition.startswith(PROVEN_GUARD):
        if not valid_impact:
            return False
        prefix = PROVEN_GUARD
    else:
        prefix = ""
    match = PAIRED_CONDITION.fullmatch(condition.removeprefix(prefix))
    return match is not None and f"{prefix}{match[1]} == 'true'" in conditions


def job_covers(
    name: object, job: object, jobs: dict[object, object], scope: str
) -> bool:
    """An always-running job whose steps for `scope` cover every case: one has no `if`, or two have the `== 'true'` and `!= 'true'` forms of one condition."""
    raw_steps = job.get("steps") if isinstance(job, dict) else None
    steps: list[object] = (
        raw_steps if isinstance(raw_steps, list) and job_always_runs(name, jobs) else []
    )
    conditions = {
        skips_a_run(step)
        for step in steps
        if isinstance(step, dict) and step_runs_check(job, step, scope)
    }
    valid_impact = _valid_impact_step(steps)
    return None in conditions or any(
        isinstance(c, str) and _paired_match(c, conditions, valid_impact)
        for c in conditions
    )


def runs_whole_check(workflow: object, sharded: bool = False) -> bool:
    """The always-running jobs cover every gate: one check with no --shard, or `--shard rest` alone with no sharded gate, or `rest` and `merge` with sharded gates (the merge fails when a numbered shard sent no report)."""
    jobs = workflow_jobs(workflow)

    def covered(scope: str) -> bool:
        return any(job_covers(n, j, jobs, scope) for n, j in jobs.items())

    return covered("") or (covered("rest") and (not sharded or covered("merge")))


def ci_check_gap(root: Path, sharded: bool = False) -> str | None:
    """Why no workflow runs the check on every pull request, or None when one does."""
    from forge import detect_forge

    if detect_forge(root) == "gitlab":
        from gitlab_ci import gitlab_ci_check_gap

        return gitlab_ci_check_gap(root, sharded)
    from workflow_blocking import policy_gap

    return policy_gap(
        {path.name: path.read_text() for path in project_workflows(root)}, sharded
    )


PR_TEXT = ".github/workflows/pr-text.yml"
HARD_ENG_CHECK_COMMAND = re.compile(r"\.hooks/hard-eng\.py\s+check(?=\s|$)[^\n;|&]*")


def is_project_workflow(relative: str) -> bool:
    return PurePosixPath(relative).suffix in {".yml", ".yaml"} and relative != PR_TEXT


def project_workflows(root: Path) -> list[Path]:
    return [
        path
        for path in (root / ".github/workflows").glob("*")
        if path.is_file() and is_project_workflow(path.relative_to(root).as_posix())
    ]


def parse_workflows(texts: dict[str, str]) -> dict[str, object]:
    """Each workflow text that is valid YAML, by file name."""
    import yaml

    loaded: dict[str, object] = {}
    for name, text in texts.items():
        try:
            loaded[name] = yaml.safe_load(text)
        except yaml.YAMLError:
            continue
    return loaded


def workflow_gap(loaded: dict[str, object], sharded: bool) -> str | None:
    """Why no workflow runs the check on every pull request, or None when one does; one judge for a checkout and for a revision."""
    gap = "no workflow in .github/workflows runs it on every pull_request, directly or by calling the one that has only workflow_call"
    for name, workflow in loaded.items():
        if not runs_whole_check(workflow, sharded):
            continue
        if filters := pull_request_filters(workflow):
            gap = f"the pull_request trigger of {name} has a `{filters[0]}` filter"
        elif "pull_request" in workflow_events(workflow):
            return None
        if (called := called_gap(loaded, name)) is not None:
            if not called:
                return None
            gap = called
    return gap


def called_gap(loaded: dict[str, object], name: str) -> str | None:
    """None when no pull_request workflow calls `name`; "" when one calls it whole; else why not."""
    found = None
    for caller_name, caller in loaded.items():
        jobs = calling_jobs(caller, f"./.github/workflows/{name}")
        if not jobs or "pull_request" not in workflow_events(caller):
            continue
        if filters := pull_request_filters(caller):
            found = (
                f"the pull_request trigger of {caller_name} has a `{filters[0]}` filter"
            )
        elif not any(job_always_runs(job, workflow_jobs(caller)) for job in jobs):
            found = f"the job in {caller_name} that calls {name} has an `if` condition, or needs a job that has one"
        else:
            return ""
    return found


def migrate_impact_token(content: str) -> str:
    """Give the impact step the token it needs to find an already-proven change."""
    start = content.find("        id: impact\n")
    if start < 0:
        return content
    end = content.find("      - ", start)
    end = len(content) if end < 0 else end
    step = content[start:end]
    if IMPACT_TOKEN in step or IMPACT_BASE not in step:
        return content
    step = step.replace(IMPACT_BASE, IMPACT_BASE + IMPACT_TOKEN, 1)
    return content[:start] + step + content[end:]
