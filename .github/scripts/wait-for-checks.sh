#!/usr/bin/env bash
# Waits for the checks of Hard Eng (ci.yml) on the pushed commit, and fails when they do not pass.
# Hard Eng takes a run on GitHub only from ci.yml, so a deploy reads the result of that run.
set -euo pipefail

: "${GITHUB_REPOSITORY:?}" "${GITHUB_SHA:?}" "${GITHUB_REF:?}"
if [ "$GITHUB_REF" != refs/heads/main ]; then
  echo "::error::Deploy from main. The checks of a push run only there."
  exit 1
fi
seconds="${CHECKS_SECONDS_BETWEEN:-20}"
# 90 minutes: ci.yml may use 45, and its jobs may wait for a free machine before that.
tries="${CHECKS_TRIES:-270}"
runs="repos/${GITHUB_REPOSITORY}/actions/workflows/ci.yml/runs?head_sha=${GITHUB_SHA}&event=push&branch=main&per_page=1"

state="no run yet"
for ((try = 1; try <= tries; try++)); do
  state="$(gh api "$runs" --jq '.workflow_runs[0] | if . == null then "no run yet" else "\(.status) \(.conclusion)" end' || echo "no answer")"
  case "$state" in
    "completed success")
      echo "The checks of $GITHUB_SHA passed."
      exit 0
      ;;
    completed*)
      echo "::error::The checks of $GITHUB_SHA did not pass: $state"
      exit 1
      ;;
  esac
  sleep "$seconds"
done
echo "::error::The checks of $GITHUB_SHA have no result: $state"
exit 1
