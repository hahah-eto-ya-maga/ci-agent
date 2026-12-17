ARG REGISTRY=docker.io/library
FROM ${REGISTRY}/python:3.12-slim-trixie AS builder
WORKDIR /build
COPY executor/requirements.txt .
RUN python -m venv /opt/venv && /opt/venv/bin/pip install --no-cache-dir -r requirements.txt

FROM ${REGISTRY}/python:3.12-slim-trixie
WORKDIR /app
COPY --from=builder /opt/venv /opt/venv
COPY executor/*.py /app/executor/
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
CMD ["/opt/venv/bin/gunicorn", "--bind", "0.0.0.0:8000", "--threads", "8", "--timeout", "155", "executor.app:app"]
