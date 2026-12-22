# syntax=docker/dockerfile:1

# ---- build: resolve the locked dependencies and the package into /app/.venv ----
FROM python:3.12-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.13.13 /uv /bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --no-dev --no-install-project
COPY src ./src
# chromadb pulls in kubernetes, onnxruntime and tokenizers for its Kubernetes client and built-in ONNX embedder.
# The app uses a local PersistentClient with its own embeddings, so they are never imported: drop them (~210 MB).
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --no-dev --no-editable \
    && cd .venv/lib/python3.12/site-packages \
    && rm -rf kubernetes kubernetes-*.dist-info onnxruntime onnxruntime-*.dist-info tokenizers tokenizers-*.dist-info

# ---- actionlint: built from source with a current Go ----
# The release binary of actionlint 1.7.12 (latest) is built with Go 1.26.1, whose standard library has known HIGH CVEs
# (Trivy, 2026-12-08). Building the same version with the current Go 1.27 patch release removes them. go install checks
# the module against the Go checksum database (sum.golang.org), which replaces the old SHA-256 check of the tarball.
FROM golang:1.27-trixie AS actionlint
ARG ACTIONLINT_VERSION=1.7.12
RUN CGO_ENABLED=0 GOTOOLCHAIN=local GOBIN=/out \
    go install -trimpath -ldflags "-s -w" "github.com/rhysd/actionlint/cmd/actionlint@v${ACTIONLINT_VERSION}"

# ---- runtime ----
FROM python:3.12-slim
LABEL org.opencontainers.image.title="devops-copilot" \
      org.opencontainers.image.description="Docs-grounded DevOps assistant (FastAPI + hybrid RAG, Gemini/Groq/Ollama)"
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PATH="/app/.venv/bin:$PATH"
# Pull in Debian's security fixes released after the base image was built (openssl, zstd, ...).
# CI passes today's date here so the layer cache cannot keep an old upgrade (a stale glibc failed Trivy on 2026-12-14).
ARG APT_REFRESH=""
RUN echo "apt refresh: ${APT_REFRESH}" && apt-get update && apt-get upgrade -y --no-install-recommends && rm -rf /var/lib/apt/lists/* \
    # The app runs from /app/.venv; the base image's pip is never used at runtime and carries known CVEs.
    && python -m pip uninstall -y -q pip
COPY --from=actionlint /out/actionlint /usr/local/bin/actionlint
RUN useradd --create-home --uid 1000 copilot
WORKDIR /app
COPY --from=build /app/.venv /app/.venv
RUN mkdir -p /app/data && chown copilot:copilot /app/data
USER copilot
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4)"
CMD ["uvicorn", "devops_copilot.app:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log", "--no-proxy-headers"]
