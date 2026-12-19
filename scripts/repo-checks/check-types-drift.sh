#!/usr/bin/env bash
# Fail if ui/src/types/generated/*.ts drifts from what the repo's
# `npm --prefix ui run gen-types` produces against the committed schemas.
#
# Catches a stale TS bundle (Go DTO changed, schema regenerated, TS
# forgotten) at PR time. Pairs with each repo's Go-side schema-drift gate.

set -euo pipefail

cd "$(git rev-parse --show-toplevel)"

# Snapshot the committed generated tree, regenerate, then diff.
SNAPSHOT="$(mktemp -d)"
trap 'rm -rf "$SNAPSHOT"' EXIT

if [[ -d ui/src/types/generated ]]; then
  cp -R ui/src/types/generated "$SNAPSHOT/before"
else
  mkdir -p "$SNAPSHOT/before"
fi

npm --prefix ui run gen-types >/dev/null

if ! diff -ru "$SNAPSHOT/before" ui/src/types/generated >/dev/null; then
  echo "::error::ui/src/types/generated/*.ts is stale. Run 'npm --prefix ui run gen-types' and commit." >&2
  echo "" >&2
  echo "Diff:" >&2
  diff -ru "$SNAPSHOT/before" ui/src/types/generated || true
  exit 1
fi

echo "Generated TypeScript types are up to date."
