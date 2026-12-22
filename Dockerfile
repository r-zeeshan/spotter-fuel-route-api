FROM python:3.13-slim
COPY --from=ghcr.io/astral-sh/uv:0.9 /uv /bin/uv
WORKDIR /app
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1

COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev

COPY . .
# Bake the station table into the image. DEBUG applies to this step only, which needs no secret.
RUN DJANGO_DEBUG=1 python manage.py migrate --noinput && DJANGO_DEBUG=1 python manage.py import_stations

# One worker, so every request shares the in-process cache.
CMD ["sh", "-c", "exec gunicorn config.wsgi --bind 0.0.0.0:${PORT:-8000} --workers 1 --threads 4 --timeout 60 --access-logfile -"]
