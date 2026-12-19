# Build from the repo root:  docker build -f stack_check/Dockerfile -t stack-check .
# Stdlib only. Shares the HA add-on's redaction rules.
FROM python:3.12-slim
WORKDIR /app
COPY ha_healthcheck/healthcheck/__init__.py ha_healthcheck/healthcheck/redact.py ./healthcheck/
COPY stack_check/stackcheck ./stackcheck
ENV OUT_DIR=/out PYTHONUNBUFFERED=1
LABEL org.opencontainers.image.source=https://github.com/dmzickus/ha-healthcheck \
      org.opencontainers.image.title="Stack Check" \
      org.opencontainers.image.version="0.1.0"
EXPOSE 8099
CMD ["python3", "-m", "stackcheck.main", "--serve"]
