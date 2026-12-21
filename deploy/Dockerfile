# SPMS Cloud/Demo container scaffold (additive; local self-hosted unchanged)
FROM python:3.12-slim@sha256:d348349087e79cfc52b4a3eda389c62ff9cee8f71f01cafb9e0f4e3e7eb70c14

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PYTHONPATH=/app/src \
    PM_DATA_DIR=/app/data \
    SPMS_MODE=local

WORKDIR /app

# Upgrade the base image's bundled pip/setuptools (known CVEs in vendored
# urllib3/certifi/msgpack and old setuptools; the Trivy image gate scans them).
RUN python -m pip install --no-cache-dir --upgrade pip setuptools

# Optional: install system deps for psycopg/boto3 wheels if needed later.
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
  && rm -rf /var/lib/apt/lists/*

COPY requirements/runtime-linux-cp312.txt /app/requirements/runtime-linux-cp312.txt
RUN pip install --require-hashes -r /app/requirements/runtime-linux-cp312.txt

# Optional cloud deps (psycopg/boto3 wheels) should also be hash-pinned if added later.

# P0-10: selective copy — never ship secrets into the image.
# Only the application source is copied; *.key, *.pem, *.env, oracle.key and any
# other secrets are excluded from the build context by .dockerignore as a backstop.
COPY src /app/src
COPY ui /app/ui

RUN useradd --create-home --shell /usr/sbin/nologin spms \
  && mkdir -p /app/data \
  && chown -R spms:spms /app /app/data
USER spms

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=3).read()" || exit 1

# SQLite-safe: single worker. For Postgres/cloud mode, revisit workers after DB layer migration.
CMD ["python3", "-m", "uvicorn", "ui.web.server:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
