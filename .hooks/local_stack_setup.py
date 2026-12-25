"""Write the local stack CI job for a hosted app with a backend (HE-ENV-CONFIG local stack)."""

from __future__ import annotations

import math
import re
import sys
from pathlib import Path

from appwrite_mcp_start import MCP_KEY, MCP_LAUNCH, installed_lines, moved_start
from gate_config import GateConfig, JsonObject
from local_stack import (
    CI_RUN,
    CI_STOP,
    CLI_PINS,
    E2E_STEP,
    EXACT,
    FLUTTER_REPORT,
    JOB,
    KEEP_TITLE,
    OUTPUT,
    SECRET_FIX,
    TRACE_FLAGS,
    Suite,
    e2e_suite,
    one_playwright_run,
    output_folder,
    project_backends,
    runs_command,
    runs_local_e2e,
)
from local_stack_layout import SCRIPT

JOB_NAME = f"  {JOB}:\n"
MCP_MODE = '[ "${1:-}" = mcp ]'
TOOL_STEPS = re.compile(
    r"(?ms)^    env:\n      EXTRA_SDK_TOOLS:.*?^          bun-version: [^\n]*\n"
)
TOP_LEVEL_AFTER_JOBS = re.compile(r"(?m)^\S")
STACK_START_MINUTES = 10
STARTED = ".git/hard-eng-local-stack-$CI_JOB_ID"
STACK_NAME = (
    "          LOCAL_STACK_NAME: ls-${{ github.run_id }}-${{ github.run_attempt }}\n"
)
CACHE_ACTION = "actions/cache@55cc8345863c7cc4c66a329aec7e433d2d1c52a9 # v6.1.0"
PLAYWRIGHT_WHEN = "        if: steps.impact.outputs.proven != 'true' && steps.changed.outputs.playwright != ''\n"
PLAYWRIGHT_CACHE = (
    "      - name: Use one Playwright browser folder, also where the runner sets its own\n"
    + PLAYWRIGHT_WHEN
    + '        run: echo "PLAYWRIGHT_BROWSERS_PATH=${PLAYWRIGHT_BROWSERS_PATH:-$HOME/.cache/ms-playwright}" >> "$GITHUB_ENV"\n'
    "      - name: Restore the Playwright browsers for this Playwright version\n"
    + PLAYWRIGHT_WHEN
    + f"        uses: {CACHE_ACTION}\n"
    "        with:\n"
    "          path: ${{ env.PLAYWRIGHT_BROWSERS_PATH }}\n"
    "          key: playwright-${{ runner.os }}-${{ steps.changed.outputs.playwright }}\n"
)
RUN_E2E = (
    f"      - name: {E2E_STEP}\n"
    "        if: steps.impact.outputs.proven != 'true' && steps.changed.outputs.run == 'true'\n"
    "        env:\n"
    "          GITHUB_TOKEN: ${{ github.token }}\n"
    + STACK_NAME
    + "          SDK_TOOLS: %s\n"
    "        run: |\n"
    '          read -r -a tools <<< "$SDK_TOOLS ${EXTRA_SDK_TOOLS:-}"\n'
    '          bun x --package="$MISE_PACKAGE" mise --no-config install "${tools[@]}" &&\n'
    '          bun x --package="$MISE_PACKAGE" mise --no-config exec "${tools[@]}" -- %s\n'
)
KEEP_NAME = f"      - name: {KEEP_TITLE}\n"
KEEP = (
    KEEP_NAME + "        if: failure()\n"
    "        uses: %s\n"
    "        with:\n"
    "          name: e2e-recording-${{ github.run_attempt }}\n"
    "          path: %s\n"
)
STOP_TITLE = "Stop the local stack and remove its volumes"
STOP_NAME = f"      - name: {STOP_TITLE}\n"
STOP = (
    STOP_NAME
    + "        if: always() && steps.impact.outputs.proven != 'true' && steps.changed.outputs.run == 'true'\n"
    "        env:\n" + STACK_NAME + f"        run: {CI_STOP}\n"
)
CHANGED = (
    "      - name: Find whether backend, environment, app or E2E files changed\n"
    "        id: changed\n"
    "        env:\n"
    "          BASE_SHA: ${{ inputs.base_sha || github.event.pull_request.base.sha || github.event.before }}\n"
    '        run: python3 .hooks/hard-eng.py local-stack changed --base "$BASE_SHA" >> "$GITHUB_OUTPUT"\n'
)


def local_stack_backends(root: Path) -> list[str]:
    """The tracked backend services of a project that declares environments; empty otherwise."""
    from env_config import activation_state, read_env_policy
    from env_config_names import ENV_DIR
    from whole_project import listed_names

    if not (root / ENV_DIR).exists() and not read_env_policy(root)[1]:
        return []
    names = listed_names(root)
    active, _, _, early = activation_state(root, names)
    return project_backends(names) if active and not early else []


def local_stack_job(root: Path, template: str) -> str | None:
    """The job: the main job's tool steps, the change filter, then the script's E2E mode; None when the template has no tool steps."""
    from ci_jobs import LINUX_HEADER
    from ci_mise_cache import strip_local_stack_caches
    from ci_setup import BOOTSTRAP_TOOLS
    from shipping import load_policy

    tools = TOOL_STEPS.search(template)
    if tools is None:
        return None
    policy = load_policy(root, required=False)
    minutes = _minutes(policy["ci_seconds"] if policy else None)
    suite, _ = e2e_suite(*project_files(root))
    cache = PLAYWRIGHT_CACHE if suite and playwright_version(root, suite) else ""
    return (
        f"{JOB_NAME}    name: {JOB}\n{LINUX_HEADER}    timeout-minutes: {minutes}\n"
        + strip_local_stack_caches(tools[0])
        + CHANGED
        + cache
        + RUN_E2E % (" ".join([*BOOTSTRAP_TOOLS, *_flutter(suite)]), CI_RUN)
        + STOP
    )


def _minutes(ci_seconds: float | None) -> int:
    return (
        30 if ci_seconds is None else math.ceil(ci_seconds / 60) + STACK_START_MINUTES
    )


def _flutter(suite: Suite | None) -> list[str]:
    return ["flutter@latest"] if suite and suite.kind in {"flutter", "drive"} else []


def gitlab_local_stack_job(
    root: Path,
    config: GateConfig,
    changes: dict[str, str],
    runner: str,
    ci_seconds: float,
) -> str:
    """The job for a managed .gitlab-ci.yml, which setup renders again on each run; empty when the project needs none."""
    from ci_setup import workflow_tools
    from gitlab_ci import GITLAB_CI_FILE, mise_lines
    from tool_setup import TOOL_VERSIONS

    wanted, suite = False, None
    if (SCRIPT in changes or (root / SCRIPT).is_file()) and local_stack_backends(root):
        wanted, suite = _job_wanted(root, changes, GITLAB_CI_FILE)
    _require_job(config, wanted)
    if not wanted:
        return ""
    tools = workflow_tools(root, config)
    if not any(tool.startswith("bun@") for tool in tools):
        tools.append(f"bun@{TOOL_VERSIONS['bun']}")
    tools += _flutter(suite)
    setup = mise_lines()
    run = [
        *setup,
        'proven=$(python3 .hooks/hard-eng.py impact --base "$BASE_SHA" | sed -n "s/^proven=//p")',
        'if [ "$proven" = true ]; then echo "Hard Eng already proved this tree."; exit 0; fi',
        'run=$(python3 .hooks/hard-eng.py local-stack changed --base "$BASE_SHA" | sed -n "s/^run=//p")',
        'if [ "$run" != true ]; then echo "No backend, environment or app file changed."; exit 0; fi',
        f"touch {STARTED}",
        'read -r -a tools <<< "$LOCAL_STACK_TOOLS"',
        'mise --no-config install "${tools[@]}" &&',
        f'mise --no-config exec "${{tools[@]}}" -- {CI_RUN}',
    ]
    stop = [
        *setup,
        f"[ -f {STARTED} ] || exit 0",
        'read -r -a tools <<< "$LOCAL_STACK_TOOLS"',
        f'mise --no-config exec "${{tools[@]}}" -- {CI_STOP}',
    ]
    return (
        f"\n{JOB}:\n  stage: verify\n{runner}  timeout: {_minutes(ci_seconds)}m\n"
        "  interruptible: true\n  variables:\n"
        "    LOCAL_STACK_NAME: ls-$CI_PIPELINE_ID-$CI_JOB_ID\n"
        f'    LOCAL_STACK_TOOLS: "{" ".join(tools)}"\n'
        "  script:\n    - |\n"
        + "".join(f"      {line}\n" for line in run)
        + "  after_script:\n    - |\n"
        + "".join(f"      {line}\n" for line in stop)
    )


def _ci_texts(root: Path) -> dict[str, str]:
    files = [
        *sorted((root / ".github/workflows").glob("*.y*ml")),
        root / ".gitlab-ci.yml",
    ]
    return {
        path.relative_to(root).as_posix(): path.read_text()
        for path in files
        if path.is_file()
    }


def add_local_stack_job(
    root: Path,
    template: str,
    content: str,
    config: GateConfig,
    changes: dict[str, str],
) -> str:
    """Add the job once to the generated workflow, as a required check."""
    if not local_stack_backends(root):
        return content
    if not runs_command(content, CI_RUN):
        if not _job_wanted(root, changes)[0]:
            return content
        job = local_stack_job(root, template)
        if job is None:
            print(
                "Local stack: CI job not added: the workflow has no Hard Eng tool steps to reuse.",
                file=sys.stderr,
            )
            return content
        jobs = content.index("\njobs:\n") + len("\njobs:\n")
        after = TOP_LEVEL_AFTER_JOBS.search(content, jobs)
        end = after.start() if after else len(content)
        tail = "\n" + content[end:] if after else ""
        content = content[:end].rstrip("\n") + "\n\n" + job + tail
    if KEEP_NAME not in content:
        content = _with_keep(root, content)
    _require_job(config)
    return content


def _with_keep(root: Path, content: str) -> str:
    """Add the recording step before the stop step of the generated job, only when that job reads no secret (CI secret upload rule); else print the step for the owner."""
    from ci_cache import workflow_parts
    from ci_secret_upload import github_secret_names
    from local_stack import upload_step

    data, jobs = workflow_parts(content)
    if not jobs:
        print(
            "Local stack: recording step not added: Hard Eng cannot read the workflow as YAML, "
            "so it cannot check the secret reads; correct the YAML, then run "
            "`python3 .hooks/hard-eng.py local-stack write` again.",
            file=sys.stderr,
        )
        return content
    job = jobs.get(JOB)
    steps = job.get("steps") if isinstance(job, dict) else None
    steps = steps if isinstance(steps, list) else []
    run = _step_number(steps, "run", CI_RUN)
    runner = job if run else _e2e_job(jobs)
    if secrets := github_secret_names(data.get("env"), runner):
        print(
            f"Local stack: recording step not added: the job that runs `{CI_RUN}` reads "
            f"{', '.join(secrets)}; {SECRET_FIX}.",
            file=sys.stderr,
        )
        return content
    suite, _ = e2e_suite(*project_files(root))
    folder = output_folder(suite)
    from ci_cache import step_spans

    stop = _step_number(steps, "name", STOP_TITLE)
    span = step_spans(content).get((JOB, stop)) if run and stop > run else None
    line = content.rfind("\n", 0, span[0]) + 1 if span else -1
    if line < 0 or not content.startswith(STOP_NAME, line):
        print(
            f"Local stack: recording step not added: no `{JOB}` job with the generated stop step; "
            f"add {upload_step(folder)} after the step that runs `{CI_RUN}`.",
            file=sys.stderr,
        )
        return content
    from shards import UPLOAD

    added = content[:line] + KEEP % (UPLOAD, folder) + content[line:]
    shared = [
        f"`{name}`"
        for name, other in workflow_parts(added)[1].items()
        if name != JOB
        and isinstance(other, dict)
        and isinstance(other.get("steps"), list)
        and _step_number(other["steps"], "name", KEEP_TITLE)
    ]
    if shared:
        print(
            f"Local stack: recording step not added: the `{JOB}` job shares its steps with "
            f"{', '.join(shared)} through a YAML anchor, so an added step runs there too; "
            f"give `{JOB}` its own steps, then run "
            "`python3 .hooks/hard-eng.py local-stack write` again.",
            file=sys.stderr,
        )
        return content
    return added


def _step_number(steps: list[object], field: str, text: str) -> int:
    """The 1-based number of the first step whose `run` lines hold `text`, or whose `name` is `text`; 0 when none."""
    return next(
        (
            number
            for number, step in enumerate(steps, 1)
            if isinstance(step, dict)
            and (
                runs_command(str(step.get(field, "")), text)
                if field == "run"
                else step.get(field) == text
            )
        ),
        0,
    )


def _e2e_job(jobs: dict[object, object]) -> object:
    """The first job with a step that runs the local stack's E2E mode, or None."""
    return next(
        (
            job
            for job in jobs.values()
            if isinstance(job, dict)
            and isinstance(steps := job.get("steps"), list)
            and _step_number(steps, "run", CI_RUN)
        ),
        None,
    )


def _job_wanted(
    root: Path, changes: dict[str, str], rendered: str = ""
) -> tuple[bool, Suite | None]:
    """Never beside a job that already runs the stack or the E2E suite, and never before the start script exists; `rendered` is the CI file being written again, so its old text does not count. Also gives the E2E suite."""
    if SCRIPT not in changes and not (root / SCRIPT).is_file():
        print(f"Local stack: CI job not added: {SCRIPT} is missing.", file=sys.stderr)
        return False, None
    texts = {name: text for name, text in _ci_texts(root).items() if name != rendered}
    if runs_local_e2e(list(texts), texts):
        return False, None
    suite, _ = e2e_suite(*project_files(root))
    if suite and any(runs_command(text, suite.command) for text in texts.values()):
        print(
            f"Local stack: a CI job already runs `{suite.command}`; make it run `{CI_RUN}` instead of adding a second E2E job.",
            file=sys.stderr,
        )
        return False, suite
    return True, suite


def _require_job(config: GateConfig, needed: bool = True) -> None:
    shipping = config.get("shipping")
    checks = shipping.get("checks") if isinstance(shipping, dict) else None
    if isinstance(checks, list) and needed and JOB not in checks:
        checks.append(JOB)
    elif isinstance(checks, list) and not needed and JOB in checks:
        checks.remove(JOB)


def project_files(root: Path) -> tuple[list[str], dict[str, str]]:
    """The listed names and the package.json texts that the E2E suite finder reads."""
    from whole_project import listed_names

    names = listed_names(root)
    return names, {
        name: (root / name).read_text()
        for name in names
        if Path(name).name == "package.json" and (root / name).is_file()
    }


PLAYWRIGHT_LOCK = re.compile(r'"@playwright/test@(\d+\.\d+\.\d+)"')


def playwright_version(root: Path, suite: Suite) -> str:
    """The exact @playwright/test version in the suite's lockfile; empty when the suite does not use Playwright."""
    if suite.kind != "bun":
        return ""
    for folder in (suite.package, ""):
        lock = root / folder / "bun.lock"
        if lock.is_file() and (found := PLAYWRIGHT_LOCK.search(lock.read_text())):
            return found[1]
    return ""


NAME_LINES = """#!/bin/sh
set -eu
unset CDPATH
cd "$(dirname "$0")/.."
mkdir -p .local-stack
[ -n "${{LOCAL_STACK_NAME:-}}" ] || LOCAL_STACK_NAME=$(cat .local-stack/name 2>/dev/null || echo "ls$(od -An -N4 -tx4 /dev/urandom | tr -d ' ')")
echo "$LOCAL_STACK_NAME" > .local-stack/name
"""
SUPABASE_START = (
    NAME_LINES
    + """export SUPABASE_PROJECT_ID="$LOCAL_STACK_NAME"
supabase() {{ bun x supabase@{cli} "$@"; }}
if [ "${{1:-}}" = stop ]; then
  supabase stop --project-id "$LOCAL_STACK_NAME" ${{CI:+--no-backup}}
  exit 0
fi
if [ "${{1:-}}" = e2e ]; then
  supabase start -x studio,logflare,vector
  supabase migration up
  supabase status -o json | python3 .hooks/hard-eng.py local-stack smoke --supabase-status -
  {e2e}
fi
supabase start
supabase migration up
{serve}
"""
)
CALL_REASON = """
import json, os, pathlib, sys
name, status, jar = sys.argv[1:]
body = sys.stdin.buffer.read().decode(errors="replace")
try:
    text, limit = str(json.loads(body)["message"]), None
except (ValueError, KeyError, TypeError):
    text, limit = body, 200
hidden = [os.environ["console_secret"]]
if pathlib.Path(jar).is_file():
    hidden += [line.split("\\t")[-1] for line in pathlib.Path(jar).read_text().splitlines() if "\\t" in line]
for value in filter(None, hidden):
    text = text.replace(value, "***")
text = " ".join(text.split())[:limit] or "no message"
sys.stdout.buffer.write(f"{name}: HTTP {status}: {text}".encode(errors="replace"))
"""
KEY_SECRET = """
import json, sys
try:
    answer = json.load(sys.stdin)
except ValueError:
    answer = {}
answer = answer if isinstance(answer, dict) else {}
if not answer.get("secret"):
    fields = " ".join(", ".join(answer).split()) or "none"
    sys.exit(f"key: a good answer with no secret; its fields: {fields}")
print(answer["secret"])
"""
APPWRITE_START = (
    NAME_LINES
    + """export COMPOSE_PROJECT_NAME="$LOCAL_STACK_NAME"
settings=.local-stack/appwrite.env
if [ "${{1:-}}" = stop ]; then
  [ ! -f "$settings" ] || docker compose -f appwrite/docker-compose.yml --env-file "$settings" down ${{CI:+-v}}
  exit 0
fi
endpoint=http://localhost:{port}/v1
project=$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["projectId"])' {config})
if [ "${{1:-}}" = mcp ]; then
{key}{installed}  {launch}{mcp}
fi
if [ ! -f "$settings" ]; then
  sed "s/=local-stack-secret$/=$(openssl rand -hex 32)/" appwrite/.env.example > "$settings"
  echo "LOCAL_STACK_CONSOLE_SECRET=$(openssl rand -hex 16)" >> "$settings"
fi
console_secret=$(sed -n 's/^LOCAL_STACK_CONSOLE_SECRET=//p' "$settings")
docker compose -f appwrite/docker-compose.yml --env-file "$settings" up -d
tries=0
until curl -fsS "$endpoint/health/version" > /dev/null 2>&1; do
  tries=$((tries + 1))
  [ "$tries" -lt 150 ] || {{ echo "Appwrite did not answer at $endpoint" >&2; exit 1; }}
  sleep 2
done
jar=.local-stack/console-session
console() {{ curl -sS -b "$jar" -c "$jar" -H "X-Appwrite-Project: console" -H "content-type: application/json" "$@"; }}
rm -f "$jar"
failed=
setup_call() {{
  reply=$(console -w '\\n%{{http_code}}' -d "$3" "$endpoint/$2") || :
  status=$(printf '%s\\n' "$reply" | tail -n 1)
  reply=${{reply%"$status"}}
  case "$status" in 2[0-9][0-9]) return 0 ;; esac
  failed="$failed$(printf '%s' "$reply" | console_secret="$console_secret" python3 -c '{reason}' "$1" "$status" "$jar")
"
  return 1
}}
refuse() {{
  printf '%s' "$failed" >&2
  exit 1
}}
for wait in 2 4 8 16 30 30 30 none; do
  before=$failed
  failed=
  setup_call account account "{{\\"userId\\":\\"unique()\\",\\"email\\":\\"local@example.com\\",\\"password\\":\\"$console_secret\\"}}" || :
  if setup_call session account/sessions/email "{{\\"email\\":\\"local@example.com\\",\\"password\\":\\"$console_secret\\"}}"; then break; fi
  if [ "$status" = 429 ]; then
    failed=$before$failed
    refuse
  fi
  [ "$wait" != none ] || refuse
  sleep "$wait"
done
setup_call team teams '{{"teamId":"local","name":"Local"}}' || :
setup_call project projects "{{\\"projectId\\":\\"$project\\",\\"name\\":\\"$project\\",\\"teamId\\":\\"local\\",\\"region\\":\\"default\\"}}" || :
setup_call key "projects/$project/keys" '{{"keyId":"unique()","name":"local-stack","scopes":{scopes}}}' || refuse
key=$(printf '%s' "$reply" | python3 -c '{secret}') || refuse
rm -f .local-stack/appwrite-key
(umask 077 && printf '%s\\n' "$key" > .local-stack/appwrite-key)
appwrite() {{ HOME="$PWD/.local-stack" bun x appwrite-cli@{cli} "$@"; }}
python3 -c 'import json, sys; c = json.load(open(sys.argv[1])); c["endpoint"] = sys.argv[2]; json.dump(c, open(sys.argv[3], "w"), indent=2)' {config} "$endpoint" .local-stack.appwrite.json
appwrite client --endpoint "$endpoint" --project-id "$project" --key "$key" --config-file .local-stack.appwrite.json > /dev/null
appwrite push all --all --force --config-file .local-stack.appwrite.json
if [ "${{1:-}}" = e2e ]; then
  python3 .hooks/hard-eng.py local-stack smoke
  {e2e}
fi
{serve}
"""
)
APPWRITE_SCOPES = [
    "databases.read",
    "databases.write",
    "tables.read",
    "tables.write",
    "columns.read",
    "columns.write",
    "indexes.read",
    "indexes.write",
    "rows.read",
    "rows.write",
    "collections.read",
    "collections.write",
    "attributes.read",
    "attributes.write",
    "documents.read",
    "documents.write",
    "buckets.read",
    "buckets.write",
    "files.read",
    "files.write",
    "functions.read",
    "functions.write",
    "sites.read",
    "sites.write",
    "teams.read",
    "teams.write",
    "topics.read",
    "topics.write",
]
HTTP_PORT = re.compile(r"(?m)^_APP_HTTP_PORT=\"?(\d+)\"?\s*$")
FILE_VARIABLE = "APP_ENVIRONMENT_FILE=environments/local.json"
IGNORED = {
    "Supabase": (".local-stack/", f"{OUTPUT}/"),
    "Appwrite": (".local-stack/", ".local-stack.appwrite.json", f"{OUTPUT}/"),
}


def serve_line(root: Path, package: str = "") -> str | None:
    """The command that serves the app with local.json: the root's, else the E2E suite package's."""
    import json

    for folder in dict.fromkeys(("", package)):
        base = root / folder
        manifest = base / "package.json"
        enter = f'file="$PWD/environments/local.json"\ncd {folder}\n' if folder else ""
        variable = 'APP_ENVIRONMENT_FILE="$file"' if folder else FILE_VARIABLE
        if manifest.is_file() and "dev" in json.loads(manifest.read_text()).get(
            "scripts", {}
        ):
            return f"{enter}{variable} exec bun run dev"
        if (base / "pubspec.yaml").is_file():
            return f"{enter}exec flutter run --dart-define={variable}"
    if (root / "pyproject.toml").is_file() and (root / "main.py").is_file():
        return f"{FILE_VARIABLE} exec uv run python main.py"
    return None


def _drive_pairs(names: list[str], package: str) -> list[tuple[str, str]]:
    prefix = f"{package}/test_driver/" if package else "test_driver/"
    drivers = {
        name[len(prefix) - len("test_driver/") :]
        for name in names
        if name.startswith(prefix)
    }
    return sorted(
        (driver, driver.removesuffix("_test.dart") + ".dart")
        for driver in drivers
        if driver.endswith("_test.dart")
        and driver.removesuffix("_test.dart") + ".dart" in drivers
    )


def e2e_line(root: Path) -> tuple[str | None, str]:
    """The lines that run the E2E suite with local.json, or None and the reason none can be written."""
    import json

    names, texts = project_files(root)
    suite, finding = e2e_suite(names, texts)
    if suite is None:
        return None, finding
    enter = (
        f'file="$PWD/environments/local.json"\n  cd {suite.package}\n  '
        if suite.package
        else ""
    )
    defined = 'APP_ENVIRONMENT_FILE="$file"' if suite.package else FILE_VARIABLE
    if suite.kind == "drive":
        pairs = _drive_pairs(names, suite.package)
        if not pairs:
            return None, (
                "the flutter drive suite has no test_driver/<name>_test.dart and "
                "test_driver/<name>.dart pair; move the tests to integration_test/"
            )
        return enter + "\n  ".join(
            f"flutter drive --driver={driver} --target={target} -d flutter-tester "
            f"--dart-define={defined}"
            for driver, target in pairs
        ) + "\n  exit 0", ""
    if suite.kind == "flutter":
        line = f"exec {suite.command} {FLUTTER_REPORT} -d flutter-tester"
        return f"{enter}{line} --dart-define={defined}", ""
    manifest = json.loads(
        texts.get(
            f"{suite.package}/package.json" if suite.package else "package.json", "{}"
        )
    )
    browsers = any(
        "@playwright/test" in manifest.get(group, {})
        for group in ("dependencies", "devDependencies")
    )
    install = "\n  bun x playwright install ${CI:+--with-deps}" if browsers else ""
    variable = 'APP_ENVIRONMENT_FILE="$file"' if suite.package else FILE_VARIABLE
    script = str(manifest.get("scripts", {}).get(suite.command.split()[-1], ""))
    trace = TRACE_FLAGS if browsers and one_playwright_run(script) else ""
    return (
        f"{enter}bun install --frozen-lockfile{install}\n  {variable} exec {suite.command}{trace}",
        "",
    )


def start_script(root: Path, backends: list[str]) -> tuple[str | None, str]:
    """The start script for one detected backend, or None and the reason it is not written."""
    import json

    from tool_setup import TOOL_VERSIONS

    e2e, missing = e2e_line(root)
    if e2e is None:
        return None, missing
    suite, _ = e2e_suite(*project_files(root))
    serve = serve_line(root, suite.package if suite else "")
    if serve is None:
        return (
            None,
            "no `dev` script in package.json, pubspec.yaml or pyproject.toml with main.py names how to serve the app",
        )
    if backends == ["Supabase"]:
        return (
            SUPABASE_START.format(
                cli=cli_version(root, "Supabase"), serve=serve, e2e=e2e
            ),
            "",
        )
    if backends != ["Appwrite"]:
        return None, "the project has both a Supabase and an Appwrite config"
    config = next(
        (
            name
            for name in ("appwrite.config.json", "appwrite.json")
            if (root / name).is_file()
        ),
        None,
    )
    compose = root / "appwrite/docker-compose.yml"
    if (
        config is None
        or not compose.is_file()
        or not (root / "appwrite/.env.example").is_file()
    ):
        return None, (
            "commit the pinned self-hosted compose file as appwrite/docker-compose.yml and its "
            "settings as appwrite/.env.example (each secret value = local-stack-secret) next to a "
            "root appwrite.config.json"
        )
    port = HTTP_PORT.search((root / "appwrite/.env.example").read_text())
    return (
        APPWRITE_START.format(
            port=port[1] if port else "80",
            config=config,
            scopes=json.dumps(APPWRITE_SCOPES, separators=(",", ":")),
            cli=cli_version(root, "Appwrite"),
            reason=CALL_REASON,
            secret=KEY_SECRET,
            key=MCP_KEY,
            installed=installed_lines(TOOL_VERSIONS["mcp-server-appwrite"]),
            launch=MCP_LAUNCH,
            mcp=TOOL_VERSIONS["mcp-server-appwrite"],
            serve=serve,
            e2e=e2e,
        ),
        "",
    )


SKIPPED_FOLDERS = ("docs/", "features/", ".hooks/", ".agents/", ".claude/", ".codex/")
SKIPPED_FILES = frozenset({"hard-eng.gates.json", "hard-eng.shard-times.json"})


def needs_stack(root: Path, base: str) -> bool:
    """Whether the change since `base` touches backend, environment or app files; an unknown base runs the stack."""
    import subprocess

    try:
        changed = subprocess.run(
            ["git", "diff", "--name-only", base, "HEAD"],
            cwd=root,
            capture_output=True,
            text=True,
            check=True,
            timeout=120,
        ).stdout.splitlines()
    except (OSError, subprocess.SubprocessError):
        return True
    return any(
        not name.endswith(".md")
        and not name.startswith(SKIPPED_FOLDERS)
        and name not in SKIPPED_FILES
        for name in changed
    )


def changed_command(root: Path, base: str) -> int:
    """`local-stack changed`: whether CI starts the stack, and the Playwright version that keys the browser cache."""
    suite, _ = e2e_suite(*project_files(root))
    print(f"run={str(needs_stack(root, base)).lower()}")
    print(f"playwright={playwright_version(root, suite) if suite else ''}")
    return 0


def with_ignores(text: str, patterns: tuple[str, ...]) -> str:
    lines = text.splitlines()
    missing = [pattern for pattern in patterns if pattern not in lines]
    if not missing:
        return text
    return (
        text
        + ("" if not text or text.endswith("\n") else "\n")
        + "\n".join(missing)
        + "\n"
    )


def cli_version(root: Path, backend: str) -> str:
    """The backend CLI version the start script runs: the project's mise.toml pin, else Hard Eng's."""
    from tool_setup import TOOL_VERSIONS

    _, mise, package = CLI_PINS[backend]
    path = root / "mise.toml"
    found = mise.search(path.read_text()) if path.is_file() else None
    return (found[1] or found[2]) if found else TOOL_VERSIONS[package]


def update_branch_settles(root: Path) -> bool:
    """Whether the update branch holds this commit and its files leave no Sentry notice (#1478)."""
    import subprocess
    import tempfile

    from env_config import sentry_notice
    from project_files import GIT_LISTING, UPDATE_BRANCH, UPDATE_REF

    def git(*words: str) -> bool:
        quiet = [*GIT_LISTING, "-c", "core.hooksPath=/dev/null"]
        done = subprocess.run(
            [*quiet, *words], cwd=root, capture_output=True, check=False
        )
        return done.returncode == 0

    if not git("merge-base", "--is-ancestor", "HEAD", UPDATE_REF):
        return False
    with tempfile.TemporaryDirectory(prefix="hard-eng-update-") as folder:
        if not git("clone", "-q", "--shared", "--branch", UPDATE_BRANCH, ".", folder):
            return False
        return sentry_notice(Path(folder), _ci_texts(Path(folder))) is None


def plan_local_stack(root: Path, changes: dict[str, str]) -> None:
    """Add the start script for the detected backend when the project has none; in one that exists, move only the generated CLI and MCP server pins to their owners and give the generated MCP start its installed-server lines."""
    import sys

    from env_config import sentry_notice

    notice = sentry_notice(root, _ci_texts(root))
    if notice and not update_branch_settles(root):
        print(notice, file=sys.stderr)
    backends = local_stack_backends(root)
    if not backends or SCRIPT in changes:
        return
    if (script := root / SCRIPT).exists():
        old = script.read_text() if script.is_file() else ""
        new = old
        for backend in backends:
            package = CLI_PINS[backend][2]
            home = r'HOME="\$PWD/\.local-stack" ' if backend == "Appwrite" else ""
            wrapper = rf'(?m)^({backend.lower()}\(\) \{{ {home}bun x {package}@){EXACT}( "\$@"; \}})$'
            new = re.sub(wrapper, rf"\g<1>{cli_version(root, backend)}\g<2>", new)
        if "Appwrite" in backends:
            from tool_setup import TOOL_VERSIONS

            server = TOOL_VERSIONS["mcp-server-appwrite"]
            new = moved_start(new, server)
        if new != old:
            changes[SCRIPT] = new
        return
    text, why = start_script(root, backends)
    if text is None:
        print(f"Local stack: {SCRIPT} not written: {why}.", file=sys.stderr)
        return
    changes[SCRIPT] = text
    ignores = root / ".gitignore"
    current = changes.get(".gitignore") or (
        ignores.read_text() if ignores.is_file() else ""
    )
    if (updated := with_ignores(current, IGNORED[backends[0]])) != current:
        changes[".gitignore"] = updated


def write_command(root: Path) -> int:
    """`local-stack write`: add the missing start script and CI job in this checkout."""
    import json

    from gates_layout import gates_text
    from gitlab_ci import GITLAB_CI_FILE, GITLAB_MANAGED_MARKER, configure_gitlab_ci

    changes: dict[str, str] = {}
    plan_local_stack(root, changes)
    workflow = root / ".github/workflows/hard-eng.yml"
    gitlab = root / GITLAB_CI_FILE
    managed = gitlab.is_file() and gitlab.read_text().startswith(GITLAB_MANAGED_MARKER)
    gates = root / "hard-eng.gates.json"
    if (workflow.is_file() or managed) and gates.is_file():
        text = gates.read_text()
        config = json.loads(text)
        before = json.dumps(config)
        if managed:
            configure_gitlab_ci(root, config, changes)
        if workflow.is_file():
            content = workflow.read_text()
            updated = add_local_stack_job(root, content, content, config, changes)
            if updated != content:
                changes[".github/workflows/hard-eng.yml"] = updated
        if json.dumps(config) != before:
            changes["hard-eng.gates.json"] = gates_text(root, text, config)
    for name, text in sorted(changes.items()):
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)
        print(f"Local stack: wrote {name}.")
    if not changes:
        print("Local stack: nothing to write.")
    if not workflow.is_file() and not managed:
        print(
            f"Local stack: add a CI job that runs `{CI_RUN}`; only the Hard Eng GitHub workflow and a {GITLAB_CI_FILE} that Hard Eng manages are written."
        )
    return 0


def local_stack_command(
    root: Path, action: str, base: str | None, status_file: str | None
) -> int:
    """`local-stack smoke`, `changed` or `write`."""
    if action == "changed":
        return changed_command(root, base or "")
    if action == "write":
        from tool_setup import ensure_python_runtime

        ensure_python_runtime()
        return write_command(root)
    from local_stack_smoke import smoke_command

    return smoke_command(root, status_file)


def start_script_text(root: Path) -> str | None:
    """The start script the project has, else the one setup writes for it in the same pass."""
    script = root / SCRIPT
    if script.exists():
        return script.read_text() if script.is_file() else None
    backends = local_stack_backends(root)
    return start_script(root, backends)[0] if backends else None


def local_appwrite_server(root: Path) -> JsonObject | None:
    """The start script's `mcp` mode, which reads the key from the owner-only `.local-stack/appwrite-key`, so no key reaches the MCP config."""
    text = start_script_text(root)
    if text is None or MCP_MODE not in text:
        return None
    return {"command": "sh", "args": [SCRIPT, "mcp"]}
