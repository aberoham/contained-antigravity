# The base of the image the plugin runs agy in: everything except agy. The
# companion mounts the job's working copy, one job subdirectory, the plugin
# files and the container home at their host paths and sets HOME to that
# container home. Build context: this directory. certs/ holds the TLS
# interception roots (git-ignored); copy them from ~/.docker/certs.d/ before
# building.
#
# Build with containers/build.sh. It tags this image as the job image's name
# with -base appended to the tag (agy-sandbox:experiment-base), then adds the
# agy layer that plugins/agy/scripts/agylib/container.py defines (AGY_LAYER).
# Google releases agy most days, so a container job rebuilds only that layer
# when the image's agy is older than the host's; this base is not rebuilt.
# build.sh passes the host user's ids, so files the image creates and files
# on the bind mounts share an owner without any chown at start, and deletes
# the untagged images earlier builds left behind (the label below marks
# them). /agy:setup checks the image's user against yours before a job
# starts.

# uv for Python repositories: agy runs their tests with `uv run`. The stage is
# pinned by digest, so Docker checks every byte it pulls against that hash
# rather than running an unverified install script. Dependabot proposes
# updates (.github/dependabot.yml).
FROM ghcr.io/astral-sh/uv:0.14.0@sha256:63f073253f2826c7776cfd6072c08003422c4ada0ed87c7edc734ad2358f2c7f AS uv

# Pinned by digest like the uv stage above, so a rebuild cannot pick up a changed tag.
FROM debian:bookworm-slim@sha256:8fc23199a66929a35c183c2592c022cd5a99f07fd512fc0e1b9cee4b7329fe2c
LABEL contained-antigravity.image=sandbox

COPY certs/ /usr/local/share/ca-certificates/
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl git jq procps python3 \
    && update-ca-certificates \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/*
ENV SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt \
    NODE_EXTRA_CA_CERTS=/etc/ssl/certs/ca-certificates.crt \
    UV_SYSTEM_CERTS=1 \
    UV_LINK_MODE=copy \
    PYTHONDONTWRITEBYTECODE=1
# UV_SYSTEM_CERTS makes uv trust the interception roots above; the copy link
# mode avoids hard-link failures between the cache and a bind mount.
COPY --from=uv /uv /uvx /usr/local/bin/
RUN uv --version

# The group id may already exist in the base image (macOS staff is 20, which
# Debian gives to dialout); the agent user then simply shares it.
ARG UID=501
ARG GID=20
RUN (getent group "${GID}" || groupadd -g "${GID}" agent) \
    && useradd -m -u "${UID}" -g "${GID}" -s /bin/bash agent

# Numeric, so `docker image inspect --format '{{.Config.User}}'` can be
# compared with the host user before a job starts. The agy layer switches to
# root to install agy and back to this user.
USER ${UID}:${GID}
