"""
Конфигурация Celery для проекта purchases.

Задачи описаны в api/tasks.py: send_email (отправка писем) и do_import (импорт прайса).
По умолчанию задачи выполняются синхронно (CELERY_TASK_ALWAYS_EAGER=1 в settings.py):
для разработки и тестов брокер и воркер не нужны.
Чтобы включить настоящую очередь через Redis, задайте CELERY_TASK_ALWAYS_EAGER=0
и запустите воркер: .venv/bin/celery -A purchases worker -l info
"""

import os

from celery import Celery

# Тот же модуль настроек, что использует manage.py
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'purchases.settings')

app = Celery('purchases')

# Настройки Celery читаются из settings.py (переменные с префиксом CELERY_)
app.config_from_object('django.conf:settings', namespace='CELERY')

# Ищем задачи в модулях tasks.py установленных приложений (api/tasks.py)
app.autodiscover_tasks()
