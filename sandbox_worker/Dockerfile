FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    MPLBACKEND=Agg

# Scientific computing essentials for offline charting/data analysis inside network_mode: none container.
RUN apt-get update \
    && apt-get install -y --no-install-recommends bubblewrap \
    && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir numpy matplotlib pandas

RUN groupadd --gid 10001 sandbox \
    && useradd --uid 10001 --gid 10001 --create-home --shell /usr/sbin/nologin sandbox \
    && mkdir -p /app /workspace /run/reverie-sandbox \
    && chown -R sandbox:sandbox /app /run/reverie-sandbox

WORKDIR /app
COPY backend/reverie_runtime /app/backend/reverie_runtime
COPY sandbox_worker/daemon.py /app/daemon.py

USER sandbox

ENV SANDBOX_SOCKET_PATH=/run/reverie-sandbox/worker.sock \
    SANDBOX_WORKSPACE_BASE=/workspace \
    SANDBOX_MAX_CONCURRENCY=2

CMD ["python", "/app/daemon.py"]
