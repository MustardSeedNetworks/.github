#!/usr/bin/env bash
# Installs the phone-width gate's driver and its browser, in up to 3 tries of
# at most 3 minutes each.
#
# No `--with-deps`: the runner image already has every library Chromium needs,
# so that flag only added 22 MB of CJK, Thai and X11 fonts from the Ubuntu
# mirror. At 20 KB/s that ran into the 20-minute job limit twice on 2026-12-22
# (niac-go runs 51063570976 and 51064748599). If an image ever drops a library,
# the browser fails to start and names it.
set -euo pipefail
cd "$(dirname "$0")"

for try in 1 2 3; do
  if timeout -k 10 "${TRY_TIMEOUT:-180}" sh -ec 'npm ci; npx playwright install --only-shell chromium'; then
    exit 0
  fi
  echo "::warning::installing the phone-width driver failed (try $try of 3)"
  [ "$try" -eq 3 ] || sleep "$((try * ${RETRY_DELAY:-10}))"
done
echo "::error::could not install the phone-width driver in 3 tries"
exit 1
