ARG REGISTRY=docker.io/library

FROM ${REGISTRY}/python:3.12-slim-trixie AS builder
WORKDIR /build
COPY agent/requirements.txt .
RUN python -m venv /opt/venv && /opt/venv/bin/pip install --no-cache-dir -r requirements.txt

FROM ${REGISTRY}/python:3.12-slim-trixie AS runtime
ENV PATH="/opt/venv/bin:$PATH" PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates util-linux && rm -rf /var/lib/apt/lists/*
WORKDIR /app
RUN useradd --create-home --uid 10001 app && mkdir /app/repos && chown app:app /app/repos
COPY --from=builder /opt/venv /opt/venv
COPY agent/ /app/agent/
COPY service_secrets.py /app/
ENV PYTHONPATH=/app
USER app
CMD ["python", "agent/main.py"]
