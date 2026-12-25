# API, worker and enterprise simulator share one image. The command decides which one runs.
FROM python:3.13-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.9 /uv /bin/uv
ENV UV_LINK_MODE=copy UV_PROJECT_ENVIRONMENT=/srv/venv
WORKDIR /srv/backend
COPY backend/pyproject.toml backend/uv.lock ./
RUN uv sync --frozen --no-dev
# The search models are part of the image, so a start never depends on a download.
# Only what the download needs, so that other code changes do not repeat it.
COPY backend/app/__init__.py app/
COPY backend/app/core/__init__.py backend/app/core/config.py app/core/
COPY backend/app/adapters/__init__.py backend/app/adapters/models.py app/adapters/
COPY backend/scripts/fetch_models.py scripts/
RUN PYTHONPATH=. APP_MODEL_CACHE=/srv/models /srv/venv/bin/python scripts/fetch_models.py && chmod -R a+rX /srv/models

FROM python:3.13-slim
RUN useradd --uid 10001 --no-create-home support
ENV PATH=/srv/venv/bin:$PATH PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    APP_MODEL_CACHE=/srv/models HF_HUB_OFFLINE=1
WORKDIR /srv/backend
COPY --from=build /srv/venv /srv/venv
COPY --from=build /srv/models /srv/models
COPY backend/ .
COPY demo /srv/demo
COPY evals/reports /srv/evals/reports
USER support
EXPOSE 8010
CMD ["uvicorn", "app.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8010", "--no-access-log"]
