# Denial of Wallet: gateway, admin API, Security Lab and the AgentVault console in one image.
#   docker build -t denial-of-wallet:1.0.0-rc1 .
# Runs as a non-root user; no secrets are baked in (configure with environment variables or *_FILE secrets).
# Stage 1: build the AgentVault console (static files only; Node is not in the runtime image).
FROM node:22-slim AS console
WORKDIR /console
COPY frontend/package.json frontend/package-lock.json ./
RUN --mount=type=secret,id=ca,required=false \
    if [ -f /run/secrets/ca ]; then export NODE_EXTRA_CA_CERTS=/run/secrets/ca; fi; \
    npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npx tsc -b && npx vite build

# Stage 2: the gateway.
FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1 \
    DOW_ENV=production DOW_AUTO_MIGRATE=0
WORKDIR /srv/dow

COPY backend/requirements.txt backend/requirements.txt
# Behind a TLS-inspecting corporate proxy, pass its CA without baking it into the image:
#   docker build --secret id=ca,src=/path/to/ca.pem --build-arg HTTPS_PROXY=... .
RUN --mount=type=secret,id=ca,required=false \
    if [ -f /run/secrets/ca ]; then export PIP_CERT=/run/secrets/ca; fi; \
    pip install -r backend/requirements.txt

COPY twin_engine twin_engine
COPY backend backend
COPY sdk sdk
COPY --from=console /console/dist frontend/dist

WORKDIR /srv/dow/backend
RUN useradd --system --uid 10001 --home-dir /srv/dow dow && chown -R dow /srv/dow
USER dow

ARG DOW_GIT_COMMIT=unknown
ENV DOW_GIT_COMMIT=${DOW_GIT_COMMIT}

EXPOSE 8000
HEALTHCHECK --interval=10s --timeout=3s --start-period=20s --retries=5 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health/ready', timeout=2).status == 200 else 1)"
# Migrations are a separate step (the compose "migrate" service, or `python -m app.gateway.cli migrate`), so several
# replicas never race on the schema. Set DOW_AUTO_MIGRATE=1 for a single-container trial.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-server-header", "--timeout-graceful-shutdown", "20"]
