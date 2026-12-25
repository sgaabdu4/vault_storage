"""Adapt existing CI and generate only explicitly configured new workflows."""

import json
import os
import re
import sys
from pathlib import Path

import forge
import gitlab_ci
from ci_cache import TOOL_DIRECTORIES, report_cache_problems
from ci_jobs import (
    HARD_ENG_CHECK_COMMAND,
    PR_TEXT,
    migrate_bun_version,
    migrate_impact_token,
    migrate_runner_variable,
    migrate_swift_runner,
    migrate_tool_pins,
    project_workflows,
)
from gate_config import GateConfig, Group
from project_files import read_project_file
from project_setup import dependency_command
from tool_setup import RELEASE_AGE_SECONDS, TOOL_VERSIONS
from update_gates import base_plan

GATES_FILE = "hard-eng.gates.json"
TOOL_NAME_BEFORE_AT = re.compile(r"\b([a-z]+)@")
BUN_X_MISE_LAUNCHER = re.compile(r"bun x \S+ mise")
BASE_ARGUMENT = re.compile(r"--base(?:\s|=)\S+")
PNPM_SETUP_USES = re.compile(r"\buses: pnpm/setup@")
TOOL_SPECIFICATION = re.compile(r"[a-z]+@[\w.+-]+")
JOB_BOUNDARY = re.compile(r"(?m)^(?=  [A-Za-z0-9_-]+:\n)")
BUN_CACHE_ENV_LINE = re.compile(r'(?m)^( *)echo "BUN_INSTALL_CACHE_DIR=[^\n]*\n')
BUN_RUNNER_USAGE = re.compile(r"setup-bun|\bbunx\b|\bbun (?:x|install|run)\b")
FLUTTER_COMMAND = re.compile(r"\bflutter\s+(?:pub|test|analyze|build)\b")
DART_COMMAND = re.compile(r"\bdart\s+(?:pub|test|analyze|compile|run|format)\b")
BUN_TOOL_SPECIFICATION = re.compile(
    r"bun@(?:latest|\d+(?:\.\d+){0,2}(?:-[\w.-]+)?)(?:\+[\w.-]+)?"
)
PNPM_STEP_BLOCK = re.compile(r"(?m)^      - [^\n]*\n(?:        [^\n]*\n)*")
PNPM_ENV_LINES = re.compile(
    r'(?m)^( +)echo "PNPM_CONFIG_STORE_DIR=[^\n]*\n +echo "PNPM_CONFIG_CACHE_DIR=[^\n]*\n'
)
SDK_TOOLS_ENV_EXPRESSION = re.compile(
    r"SDK_TOOLS: \$\{\{ steps\.impact\.outputs\.tools \|\| '[^']*' \}\}"
)
PNPM_MISE_LAUNCHER = re.compile(
    r"pnpm dlx (?:--config\.ignore-scripts=false )?--allow-build=@jdxcode/mise "
    r"--package=@jdxcode/mise@latest mise"
)
PNPM_MISE_CHECK_STEP = re.compile(
    r"(?m)^        run: >-\n"
    r"          pnpm dlx --allow-build=@jdxcode/mise\n"
    r"          --package=@jdxcode/mise@latest mise --no-config exec\n"
    r"          (?P<tools>[^\n]+)\n"
    r"          -- (?P<check>uv run --no-project --with pyyaml python "
    r'\.hooks/hard-eng\.py check --base "\$BASE_SHA")\n'
)

MAINTENANCE_EVENTS = {"schedule", "workflow_dispatch"}
TEMPLATE = ".github/hard-eng.yml"
TEMPLATE_BEFORE_MOVE = ".github/workflows/hard-eng.yml"
BOOTSTRAP_TOOLS = [f"uv@{TOOL_VERSIONS['uv']}", "python@3.12"]
FLOATING_BOOTSTRAP = {"uv@latest", "bun@latest"}


def bun_specification(root: Path, package: Group, groups: list[Group]) -> str:
    """Reuse the pin of an established workspace dependency-install owner."""
    directory = root / package["path"]
    manifest = read_project_file(directory / "package.json", root)
    if (
        "packageManager" not in manifest
        and not (directory / "bun.lock").exists()
        and not any(gate.get("role") == "lockfiles" for gate in package["checks"])
    ):
        owners = sorted(
            (
                root / group["path"]
                for group in groups
                if root / group["path"] in directory.parents
                and any(
                    gate.get("role") == "lockfiles"
                    and gate["command"] == ["bun", "install", "--frozen-lockfile"]
                    for gate in group["checks"]
                )
            ),
            key=lambda path: len(path.parts),
            reverse=True,
        )
        if owners and (owners[0] / "package.json").is_file():
            manifest = read_project_file(owners[0] / "package.json", root)
    pinned_bun = f"bun@{TOOL_VERSIONS['bun']}"
    declared = manifest.get("packageManager", pinned_bun)
    if isinstance(declared, str) and (
        not declared.startswith("bun@") or declared == "bun@latest"
    ):
        declared = pinned_bun
    if (
        not isinstance(declared, str)
        or BUN_TOOL_SPECIFICATION.fullmatch(declared) is None
    ):
        raise ValueError("CI requires a valid bun packageManager version")
    return declared.split("+", 1)[0]


def impact_tools(
    root: Path, groups: list[Group], every: list[Group] | None = None, base: str = ""
) -> list[str]:
    """Read selected SDK requirements before third-party Python packages exist."""
    tools = list(BOOTSTRAP_TOOLS)
    has_dart_lock = (root / ".hooks/dart_declarations.pubspec.lock").is_file()
    for group in groups:
        directory = root / group["path"]
        language = group.get("language")
        commands = " ".join(" ".join(gate["command"]) for gate in group["checks"])
        executables = {Path(gate["command"][0]).name for gate in group["checks"]}
        flutter = "flutter" in executables or FLUTTER_COMMAND.search(commands)
        dart = "dart" in executables or DART_COMMAND.search(commands)
        if language == "dart" or flutter or dart:
            tools.append("flutter@latest" if flutter else "dart@latest")
        if language == "python" and (directory / "poetry.lock").exists():
            tools.append("poetry@latest")
        if (
            language == "python"
            and has_dart_lock
            and "flutter@latest" not in tools
            and "dart@latest" not in tools
            and any(
                gate.get("role") == "tests" and "pytest" in gate["command"]
                for gate in group["checks"]
            )
        ):
            from shards import shard_needs_dart

            if any(
                shard_needs_dart(root, group, gate, every or groups, base)
                for gate in group["checks"]
            ):
                tools.append("dart@latest")
        if language == "javascript":
            tools.append(bun_specification(root, group, groups))
        if language == "deno" or "deno" in executables:
            tools.append("deno@latest")
    if "flutter@latest" in tools:
        tools = [tool for tool in tools if tool != "dart@latest"]
    return list(dict.fromkeys(tools))


def template_text(source: Path) -> str:
    """The template of a release tree; a tree from before the move holds it as the workflow."""
    path = source / TEMPLATE
    return (path if path.is_file() else source / TEMPLATE_BEFORE_MOVE).read_text()


def workflow_triggers(source: Path, base: str, release: str = "") -> tuple[str, str]:
    """The template trigger block and its copy for the project's base branch, and its default branch when a release PR merges into it."""
    template = template_text(source)
    block = template[template.index("on:\n") : template.index("\n\npermissions:") + 1]
    project = block.replace("      - develop\n", "", 1)
    pushed = "".join(f"      - {n}\n" for n in dict.fromkeys((base, release or base)))
    return block, project.replace("      - main\n", pushed, 1)


def migrate_workflow_triggers(root: Path, source: Path, content: str) -> str:
    """Add the default branch to the generated push trigger of a project that releases into it."""
    from shipping import load_policy

    policy = load_policy(root, required=False)
    if policy is None:
        return content
    _, alone = workflow_triggers(source, policy["base"])
    _, triggers = workflow_triggers(source, policy["base"], forge.release_branch(root))
    return content.replace(alone, triggers, 1)


def workflow_budget(root: Path, content: str, *, update: bool = False) -> str:
    """Give each job that runs gates its limit; an update replaces only the number that an older setup wrote for the same budget."""
    from gate_times import job_minutes, old_job_minutes
    from shipping import load_policy

    policy = load_policy(root, required=False)
    if policy is None:
        return content
    jobs = "hard-eng"
    for name, pair in (("apple", "linux|apple"), ("checks", "checks|tests")):
        header = f"\n  {name}:\n    name: hard-eng-{name}\n"
        jobs = pair if header in content else jobs
    number = old_job_minutes(policy["ci_seconds"]) if update else r"\d+"
    return re.sub(
        rf"(?ms)(^  (?:{jobs}):\n(?:(?!^  \S).)*?^    timeout-minutes: ){number}$",
        rf"\g<1>{job_minutes(policy['ci_seconds'])}",
        content,
    )


def migrate_workflow_pins(content: str) -> str:
    for action, old, new, before, after in (
        (
            "actions/checkout",
            "fbc6f3992d24b796d5a048ff273f7fcc4a7b6c09",
            "3d3c42e5aac5ba805825da76410c181273ba90b1",
            "v5",
            "v7.0.1",
        ),
    ):
        content = re.sub(
            rf"(?m)^([ \t]*(?:-[ \t]+)?uses:[ \t]+){re.escape(action)}@{old}([ \t]*(?:#.*)?)$",
            lambda match, action=action, new=new, before=before, after=after: (
                match[1]
                + action
                + "@"
                + new
                + match[2].replace(f"# {before}", f"# {after}", 1)
            ),
            content,
        )
    return content


def migrate_bun(source: Path, content: str) -> str:
    """Replace the generated pnpm bootstrap with the template's Bun steps."""
    template = template_text(source)
    start = template.index("      - uses: oven-sh/setup-bun@")
    setup = template[start : template.index("      - name: ", start)]
    launcher = BUN_X_MISE_LAUNCHER.search(template)
    if launcher is None:
        raise ValueError("Hard Eng workflow template has no Bun mise launcher")
    content = PNPM_STEP_BLOCK.sub(
        lambda step: setup if PNPM_SETUP_USES.search(step[0]) else step[0], content
    )
    content = PNPM_MISE_LAUNCHER.sub(lambda _: launcher[0], content)
    content = PNPM_ENV_LINES.sub(
        r'\1echo "BUN_INSTALL_CACHE_DIR=$RUNNER_TEMP/hard-eng-tools/bun/cache"\n',
        content,
    )
    tool = r"(?:node@latest|pnpm@[\w.+-]+)"
    return "".join(
        re.sub(rf"(?<=['\"]){tool} ?| {tool}(?=[ '\"\n])", "", line)
        if "mise --no-config" in line or "SDK_TOOLS" in line
        else line
        for line in content.splitlines(keepends=True)
    )


LEGACY_PACKAGE = '--package="@jdxcode/mise-linux-${RUNNER_ARCH,,}@latest"'
MISE_PACKAGE = '--package="$MISE_PACKAGE"'


def migrate_launcher(source: Path, content: str) -> str:
    """Bash 3.2 on macOS runners cannot lowercase with ${var,,}; compute the package once per job."""
    if LEGACY_PACKAGE not in content and MISE_PACKAGE not in content:
        return content
    template = template_text(source)
    echo = next(line for line in template.splitlines() if "MISE_PACKAGE=" in line)
    # Each job runs on its own runner, so every job that launches mise sets the package.
    jobs = JOB_BOUNDARY.split(content)
    for index, job in enumerate(jobs):
        if (
            LEGACY_PACKAGE in job or MISE_PACKAGE in job
        ) and 'echo "MISE_PACKAGE=' not in job:
            anchor = BUN_CACHE_ENV_LINE.search(job)
            if anchor is None:
                name = job.split(":", 1)[0].strip()
                print(
                    f"CI launcher not updated in job {name}: add the MISE_PACKAGE line "
                    "from the Hard Eng template to its first step so mise installs on "
                    "every runner.",
                    file=sys.stderr,
                )
                continue
            line = anchor[1] + echo.strip() + "\n"
            jobs[index] = job[: anchor.end()] + line + job[anchor.end() :]
    return "".join(jobs).replace(LEGACY_PACKAGE, MISE_PACKAGE)


def migrate_tool_environment(content: str) -> str:
    """A runner that already exports a tool or cache directory keeps it; the temp path fills only a missing one."""
    content = re.sub(
        rf'(?m)^( *echo ")({"|".join(TOOL_DIRECTORIES)})=(\$RUNNER_TEMP/hard-eng-tools/[^"\n]*)"$',
        r'\1\2=${\2:-\3}"',
        content,
    )
    for name in TOOL_DIRECTORIES:
        if f'echo "{name}=${{{name}:-' in content:
            # A step env mapping beats the value exported to GITHUB_ENV, so it would undo the runner's.
            content = re.sub(
                rf"(?m)^ +{name}: \$\{{\{{ runner\.temp \}}\}}/hard-eng-tools/[^\n]*\n",
                "",
                content,
            )
    return content


OLD_LAUNCHER = "pnpm dlx --allow-build=@jdxcode/mise"
LAUNCHER = "pnpm dlx --config.ignore-scripts=false --allow-build=@jdxcode/mise"


def migrate_workflow_tools(content: str) -> str:
    launcher = f"{LAUNCHER} --package=@jdxcode/mise@latest mise --no-config"
    return PNPM_MISE_CHECK_STEP.sub(
        lambda match: (
            "        run: |\n"
            f"          {launcher} install {match['tools']} &&\n"
            f"          MISE_FETCH_REMOTE_VERSIONS_CACHE=1h {launcher} exec {match['tools']} -- {match['check']}\n"
        ),
        content,
    ).replace(f"{OLD_LAUNCHER} ", f"{LAUNCHER} ")


def migrate_docs_path(source: Path, content: str) -> str:
    """Add the template's docs-only steps to a generated workflow without them."""
    from ci_mise_cache import strip_step_cache_guards
    from shards import step_end, without_record

    template = without_record(template_text(source))
    setup = "      - uses: oven-sh/setup-bun@"
    checks = "      - name: Run required checks\n"
    if "id: impact" in content:
        return content
    if any(content.count(step) != 1 for step in (setup, checks)) or (
        checks + "        if:" in content
    ):
        print(
            "Docs-only CI steps not added: .github/workflows/hard-eng.yml is customised. "
            "Copy the `impact` and docs-only secret scan steps from the Hard Eng template "
            "to skip tool setup when only docs change.",
            file=sys.stderr,
        )
        return content
    impact_start = template.index("      - name: Find whether")
    impact = template[impact_start : step_end(template, impact_start + 1)]
    scan = strip_step_cache_guards(
        template[
            template.index("      - name: Run the secret") : template.index(checks)
        ]
    )
    condition = "        if: steps.impact.outputs.proven != 'true' && steps.impact.outputs.docs_only != 'true'\n"
    content = content.replace(setup, impact + setup)
    return content.replace(checks, scan + checks + condition)


SETUP_BUN_UNCONDITIONAL = re.compile(
    r"(?m)^(      - uses: oven-sh/setup-bun@[^\n]*\n)(        with:\n)"
)


def migrate_proven_fast_path(content: str) -> str:
    """Short-circuit setup-bun and Hard Eng check steps when impact already proved the tree."""
    jobs = JOB_BOUNDARY.split(content)
    updated: list[str] = []
    for job in jobs:
        if "        id: impact\n" in job:
            job = SETUP_BUN_UNCONDITIONAL.sub(
                r"\1        if: steps.impact.outputs.proven != 'true'\n\2", job
            )
            for heading, op in (
                ("      - name: Run the secret scan for docs-only changes\n", "=="),
                ("      - name: Run required checks\n", "!="),
            ):
                job = job.replace(
                    f"{heading}        if: steps.impact.outputs.docs_only {op} 'true'\n",
                    f"{heading}        if: steps.impact.outputs.proven != 'true' && steps.impact.outputs.docs_only {op} 'true'\n",
                )
        updated.append(job)
    return "".join(updated)


def workflow_tools(root: Path, config: GateConfig) -> list[str]:
    tools = list(BOOTSTRAP_TOOLS)
    groups: list[Group] = [
        *config["packages"],
        {"path": ".", "checks": config["shared"]},
    ]
    for package in config["packages"]:
        directory = root / package["path"]
        language = package.get("language")
        if language not in {"python", "javascript", "dart", "deno"}:
            continue
        try:
            manager = dependency_command(directory, language)[0]
        except ValueError:
            if language != "javascript":
                raise
            manager = "bun"
        if manager in {"dart", "flutter", "bun", "poetry", "deno"}:
            specification = (
                bun_specification(root, package, groups)
                if language == "javascript"
                else manager + "@latest"
            )
            if TOOL_SPECIFICATION.fullmatch(specification) is None:
                raise ValueError(
                    "CI SDK specifications must contain a tool and version"
                )
            if specification not in tools:
                tools.append(specification)
    if "flutter@latest" in tools and "dart@latest" in tools:
        tools.remove("dart@latest")
    return tools


def workflow_extra_tools(root: Path, config: GateConfig) -> list[str]:
    """Keep manifest SDKs hidden behind custom command wrappers available."""
    extras: list[str] = []
    for package in config["packages"]:
        inferred = impact_tools(root, [package])
        required = workflow_tools(root, {"packages": [package], "shared": []})
        extras.extend(tool for tool in required if tool not in inferred)
    return list(dict.fromkeys(extras))


def migrate_workflow_sdks(root: Path, config: GateConfig, content: str) -> str:
    """Add SDKs that packages added after CI generation need; keep project tools."""
    required = workflow_tools(root, config)[len(BOOTSTRAP_TOOLS) :]
    if "SDK_TOOLS: ${{ steps.impact.outputs.tools" in content:
        import yaml

        extras = workflow_extra_tools(root, config)
        extra_pattern = r"(?m)^      EXTRA_SDK_TOOLS: (?P<tools>[^\n]+)$"
        match = re.search(extra_pattern, content)
        if extras and match:
            old = yaml.safe_load(match["tools"])
            if isinstance(old, str) and not old.startswith("${{"):
                names = {tool.split("@", 1)[0] for tool in old.split()}
                missing = [
                    tool for tool in extras if tool.split("@", 1)[0] not in names
                ]
                if missing:
                    content = re.sub(
                        extra_pattern,
                        "      EXTRA_SDK_TOOLS: "
                        + json.dumps(" ".join([*old.split(), *missing])),
                        content,
                    )
        fallback = " ".join([*BOOTSTRAP_TOOLS, *required])
        return SDK_TOOLS_ENV_EXPRESSION.sub(
            "SDK_TOOLS: ${{ steps.impact.outputs.tools || '" + fallback + "' }}",
            content,
        )
    from ci_mise_cache import MISE_INSTALL_EXEC_LINE
    from shards import step_end

    docs = "      - name: Run the secret scan for docs-only changes\n"
    docs_start = content.find(docs)
    docs_end = step_end(content, docs_start + len(docs)) if docs_start >= 0 else -1
    match = next(
        (
            found
            for found in MISE_INSTALL_EXEC_LINE.finditer(content)
            if not (docs_start <= found.start() < docs_end)
        ),
        None,
    )
    if match is None:
        names = set(TOOL_NAME_BEFORE_AT.findall(content))
        missing = [tool for tool in required if tool.split("@")[0] not in names]
        if missing:
            print(
                "CI tools not added: .github/workflows/hard-eng.yml is customised. "
                f"Add {' '.join(missing)} to its mise install and exec tool lists.",
                file=sys.stderr,
            )
        return content
    tools = match["tools"].split()
    names = {tool.split("@")[0] for tool in tools}
    tools += [tool for tool in required if tool.split("@")[0] not in names]
    if any(tool.startswith("flutter@") for tool in tools):
        tools = [tool for tool in tools if not tool.startswith("dart@")]
    if tools == match["tools"].split():
        return content
    updated = match.group(0).replace(match["tools"], " ".join(tools))
    return content.replace(match.group(0), updated, 1)


def _replace_extra_sdk_tools(text: str, extras: list[str]) -> str:
    replacement = "EXTRA_SDK_TOOLS: " + json.dumps(" ".join(extras))
    for placeholder in ('EXTRA_SDK_TOOLS: ""', "EXTRA_SDK_TOOLS: dart@latest"):
        if placeholder in text:
            return text.replace(placeholder, replacement, 1)
    return text


def migrate_affected_tools(
    root: Path, source: Path, config: GateConfig, content: str
) -> str:
    """Replace only the generated SDK/cache blocks; retain declared extra tools."""
    import yaml

    if "SDK_TOOLS: ${{ steps.impact.outputs.tools" in content:
        return content
    try:
        jobs = yaml.safe_load(content).get("jobs", {})
    except (yaml.YAMLError, AttributeError):
        return content
    if (
        not isinstance(jobs, dict)
        or list(jobs) != ["hard-eng"]
        or not isinstance(jobs["hard-eng"], dict)
        or "env" in jobs["hard-eng"]
    ):
        return content
    marker = "      - name: Run required checks\n"
    if "id: impact" not in content or content.count(marker) != 1:
        return content
    from ci_mise_cache import MISE_CHECK_STEP

    checks_start = content.index(marker)
    match = MISE_CHECK_STEP.search(content, checks_start)
    if match is None:
        return content
    if "        env:\n" not in content.split(marker, 1)[1].split("\n      - ", 1)[0]:
        return content
    from shards import step_end, without_record

    template = without_record(template_text(source))
    required = workflow_tools(root, config)
    known = {tool.split("@", 1)[0] for tool in required}
    if any(
        tool.split("@", 1)[0] in known
        and tool not in required
        and tool not in FLOATING_BOOTSTRAP
        for tool in match["tools"].split()
    ):
        print(
            "Affected SDK setup pending: preserve and review the workflow's custom SDK versions before using dynamic provisioning.",
            file=sys.stderr,
        )
        return content
    extras = [
        tool for tool in match["tools"].split() if tool.split("@", 1)[0] not in known
    ]
    extras = list(dict.fromkeys([*extras, *workflow_extra_tools(root, config)]))
    environment = _replace_extra_sdk_tools(
        template[template.index("    env:\n") : template.index("    steps:\n")],
        extras,
    )
    run_end = step_end(template, template.index(marker) + len(marker))
    run = template[template.index("          read -r -a tools") : run_end]
    content = content[: match.start()] + run + content[match.end() :]
    content = content.replace("    steps:\n", environment + "    steps:\n", 1)
    before, checks = content.split(marker, 1)
    sdk = (
        "          SDK_TOOLS: ${{ steps.impact.outputs.tools || '"
        + " ".join(required)
        + "' }}\n"
    )
    checks = checks.replace("        env:\n", "        env:\n" + sdk, 1)
    return migrate_tool_cache(source, before + marker + checks)


def migrate_tool_cache(source: Path, content: str) -> str:
    """Keep installed tools and store data in the template's runner storage."""
    template = template_text(source)
    old = '        run: python3 .hooks/hard-eng.py impact --base "$BASE_SHA" >> "$GITHUB_OUTPUT" || echo docs_only=false >> "$GITHUB_OUTPUT"\n'
    start = template.index("        run: |\n", template.index("id: impact"))
    end = template.index("      - uses: oven-sh/setup-bun@", start)
    return content.replace(old, template[start:end], 1)


def maintenance_workflows_only(workflows: list[Path]) -> bool:
    """Allow a generated quality owner beside scheduled/manual maintenance jobs."""
    import yaml

    if not workflows:
        return False
    for path in workflows:
        try:
            workflow = yaml.safe_load(path.read_text())
        except yaml.YAMLError:
            return False
        if not isinstance(workflow, dict):
            return False
        triggers = workflow.get("on", workflow.get(True))
        events = (
            {triggers}
            if isinstance(triggers, str)
            else set(triggers)
            if isinstance(triggers, (list, dict))
            and all(isinstance(event, str) for event in triggers)
            else set()
        )
        if not events or not events <= MAINTENANCE_EVENTS:
            return False
        if runs_hard_eng_check(workflow):
            return False
    return True


def runs_hard_eng_check(workflow: object, *, require_base: bool = False) -> bool:
    jobs = workflow.get("jobs") if isinstance(workflow, dict) else None
    if not isinstance(jobs, dict):
        return False
    commands = [
        match[0]
        for job in jobs.values()
        if isinstance(job, dict) and isinstance(job.get("steps"), list)
        for step in job["steps"]
        if isinstance(step, dict) and isinstance(step.get("run"), str)
        for match in HARD_ENG_CHECK_COMMAND.finditer(step["run"].replace("\\\n", " "))
    ]
    return bool(commands) and (
        not require_base or all(BASE_ARGUMENT.search(command) for command in commands)
    )


def report_missing_bun(path: Path) -> None:
    if not BUN_RUNNER_USAGE.search(path.read_text()):
        print(
            f"CI adaptation pending: {path.name} runs Hard Eng without setting up Bun; "
            "add an oven-sh/setup-bun step before the check.",
            file=sys.stderr,
        )


def report_branch_filter(path: Path, triggers: object) -> None:
    """Say when a pull_request branch filter leaves out PRs into other branches."""
    event = triggers.get("pull_request") if isinstance(triggers, dict) else None
    branches = event.get("branches") if isinstance(event, dict) else None
    names = [branches] if isinstance(branches, str) else branches
    if isinstance(names, list) and names and "**" not in names:
        print(
            f"CI adaptation pending: {path.name} runs Hard Eng only for PRs into "
            f"{', '.join(map(str, names))}; a stacked PR into another branch skips "
            "the check. Add '**' to its pull_request branches.",
            file=sys.stderr,
        )


def integrated(workflows: list[Path]) -> bool:
    """Existing CI that already runs the check needs no integration reminder."""
    import yaml

    found, complete = False, True
    for path in workflows:
        try:
            workflow = yaml.safe_load(path.read_text())
            if runs_hard_eng_check(workflow):
                found = True
                report_missing_bun(path)
                triggers = workflow.get("on", workflow.get(True))
                report_branch_filter(path, triggers)
                if (isinstance(triggers, str) and triggers in MAINTENANCE_EVENTS) or (
                    isinstance(triggers, (list, dict))
                    and triggers
                    and set(triggers) <= MAINTENANCE_EVENTS
                ):
                    continue
                if runs_hard_eng_check(workflow, require_base=True):
                    continue
                complete = False
                print(
                    f"CI adaptation pending: {path.name} runs Hard Eng without --base; "
                    "pass the PR/push comparison commit to enable affected checks.",
                    file=sys.stderr,
                )
        except yaml.YAMLError:
            continue
    return found and complete


def setup_installed(
    root: Path, base: str, names: set[str], sources: tuple[Path, Path]
) -> bool:
    """Whether changed setup-owned files are what the release's setup writes from the base."""
    from agent_hooks import HOOK_FILES

    owned = names & {
        ".github/workflows/hard-eng.yml",
        ".gitlab-ci.yml",
        *HOOK_FILES.values(),
    }
    return not owned or setup_written(root, base, owned, sources) == owned


def setup_written(
    root: Path,
    base: str,
    names: set[str],
    sources: tuple[Path, Path],
    *,
    formatter: bool = False,
    commit: str = "",
) -> set[str]:
    """The changed paths the release's setup writes exactly when it updates the base tree."""
    from hook_chain import matches_planned, tracked_hooks_path
    from project_files import keep
    from update import contained

    hooks = tracked_hooks_path(root, base, names)
    key = ("base_plan", str(root), base, *map(str, sources), hooks or "")
    planned, staged = keep(
        "references", key, lambda: base_plan(root, base, sources, hooks)
    )
    if commit:
        from update_gates import committed_setup_files

        return committed_setup_files(root, commit, names, planned)
    formatted = set(staged) if formatter else set()
    if formatted:
        from update_runner import tree_entries

        head = tree_entries(
            root,
            ["git", "--literal-pathspecs", "ls-tree", "-r", "HEAD"],
            2,
            sorted(formatted),
        )
        if not formatted <= names or head != staged:
            raise ValueError(
                "the committed Biome output differs from the verified setup plan"
            )
    return formatted | {
        n
        for n in names - formatted
        if n in planned
        and contained(root, root / n)
        and matches_planned(root / n, planned[n])
    }


def migrate_project_workflows(
    root: Path, workflows: list[Path], changes: dict[str, str]
) -> None:
    """Project-owned workflows carry copies of the generated tool-directory lines and call hard-eng.yml."""
    import ci_mise_cache

    hard_eng = ".github/workflows/hard-eng.yml"
    required: tuple[tuple[str, str], ...] | None = None
    for path in workflows:
        relative = path.relative_to(root).as_posix()
        if path.is_symlink() or relative == hard_eng:
            continue
        moved = migrate_tool_environment(original := path.read_text())
        if ci_mise_cache.calls_hard_eng(moved):
            if required is None:
                called = changes.get(hard_eng) or (
                    (root / hard_eng).read_text() if (root / hard_eng).is_file() else ""
                )
                required = (
                    ci_mise_cache.required_caller_permissions(called) if called else ()
                )
            moved = ci_mise_cache.migrate_caller_permissions(moved, required)
        if moved != original:
            changes[relative] = moved


def configure_ci(
    root: Path, source: Path, config: GateConfig, changes: dict[str, str]
) -> None:
    from ci_default import write_push_checks

    adapt_ci(root, source, config, changes)
    report_cache_problems(root, changes)
    write_push_checks(root, config, changes)


def adapt_ci(
    root: Path, source: Path, config: GateConfig, changes: dict[str, str]
) -> None:
    workflows = project_workflows(root)
    _adapt_hard_eng_workflow(root, source, config, changes, workflows)
    migrate_project_workflows(root, workflows, changes)


def _adapt_hard_eng_workflow(
    root: Path,
    source: Path,
    config: GateConfig,
    changes: dict[str, str],
    workflows: list[Path],
) -> None:
    from ci_mise_cache import (
        drop_tool_cache,
        migrate_docs_token,
        migrate_gate_record,
        migrate_mise_cache,
        migrate_permissions,
    )
    from local_stack_setup import add_local_stack_job
    from shards import add_fallow_report, split_test_shards

    name = ".github/workflows/hard-eng.yml"
    if (root / name).exists():
        original = (root / name).read_text()
        migrated = migrate_bun(
            source,
            migrate_workflow_tools(migrate_workflow_pins(drop_tool_cache(original))),
        )
        migrated = migrate_workflow_sdks(root, config, migrated)
        migrated = migrate_workflow_triggers(
            root, source, migrate_docs_path(source, migrated)
        )
        migrated = migrate_affected_tools(root, source, config, migrated)
        migrated = migrate_docs_token(migrate_impact_token(migrated))
        template = source / TEMPLATE
        migrated = add_fallow_report(
            template.read_text() if template.is_file() else "", migrated
        )
        migrated = migrate_gate_record(template_text(source), migrated)
        migrated = migrate_swift_runner(
            config, migrate_runner_variable(migrate_launcher(source, migrated))
        )
        migrated = migrate_tool_pins(
            migrate_tool_environment(
                migrate_bun_version(
                    migrate_mise_cache(
                        template_text(source), migrate_proven_fast_path(migrated)
                    )
                )
            )
        )
        migrated = split_test_shards(
            config, workflow_budget(root, migrated, update=True)
        )
        migrated = add_local_stack_job(
            root, template_text(source), migrated, config, changes
        )
        migrated = migrate_permissions(migrated)
        migrated = migrated.replace(
            "MISE_MINIMUM_RELEASE_AGE: 0s\n",
            f"MISE_MINIMUM_RELEASE_AGE: {RELEASE_AGE_SECONDS // 86400}d\n",
        )
        for switch in ("MISE_PREFER_OFFLINE", "MISE_USE_VERSIONS_HOST"):
            migrated = migrated.replace(f"{switch}: 'false'\n", f'{switch}: "false"\n')
        if migrated != original:
            changes[name] = migrated
        integrated(workflows)
        return
    if workflows and not maintenance_workflows_only(workflows):
        if integrated(workflows):
            return
        print(
            "Existing CI retained: integrate missing Hard Eng checks into their current jobs and require those results in shipping.checks; do not add a duplicate full pipeline.",
            file=sys.stderr,
        )
        return
    from shipping import load_policy

    policy = load_policy(root, required=False)
    if policy is None:
        print(
            "CI setup pending: add a `shipping` block with the project's checks and a measured ci_seconds budget to hard-eng.gates.json. After it is on the base branch, rerun setup; the update then adds the workflow. The source repository's timeout is not a project budget.",
            file=sys.stderr,
        )
        return
    require_shipping_checks(config)
    tools = workflow_tools(root, config)
    block, triggers = workflow_triggers(
        source, policy["base"], forge.release_branch(root)
    )
    rendered = _replace_extra_sdk_tools(
        template_text(source), workflow_extra_tools(root, config)
    )
    changes[name] = rendered.replace(
        " || '" + " ".join(BOOTSTRAP_TOOLS) + "'",
        " || '" + " ".join(tools) + "'",
        1,
    ).replace(block, triggers, 1)
    changes[name] = add_local_stack_job(
        root,
        template_text(source),
        split_test_shards(
            config, workflow_budget(root, migrate_swift_runner(config, changes[name]))
        ),
        config,
        changes,
    )


def require_shipping_checks(config: GateConfig) -> None:
    shipping = config.get("shipping")
    checks = shipping.get("checks") if isinstance(shipping, dict) else None
    if not isinstance(checks, list) or not all(isinstance(c, str) for c in checks):
        raise ValueError("Generated CI requires shipping checks in gate configuration")
    if "hard-eng" not in checks:
        checks.append("hard-eng")


def add_workflow_checks(config: GateConfig) -> None:
    for role, command in (
        ("workflows", ["actionlint", "-no-color"]),
        (
            "ci-security",
            [
                "zizmor",
                "--strict-collection",
                "--persona=auditor",
                "--format=plain",
                ".",
            ],
        ),
    ):
        if any(
            gate.get("role") == role
            or (gate.get("command") and Path(gate["command"][0]).name == command[0])
            for gate in config["shared"]
        ):
            continue
        config["shared"].append(
            {
                "name": command[0],
                "role": role,
                "parallel": True,
                "command": command,
            }
        )


def require_ci_base(base: str | None, root: Path, *, ci_gates: bool = False) -> None:
    if forge.is_gitlab_only():
        gitlab_ci.require_gitlab_ci_base(base, root)
    elif os.environ.get("GITHUB_ACTIONS") == "true":
        forge.require_ci_checkout(
            root,
            "GITHUB_SHA",
            "GITHUB_WORKSPACE",
            "GITHUB_REPOSITORY",
            "remove `ref:` from the checkout step and any step that moves HEAD before the check",
        )
        event = os.environ.get("GITHUB_EVENT_NAME")
        needs_base = event in {"push", "pull_request", "pull_request_target"}
        if needs_base and not (base or "").strip():
            raise ValueError(
                "GitHub push/PR checks require --base with the comparison commit; "
                "pass github.event.pull_request.base.sha || github.event.before. "
                "Manual full checks may omit --base."
            )
    else:
        return
    if ci_gates:
        from debt_update import enable_send_limits

        enable_send_limits(root)


def push_base(root: Path, base: str | None) -> str | None:
    """A force push names a base outside the new history; compare with HEAD's parent. A request's merge commit can hold a newer base tip than the event names; compare with that tip."""
    base = forge.request_base(root, base)
    if forge.is_gitlab_only():
        return gitlab_ci.gitlab_push_base(root, base)
    if (
        os.environ.get("GITHUB_ACTIONS") != "true"
        or os.environ.get("GITHUB_EVENT_NAME") != "push"
    ):
        return base
    return gitlab_ci.resolve_push_base(root, base)


def configure_github_ci(
    root: Path, source: Path, config: GateConfig, changes: dict[str, str]
) -> list[str]:
    from local_stack_setup import plan_local_stack

    plan_local_stack(root, changes)
    if forge.detect_forge(root) == "gitlab":
        gitlab_ci.configure_gitlab_ci(root, config, changes)
        return []
    workflow = ".github/workflows/hard-eng.yml"
    configure_ci(root, source, config, changes)
    if workflow in changes:
        add_workflow_checks(config)
    if (
        workflow not in changes
        and not (root / workflow).is_file()
        and not project_workflows(root)
    ):
        return []
    # This workflow removes the Claude footer that the cloud GitHub proxy adds to PR bodies, and checks the PR text.
    content = (source / PR_TEXT).read_text()
    if not (root / PR_TEXT).is_file() or (root / PR_TEXT).read_text() != content:
        changes[PR_TEXT] = content
    old = ".github/workflows/hard-eng-bump.yml"
    file = root / old
    ours = file.is_file() and file.resolve() == root.resolve() / old
    return [old] if ours and "dependency_bump.py publish" in file.read_text() else []
