# orrery-render: the scryer renderer, built at the commit scryer.lock pins.
#
# scryer binds the vizInterface scene socket (tcp/5556) and returns the frames
# the Basilisk camera module receives.
#
#   build:  scripts/image.sh render
#   run:    scripts/renderer.sh stage <scenario.toml>        (via fleet.sh)
#
# Two stages keep the Rust toolchain out of the runtime image. The runtime stage
# carries Mesa's lavapipe so rendering works without a GPU;
# docker/render-{dri,nvidia}.yml pass a host GPU. Pinned by digest.

FROM ubuntu:24.04@sha256:4fbb8e6a8395de5a7550b33509421a2bafbc0aab6c06ba2cef9ebffbc7092d90 AS build

# libvulkan-dev provides the Vulkan loader headers.
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    ca-certificates \
    curl \
    git \
    libvulkan-dev \
    pkg-config \
    && rm -rf /var/lib/apt/lists/*

# A pinned Rust version so rebuilds are reproducible. CARGO_HOME/RUSTUP_HOME are
# set before rustup runs so later steps find cargo.
ARG RUST_TOOLCHAIN=1.97.1
ENV CARGO_HOME=/usr/local/cargo \
    RUSTUP_HOME=/usr/local/rustup \
    PATH="/usr/local/cargo/bin:/usr/local/rustup/bin:${PATH}"
RUN curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs \
        | sh -s -- -y --profile minimal --default-toolchain "$RUST_TOOLCHAIN" && \
    cargo --version && rustc --version

# scripts/image.sh render passes the pin from scryer.lock; no default here.
ARG SCRYER_URL
ARG SCRYER_REV
RUN if [ -z "$SCRYER_URL" ] || [ -z "$SCRYER_REV" ]; then \
        echo "SCRYER_URL/SCRYER_REV are not set: build through scripts/image.sh render, which reads scryer.lock"; \
        exit 1; \
    fi && \
    git clone --filter=blob:none "$SCRYER_URL" /src/scryer && \
    git -C /src/scryer checkout --quiet --detach "$SCRYER_REV" && \
    test "$(git -C /src/scryer rev-parse HEAD)" = "$SCRYER_REV" && \
    for path in Cargo.toml Cargo.lock crates/scryer/src/main.rs \
                crates/renderer-vk/src/device.rs assets/MANIFEST; do \
        [ -e "/src/scryer/$path" ] || { echo "scryer.lock verify: missing $path"; exit 1; }; \
    done

# --locked builds exactly scryer's Cargo.lock.
RUN --mount=type=cache,target=/usr/local/cargo/registry \
    --mount=type=cache,target=/src/scryer/target \
    cd /src/scryer && cargo build --release --locked -p scryer && \
    cp target/release/scryer /usr/local/bin/scryer && \
    /usr/local/bin/scryer --help >/dev/null

# scryer has no --version; renderer.sh reads this file for the flight record.
RUN printf 'version=%s\ncommit=%s\n' \
        "$(sed -n 's/^version = "\([^"]*\)".*/\1/p' /src/scryer/Cargo.toml | head -1)" \
        "$SCRYER_REV" > /opt/scryer-VERSION

FROM ubuntu:24.04@sha256:4fbb8e6a8395de5a7550b33509421a2bafbc0aab6c06ba2cef9ebffbc7092d90

# libvulkan1 is the loader; mesa-vulkan-drivers provides the lavapipe software ICD.
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    libvulkan1 \
    mesa-vulkan-drivers \
    && rm -rf /var/lib/apt/lists/*

COPY --from=build /usr/local/bin/scryer /usr/local/bin/scryer
COPY --from=build /src/scryer/assets /opt/scryer/assets
COPY --from=build /src/scryer/LICENSES /opt/scryer/LICENSES
COPY --from=build /opt/scryer-VERSION /opt/scryer/VERSION

# Spacecraft models; without one scryer draws a 5.7 m placeholder. Each obj is
# registered in MANIFEST by hash; its material and texture need no entry.
COPY render-assets/ /opt/scryer/assets/
RUN for spacecraft in chief deputy; do \
    printf '%s\t%s.obj\t%s\tMIT\torrery\t-\n' \
        "$spacecraft" "$spacecraft" "$(sha256sum "/opt/scryer/assets/$spacecraft.obj" | cut -d' ' -f1)" \
        >> /opt/scryer/assets/MANIFEST; \
    done

ARG SCRYER_URL
ARG SCRYER_REV
LABEL org.opencontainers.image.title="orrery-render" \
      org.opencontainers.image.description="scryer: the headless scene generator behind orrery's cameras" \
      org.opencontainers.image.revision="$SCRYER_REV" \
      org.opencontainers.image.source="$SCRYER_URL" \
      org.opencontainers.image.licenses="MIT"

ENTRYPOINT ["/usr/local/bin/scryer"]
CMD ["--bind", "tcp://127.0.0.1:5556", "--assets", "/opt/scryer/assets"]
