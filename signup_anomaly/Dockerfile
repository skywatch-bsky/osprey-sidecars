# syntax=docker/dockerfile:1
FROM python:3.14-slim

WORKDIR /app

COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/

COPY pyproject.toml uv.lock /app/

RUN mkdir -p /app/src/signup_anomaly && \
    touch /app/src/signup_anomaly/__init__.py && \
    uv sync --locked --no-dev --python=$(which python3.14) && \
    uv cache clean

COPY src/ /app/src/

CMD [".venv/bin/python", "-m", "signup_anomaly.main"]
