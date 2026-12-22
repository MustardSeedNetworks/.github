# Linux lint environment for the cgo-tagged files macOS cannot lint.
#
# seed has 6 files and stem 17 behind `//go:build cgo` / `linux` tags. On macOS
# they never compile, so `golangci-lint run` silently skips them — stem shipped
# a PR that was clean locally and red in CI for exactly this reason. Running
# GOOS=linux on the host does NOT help: it forces CGO_ENABLED=0 and produces
# gopacket/pcap typecheck noise rather than findings.
#
# This image gives cgo a real Linux toolchain and the C headers those files need.
# golangci-lint has no default here: the consuming repo's `make lint-linux-image`
# passes its ci.yml pin as GOLANGCI_VERSION, so the image cannot lint with a
# version CI does not run (a default here sat behind CI more than once). A
# stale Go base reports stdlib-named errors that look like code defects but are
# toolchain skew, so keep it on the fleet's Go.
FROM golang:1.27.5-bookworm@sha256:d4287285014a0f2664e06158c254c19ac707abbdc2120e66cf6a5b6b6d29ed8f

ARG GOLANGCI_VERSION

RUN apt-get update && apt-get install -y --no-install-recommends \
      libpcap-dev \
      libbpf-dev \
      libelf-dev \
      zlib1g-dev \
      clang \
      cppcheck \
 && rm -rf /var/lib/apt/lists/*

RUN test -n "$GOLANGCI_VERSION" || { echo "pass --build-arg GOLANGCI_VERSION=<the repo's ci.yml golangci-lint-version>" >&2; exit 1; } \
 && go install github.com/golangci/golangci-lint/v2/cmd/golangci-lint@${GOLANGCI_VERSION}

WORKDIR /src
ENV CGO_ENABLED=1
ENTRYPOINT ["golangci-lint"]
CMD ["run", "--max-issues-per-linter=0", "--max-same-issues=0", "./..."]
