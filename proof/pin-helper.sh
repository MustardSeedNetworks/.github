#!/bin/sh
# Has the self-test build the installer's program from this version or commit of roots.
set -eu
cd "$(dirname "$0")/.."
dir=.github/actions/windows-msi-smoke/helper
mkdir -p "$dir"
cd "$dir"
printf 'module github.com/MustardSeedNetworks/.github/actions/windows-msi-smoke/helper\n\ngo 1.27.5\n' > go.mod
go get -tool "github.com/MustardSeedNetworks/roots/cmd/msihelper@$1"
go mod tidy
GOOS=windows GOARCH=amd64 CGO_ENABLED=0 go build -o /dev/null github.com/MustardSeedNetworks/roots/cmd/msihelper
