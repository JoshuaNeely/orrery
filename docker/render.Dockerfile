# orrery-render: scryer at the commit scryer.lock pins, run by the render agent
# (services/render.py), which restarts it for every run with cameras.
#
# Two stages keep the Rust toolchain out of the runtime image. The runtime stage
# carries Mesa's lavapipe so rendering works without a GPU; compose.gpu.yml passes
# a host GPU. Built from the repository root by compose.yml. Pinned by digest.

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

# The scryer pin: repository and commit from scryer.lock.
COPY scryer.lock /tmp/scryer.lock
RUN url="$(sed -n 's/^repository = "\(.*\)"$/\1/p' /tmp/scryer.lock)" && \
    rev="$(sed -n 's/^commit = "\([0-9a-f]\{40\}\)"$/\1/p' /tmp/scryer.lock)" && \
    [ -n "$url" ] && [ -n "$rev" ] || { echo "scryer.lock names no repository and commit"; exit 1; } && \
    git clone --filter=blob:none "$url" /src/scryer && \
    git -C /src/scryer checkout --quiet --detach "$rev" && \
    test "$(git -C /src/scryer rev-parse HEAD)" = "$rev" && \
    printf '%s\n' "$rev" > /tmp/scryer.rev && printf '%s\n' "$url" > /tmp/scryer.url && \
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

# scryer has no --version; the render agent reads this file for the flight record.
RUN printf 'version=%s\ncommit=%s\nrepository=%s\n' \
        "$(sed -n 's/^version = "\([^"]*\)".*/\1/p' /src/scryer/Cargo.toml | head -1)" \
        "$(cat /tmp/scryer.rev)" "$(cat /tmp/scryer.url)" > /opt/scryer-VERSION

FROM ubuntu:24.04@sha256:4fbb8e6a8395de5a7550b33509421a2bafbc0aab6c06ba2cef9ebffbc7092d90

# libvulkan1 is the loader; mesa-vulkan-drivers provides the lavapipe software ICD.
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    libvulkan1 \
    mesa-vulkan-drivers \
    python3 \
    && rm -rf /var/lib/apt/lists/*

COPY --from=build /usr/local/bin/scryer /usr/local/bin/scryer
COPY --from=build /src/scryer/assets /opt/scryer/assets
COPY --from=build /src/scryer/LICENSES /opt/scryer/LICENSES
COPY --from=build /opt/scryer-VERSION /opt/scryer/VERSION

# Spacecraft models; without one scryer draws a 5.7 m placeholder. Each obj is
# registered in MANIFEST by hash; its material and texture need no entry.
COPY docker/render-assets/ /opt/scryer/assets/
RUN for spacecraft in chief deputy; do \
    printf '%s\t%s.obj\t%s\tMIT\torrery\t-\n' \
        "$spacecraft" "$spacecraft" "$(sha256sum "/opt/scryer/assets/$spacecraft.obj" | cut -d' ' -f1)" \
        >> /opt/scryer/assets/MANIFEST; \
    done

LABEL org.opencontainers.image.title="orrery-render" \
      org.opencontainers.image.description="scryer, the headless scene generator behind orrery's cameras, and its render agent" \
      org.opencontainers.image.licenses="MIT"

RUN useradd --uid 10001 --create-home --shell /bin/bash orrery \
    && install -d -o orrery -g orrery /opt/orrery /var/lib/orrery/render
USER orrery
WORKDIR /opt/orrery
COPY --chown=orrery services/ services/
ENV PYTHONUNBUFFERED=1
EXPOSE 8492 5556
CMD ["python3", "-m", "services.render"]
