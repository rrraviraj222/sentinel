# ── Build stage ───────────────────────────────────────────────────────────────
FROM python:3.11-slim AS builder

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential curl \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
# Install CPU-only PyTorch first to avoid pulling ~4GB of CUDA libraries
RUN pip install --no-cache-dir --user \
    torch torchvision --index-url https://download.pytorch.org/whl/cpu
RUN pip install --no-cache-dir --user -r requirements.txt


# ── Runtime stage ─────────────────────────────────────────────────────────────
FROM python:3.11-slim AS runtime

WORKDIR /app

# Install gcloud CLI (required for GCP log queries)
RUN apt-get update && apt-get install -y --no-install-recommends \
    curl gnupg apt-transport-https ca-certificates \
    && echo "deb [signed-by=/usr/share/keyrings/cloud.google.gpg] https://packages.cloud.google.com/apt cloud-sdk main" \
       > /etc/apt/sources.list.d/google-cloud-sdk.list \
    && curl -fsSL https://packages.cloud.google.com/apt/doc/apt-key.gpg \
       | gpg --dearmor -o /usr/share/keyrings/cloud.google.gpg \
    && apt-get update && apt-get install -y --no-install-recommends google-cloud-cli \
    && rm -rf /var/lib/apt/lists/*

# Copy installed Python packages from builder
COPY --from=builder /root/.local /root/.local
ENV PATH=/root/.local/bin:$PATH

# Prevent HuggingFace transformers from scanning unused vision models at import time
# This stops Streamlit's local_sources_watcher from entering a CPU spin loop
ENV TRANSFORMERS_VERBOSITY=error
ENV HF_HUB_DISABLE_TELEMETRY=1

# Copy application source
COPY src/            ./src/
COPY scripts/        ./scripts/
COPY evaluation/     ./evaluation/
COPY tests/evaluation_queries.json ./tests/evaluation_queries.json
COPY .streamlit/     ./.streamlit/
COPY incident_app.py .
COPY requirements.txt .

# config/ is gitignored (env-specific) — must be mounted at runtime via:
#   docker run -v /path/to/config:/app/config ...
# or baked in during CI by copying from a secrets store before docker build.
# Dockerfile creates the directory so the app does not crash on import if missing.
RUN mkdir -p config/service_thresholds

# Create all runtime directories
RUN mkdir -p \
    artifacts/audit \
    artifacts/causal_graph \
    artifacts/entity_memory \
    artifacts/environment_memory \
    artifacts/feedback \
    artifacts/incident_memory \
    artifacts/metric_discovery \
    artifacts/observability \
    artifacts/rca_history \
    artifacts/remediation_memory \
    artifacts/ui_sessions \
    artifacts/user_memory \
    artifacts/vector_memory \
    cache/checkpoints \
    cache/service_map \
    cache/topology \
    data \
    logs/app \
    logs/gcp_raw \
    logs/t0 \
    logs/t0_detector \
    src/cache/repo_trees \
    cache/service_profiles

# Healthcheck: verify config is valid before accepting traffic
HEALTHCHECK --interval=30s --timeout=10s --start-period=15s --retries=3 \
    CMD python -c "from src.core.healthcheck import is_ready_for_investigation; exit(0 if is_ready_for_investigation() else 1)"

EXPOSE 8501

# Startup: compile check, background setup, then launch
CMD ["sh", "-c", \
    "python scripts/compile_check.py && \
     python scripts/setup_fresh.py & \
     streamlit run incident_app.py \
       --server.port=8501 \
       --server.address=0.0.0.0 \
       --server.headless=true \
       --browser.gatherUsageStats=false"]
