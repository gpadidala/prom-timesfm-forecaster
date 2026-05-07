# syntax=docker/dockerfile:1.7
# ---------------------------------------------------------------------------
# Multi-stage Dockerfile — Chainguard Python runtime with baked TimesFM 2.5
# weights (HC-7: zero runtime HuggingFace pulls).
#
# Build args:
#   BAKE_MODEL=true|false           (default: true — production builds)
#                                   When true, snapshot_downloads the TimesFM
#                                   checkpoint into /opt/model so the runtime
#                                   image is air-gap-friendly. Set to false in
#                                   CI PR builds to keep validation cheap.
#   TIMESFM_GIT_REF=main            (default: main) — git ref to install timesfm
#                                   from (the PyPI release does not yet expose
#                                   the 2.5 model classes — see CLAUDE.md).
#   APP_VERSION=0.1.0               OCI label only.
#
# Build:
#   docker buildx build \
#     --platform linux/amd64,linux/arm64 \
#     --build-arg BAKE_MODEL=true \
#     --tag ghcr.io/gpadidala/prom-timesfm:0.1.0 \
#     --push .
# ---------------------------------------------------------------------------

ARG BAKE_MODEL=true
ARG TIMESFM_GIT_REF=main
ARG APP_VERSION=0.1.0

# ===========================================================================
# Stage 1 — builder (Debian-based; has compilers and HF Hub)
# ===========================================================================
FROM python:3.11-slim-bookworm AS builder

ARG BAKE_MODEL
ARG TIMESFM_GIT_REF
ARG DEBIAN_FRONTEND=noninteractive

ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_INSTALL_DIR=/opt/pyenv

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates \
        curl \
        git \
        build-essential \
    && rm -rf /var/lib/apt/lists/*

RUN curl -LsSf https://astral.sh/uv/install.sh | sh \
    && mv /root/.local/bin/uv /usr/local/bin/uv

WORKDIR /build

# Copy only what's needed to resolve deps first — keeps the layer cache hot
# across source-only edits.
COPY pyproject.toml uv.lock README.md ./
COPY src/ ./src/

# Install runtime deps + the [ml] extras (torch + timesfm) into a dedicated
# venv we then copy verbatim into the runtime image.
RUN uv venv /opt/venv \
    && uv pip install --python /opt/venv/bin/python --no-cache .[ml,profiling] \
    && uv pip install --python /opt/venv/bin/python --no-cache \
         "timesfm @ git+https://github.com/google-research/timesfm.git@${TIMESFM_GIT_REF}"

# Bake the model checkpoint when BAKE_MODEL=true. The model is roughly 1 GB
# uncompressed; CI PR builds skip this to stay quick.
RUN --mount=type=secret,id=hf_token,required=false \
    if [ "${BAKE_MODEL}" = "true" ]; then \
        echo "Baking TimesFM 2.5 checkpoint into /opt/model" \
        && HF_HUB_DOWNLOAD_TIMEOUT=600 \
           HF_TOKEN=$( [ -f /run/secrets/hf_token ] && cat /run/secrets/hf_token || true ) \
           /opt/venv/bin/python -c "from huggingface_hub import snapshot_download; \
                snapshot_download(\
                    repo_id='google/timesfm-2.5-200m-pytorch',\
                    local_dir='/opt/model',\
                    local_dir_use_symlinks=False)" ; \
    else \
        echo "BAKE_MODEL=false — skipping checkpoint download" \
        && mkdir -p /opt/model ; \
    fi

# Pre-byte-compile the venv so the runtime image's first import is fast.
RUN /opt/venv/bin/python -m compileall -q /opt/venv/lib

# ===========================================================================
# Stage 2 — runtime (Chainguard distroless-style Python)
# ===========================================================================
FROM cgr.dev/chainguard/python:latest AS runtime

ARG APP_VERSION

LABEL org.opencontainers.image.title="prom-timesfm-forecaster" \
      org.opencontainers.image.description="Prometheus + TimesFM 2.5 forecasting platform" \
      org.opencontainers.image.source="https://github.com/gpadidala/prom-timesfm-forecaster" \
      org.opencontainers.image.licenses="Apache-2.0" \
      org.opencontainers.image.vendor="gpadidala" \
      org.opencontainers.image.version="${APP_VERSION}"

ENV PATH="/opt/venv/bin:${PATH}" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH="/opt/venv/lib/python3.11/site-packages" \
    HF_HOME=/opt/model \
    TRANSFORMERS_OFFLINE=1 \
    HF_HUB_OFFLINE=1 \
    PROM_TIMESFM_MODEL__CHECKPOINT=/opt/model

WORKDIR /app

COPY --from=builder /opt/venv /opt/venv
COPY --from=builder /opt/model /opt/model
COPY targets.yaml /app/targets.yaml
COPY examples/ /app/examples/

USER nonroot

EXPOSE 8080

# Default: serve. Override with `["worker"]` for the CronJob.
ENTRYPOINT ["python", "-m", "prom_timesfm"]
CMD ["serve", "--host", "0.0.0.0", "--port", "8080"]
