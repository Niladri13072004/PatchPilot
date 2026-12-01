FROM docker:29-cli AS docker-cli

FROM python:3.13-slim AS api
WORKDIR /studio
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/*
COPY requirements-api.txt ./
RUN pip install --no-cache-dir -r requirements-api.txt
COPY alembic.ini ./
COPY migrations ./migrations
COPY fixtures ./fixtures
COPY patchpilot ./patchpilot

FROM api AS worker
COPY --from=docker-cli /usr/local/bin/docker /usr/local/bin/docker
CMD ["python", "-B", "-m", "patchpilot.worker"]
