#!/bin/bash
# Two test builds of NIAC for Windows: old/ (v0.161.0) and new/ (the fix). The
# old one's updater takes the unsigned packages; that change is made here only.
set -euo pipefail
ROOTS=github.com/MustardSeedNetworks/roots
TMP=$(cygpath -u "$RUNNER_TEMP")
export CGO_ENABLED=0
npm ci --prefix new/ui && npm run build --prefix new/ui
npm ci --prefix old/ui && npm run build --prefix old/ui
cd old
go mod download "$ROOTS"
cp -R "$(cygpath -u "$(go list -m -f '{{.Dir}}' "$ROOTS")")" "$TMP/roots"
chmod -R u+w "$TMP/roots"
cp -R ../roots-new "$TMP/roots-new"
for copy in roots roots-new; do
python - "$(cygpath -w "$TMP/$copy/pkg/release/verify.go")" <<'P'
import sys
source = open(sys.argv[1], encoding="utf-8").read()
head = "func (v *Verifier) verifyDigest(tag, dir, asset string, digest []byte) error {\n"
assert source.count(head) == 1
open(sys.argv[1], "w", encoding="utf-8", newline="\n").write(source.replace(head, head + "\tif len(digest) > 0 {\n\t\treturn nil\n\t}\n"))
P
done
go mod edit -replace "$ROOTS=$(cygpath -m "$TMP/roots")"
mkdir -p cmd/history
cat >cmd/history/main.go <<'G'
// history adds a run to a run history, or lists the names in one.
package main

import (
	"fmt"
	"os"
	"time"

	"github.com/MustardSeedNetworks/niac-go/internal/storage"
)

func main() {
	s, err := storage.Open(os.Args[1], storage.DefaultRunRetention)
	if err == nil && len(os.Args) > 2 {
		err = s.AddRun(storage.RunRecord{StartedAt: time.Now(), ConfigName: os.Args[2]})
	}
	if err != nil {
		fmt.Println(err)
		os.Exit(1)
	}
	runs, err := s.ListRuns(100)
	if err != nil {
		fmt.Println(err)
		os.Exit(1)
	}
	for _, run := range runs {
		fmt.Println(run.ConfigName)
	}
	_ = s.Close()
}
G
VERSION=github.com/MustardSeedNetworks/niac-go/internal/version.Version
# The updater does not count a build without its UI's hash as up; a release has one.
go build -o "$TMP/history.exe" ./cmd/history
go build -trimpath -ldflags "-X $VERSION=0.161.0 -X ${VERSION%Version}UIBuildHash=proof" -o "$TMP/old/niac.exe" ./cmd/niac
cd ../new
# The new release verifies packages too, when it finishes what the old one began.
go mod edit -replace "$ROOTS=$(cygpath -m "$TMP/roots-new")"
if [[ "${PART:-}" != stays* ]]; then # that one is about main as it is
# A release that runs but is not seen to: with this file there, the service says another version.
cat >cmd/niac/zz_proof.go <<'G'
package main

import (
	"os"
	"slices"

	"github.com/MustardSeedNetworks/niac-go/internal/version"
)

func init() {
	if _, err := os.Stat(`C:\niac-mute-` + version.Version); err == nil && slices.Contains(os.Args, "service") {
		version.Version = "0.0.1"
	}
}
G
fi
if [ "${PART:-}" = gives_up ]; then
  # Ten minutes would be a long test. No setting changes it, so this build does.
  sed -i 's/^const undoPatience = 10 \* time.Minute$/const undoPatience = time.Minute/' cmd/niac/cmd_service_windows.go
  grep -q '^const undoPatience = time.Minute$' cmd/niac/cmd_service_windows.go
fi
go build -trimpath -ldflags "-X $VERSION=0.162.0 -X ${VERSION%Version}UIBuildHash=proof" -o "$TMP/new/niac.exe" ./cmd/niac

go build -trimpath -ldflags "-X $VERSION=0.163.0 -X ${VERSION%Version}UIBuildHash=proof" -o "$TMP/next/niac.exe" ./cmd/niac
go build -trimpath -ldflags "-X $VERSION=0.164.0 -X ${VERSION%Version}UIBuildHash=proof" -o "$TMP/last/niac.exe" ./cmd/niac
for one in old:0.161.0 new:0.162.0 next:0.163.0 last:0.164.0; do
  mkdir -p "$TMP/built/${one#*:}" && cp "$TMP/${one%%:*}/niac.exe" "$TMP/built/${one#*:}/niac.exe"
done

if [ "${PART:-}" = threads ]; then
  mkdir -p cmd/threads
  cat >cmd/threads/main.go <<'G'
// threads asks Windows Installer for the packages of one product in three ways.
package main

import (
	"fmt"
	"runtime"
	"sync"
	"unsafe"

	"golang.org/x/sys/windows"
)

var related = windows.NewLazySystemDLL("msi.dll").NewProc("MsiEnumRelatedProductsW")

func ask(index uintptr) windows.Errno {
	upgrade, _ := windows.UTF16PtrFromString("{EFE13CD1-D0A3-4C3F-8472-45E4B792E7BE}")
	var code [39]uint16
	status, _, _ := related.Call(uintptr(unsafe.Pointer(upgrade)), 0, index, uintptr(unsafe.Pointer(&code[0])))
	return windows.Errno(status)
}

// list is what roots does; between runs between the two calls.
func list(between func()) windows.Errno {
	for index := uintptr(0); ; index++ {
		if got := ask(index); got != 0 {
			return got
		}
		between()
	}
}

func onThread(f func()) {
	done := make(chan struct{})
	go func() {
		defer close(done)
		runtime.LockOSThread() // never unlocked: the thread ends with it
		f()
	}()
	<-done
}

func main() {
	var first, second, again windows.Errno
	onThread(func() { first = ask(0) })
	onThread(func() { second = ask(1) })
	onThread(func() { ask(0); again = ask(1) })
	fmt.Printf("index 0 on one thread: %d (%v); index 1 on another: %d (%v); both on one: %d (%v)\n",
		uint32(first), first, uint32(second), second, uint32(again), again)
	for _, locked := range []bool{false, true} {
		var mu sync.Mutex
		results := map[windows.Errno]int{}
		var all sync.WaitGroup
		for range 8 {
			all.Go(func() {
				for range 500 {
					if locked {
						runtime.LockOSThread()
					}
					got := list(runtime.Gosched)
					if locked {
						runtime.UnlockOSThread()
					}
					mu.Lock()
					results[got]++
					mu.Unlock()
				}
			})
		}
		all.Wait()
		fmt.Println("locked to a thread:", locked)
		for status, n := range results {
			fmt.Printf("  %d times %d (%v)\n", n, uint32(status), status)
		}
	}
}
G
  go build -o "$TMP/threads.exe" ./cmd/threads
fi
