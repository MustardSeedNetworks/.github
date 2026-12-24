#!/bin/bash
# build.sh <product>: build the packages that prove.sh offers, from
# the product checkout in the current directory.
#
# An updater installs only what the product's release workflow signed, and these
# packages are not. So this build uses a copy of roots whose signature check
# accepts them. The change exists in this throwaway checkout alone: nothing here
# is uploaded, and no product or roots source has a way to switch the check off.
set -euo pipefail
NAME=$1
ROOTS=github.com/MustardSeedNetworks/roots
PKGS=/tmp/pkgs

go mod download "$ROOTS"
cp -R "$(go list -m -f '{{.Dir}}' "$ROOTS")" /tmp/roots
chmod -R u+w /tmp/roots
python3 -I - <<'P'
path = "/tmp/roots/pkg/release/verify.go"
source = open(path).read()
head = "func (v *Verifier) verifyDigest(tag, dir, asset string, digest []byte) error {\n"
assert source.count(head) == 1, "roots changed: verifyDigest is not where this expects it"
open(path, "w").write(source.replace(head, head + "\tif len(digest) > 0 {\n\t\treturn nil\n\t}\n"))
P
go mod edit -replace "$ROOTS=/tmp/roots"

provenance=$(sed -n 's/^.*ProvenanceAsset: *p\.Name + "\(.*\)",$/\1/p' /tmp/roots/pkg/update/product.go)
[ -n "$provenance" ] || { echo "::error::roots changed: the provenance's name is not where this expects it"; exit 1; }

npm ci --prefix ui
npm run build --prefix ui
[ -f internal/api/ui/index.html ] || { echo "::error::the web UI was not built into internal/api/ui"; exit 1; }
# As a release's build does: an updater refuses a release that does not name its web UI.
ui_hash=$(find internal/api/ui -type f -exec md5 -q {} + | sort | md5 -q)
version_pkg=$(go list -m)/internal/version

package() { # package <version> <binary>
  SEED_SKIP_WIFI_HELPER=1 ./deploy/macos/build-pkg.sh "$2" "$1" >"/tmp/package-$1.log" 2>&1 ||
    { tail -20 "/tmp/package-$1.log"; exit 1; }
  local asset="$NAME-$1-darwin-arm64.pkg" dir="$PKGS/v$1"
  mkdir -p "$dir"
  cp "dist/$asset" "$dir/"
  # Fetched with every release; the patched check does not read them. The
  # provenance has the name this version of roots looks for.
  touch "$dir/$asset.cosign.bundle" "$dir/checksums.txt" "$dir/checksums.txt.cosign.bundle" \
    "$dir/$NAME$provenance"
}

# As each product's own macOS release is built: Seed and NIAC bind system libraries.
cgo=1
[ "$NAME" = stem ] && cgo=0

build() { # build <version>
  local binary="/tmp/$NAME-$1" reported
  CGO_ENABLED=$cgo go build -trimpath \
    -ldflags "-X $version_pkg.Version=$1 -X $version_pkg.UIBuildHash=$ui_hash" -o "$binary" "./cmd/$NAME"
  reported=$("$binary" version)
  [[ $reported == *"$1"* ]] || { echo "::error::the build reports $reported, want $1"; exit 1; }
  # The linker says nothing when a product has no such variable.
  grep -qF "$ui_hash" "$binary" ||
    { echo "::error::$NAME $1 has no uiBuildHash, so every update to it would be refused: build.sh of the macOS update check has to set it"; exit 1; }
}

for version in 0.98.0 0.99.0 0.99.2; do
  build "$version"
  package "$version" "/tmp/$NAME-$version"
done

# A release whose settle job file is so large that writing it takes a while. The
# packages are built with the product's own scripts, so postinstall.sh can stop
# them in the middle of it.
boot_plist=deploy/launchd/com.$NAME.update-boot.plist
cp "$boot_plist" /tmp/boot.plist
python3 -I - "$boot_plist" <<'P'
import sys
with open(sys.argv[1], "a") as file:
    file.write("<!--" + ("x" * 99 + "\n") * 2_000_000 + "-->\n")
P
build 0.99.3
package 0.99.3 "/tmp/$NAME-0.99.3"
mv "$boot_plist" /tmp/large-boot.plist
cp /tmp/boot.plist "$boot_plist"

# A release that never comes up.
mkdir -p /tmp/broken
cat >/tmp/broken/main.go <<'G'
package main

import (
	"fmt"
	"os"
)

func main() {
	if len(os.Args) > 1 && os.Args[1] == "version" {
		fmt.Println("0.99.1")
		return
	}
	os.Exit(1)
}
G
CGO_ENABLED=0 go build -o "/tmp/$NAME-0.99.1" /tmp/broken/main.go
package 0.99.1 "/tmp/$NAME-0.99.1"
