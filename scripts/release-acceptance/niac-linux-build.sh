#!/bin/bash
# Two packages of NIAC (KIND: deb or rpm) from the same commit, one release apart. The updater
# takes unsigned packages; that change is made here only.
set -euo pipefail
sudo apt-get update -qq && sudo apt-get install -y -qq libpcap-dev libcap2-bin flex bison
python3 - roots-new/pkg/release/verify.go <<'P'
import sys
source = open(sys.argv[1], encoding="utf-8").read()
head = "func (v *Verifier) verifyDigest(tag, dir, asset string, digest []byte) error {\n"
assert source.count(head) == 1
open(sys.argv[1], "w", encoding="utf-8").write(source.replace(head, head + "\tif len(digest) > 0 {\n\t\treturn nil\n\t}\n"))
P
npm ci --prefix new/ui && npm run build --prefix new/ui
go install github.com/goreleaser/nfpm/v2/cmd/nfpm@v2.46.3
# Linked as the release links it: Fedora has no library under the name Ubuntu's has.
(
  cd "$(mktemp -d)"
  curl -fsSLO https://www.tcpdump.org/release/libpcap-1.10.7.tar.gz
  echo "0b394ac90dbc0a9838ff97468e05c9c9a3e873dec2514cd58db65d859d296e31  libpcap-1.10.7.tar.gz" | sha256sum -c -
  tar xzf libpcap-1.10.7.tar.gz && cd libpcap-1.10.7
  ./configure --prefix=/opt/libpcap-static --disable-shared --disable-rdma --disable-dbus --without-libnl \
    --disable-bluetooth --disable-usb --disable-netmap >/dev/null
  make -j"$(nproc)" >/dev/null && sudo make install >/dev/null
)
export CGO_CFLAGS=-I/opt/libpcap-static/include CGO_LDFLAGS=/opt/libpcap-static/lib/libpcap.a
cd new
go mod edit -replace "github.com/MustardSeedNetworks/roots=$(realpath ../roots-new)"
VERSION=github.com/MustardSeedNetworks/niac-go/internal/version.Version
for release in 0.162.0 0.163.0; do
  go build -trimpath -ldflags "-X $VERSION=$release -X ${VERSION%Version}UIBuildHash=proof" -o "../bin/niac-$release" ./cmd/niac
  python3 - "$release" "$KIND" <<'P'
import sys
import textwrap
release, kind = sys.argv[1:]
text = open(".goreleaser.yml").read()
start = text.index("nfpms:")
block = textwrap.dedent(text[text.index("    contents:\n", start):text.index("    # Default install location", start)])
binary = f"contents:\n  - src: ../bin/niac-{release}\n    dst: /usr/bin/niac\n    file_info:\n      mode: 0755\n"
head = f"name: niac\narch: amd64\nversion: {release}\nmaintainer: x <x@example.com>\ndescription: test\nlicense: BUSL-1.1\ndepends: [systemd, {'libcap' if kind == 'rpm' else 'libcap2-bin'}]\n"
open("nfpm.yaml", "w").write(head + block.replace("contents:\n", binary, 1))
P
  folder=/rel/v$release
  sudo install -d -o "$USER" "$folder"
  package=niac_${release}_amd64.deb
  [ "$KIND" = deb ] || package=niac-$release-1.x86_64.rpm
  "$(go env GOPATH)/bin/nfpm" package -f nfpm.yaml -p "$KIND" -t "$folder/$package"
  touch "$folder/$package.cosign.bundle" "$folder/checksums.txt" "$folder/checksums.txt.cosign.bundle" "$folder/niac-provenance.intoto.jsonl"
done
ldd ../bin/niac-0.162.0
sudo chown -R root:root /rel && sudo chmod -R a+rX /rel
