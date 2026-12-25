# The Linux hosts that roots' scripts/test-update-kill.sh cuts off in the
# middle of a package update: per distribution, a container that runs systemd
# and the disk of a virtual machine.
#
# The test built the containers and downloaded the disks on every run, and an
# unreachable Fedora mirror ejected two pull requests from roots' merge queue
# (roots#837 run 51618362740, roots#848 run 51711146471). Here one run fetches
# them, and the test pulls each target by digest from ghcr.io.
#
# Renewal: Renovate proposes new base digests. Whoever merges one moves the
# Ubuntu disk in the same pull request, to the newest dated folder and its
# SHA256SUMS entry, and then the digests in roots' script. Fedora publishes one
# disk per release, so that one changes with the version number.

FROM ubuntu:26.04@sha256:a8417def3fc37c2d8cf513fe69ef871d415a45a27847779fae461c5047710edd AS ubuntu
RUN apt-get update \
 && DEBIAN_FRONTEND=noninteractive apt-get install -y systemd systemd-sysv curl procps \
 && rm -rf /var/lib/apt/lists/*
CMD ["/sbin/init"]

FROM registry.fedoraproject.org/fedora:44@sha256:6bd89eced4fc98766abb5cced89899520fb4bed71e6c393e889b06bfb951bcd1 AS fedora
RUN dnf install -y systemd curl procps-ng rpm-build \
 && dnf clean all
CMD ["/sbin/init"]

# Only a file each: the test copies the disk out and never runs these.
FROM scratch AS ubuntu-disk
ADD --checksum=sha256:3deac6366b7ab3a2f0c60e96292362ec707ea245c8a5d3cbdff02f5afaa6f1c0 \
    https://cloud-images.ubuntu.com/releases/26.04/release-20261212/ubuntu-26.04-server-cloudimg-amd64.img /disk.qcow2

FROM scratch AS fedora-disk
ADD --checksum=sha256:28680fe5b371a5a82ebf43a31926e086a168e59949d03969c5093e7071f90b7f \
    https://dl.fedoraproject.org/pub/fedora/linux/releases/44/Cloud/x86_64/images/Fedora-Cloud-Base-Generic-44-1.7.x86_64.qcow2 /disk.qcow2
