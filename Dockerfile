FROM python:3.12.8-slim-bookworm
WORKDIR /app
RUN pip install --no-cache-dir uv==0.12.5
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY src src
COPY migrations migrations
COPY alembic.ini ./
RUN uv sync --frozen --no-dev && useradd --create-home blog
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1
USER blog
CMD ["hypercorn","--bind","0.0.0.0:8000","blog_service.sis4.entry:app()"]
