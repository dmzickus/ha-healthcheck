# Used both as the HA add-on image (BUILD_FROM set by the Supervisor) and standalone.
ARG BUILD_FROM=python:3.12-slim
FROM ${BUILD_FROM}
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY healthcheck ./healthcheck
COPY run.py .
CMD ["python3", "run.py"]
