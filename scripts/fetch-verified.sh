#!/usr/bin/env bash
# Downloads a file and checks its SHA-256: fetch-verified.sh URL SHA256 FILE
#
# GitHub sometimes answers 403 or 503 to one runner for a while, and curl's own
# --retry gives up on a 403. So a failed download is tried again, four times in
# all and for two minutes at most. A wrong checksum fails at once.
#
# gitleaks.yml carries a copy, because a reusable workflow brings no scripts.
set -euo pipefail

url=$1 sha256=$2 file=$3
for pause in 5 15 35 0; do
  curl -sSfL --max-time 15 -o "$file" "$url" && break
  if [ "$pause" = 0 ]; then
    echo "::error::could not download $url in four tries"
    exit 1
  fi
  echo "The download failed. Trying again in $pause s."
  sleep "$pause"
done
echo "$sha256  $file" | sha256sum -c -
