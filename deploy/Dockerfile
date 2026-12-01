FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

# Install ripgrep for fast autonomous workspace retrieval (grep tool).
RUN apt-get update \
    && apt-get install -y --no-install-recommends ripgrep curl \
    && rm -rf /var/lib/apt/lists/*

# Non-root runtime user matching sandbox-worker UID/GID for shared workspace permissions.
RUN groupadd --gid 10001 reverie \
    && useradd --uid 10001 --gid 10001 --create-home --shell /usr/sbin/nologin reverie

WORKDIR /app

COPY backend/requirements.txt /app/backend/requirements.txt
RUN pip install --no-cache-dir -r /app/backend/requirements.txt

COPY backend /app/backend
COPY eval /app/eval
COPY alembic.ini /app/alembic.ini

RUN mkdir -p /app/var/workspaces /app/var/eval/runs /run/reverie-sandbox \
    && chown -R reverie:reverie /app /run/reverie-sandbox

USER reverie

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD curl -fsS http://127.0.0.1:8000/api/health/ready || exit 1

# Single Uvicorn worker + ProcessPoolExecutor(max_workers=1) tuned for 2C4G hosts.
CMD ["uvicorn", "backend.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
