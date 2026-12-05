ARG PYTHON_VERSION=3.12.0
FROM python:${PYTHON_VERSION}-slim AS base

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1

WORKDIR /app

ARG UID=10001
RUN adduser \
    --disabled-password \
    --gecos "" \
    --home "/nonexistent" \
    --shell "/sbin/nologin" \
    --no-create-home \
    --uid "${UID}" \
    appuser

COPY requirements.txt .
RUN --mount=type=cache,target=/root/.cache/pip \
    pip install --no-cache-dir -r requirements.txt

USER appuser
COPY --chown=appuser:appuser . .

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=10s --start-period=10s --retries=3 \
    CMD python -c "import httpx; httpx.get('http://localhost:8000/readyz', timeout=10.0).raise_for_status()"

# One worker per container — scale with replicas/HPA, not uvicorn workers.
# compose.yaml overrides this to --workers 2 for local single-container use.
CMD ["uvicorn", "app.main:app", "--host=0.0.0.0", "--port=8000", "--workers=1"]
