# syntax=docker/dockerfile:1
# Build:  docker build --build-arg VERSION=v0 -t school-selection:v0 .
# Run:    docker run -p 8501:8501 -v school-data:/app/DataFiles school-selection:v0   (or just: docker compose up)

# ---- builder: resolve the hash-pinned lockfile into /app/.venv with Poetry (Poetry itself stays out of the final image)
FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016 AS builder
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1 POETRY_NO_INTERACTION=1
RUN pip install poetry==2.5.2  # keep in step with render.yaml and .github/workflows/tests.yaml
WORKDIR /app
COPY pyproject.toml poetry.lock poetry.toml ./
RUN poetry install --only main --no-root

# ---- runtime: the virtualenv and app code only, run as a non-root user
FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016
ENV PATH=/app/.venv/bin:$PATH PYTHONUNBUFFERED=1
RUN useradd --create-home app
WORKDIR /app
COPY --from=builder /app/.venv .venv
COPY *.py ./
# DataFiles/ holds the SQLite cache; mount a named volume here so it survives across containers.
# A fresh named volume copies this directory's ownership, so the non-root user can write to it.
RUN mkdir DataFiles && chown app:app DataFiles
USER app
EXPOSE 8501
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --start-interval=2s \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://localhost:8501/_stcore/health', timeout=4)"]

# The version goes last so a new release number doesn't invalidate the cached layers above
ARG VERSION=dev
LABEL org.opencontainers.image.title="school-selection" \
      org.opencontainers.image.source="https://github.com/inspectorG4dget/school-selection" \
      org.opencontainers.image.version="$VERSION"
ENV APP_VERSION=$VERSION
CMD ["streamlit", "run", "app.py", "--server.address=0.0.0.0", "--server.headless=true", "--browser.gatherUsageStats=false"]
