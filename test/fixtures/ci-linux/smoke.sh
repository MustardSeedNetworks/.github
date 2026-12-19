#!/bin/sh
# Runs inside the ci-linux image: every tool the callers use answers, and the
# C headers they compile against are present and link.
set -eu
[ "$(id -u)" = 1001 ] || { echo "runs as uid $(id -u), want 1001 (the hosted runner's user)"; exit 1; }
grep -Eqx '[0-9a-f]{32}' /etc/machine-id || { echo "/etc/machine-id is not a 32-digit hex ID"; exit 1; }
for tool in bear clang-18 clang-format-18 clang-tidy-18 cppcheck gcc-14 llvm-strip-18 make python3 rg git curl xz zstd; do
  command -v "$tool" >/dev/null || { echo "missing: $tool"; exit 1; }
done
clang-18 --version | head -1
gcc-14 --version | head -1
tmp=$(mktemp -d)
# pcap/bpf.h and linux/bpf.h both define struct bpf_insn, so a program never
# includes both; the callers keep them in separate files too.
cat >"$tmp/pcap.c" <<'C'
#include <pcap/pcap.h>
const char *pcap_version(void) { return pcap_lib_version(); }
C
cat >"$tmp/main.c" <<'C'
#include <bpf/libbpf.h>
#include <xdp/libxdp.h>
#include <libelf.h>
#include <zlib.h>
const char *pcap_version(void);
int main(void) {
  return pcap_version() == 0 || libbpf_major_version() == 0 || zlibVersion() == 0;
}
C
gcc-14 "$tmp/pcap.c" "$tmp/main.c" -o "$tmp/h" -lpcap -lxdp -lbpf -lelf -lz
"$tmp/h"
cat >"$tmp/race.c" <<'C'
int main(void) { return 0; }
C
clang-18 -fsanitize=thread "$tmp/race.c" -o "$tmp/race" && "$tmp/race"
echo "ci-linux smoke: ok"
