# syntax=docker/dockerfile:1

# Образ сервиса закупок. Из него запускаются и Django (runserver), и Celery-воркер:
# команды заданы в docker-compose.yml. Зависимости ставятся через uv по uv.lock
# в отдельное окружение /opt/venv, поэтому в образ не попадают ни uv, ни .venv проекта.

FROM python:3.14-slim

# uv той же версии, что и в локальном окружении разработчика
COPY --from=ghcr.io/astral-sh/uv:0.14.0 /uv /uvx /bin/

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH="/opt/venv/bin:$PATH"

WORKDIR /app

# Сначала манифесты: слой с зависимостями пересобирается только при изменении pyproject.toml или uv.lock
COPY pyproject.toml uv.lock .python-version ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-install-project

# Код проекта; лишние файлы перечислены в .dockerignore
COPY . .

# Непривилегированный пользователь; /app/db — каталог для файла SQLite (в compose туда монтируется том)
RUN useradd --create-home --uid 1000 app \
    && mkdir -p /app/db \
    && chown app:app /app/db

USER app

EXPOSE 8000

# Сервер разработки; воркер переопределяет команду в docker-compose.yml
CMD ["python", "manage.py", "runserver", "0.0.0.0:8000"]
