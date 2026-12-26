#!/bin/sh
# Written by `hard-eng install`. Starts the program that hard-eng.lock names, and fetches it the first time.
set -eu
case $0 in */*) here=${0%/*} ;; *) here=. ;; esac

case "$(uname -s) $(uname -m)" in
    "Linux x86_64") platform=linux-x64 ;;
    "Darwin arm64") platform=darwin-arm64 ;;
    *) platform=none ;;
esac
sha256=none
if [ -f "$here/hard-eng.lock" ]; then
    while IFS=' ' read -r name _ program _ || [ -n "$name" ]; do
        if [ "$name" = "$platform" ]; then sha256=$program; fi
    done <"$here/hard-eng.lock"
fi
case $sha256 in *[!0-9a-f]* | "") sha256=none ;; esac
if [ "$sha256" = none ]; then
    # fetch.sh refuses such a lock file with the reason. The place is one that no program can lie at.
    sh "$here/fetch.sh" "$here/hard-eng.lock" /dev/null/hard-eng
    exit 1
fi

data=${XDG_DATA_HOME:-${HOME:?names no folder for the program}/.local/share}
program=$data/hard-eng/programs/$sha256/hard-eng
# A machine that lost its power can hold an empty file, which `sh` would start as an empty script.
{ [ -s "$program" ] && [ -x "$program" ]; } || sh "$here/fetch.sh" "$here/hard-eng.lock" "$program"
exec "$program" "$@"
