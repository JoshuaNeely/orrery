# orrery-bsk: the Basilisk engine image for the world, truth gateways and sync.
# The repository is mounted at /work; dependencies install at first run
# (`uv sync --frozen`). Run with OMP_NUM_THREADS=1 so digests are reproducible.
#
#   build:  scripts/image.sh basilisk
#   run:    docker run --rm --network host --user $(id -u):$(id -g) \
#             -e HOME=/tmp -e OMP_NUM_THREADS=1 -v "$PWD":/work \
#             -v orrery-bsk-venv:/opt/engine -v orrery-bsk-eds:/opt/edslink \
#             orrery-bsk:dev bash -c 'uv sync --frozen && \
#               /opt/engine/venv/bin/python -m sim.forge_scenario --zmq --pace'

# Ubuntu's gcc, as in cfs.Dockerfile: gcc-14 fails EdsLib's -Werror build.
# Pinned by digest.
FROM ubuntu:24.04@sha256:4fbb8e6a8395de5a7550b33509421a2bafbc0aab6c06ba2cef9ebffbc7092d90

# EdsLib build deps (edslink/build.sh `check`), python3-dev for the binding,
# and git for uv to fetch bskforge.
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    ca-certificates \
    cmake \
    curl \
    git \
    libexpat1-dev \
    liblua5.4-dev \
    pkg-config \
    python3 \
    python3-dev \
    && rm -rf /var/lib/apt/lists/*

LABEL org.opencontainers.image.title="orrery-bsk" \
      org.opencontainers.image.description="The Basilisk simulation engine: one lockstep world whose stepped ticks gate on acks from the flight containers; where trajectory digests are born" \
      org.opencontainers.image.licenses="MIT"

# The venv lives at /opt/engine/venv, inside the volume rather than at its
# mount point, so uv can delete and recreate it.

WORKDIR /work

CMD ["bash", "-c", "echo 'orrery-bsk: the Basilisk engine (the world that mission containers gate on).'; echo '  mount the repository at /work, the venv volume at /opt/engine and the'; echo '  edslink volume at /opt/edslink, run as your host UID, e.g.:'; echo '  uv sync --frozen && /opt/engine/venv/bin/python -m sim.forge_scenario --zmq --pace'"]
