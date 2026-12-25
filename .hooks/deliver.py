"""The commands that run no gates: adopt, bloat-audit, bug-audit, candidate, ci-usage, hot-paths, live-change, real-service, spec-run, tool-pins, shard-times, ui-library, parts, text-walls, pr-text, gap-issue, challenge and ship."""

import sys
import time
from argparse import REMAINDER, ArgumentParser, Namespace
from collections.abc import Callable
from pathlib import Path

DELIVER_COMMANDS = frozenset(
    {
        "adopt",
        "bloat-audit",
        "bug-audit",
        "candidate",
        "challenge",
        "decisions",
        "env-config",
        "local-stack",
        "ship",
        "gap-issue",
        "ci-usage",
        "hot-paths",
        "live-change",
        "parts",
        "real-service",
        "spec-run",
        "reuse",
        "tool-pins",
        "shard-times",
        "pr-text",
        "text-walls",
        "ui-library",
        "e2e-cleanup",
        "e2e-tag",
        "nightly-e2e",
    }
)


def add_nightly_command(add_parser: Callable[..., ArgumentParser]) -> None:
    nightly = add_parser(
        "nightly-e2e",
        help="Render or validate the opt-in nightly E2E workflow, check CORS on error responses, or file deduplicated issues",
    )
    nightly.add_argument(
        "action",
        choices=("render-workflow", "validate-workflow", "cors-check", "file-issues"),
    )
    nightly.add_argument(
        "--write", action="store_true", help="Write the rendered workflow file"
    )
    nightly.add_argument(
        "--findings",
        nargs="+",
        type=Path,
        help="Findings JSON file(s) to filter and file",
    )
    nightly.add_argument(
        "--responses",
        type=Path,
        help="Recorded HTTP responses JSON for offline CORS error checks",
    )
    nightly.add_argument("--url", help="Target URL for cors-check")
    nightly.add_argument("--origin", help="Request Origin header for cors-check")
    nightly.add_argument("--out", type=Path, help="Write JSON findings report here")


def add_candidate_command(add_parser: Callable[..., ArgumentParser]) -> None:
    if sys.argv[1:2] not in (["candidate"], ["-h"], ["--help"]):
        return
    joining = add_parser(
        "candidate",
        help="Join the members onto the base tip on origin in landing order, with no checkout; name each member that does not join the base, or that does not join after the members before it, with the files",
    )
    joining.add_argument("--base", required=True, help="The base branch on origin")
    joining.add_argument(
        "members", nargs="+", help="Branch or commit names, in landing order"
    )


def add_spec_run_command(add_parser: Callable[..., ArgumentParser]) -> None:
    if sys.argv[1:2] in (["spec-run"], ["-h"], ["--help"]):
        running = add_parser(
            "spec-run",
            help="Run browser specs that no gate runs; a run that exits 0 is recorded for the head",
        )
        running.add_argument(
            "words",
            nargs=REMAINDER,
            help="The spec files; after --, the command that runs them, when it is not the runner of their package",
        )


def add_lookup_commands(add_parser: Callable[..., ArgumentParser]) -> None:
    add_parser(
        "decisions",
        help="Print each Decision line of the plans that holds every given word",
    ).add_argument("words", nargs="*")
    add_parser(
        "hot-paths",
        help="List known slow patterns in the named files, else the whole repository",
    ).add_argument("paths", nargs="*")


def add_reuse_command(add_parser: Callable[..., ArgumentParser]) -> None:
    if sys.argv[1:2] in (["reuse"], ["-h"], ["--help"]):
        reusing = add_parser(
            "reuse",
            help="Print reused=true when this job did its work on this tree in an earlier run, else reused=false, for a job's first step",
        )
        reusing.add_argument("--job", required=True, help="This job's key: $GITHUB_JOB")


def add_parts_command(add_parser: Callable[..., ArgumentParser]) -> None:
    if sys.argv[1:2] not in (["parts"], ["-h"], ["--help"]):
        return
    add_parser(
        "parts",
        help="Print the parts and templates of the shared UI library that fit a job in plain words, best first, with use lines and variants",
    ).add_argument("job", nargs="+", help='Such as "confirm a delete"')


def add_deliver_commands(add_parser: Callable[..., ArgumentParser]) -> None:
    add_parser("pre-push", help="Verify the actual commits being pushed")
    add_parser(
        "adopt", help="Record old findings or count this PR's fixes"
    ).add_argument(
        "--update",
        action="store_true",
        help="In a Hard Eng update branch: scan, and run only the gates this release changed",
    )
    usage = add_parser(
        "ci-usage", help="Report billed GitHub Actions minutes by workflow and job"
    )
    usage.add_argument("--repo", help="owner/name; defaults to origin")
    usage.add_argument("--days", type=int, default=14)
    usage.add_argument(
        "--runs", type=int, help="Use the newest N runs instead of --days"
    )
    add_parser(
        "tool-pins",
        help="Report each pinned tool or action that trails its newest stable release; exit 1 unless a dated hold names it",
    )
    add_parser(
        "shard-times",
        help="Rewrite hard-eng.shard-times.json from the JUnit files or folders of CI runs",
    ).add_argument("runs", nargs="*", type=Path)
    add_lookup_commands(add_parser)
    mutating = add_parser(
        "mutation",
        help="Report changed lines whose tests miss small deliberate bugs",
    )
    mutating.add_argument("--base", required=True)
    mutating.add_argument("--seconds", type=float, help="Stop after this many seconds")
    mutating.add_argument(
        "--in-place",
        action="store_true",
        help="Mutate this checkout, which must be disposable, instead of a snapshot",
    )
    updating = add_parser(
        "update",
        help="Install the newest CI-verified Hard Eng revision and record the result",
    )
    updating.add_argument(
        "--apply", action="store_true", help="Run inside the supervising update process"
    )
    updating.add_argument(
        "--take-update",
        action="store_true",
        help="Take the update's lines on overlapping merged-skill conflicts",
    )
    add_parser(
        "update-pr",
        help="Push the prepared Hard Eng update branch, open its PR and merge it once its checks pass; --no-merge prints the merge command instead",
    ).add_argument("--no-merge", dest="merge", action="store_false")
    challenging = add_parser(
        "challenge",
        help="Have another agent review this branch and record the result: a separate session of the harness when it can start one, else the local agent programs with --local",
    )
    challenging.add_argument(
        "--base", help="Git comparison base; defaults to the merge base"
    )
    challenging.add_argument(
        "--host",
        choices=("claude", "codex", "agy"),
        help="The running agent, only when it cannot be detected",
    )
    by_host = challenging.add_mutually_exclusive_group()
    by_host.add_argument(
        "--local",
        action="store_true",
        help="Use the local agent programs, when the harness cannot start a separate session for the review",
    )
    by_host.add_argument(
        "--task",
        metavar="TOKEN",
        help="In the reviewing session: print the review task",
    )
    by_host.add_argument(
        "--answer",
        metavar="TOKEN",
        help="In the reviewing session: hand in the review on standard input",
    )
    for flag, text in (
        ("--send", "Write the open request to a file for a session in another clone"),
        ("--take", "In another clone: check a request file and print the review task"),
        (
            "--receive",
            "In the asking checkout: record the answer file of the other clone",
        ),
    ):
        by_host.add_argument(flag, metavar="FILE", help=text)
    changing = add_parser(
        "live-change",
        help="Change listed live rows: a dry run, then with --yes apply and compare snapshots; fail and print the undo when a row outside the list changed",
    )
    changing.add_argument(
        "--ids", required=True, help="File with one row ID on each line"
    )
    changing.add_argument(
        "--snapshot", required=True, help="Command that prints the rows as JSON"
    )
    changing.add_argument(
        "--apply", required=True, help="Command that makes the change"
    )
    changing.add_argument("--key", help="Row ID field; defaults to $id, else id")
    changing.add_argument("--yes", action="store_true", help="Apply after the dry run")
    # Built only when named, so the hook and CI paths that build these parsers do no added work.
    if sys.argv[1:2] in (["real-service"], ["-h"], ["--help"]):
        service = add_parser(
            "real-service",
            help="Run the changed calls one time against a test project; a run that exits 0 is recorded for the plan's Real service: Passed line",
        )
        service.add_argument(
            "--plan", required=True, help="The plan that the run proves"
        )
        service.add_argument(
            "--target",
            required=True,
            help="A test project file in environments/, without .json; with none, the approved test account",
        )
        service.add_argument(
            "words", nargs=REMAINDER, help="After --: the command to run"
        )
    add_spec_run_command(add_parser)
    add_reuse_command(add_parser)
    add_candidate_command(add_parser)
    add_parts_command(add_parser)
    add_parser(
        "gap-issue", help="File a Hard Eng issue for a check it lacks"
    ).add_argument("text", help="the missing check, described generically")
    add_nightly_command(add_parser)
    shipping = add_parser(
        "ship", help="Verify PR delivery or perform guarded shipping actions"
    )
    shipping.add_argument(
        "--plan",
        help="Task plan; optional only when `check` reports Size: small or that only dependency versions or pins changed",
    )
    asked = shipping.add_mutually_exclusive_group(required=True)
    asked.add_argument("--pr")
    asked.add_argument(
        "--status",
        action="store_true",
        help="Print the steps not yet done for this commit, up to and including the merge, and how long the last timed run of each step took",
    )
    shipping.add_argument(
        "--stage", choices=("ready", "merge", "delivered", "cleanup"), default="ready"
    )
    shipping.add_argument("--worktree", help="Task worktree in the same repository")
    shipping.add_argument("--merge-method", choices=("rebase",), default="rebase")


def _deliver_audit(root: Path, args: Namespace) -> int | None:
    if args.command == "bloat-audit":
        from bloat_audit import bloat_audit_command

        return bloat_audit_command(root, args.paths, args.limit, args.as_json)
    if args.command == "bug-audit":
        from bug_audit import bug_audit_command

        return bug_audit_command(root, args.since, args.limit, args.as_json)
    if args.command == "ci-usage":
        from ci_usage import ci_usage

        return ci_usage(root, args.repo, args.days, args.runs)
    if args.command == "tool-pins":
        from tool_pins import tool_pins_command

        return tool_pins_command(root)
    if args.command == "shard-times":
        from shards import shard_times_command

        return shard_times_command(root, args.runs)
    if args.command == "hot-paths":
        from hot_paths import scan_all

        return scan_all(root, paths=args.paths)
    if args.command == "ui-library":
        from ui_library import write_index

        return write_index(root)
    if args.command == "env-config":
        from env_config import env_config_command

        return env_config_command(root)
    if args.command == "text-walls":
        from text_walls import walls_command

        return walls_command(root, args.paths, args.stdin)
    return None


def _deliver_service(root: Path, args: Namespace) -> int | None:
    if args.command == "decisions":
        from decision_lines import print_decisions

        return print_decisions(root, args.words)
    if args.command == "live-change":
        from live_change import live_change_command

        return live_change_command(args)
    if args.command == "real-service":
        from real_service import command

        return command(args)
    if args.command == "spec-run":
        from unrun_tests import spec_run_command

        return spec_run_command(args.words)
    if args.command == "local-stack":
        from local_stack_setup import local_stack_command

        return local_stack_command(root, args.action, args.base, args.supabase_status)
    if args.command == "reuse":
        from reuse_evidence import reuse_command

        return reuse_command(root, args.job)
    if args.command == "candidate":
        from candidate import candidate_command

        return candidate_command(root, args.base, args.members)
    if args.command == "parts":
        from ui_parts import parts_command

        return parts_command(root, " ".join(args.job))
    if args.command == "nightly-e2e":
        from nightly_e2e_workflow import run_nightly_command

        return run_nightly_command(root, args)
    return None


def _deliver_challenge(root: Path, args: Namespace) -> int:
    if args.send or args.take or args.receive:
        import challenge_away

        if args.send:
            return challenge_away.send(root, args.send)
        if args.take:
            return challenge_away.take(root, args.take)
        return challenge_away.receive(root, args.receive)
    from challenge_host import host_review

    step = (args.local, args.task or "", args.answer or "")
    return host_review(root, args.base, args.host, step)


def deliver(root: Path, args: Namespace, adopt: Callable[[bool], int]) -> int:
    if args.command == "adopt":
        from process_group import drop_git_location

        drop_git_location()
        return adopt(args.update)
    if args.command in ("e2e-cleanup", "e2e-tag"):
        from e2e_cleanup import run_cli

        return run_cli(root, tag_only=args.command == "e2e-tag", run_id=args.run_id)
    if (code := _deliver_audit(root, args)) is not None:
        return code
    if args.command == "pr-text":
        from pr_text import pr_text_command

        return pr_text_command(root, args.pr, args.body_file, args.base)
    if (code := _deliver_service(root, args)) is not None:
        return code
    if args.command == "gap-issue":
        from gap_issue import file_gap

        return file_gap(root, args.text)
    if args.command == "challenge":
        return _deliver_challenge(root, args)
    import ship_status
    from tool_setup import ensure_python_runtime

    ensure_python_runtime()
    if args.status:
        return ship_status.status(root)
    from ship_actions import run

    started = time.monotonic()
    code = run(root, args.plan, args.pr, args.stage, args.worktree, args.merge_method)
    if code == 0 and args.stage in ("ready", "merge"):
        ship_status.record_step(
            root, f"ship --stage {args.stage}", time.monotonic() - started
        )
    return code
