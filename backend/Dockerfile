FROM python:3.11-slim

WORKDIR /app
ENV MNEMOX_DATA_DIR=/app/data

# Install system dependencies for psycopg/asyncpg and lightweight PDF rasterization (pdftoppm)
RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc libpq-dev poppler-utils && \
    rm -rf /var/lib/apt/lists/*

COPY requirements.lock .
RUN pip install --no-cache-dir --require-hashes -r requirements.lock

# The long-running backend and migrations must never run as root. /app/data
# is a Compose-managed volume and is made writable by backend-volume-init.
RUN groupadd --gid 10001 app \
    && useradd --create-home --uid 10001 --gid 10001 --shell /usr/sbin/nologin app \
    && mkdir -p /app/data/uploads /app/data/chromadb \
    && chown -R 10001:10001 /app/data
COPY --chown=10001:10001 . .

ARG MNEMOX_REVISION=unknown
LABEL org.opencontainers.image.revision=$MNEMOX_REVISION

ENV HOME=/home/app
USER app

EXPOSE 8000

CMD ["sh", "-c", "python run_migrations.py && exec uvicorn app.main:app --host 0.0.0.0 --port 8000"]
