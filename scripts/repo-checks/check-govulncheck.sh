#!/usr/bin/env bash
# check-govulncheck.sh — the fleet's hard gate on reachable Go vulnerabilities.
#
# The one definition of the gate: CI's ci-security workflow and each product's
# `make security` both run this script, so the pinned version and the failure
# rule cannot differ between repos or between CI and a laptop. Any finding in
# code the module can reach fails, and so does a scan that could not run.
#
# Run locally: scripts/shared-check.sh govulncheck
set -euo pipefail

cd "$(git rev-parse --show-toplevel)"

bin=$(mktemp -d)
trap 'rm -rf "$bin"' EXIT

# Built with the module's own toolchain: a govulncheck built by an older Go
# cannot type-check a module that requires a newer one, and `go install
# pkg@version` does not read this go.mod to choose.
GOTOOLCHAIN=$(go env GOVERSION)
export GOTOOLCHAIN
GOBIN="$bin" go install golang.org/x/vuln/cmd/govulncheck@v1.7.0

"$bin/govulncheck" ./...
