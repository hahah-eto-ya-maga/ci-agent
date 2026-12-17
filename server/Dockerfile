ARG REGISTRY=docker.io/library

FROM ${REGISTRY}/python:3.12-slim AS builder
WORKDIR /build
COPY server/requirements.txt .
RUN python -m venv /opt/venv && /opt/venv/bin/pip install --no-cache-dir -r requirements.txt

FROM ${REGISTRY}/python:3.12-slim AS runtime
ENV PATH="/opt/venv/bin:$PATH" PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
RUN useradd --create-home --uid 10001 app
COPY --from=builder /opt/venv /opt/venv
COPY server/*.py /app/server/
COPY service_secrets.py /app/
USER app
EXPOSE 8000
CMD ["gunicorn", "--bind", "0.0.0.0:8000", "--workers", "2", "--threads", "6", "--access-logfile", "-", "--error-logfile", "-", "server.app:app"]
