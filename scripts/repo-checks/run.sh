#!/usr/bin/env bash
# Run the named shared repo checks against the current directory.
#
# One entry point for both callers: the repo-checks composite action in CI, and
# each product's scripts/shared-check.sh shim locally, so a check name means the
# same script in both places.
#
#   run.sh <check>...             every named check runs even after one fails,
#                                 so a single CI run reports all of them
#   run.sh <tool> -- [args...]    one tool with its arguments; output passes
#                                 through untouched (ui hashes, release gates)

set -euo pipefail

usage() {
	echo "usage: run.sh <check>... | run.sh <tool> -- [args...]" >&2
	exit 2
}

[ "$#" -gt 0 ] || usage

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

resolve() {
	case "$1" in
		banned-vocabulary | built-in-licenses | component-variants | npm-deps | output-escaping | package-reachability | playwright-pin | skipped-tests | tsconfig-flags | release-notes | token-discipline)
			command=(python3 "$HERE/check-$1.py") ;;
		file-size | filename-policy | glibc | govulncheck | json-casing | npm-audit | openapi-drift | schema-drift | stale-tests | types-drift | untracked-todo)
			command=(bash "$HERE/check-$1.sh") ;;
		release-go)
			command=(bash "$HERE/assert-release-go.sh") ;;
		favicons)
			command=(node "$HERE/build-favicons.mts") ;;
		*)
			echo "::error::unknown repo check: $1" >&2
			exit 2 ;;
	esac
}

if [ "$#" -ge 2 ] && [ "$2" = "--" ]; then
	resolve "$1"
	shift 2
	exec "${command[@]}" "$@"
fi

failed=()
for check in "$@"; do
	[ "$check" != "--" ] || usage
	resolve "$check"
	# CI runs release-notes as the pending-release gate; a tag check names its
	# tag through the `--` form.
	[ "$check" != "release-notes" ] || command+=(--pending)
	echo "── $check"
	"${command[@]}" || failed+=("$check")
done

if [ "${#failed[@]}" -gt 0 ]; then
	echo "::error::repo checks failed: ${failed[*]}"
	exit 1
fi
