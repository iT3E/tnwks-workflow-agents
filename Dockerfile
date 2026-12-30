# syntax=docker/dockerfile:1@sha256:572cebbc2b15e6f84c077742952674889cb63cd5e9b80abdffcbe587b6f19183

# One image for each part of the run path of a workflow agent: the container
# contract of each agent, the run receiver, the run job and the sweep. One
# entrypoint; its first argument names the part, and AGENT_NAME names the agent
# that `serve` starts (README, "The image contract").

# Base image pinned by tag and digest (Debian 13 "trixie", Python 3.13).
ARG PYTHON_IMAGE=python:3.13.18-slim-trixie@sha256:8ecf205d1da0963036b80808e1d91b2a92c6eb305ecf9e663b5b4934e33d0f1f

# The OpenShell release of the sandbox layer, at its tag and digest, as in the
# agent image. Nothing copies from this stage, so a build skips it. The test
# cluster of CI (tests/kind/up.sh) installs the chart of this release with this
# sandbox runtime, and checks that OPENSHELL_VERSION below is the same release.
# Renovate moves the tag and the digest; the CLI and its checksums follow by hand.
FROM ghcr.io/nvidia/openshell/sandbox:0.1.9@sha256:e57d07cd6cc1fc314b80368d6b51ec6fbf825fb62cd8f081312941180846866f AS openshell-release

# ---- the OpenShell CLI, for the run job and the sweep ----
FROM ${PYTHON_IMAGE} AS openshell
ARG TARGETARCH
# The CLI release must match the release of the sandbox gateway chart in
# tnwks-ops. A new version needs the two checksums of its release
# (openshell-checksums-sha256.txt): the build fails until they match.
# renovate: datasource=github-releases depName=NVIDIA/OpenShell
ARG OPENSHELL_VERSION=v0.1.15
ARG OPENSHELL_SHA256_AMD64=5c1adfcae797eac9b2e8b9280c66c1f75e4e84d9e31ce6938c5b994314ef6098
ARG OPENSHELL_SHA256_ARM64=696b523c263895b69eaa7c7e6afbb19b8af6c65cd79c7ffac7b685b6e3aa23da
RUN set -eu; \
    case "${TARGETARCH:-amd64}" in \
      amd64) arch=x86_64; sum="${OPENSHELL_SHA256_AMD64}" ;; \
      arm64) arch=aarch64; sum="${OPENSHELL_SHA256_ARM64}" ;; \
      *) echo "no OpenShell CLI for ${TARGETARCH}" >&2; exit 1 ;; \
    esac; \
    file="openshell-${arch}-unknown-linux-musl.tar.gz"; \
    python3 -c "import sys, urllib.request; urllib.request.urlretrieve(sys.argv[1], sys.argv[2])" \
      "https://github.com/NVIDIA/OpenShell/releases/download/${OPENSHELL_VERSION}/${file}" "/tmp/${file}"; \
    echo "${sum}  /tmp/${file}" | sha256sum -c -; \
    tar -xzf "/tmp/${file}" -C /usr/local/bin openshell; \
    chmod 0755 /usr/local/bin/openshell; \
    /usr/local/bin/openshell --version

# ---- betterleaks, the secret scan of the merge check ----
FROM ${PYTHON_IMAGE} AS betterleaks
ARG TARGETARCH
# The release that the write guard of tnwks-ops runs, so the merge check finds
# what it finds. Renovate moves the version and the two checksums in one change
# (.github/renovate.json5): the github-release-attachments datasource reads each
# checksum from checksums.txt of the new release, and digestVersion names the
# release of the checksum. The build fails until each checksum matches its
# download. CI builds the image only for amd64, so CI does not verify the ARM64
# checksum.
# renovate: datasource=github-releases depName=betterleaks/betterleaks
ARG BETTERLEAKS_VERSION=v1.10.1
# renovate: datasource=github-release-attachments depName=betterleaks/betterleaks digestVersion=v1.10.1
ARG BETTERLEAKS_SHA256_AMD64=c174b42d7aa60caf58c0c3e555c0e4bed01fe6b0d99a412bce777b5af4ce913e
# renovate: datasource=github-release-attachments depName=betterleaks/betterleaks digestVersion=v1.10.1
ARG BETTERLEAKS_SHA256_ARM64=62a63199f9f61a6b5e5a6f58f048493db20fbc8c770014f4d903a4d97886e1bf
RUN set -eu; \
    case "${TARGETARCH:-amd64}" in \
      amd64) arch=x64; sum="${BETTERLEAKS_SHA256_AMD64}" ;; \
      arm64) arch=arm64; sum="${BETTERLEAKS_SHA256_ARM64}" ;; \
      *) echo "no betterleaks for ${TARGETARCH}" >&2; exit 1 ;; \
    esac; \
    file="betterleaks_${BETTERLEAKS_VERSION#v}_linux_${arch}.tar.gz"; \
    python3 -c "import sys, urllib.request; urllib.request.urlretrieve(sys.argv[1], sys.argv[2])" \
      "https://github.com/betterleaks/betterleaks/releases/download/${BETTERLEAKS_VERSION}/${file}" "/tmp/${file}"; \
    echo "${sum}  /tmp/${file}" | sha256sum -c -; \
    tar -xzf "/tmp/${file}" -C /usr/local/bin betterleaks; \
    chmod 0755 /usr/local/bin/betterleaks; \
    /usr/local/bin/betterleaks version

# ---- runtime ----
FROM ${PYTHON_IMAGE}

ARG VERSION=dev
ARG REVISION=unknown
LABEL org.opencontainers.image.title="tnwks-workflow-agents" \
      org.opencontainers.image.description="Workflow agents with the container contract, their run receiver and their run job" \
      org.opencontainers.image.source="https://github.com/iT3E/tnwks-workflow-agents" \
      org.opencontainers.image.url="https://github.com/iT3E/tnwks-workflow-agents" \
      org.opencontainers.image.vendor="tnwks" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.revision="${REVISION}"

# The OpenShell CLI starts the `ssh` client for `forward start`, the port
# forward of the run job to the contract port of the sandbox.
RUN apt-get update \
 && apt-get install -y --no-install-recommends openssh-client \
 && rm -rf /var/lib/apt/lists/*

RUN --mount=type=bind,source=requirements.txt,target=/tmp/requirements.txt \
    --mount=type=bind,source=constraints.txt,target=/tmp/constraints.txt \
    pip install --no-cache-dir --root-user-action=ignore --disable-pip-version-check \
      -r /tmp/requirements.txt -c /tmp/constraints.txt \
 && groupadd --gid 10001 app \
 && useradd --uid 10001 --gid 10001 --no-create-home --home-dir /tmp --shell /usr/sbin/nologin app

COPY --from=openshell /usr/local/bin/openshell /usr/local/bin/openshell
COPY --from=betterleaks /usr/local/bin/betterleaks /usr/local/bin/betterleaks

# Code only, owned by root and read-only for the app user. A sandbox policy
# must list /app as a read-only path, or the agent cannot read its code.
COPY src/ /app/src/

# The redaction setting of Strands: no prompt, answer or tool text in a span.
# The code sets the same default, for a runtime that drops the image env.
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    HOME=/tmp \
    TMPDIR=/tmp \
    OTEL_SEMCONV_STABILITY_OPT_IN=gen_ai_latest_experimental,gen_ai_unredacted_attributes=

WORKDIR /app
USER 10001:10001
EXPOSE 8080
ENTRYPOINT ["python3", "/app/src/entrypoint.py"]
CMD ["serve"]
