#!/bin/bash
# Two .deb packages of NIAC from the same commit, one release apart. The updater
# takes unsigned packages; that change is made here only.
set -euo pipefail
sudo apt-get update -qq && sudo apt-get install -y -qq libpcap-dev libcap2-bin
python3 - roots-new/pkg/release/verify.go <<'P'
import sys
source = open(sys.argv[1], encoding="utf-8").read()
head = "func (v *Verifier) verifyDigest(tag, dir, asset string, digest []byte) error {\n"
assert source.count(head) == 1
open(sys.argv[1], "w", encoding="utf-8").write(source.replace(head, head + "\tif len(digest) > 0 {\n\t\treturn nil\n\t}\n"))
P
npm ci --prefix new/ui && npm run build --prefix new/ui
go install github.com/goreleaser/nfpm/v2/cmd/nfpm@v2.46.3
cd new
go mod edit -replace "github.com/MustardSeedNetworks/roots=$(realpath ../roots-new)"
VERSION=github.com/MustardSeedNetworks/niac-go/internal/version.Version
for release in 0.162.0 0.163.0; do
  go build -trimpath -ldflags "-X $VERSION=$release -X ${VERSION%Version}UIBuildHash=proof" -o "../bin/niac-$release" ./cmd/niac
  python3 - "$release" <<'P'
import sys
import textwrap
release = sys.argv[1]
text = open(".goreleaser.yml").read()
start = text.index("nfpms:")
block = textwrap.dedent(text[text.index("    contents:\n", start):text.index("    # Default install location", start)])
binary = f"contents:\n  - src: ../bin/niac-{release}\n    dst: /usr/bin/niac\n    file_info:\n      mode: 0755\n"
head = f"name: niac\narch: amd64\nversion: {release}\nmaintainer: x <x@example.com>\ndescription: test\nlicense: BUSL-1.1\ndepends: [systemd, libcap2-bin]\n"
open("nfpm.yaml", "w").write(head + block.replace("contents:\n", binary, 1))
P
  folder=/rel/v$release
  sudo install -d -o "$USER" "$folder"
  "$(go env GOPATH)/bin/nfpm" package -f nfpm.yaml -p deb -t "$folder/niac_${release}_amd64.deb"
  touch "$folder/niac_${release}_amd64.deb.cosign.bundle" "$folder/checksums.txt" "$folder/checksums.txt.cosign.bundle" "$folder/niac-provenance.intoto.jsonl"
done
sudo chown -R root:root /rel && sudo chmod -R a+rX /rel
