FROM python:3.12-slim

ARG INSTALL_BROWSER=true

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    LLM_READER_HOST=0.0.0.0 \
    LLM_READER_PORT=8000 \
    LLM_READER_WORKERS=1 \
    LLM_READER_BROWSER_CONCURRENCY=3 \
    LLM_READER_CACHE_BACKEND=memory

WORKDIR /app

# Install system deps only if Chromium is requested
RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    && rm -rf /var/lib/apt/lists/*

COPY pyproject.toml setup.py requirements.txt README.md ./
COPY src ./src

RUN pip install --no-cache-dir ".[server]" \
    && if [ "$INSTALL_BROWSER" = "true" ]; then \
        playwright install chromium && playwright install-deps chromium; \
    fi

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD curl -fsS http://127.0.0.1:8000/health || exit 1

CMD ["llm-reader-server"]
