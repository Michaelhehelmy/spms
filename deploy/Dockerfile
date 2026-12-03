# SPMS Cloud/Demo container scaffold (additive; local self-hosted unchanged)
FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PYTHONPATH=/app/src \
    PM_DATA_DIR=/app/data \
    SPMS_MODE=local

WORKDIR /app

# Optional: install system deps for psycopg/boto3 wheels if needed later.
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
  && rm -rf /var/lib/apt/lists/*

COPY requirements/runtime-linux-cp312.txt /app/requirements/runtime-linux-cp312.txt
RUN pip install --require-hashes -r /app/requirements/runtime-linux-cp312.txt

# Optional cloud deps (psycopg/boto3 wheels) should also be hash-pinned if added later.

COPY . /app

RUN useradd --create-home --shell /usr/sbin/nologin spms \
  && mkdir -p /app/data \
  && chown -R spms:spms /app /app/data
USER spms

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=3).read()" || exit 1

# SQLite-safe: single worker. For Postgres/cloud mode, revisit workers after DB layer migration.
CMD ["python3", "-m", "uvicorn", "ui.web.server:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
