# Fleet CI image for the Linux Go jobs in ci-backend and ci-race.
#
# Those jobs apt-installed their C toolchain and headers on every run, and a
# slow or broken Ubuntu mirror failed them: niac-go `libpcap-dev` in 4 of 22
# sampled failures, stem race 48118479382 and Dataplane Safety 45257830494
# (support plan G-30). Baking the packages in moves that fetch to the one run
# that builds this image. The jobs pull it by digest from ghcr.io.
#
# The list is the union of what the four products install for those jobs:
# libpcap for seed and niac-go; the BPF/XDP toolchain, C linters and gcc-14
# for stem; ripgrep for niac-go's checks; python3 for the repo-checks and
# i18n gates every product runs (it used to arrive only as a transitive
# dependency, so nothing guaranteed it). Go and Node still come from
# setup-go / setup-node, which read each repo's own pins. The base is the
# Ubuntu LTS the packages are proven on; the hosted runner's own release
# (ubuntu-latest) no longer matters to a job that runs in here.
#
# Jobs run as `runner`, uid 1001, the hosted runner's user. The checkout is
# owned by that uid, so git trusts it, and tests that act only as root
# (stem's veth/XDP suites create interfaces) skip here exactly as they do on
# the runner. As root they ran and failed (stem#2384 race job 154644244462).
FROM ubuntu:24.04@sha256:b70dd3c4c01054b2d52f59986b17a9b070612a0a8eee1bc8a8dde885bd120e18

RUN apt-get update \
 && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
      bear \
      build-essential \
      ca-certificates \
      clang-18 \
      clang-format-18 \
      clang-tidy-18 \
      cppcheck \
      curl \
      gcc-14 \
      git \
      libbpf-dev \
      libclang-rt-18-dev \
      libelf-dev \
      libpcap-dev \
      libxdp-dev \
      llvm-18 \
      make \
      python3 \
      ripgrep \
      xz-utils \
      zlib1g-dev \
      zstd \
 && rm -rf /var/lib/apt/lists/*

# Container images ship no machine ID; the hosted runner has one, and stem's
# license fingerprint reads it (stem#2384 backend job: "/etc/machine-id does
# not hold a 32-digit hex ID"). One per image build, as a runner VM image has.
RUN od -An -N16 -tx1 /dev/urandom | tr -d ' \n' >/etc/machine-id \
 && useradd --create-home --uid 1001 --user-group runner
USER runner
