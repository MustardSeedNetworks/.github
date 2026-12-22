#!/usr/bin/env bash
# check-json-casing.sh — JSON struct tags on the wire are camelCase.
#
# Every `json:"..."` tag the API emits or accepts is camelCase, with no per-key
# allow-list. snake_case lives off the wire: config files, SQL columns, and the
# adapters that parse another tool's output.
#
# Such an adapter has to match the foreign casing, and maps it to a camelCase
# type before anything is emitted. The file says so with a marker comment:
#
#     // json-wire:external-adapter — <which tool, and where it maps>
#
# The marker describes the file ("this parses a foreign format"). It is not a
# way to keep a snake_case key of our own; rename that instead.
#
# The packages that hold wire types differ per repo, so each lists its own in
# scripts/json-casing-dirs.txt, one directory per line. A listed directory that
# no longer exists fails: a scan of nothing would pass for ever.
#
# Run locally: scripts/shared-check.sh json-casing
set -euo pipefail

readonly DIRS_FILE=scripts/json-casing-dirs.txt
readonly MARKER='json-wire:external-adapter'
readonly SNAKE_TAG='json:"[A-Za-z][A-Za-z0-9]*_[A-Za-z0-9_]+[^"]*"'

if [ ! -f "$DIRS_FILE" ]; then
	echo "::error::$DIRS_FILE is missing; list the directories that hold wire types"
	exit 1
fi

pathspecs=()
while read -r dir _; do
	case "$dir" in '' | '#'*) continue ;; esac
	if [ ! -d "$dir" ]; then
		echo "::error::$DIRS_FILE lists $dir, which does not exist"
		exit 1
	fi
	pathspecs+=(":(glob)$dir/**/*.go")
done <"$DIRS_FILE"
if [ "${#pathspecs[@]}" -eq 0 ]; then
	echo "::error::$DIRS_FILE lists no directory"
	exit 1
fi
pathspecs+=(':(exclude,glob)**/*_test.go')

# git grep exits 1 for no match; anything higher is a failed scan.
status=0
files=$(git grep --untracked -lE "$SNAKE_TAG" -- "${pathspecs[@]}") || status=$?
[ "$status" -le 1 ] || exit "$status"

failed=0
while IFS= read -r file; do
	[ -n "$file" ] || continue
	grep -qF "$MARKER" "$file" && continue
	grep -HnoE "$SNAKE_TAG" "$file"
	failed=1
done <<<"$files"

if [ "$failed" -ne 0 ]; then
	echo "::error::snake_case JSON wire tags"
	echo "Use camelCase. If the file only parses another tool's output and maps it"
	echo "before emitting, mark it: // $MARKER — <tool, where it maps>"
	exit 1
fi
echo "✓ every JSON wire tag is camelCase"
