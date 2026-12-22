#!/usr/bin/env bash
# check-npm-audit.sh — fail on a high or critical npm advisory.
#
# Audits every committed package-lock.json, not just ui/: the products' root
# lockfile (commit tooling) was never audited. It reads the lockfile alone, so
# no `npm ci` is needed first.
#
# `npm audit` asks registry.npmjs.org, so its exit code mixes "there is a
# finding" with "the endpoint is down", and an outage on 2026-09-04 stopped the
# fleet's merge queues (seed#2387). --json separates them: a transport failure
# returns a top-level "error" key, a completed audit returns
# "metadata.vulnerabilities". Only the first is retried. Deciding on npm's
# prose instead misread a finding in a package named "network" (seed#2416).
#
# A sustained outage still fails: a gate that could not run has not passed.
#
# Run locally: scripts/shared-check.sh npm-audit
set -euo pipefail

readonly ATTEMPTS=3
readonly DELAY=${NPM_AUDIT_RETRY_DELAY:-15}

cd "$(git rev-parse --show-toplevel)"

audit() {
	local dir=$1 attempt out reason
	for ((attempt = 1; attempt <= ATTEMPTS; attempt++)); do
		# npm exits non-zero for a finding and for an outage; the JSON says which.
		out=$(cd "$dir" && npm audit --package-lock-only --json) || true

		if jq -e '.metadata.vulnerabilities' >/dev/null 2>&1 <<<"$out"; then
			jq -r --arg dir "$dir" '.metadata.vulnerabilities |
				"\($dir): \(.total) vulnerabilities (\(.high) high, \(.critical) critical)"' <<<"$out"
			jq -r '.vulnerabilities // {} | to_entries[]
				| select(.value.severity == "high" or .value.severity == "critical")
				| "  \(.value.severity): \(.key) \(.value.range // "")"' <<<"$out"
			jq -e '.metadata.vulnerabilities | .high + .critical == 0' >/dev/null <<<"$out"
			return
		fi

		if ! jq -e 'has("error")' >/dev/null 2>&1 <<<"$out"; then
			echo "::error::$dir: npm audit returned neither a result nor an error"
			echo "$out"
			return 1
		fi

		reason=$(jq -r '[.error.summary?, .message?] | map(select(. != null and . != "")) | first // "no reason given"' <<<"$out")
		echo "$dir: npm audit did not complete (attempt $attempt/$ATTEMPTS): $reason"
		[ "$attempt" -eq "$ATTEMPTS" ] || sleep "$((DELAY * attempt))"
	done
	echo "::error::$dir: npm audit did not run, so this is not a finding, but the gate cannot pass"
	return 1
}

status=0
while IFS= read -r lock; do
	audit "$(dirname "$lock")" || status=1
done < <(git ls-files -- 'package-lock.json' '**/package-lock.json')
exit "$status"
