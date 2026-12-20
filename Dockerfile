# ──────────────────────────────────────────────────────────────
# Stage 1: Charm base runtime
# ──────────────────────────────────────────────────────────────
FROM python:3.12-slim-bookworm AS base

# ──────────────────────────────────────────────────────────────
# Stage 2: System dependencies for Hermes Agent
# ──────────────────────────────────────────────────────────────
USER root

# Hermes requires: git (for skills hub), ripgrep (code search tool),
# ffmpeg (voice memo transcription), and sqlite3 (FTS5 session store).
RUN apt-get update && \
    apt-get install -y --no-install-recommends \
        git \
        ripgrep \
        ffmpeg \
        sqlite3 \
    && rm -rf /var/lib/apt/lists/*

# Install uv (Hermes's package manager of choice)
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

# ──────────────────────────────────────────────────────────────
# Stage 3: Install Hermes Agent from source
# ──────────────────────────────────────────────────────────────
WORKDIR /opt/hermes

# Clone the pinned release of hermes-agent
ARG HERMES_VERSION=v2026.9.11
RUN git clone --depth 1 --branch ${HERMES_VERSION} \
    https://github.com/NousResearch/hermes-agent.git . \
    && test "$(git rev-parse HEAD)" = "939e45c91d751fadd94dcd1b873ac3cb44846213" \
    && uv venv /opt/hermes/.venv \
    && uv pip install --python /opt/hermes/.venv/bin/python -e "." \
    && rm -rf .git

# Make the hermes package importable from anywhere
ENV PYTHONPATH="/opt/hermes"
ENV PATH="/opt/hermes/.venv/bin:${PATH}"

# ──────────────────────────────────────────────────────────────
# Stage 4: Install the Charm adapter bridge
# ──────────────────────────────────────────────────────────────
COPY pyproject.toml README.md /opt/charm-adapter-hermes/
COPY src /opt/charm-adapter-hermes/src
# Build the daemon against the SDK revision tested with this adapter.
RUN uv pip install --python /opt/hermes/.venv/bin/python \
        "charmos @ git+https://github.com/charm-ai-labs/Charm.git@f215ae87a2dea0840dcc738d6226c80f764569e7" \
        /opt/charm-adapter-hermes \
    && python3 -c "from charm.core.loader import CharmLoader; from charm_adapter_hermes.adapter import HermesAdapter"

# ──────────────────────────────────────────────────────────────
# Runtime defaults
# ──────────────────────────────────────────────────────────────
# HERMES_HOME is redirected at runtime by the adapter to
# CHARM_WORKSPACE_DIR for daemon persistence, but set a safe
# default for local testing.
ENV HERMES_HOME="/workspace/.hermes"

WORKDIR /app/agent_code
