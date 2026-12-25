# Reuse a passed job on GitHub Actions

Add a `reuse` step only to a heavy job whose result depends only on the files in the commit. If a Hard Eng gate or local-stack job fits the work, put it there with no `reuse` step.
Never add `reuse` to deploys, staging journeys, live checks, Hard Eng’s own gate jobs, matrix jobs or called workflows.

The job needs uv and the GitHub CLI. `ubuntu-latest` has the GitHub CLI and not uv: install uv before the reuse step, as the project's Hard Eng job does.
Pass `--job` the job key. Omit the job `name`, or set it to the job key. Steps before the reuse step have no `if`.
Give the reuse step an `id`. Each later step has only `if: steps.<id>.outputs.reused != 'true'`, with that `id`.
Read no secret except `secrets.GITHUB_TOKEN`, in the job or workflow `env`.
Remove commented reuse commands and move other steps that name `hard-eng.py` to a job without reuse.
Write each `hard-eng.py` command as plain text. `check` cannot see a command built from variables, expressions, scripts or YAML escapes.

```yaml
name: Tests
on: [push, pull_request]
permissions: {}
concurrency:
  group: tests-${{ github.ref }}
  cancel-in-progress: true
jobs:
  tests:
    name: tests
    runs-on: ubuntu-latest
    permissions:
      actions: read # Read earlier job records.
      checks: read # Verify check runs on the commit.
      contents: read # Check out the tree.
      pull-requests: read # Find the merged pull request.
    steps:
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1
        with:
          fetch-depth: 0
          persist-credentials: false
      # Install uv here, as this project's Hard Eng job does.
      - id: prior
        env:
          GH_TOKEN: ${{ github.token }}
        run: uv run --no-project --with pyyaml python .hooks/hard-eng.py reuse --job tests
      - if: steps.prior.outputs.reused != 'true'
        run: ./scripts/test.sh
```

`check` needs the reuse step, its `id`, the job key and the `if` lines. `fetch-depth`, `GH_TOKEN` and `permissions` serve the command.
GitHub records a skipped step when the earlier run covers this tree. Hard Eng follows that record back to the run that did the work.
Skip work only through the step's `if`, never inside a script, and add no second condition.
