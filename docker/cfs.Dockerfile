# orrery-cfs: build and run environment for the cFS mission.
#
# The repository is mounted at /work, never copied: the CMake cache records that
# path. Run as the host user (`--user $(id -u):$(id -g) -e HOME=/tmp`).
#
#   build it:   scripts/image.sh cfs
#   use it:     scripts/mission_build.sh        (host side; calls this image)
#   inside it:  cd /work/cfs_mission && ./build.sh all

# Pinned by digest.
FROM ubuntu:24.04@sha256:4fbb8e6a8395de5a7550b33509421a2bafbc0aab6c06ba2cef9ebffbc7092d90

LABEL org.opencontainers.image.title="orrery-cfs" \
      org.opencontainers.image.description="Build and flight-run environment for the orrery cFS mission: native PSP, libzmq, and the toolchain that compiles the mission's EdsLib runtime database" \
      org.opencontainers.image.licenses="MIT"

ENV DEBIAN_FRONTEND=noninteractive

RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    ca-certificates \
    cmake \
    git \
    libzmq3-dev \
    libexpat1-dev \
    liblua5.4-dev \
    pkg-config \
    && rm -rf /var/lib/apt/lists/*
# build-essential  cFE/OSAL/PSP and the EdsLib database are plain C
# ca-certificates  scripts/fetch_cfs.sh clones over TLS; the base image has no CA bundle
# cmake            the mission's configure step
# git              scripts/fetch_cfs.sh, and `git ls-files` for the provenance stamp
# libzmq3-dev      apps/bsk_link talks to Basilisk over ZeroMQ
# libexpat1-dev    EdsLib parses the EDS XML with expat
# liblua5.4-dev    EdsLib's code generator embeds Lua (>= 5.3)
# pkg-config       CMake finders for the two libraries above
# No Python: this image builds EdsLib with EDSLINK_NO_PYTHON=1.

WORKDIR /work
