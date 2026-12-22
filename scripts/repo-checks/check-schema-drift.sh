#!/usr/bin/env bash
# check-schema-drift.sh — the committed JSON schemas match the Go types.
#
# The repo's one cmd/<product>-schema generates either a directory of API
# schemas (docs/schemas/api, seed and stem) or a single config schema
# (docs/schemas/<product>.schema.json, niac). Whichever is committed is what
# gets compared. Refresh with `make schema`.
#
# Run locally: scripts/shared-check.sh schema-drift
set -euo pipefail

generators=(cmd/*-schema)
if [ "${#generators[@]}" -ne 1 ] || [ ! -d "${generators[0]}" ]; then
	echo "::error::expected one cmd/<product>-schema, found: ${generators[*]}"
	exit 1
fi
product=$(basename "${generators[0]}" -schema)

committed=docs/schemas/api
[ -d "$committed" ] || committed="docs/schemas/$product.schema.json"

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT

go run "./${generators[0]}" -o "$tmp/generated"

if ! diff -ruN "$committed" "$tmp/generated"; then
	echo "::error::$committed is stale. Run 'make schema' and commit the result."
	exit 1
fi
echo "✓ $committed is up to date"
