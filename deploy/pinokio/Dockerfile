FROM node@sha256:2cf067cfed83d5ea958367df9f966191a942351a2df77d6f0193e162b5febfc0 AS build

ARG PINOKIOD_VERSION=8.2.0
ARG PINOKIOD_TARBALL_URL=https://registry.npmjs.org/pinokiod/-/pinokiod-8.2.0.tgz
ARG PINOKIOD_TARBALL_SHA256=d865ad03f32220632ffe82464b0c9471709e51ac53798509c494541b6db08501

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl g++ make python3 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /opt/pinokiod
RUN curl --fail --location --proto '=https' --tlsv1.2 "${PINOKIOD_TARBALL_URL}" -o /tmp/pinokiod.tgz \
    && echo "${PINOKIOD_TARBALL_SHA256}  /tmp/pinokiod.tgz" | sha256sum --check --strict \
    && tar --extract --gzip --file /tmp/pinokiod.tgz --strip-components=1 --directory /opt/pinokiod \
    && test "$(node -p "require('/opt/pinokiod/package.json').version")" = "${PINOKIOD_VERSION}" \
    && rm /tmp/pinokiod.tgz

COPY package-lock.json /opt/pinokiod/package-lock.json
RUN npm ci --omit=dev --no-audit --no-fund \
    && npm cache clean --force

FROM node@sha256:2cf067cfed83d5ea958367df9f966191a942351a2df77d6f0193e162b5febfc0 AS runtime

LABEL org.opencontainers.image.title="B1 managed Pinokio worker" \
      org.opencontainers.image.description="Scheduler-gated Pinokio 8.2.0 backend for the B1 P40 worker" \
      org.opencontainers.image.source="https://github.com/pinokiocomputer/pinokio" \
      org.opencontainers.image.version="8.2.0" \
      org.opencontainers.image.revision="0765ab1c24eee9bf7acf1618b94e1cfdc52886fc" \
      b1.runtime.name="lan-pinokio-worker" \
      b1.pinokiod.tarball.sha256="d865ad03f32220632ffe82464b0c9471709e51ac53798509c494541b6db08501"

ENV DEBIAN_FRONTEND=noninteractive \
    NODE_ENV=production \
    HOME=/data/user \
    PINOKIO_HOME=/data/home \
    PINOKIO_DISABLE_WATCH=0 \
    NVIDIA_DRIVER_CAPABILITIES=compute,utility \
    NVIDIA_VISIBLE_DEVICES=all

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        bash \
        build-essential \
        bzip2 \
        ca-certificates \
        curl \
        ffmpeg \
        git \
        git-lfs \
        lsof \
        openssh-client \
        p7zip-full \
        procps \
        python3 \
        python3-venv \
        unzip \
        wget \
        xz-utils \
    && rm -rf /var/lib/apt/lists/*

COPY --from=build /opt/pinokiod /opt/pinokiod
COPY b1-pinokio-server.js /opt/pinokiod/b1-pinokio-server.js
COPY b1-pinokio-app-proxy.js /opt/pinokiod/b1-pinokio-app-proxy.js
COPY b1-pinokio-supervisor.py /usr/local/libexec/b1-pinokio-supervisor.py
COPY entrypoint.sh /usr/local/bin/b1-pinokio-entrypoint

RUN chmod 0755 /usr/local/bin/b1-pinokio-entrypoint /usr/local/libexec/b1-pinokio-supervisor.py \
    && chown -R root:root /opt/pinokiod /usr/local/libexec/b1-pinokio-supervisor.py \
    && chmod -R a-w /opt/pinokiod

WORKDIR /data/home
EXPOSE 8090 42000 42001
ENTRYPOINT ["/usr/local/bin/b1-pinokio-entrypoint"]
