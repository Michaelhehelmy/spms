# SPMS Cloud/Demo container scaffold (additive; local self-hosted unchanged)
FROM python:3.13-slim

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

COPY requirements.txt /app/requirements.txt
RUN pip install --upgrade pip && pip install -r /app/requirements.txt

# Optional cloud deps (install explicitly in image build if needed):
# RUN pip install boto3 psycopg[binary]

COPY . /app

RUN mkdir -p /app/data
EXPOSE 8000

# SQLite-safe: single worker. For Postgres/cloud mode, revisit workers after DB layer migration.
CMD ["python3", "-m", "uvicorn", "ui.web.server:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
