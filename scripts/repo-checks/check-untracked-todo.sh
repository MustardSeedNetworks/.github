#!/usr/bin/env bash
# check-untracked-todo.sh — a TODO in source must name its tracking issue.
#
# Fails on a comment that opens with TODO, FIXME, HACK or XXX and is not
# written as `TODO(#123)`. It replaces the products' weekly todo-tracker
# workflow, which filed a summary issue after the marker had already merged.
#
# The marker must be the comment's first token. Matching the letters anywhere
# on a line reported `context.TODO()`, `XXXX-XXXX` licence-key placeholders and
# the `XXX-XX-XXXX` SSN format, and nothing else, for four weeks (stem#926).
#
# POSIX ERE only, so GNU and macOS agree: "not a word character, or end of
# line" stands in for `\b`. `*` is anchored to the line start so that a
# multiplication is not read as a block-comment continuation. `#` is not an
# opener in any language scanned here, but is a private-field sigil in TS.
#
# Run locally: scripts/shared-check.sh untracked-todo
set -euo pipefail

readonly MARKER='(TODO|FIXME|HACK|XXX)'
readonly OPENER='(//|/\*|^[[:space:]]*\*)[[:space:]]*'

# --untracked sees a new file before it is staged and still skips ignored
# trees such as ui/storybook-static, whose vendored source has TODOs of its own.
status=0
found=$(git grep --untracked -nIE \
	-e "${OPENER}${MARKER}([^A-Za-z0-9_]|\$)" \
	--and --not -e "${OPENER}${MARKER}\\(#[0-9]+\\)" \
	-- '*.go' '*.ts' '*.tsx' '*.mts' '*.js' '*.jsx' '*.mjs' '*.c' '*.h' \
	':(exclude)vendor/**' ':(exclude)**/node_modules/**') || status=$?

# git grep exits 1 for no match; anything higher is a failed scan.
case "$status" in
	0) ;;
	1) echo "✓ every TODO names its tracking issue"; exit 0 ;;
	*) echo "::error::untracked-todo: git grep failed (exit $status)"; exit "$status" ;;
esac

echo "::error::TODO without a tracking issue"
echo "$found"
echo
echo "Fix it now, or file an issue and write the marker as TODO(#123)."
exit 1
