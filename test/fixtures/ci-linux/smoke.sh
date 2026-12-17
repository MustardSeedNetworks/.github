#!/bin/sh
# Runs inside the ci-linux image: every tool the callers use answers, and the
# C headers they compile against are present and link.
set -eu
for tool in bear clang-18 clang-format-18 clang-tidy-18 cppcheck gcc-14 llvm-strip-18 make rg git curl xz zstd; do
  command -v "$tool" >/dev/null || { echo "missing: $tool"; exit 1; }
done
clang-18 --version | head -1
gcc-14 --version | head -1
tmp=$(mktemp -d)
cat >"$tmp/h.c" <<'C'
#include <pcap/pcap.h>
#include <bpf/libbpf.h>
#include <xdp/libxdp.h>
#include <libelf.h>
#include <zlib.h>
int main(void) { return pcap_lib_version() == 0; }
C
gcc-14 "$tmp/h.c" -o "$tmp/h" -lpcap -lbpf -lxdp -lelf -lz
"$tmp/h"
cat >"$tmp/race.c" <<'C'
int main(void) { return 0; }
C
clang-18 -fsanitize=thread "$tmp/race.c" -o "$tmp/race" && "$tmp/race"
echo "ci-linux smoke: ok"
