#!/bin/bash
# Publishes the draft $TAG if its files are the ones in $TESTED, a line for each: its name and digest.
set -euo pipefail
if [[ -z ${TESTED//[[:space:]]/} ]]; then
  echo "::error::the release gate returned no list of tested files"
  exit 1
fi
now=$(gh release view "$TAG" --repo "$GITHUB_REPOSITORY" --json assets --jq '[.assets[] | "\(.name) \(.digest)"] | sort | .[]')
if ! diff <(printf '%s\n' "$TESTED") <(printf '%s\n' "$now"); then
  echo "::error::the files of $TAG are not the ones that were tested (< tested, > now)"
  exit 1
fi
gh release edit "$TAG" --repo "$GITHUB_REPOSITORY" --draft=false
