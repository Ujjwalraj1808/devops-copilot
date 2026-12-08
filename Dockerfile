# syntax=docker/dockerfile:1
FROM python:3.12-slim AS build
WORKDIR /app
COPY requirements.txt .
# chromadb pulls in kubernetes, onnxruntime and tokenizers for its Kubernetes client and built-in ONNX embedder.
# The app uses a local PersistentClient with its own Gemini embeddings, so they are never imported: drop them.
RUN pip install --no-cache-dir --prefix=/install -r requirements.txt \
    && cd /install/lib/python3.12/site-packages \
    && rm -rf kubernetes kubernetes-*.dist-info onnxruntime onnxruntime-*.dist-info tokenizers tokenizers-*.dist-info

FROM python:3.12-slim
LABEL org.opencontainers.image.title="devops-copilot" \
      org.opencontainers.image.description="Docs-grounded DevOps assistant (FastAPI + Gemini RAG)"
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
ARG ACTIONLINT_VERSION=1.7.12
ARG ACTIONLINT_SHA256=8aca8db96f1b94770f1b0d72b6dddcb1ebb8123cb3712530b08cc387b349a3d8
RUN apt-get update && apt-get install -y --no-install-recommends curl ca-certificates \
    && curl -fsSL -o /tmp/actionlint.tgz \
       "https://github.com/rhysd/actionlint/releases/download/v${ACTIONLINT_VERSION}/actionlint_${ACTIONLINT_VERSION}_linux_amd64.tar.gz" \
    && echo "${ACTIONLINT_SHA256}  /tmp/actionlint.tgz" | sha256sum -c - \
    && tar -xzf /tmp/actionlint.tgz -C /usr/local/bin actionlint \
    && rm /tmp/actionlint.tgz \
    && apt-get purge -y curl && apt-get autoremove -y && rm -rf /var/lib/apt/lists/*
COPY --from=build /install /usr/local
WORKDIR /app
COPY config.py ingest.py clean.py gemini.py retrieval.py chat.py analyze.py workflowtrim_adapter.py app.py ./
COPY router.py assistant.py store.py files.py web.py ./
COPY workflowtrim ./workflowtrim
COPY static ./static
RUN useradd --create-home --uid 1000 copilot && mkdir -p /app/data && chown -R copilot:copilot /app
USER copilot
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4)"
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
