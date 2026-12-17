# syntax=docker/dockerfile:1
# orrery's images, one target each, built from the repository root (compose.yml builds them):
#
#   firmware   the firmware service: toolchain, the pinned cFS core and the flight source
#   fsw        a flight computer: the cFS runtime libraries and the slot agent
#   app        control, console and the world: Basilisk, the Python environment and the code
#
# Every image runs as the unprivileged user `orrery` and carries the code it runs. Volume
# mount points exist in the image, owned by orrery, so named volumes inherit that owner.

ARG UBUNTU=ubuntu:24.04@sha256:4fbb8e6a8395de5a7550b33509421a2bafbc0aab6c06ba2cef9ebffbc7092d90

# ---- the toolchain the cFS build and EdsLib need ----------------------------------------
FROM ${UBUNTU} AS toolchain
RUN apt-get update && apt-get install -y --no-install-recommends \
        build-essential ca-certificates cmake git libexpat1-dev liblua5.4-dev libzmq3-dev \
        pkg-config python3 python3-dev \
    && rm -rf /var/lib/apt/lists/*
RUN useradd --uid 10001 --create-home --shell /bin/bash orrery \
    && install -d -o orrery -g orrery /opt/orrery /var/lib/orrery/control \
        /var/lib/orrery/console /var/lib/orrery/world /var/lib/orrery/firmware \
        /var/lib/orrery/fsw /var/lib/orrery/link

# ---- the pinned cFS core and the flight-software source ---------------------------------
FROM toolchain AS source
USER orrery
WORKDIR /opt/orrery
# Fetched before the source is copied, so source edits do not fetch the core again.
COPY --chown=orrery cfs_mission/cfs.lock cfs_mission/cfs.lock
COPY --chown=orrery scripts/fetch_cfs.sh scripts/fetch_cfs.sh
RUN scripts/fetch_cfs.sh
COPY --chown=orrery cfs_mission/ cfs_mission/
COPY --chown=orrery edslink/ edslink/
COPY --chown=orrery scripts/firmware.sh scripts/firmware.sh
COPY --chown=orrery services/ services/

# ---- the EdsLib runtime database and CPython binding the world loads --------------------
FROM source AS eds
RUN EDSLINK_PYTHON=/usr/bin/python3 EDSLINK_BUILD_DIR=/tmp/edslink \
        EDSLINK_DIST=/opt/orrery/eds-dist bash edslink/build.sh \
    && rm -rf /tmp/edslink

# ---- the cFS EDS packages, without the rest of the core ----------------------------------
FROM source AS cfs-eds
RUN find cfs_mission/cFS -path '*/eds/*.xml' -print0 | tar --null -cf /tmp/cfs-eds.tar -T -

# ---- the firmware service ---------------------------------------------------------------
FROM source AS firmware
# USER is part of cFE's compiled-in build identity; a fixed value keeps builds reproducible.
ENV ORRERY_SOURCE=/opt/orrery \
    ORRERY_FIRMWARE_WORK=/var/lib/orrery/firmware \
    HOME=/tmp \
    USER=orrery-build \
    PYTHONUNBUFFERED=1
EXPOSE 8480
CMD ["python3", "-m", "services.firmware"]

# ---- a flight computer --------------------------------------------------------------------
FROM ${UBUNTU} AS fsw
RUN apt-get update && apt-get install -y --no-install-recommends \
        ca-certificates libzmq5 python3 \
    && rm -rf /var/lib/apt/lists/*
RUN useradd --uid 10001 --create-home --shell /bin/bash orrery \
    && install -d -o orrery -g orrery /opt/orrery /var/lib/orrery/control \
        /var/lib/orrery/console /var/lib/orrery/world /var/lib/orrery/firmware \
        /var/lib/orrery/fsw /var/lib/orrery/link
USER orrery
WORKDIR /opt/orrery
COPY --chown=orrery services/ services/
ENV PYTHONUNBUFFERED=1
EXPOSE 8490
CMD ["python3", "-m", "services.fsw"]

# ---- the console's web app ----------------------------------------------------------------
FROM node:22-bookworm-slim AS web
WORKDIR /web
COPY console/web/package.json console/web/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY console/web/ ./
RUN npm run build

# ---- control, console and the world -------------------------------------------------------
FROM toolchain AS app
COPY --from=ghcr.io/astral-sh/uv:0.12.0 /uv /usr/local/bin/uv
RUN install -d -o orrery -g orrery /opt/venv /opt/support_data /opt/edslink
USER orrery
WORKDIR /opt/orrery
ENV UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_PYTHON=/usr/bin/python3 \
    UV_PYTHON_DOWNLOADS=never \
    UV_LINK_MODE=copy \
    UV_CACHE_DIR=/tmp/uv-cache \
    PATH=/opt/venv/bin:$PATH \
    BSK_SUPPORT_DATA_CACHE=/opt/support_data \
    EDSLINK_DIST=/opt/edslink/dist \
    OMP_NUM_THREADS=1 \
    PYTHONUNBUFFERED=1 \
    HOME=/tmp
COPY --chown=orrery pyproject.toml uv.lock ./
RUN uv sync --frozen --no-install-project --no-dev --group console && rm -rf /tmp/uv-cache
# Ephemeris kernels land in the image, so a flight needs no network.
COPY --chown=orrery sim/__init__.py sim/kernels.py sim/
RUN python -m sim.kernels
COPY --from=eds --chown=orrery /opt/orrery/eds-dist /opt/edslink/dist
COPY --chown=orrery . .
COPY --from=web --chown=orrery /web/dist console/web/dist
# Uplink encoding, the [[events]] uplink check and generated definitions read these.
COPY --from=cfs-eds --chown=orrery /tmp/cfs-eds.tar /tmp/cfs-eds.tar
RUN tar -xf /tmp/cfs-eds.tar && rm /tmp/cfs-eds.tar
EXPOSE 8400 8470 8491
CMD ["python", "-m", "control", "serve"]
