# ── Stage 1: dependency builder ───────────────────────────────────────────────
# python:3.11-slim is multi-arch (linux/amd64 + linux/arm64) so this builds on
# both Mac (ARM64) and Linux servers (x86_64).  Both stages use the same base
# image so Python lives at the same path (/usr/local/bin/python3.11) in each —
# the .venv symlinks resolve correctly when copied from builder to runtime.
FROM --platform=linux/amd64 python:3.11-slim AS builder

# Copy the uv binary from its official image — no pip install needed.
COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/

WORKDIR /app

# Copy dependency manifests before source code. Docker caches this layer and
# skips the full install on rebuilds when only app code changed (not deps).
COPY pyproject.toml uv.lock ./

# Install all production packages into .venv.
#   --frozen:  fail if uv.lock is out of sync with pyproject.toml (no silent upgrades)
#   --no-dev:  exclude [dependency-groups] dev (pytest, etc.) — not needed at runtime
RUN uv sync --frozen --no-dev


# ── Stage 2: runtime ──────────────────────────────────────────────────────────
# Same base as the builder — keeps Python at the same path so .venv is portable.
# PyTorch's CUDA 12.4 wheels bundle their own CUDA runtime libraries, so this
# image does NOT need an nvidia/cuda base to use the GPU. GPU passthrough is
# handled at the Docker Compose level via the NVIDIA Container Toolkit on the
# host (see docker-compose.gpu.yml). This image runs on CPU-only machines too.
FROM --platform=linux/amd64 python:3.11-slim AS runtime

# OS libraries required by our Python dependencies:
#   libgomp1: OpenMP — used by PyTorch and sentence-transformers for CPU threading
#   libgl1:   OpenGL — required by PyMuPDF (fitz) for PDF rendering
RUN apt-get update && apt-get install -y --no-install-recommends \
    libgomp1 \
    libgl1 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Copy the fully-resolved virtual environment from the builder stage.
# No compilation or network access happens in the runtime image — it stays lean
# and fully deterministic.
COPY --from=builder /app/.venv /app/.venv

# Application source code.
COPY packages/ ./packages/
COPY services/ ./services/

# Domain YAML files and prompt templates — read at startup and during queries.
# Uploaded PDFs and the vector DB are NOT baked in; they arrive via volumes
# (see docker-compose.yml) so data persists across container restarts.
COPY data/domain/ ./data/domain/
COPY data/prompts/ ./data/prompts/

# Prepend the venv's bin/ directory to PATH so `python`, `uvicorn`, etc.
# all resolve from the venv without needing to activate it explicitly.
ENV PATH="/app/.venv/bin:$PATH"
ENV VIRTUAL_ENV="/app/.venv"

# FastAPI / uvicorn listens on 8000 — mapped to the host in docker-compose.yml.
EXPOSE 8000

# Production server: no --reload (that is added in docker-compose.dev.yml).
# --host 0.0.0.0 is required inside Docker; the default 127.0.0.1 would make
# the service unreachable from outside the container.
CMD ["uvicorn", "services.query.main:app", "--host", "0.0.0.0", "--port", "8000"]
