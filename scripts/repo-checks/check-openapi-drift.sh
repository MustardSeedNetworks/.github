#!/usr/bin/env bash
# check-openapi-drift.sh — docs/openapi.yaml matches what the product generates.
#
# The description is generated from the routes the daemon serves, by the repo's
# one cmd/<product>-openapi, so a new or changed route brings its documentation
# along or fails here. Refresh with `make openapi`.
#
# Run locally: scripts/shared-check.sh openapi-drift
set -euo pipefail

generators=(cmd/*-openapi)
if [ "${#generators[@]}" -ne 1 ] || [ ! -d "${generators[0]}" ]; then
	echo "::error::expected one cmd/<product>-openapi, found: ${generators[*]}"
	exit 1
fi

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT

go run "./${generators[0]}" -o "$tmp/openapi.yaml"

if ! diff -u docs/openapi.yaml "$tmp/openapi.yaml"; then
	echo "::error::docs/openapi.yaml is stale. Run 'make openapi' and commit the result."
	exit 1
fi
echo "✓ docs/openapi.yaml is up to date"
