#!/usr/bin/env bash
# Fail a release whose Linux programs need a newer glibc than the oldest system the
# products support has. A newer build image raises what they need without a word.
#
# From the repository root, through the repo-checks action or shared-check.sh:
#   glibc -- PATH...   every Linux program and library under each PATH
set -euo pipefail

oldest=2.39 # Ubuntu 24.04 and RHEL 10

[[ $# -gt 0 ]] || { echo "usage: glibc -- PATH..." >&2; exit 2; }

checked=0 failed=0
while IFS= read -r -d '' file; do
  [[ "$(head -c 4 "$file" | od -An -c | tr -d ' ')" == '177ELF' ]] || continue
  checked=$((checked + 1))
  needs=$(LC_ALL=C readelf --version-info --wide "$file")
  newest=$(grep -oE 'GLIBC_[0-9.]+' <<<"$needs" | sed 's/GLIBC_//' | sort -Vu | tail -1) || true
  echo "$file: glibc ${newest:-not used}"
  if [[ -n "$newest" && "$(printf '%s\n' "$oldest" "$newest" | sort -V | tail -1)" != "$oldest" ]]; then
    echo "::error::$file needs glibc $newest, and the oldest Linux we support has $oldest" >&2
    failed=1
  fi
done < <(find "$@" -type f -print0)

if [[ $checked -eq 0 ]]; then
  echo "::error::no Linux programs found under $*" >&2
  exit 1
fi
exit "$failed"
