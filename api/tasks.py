"""Фоновые задачи Celery: отправка писем и импорт прайса из админки."""

import yaml
from celery import shared_task
from django.core.mail import send_mail

from api.models import Shop
from api.services.import_data import import_shop_data


@shared_task
def send_email(subject, message, recipient_list, from_email=None):
    """
    Отправка письма через очередь Celery (обёртка над django.core.mail.send_mail).

    В eager-режиме (по умолчанию) ошибки SMTP доходят до вызывающего кода,
    как при обычном вызове send_mail; при работе через брокер они остаются
    в логе воркера.
    """
    return send_mail(
        subject=subject,
        message=message,
        from_email=from_email,
        recipient_list=recipient_list,
    )


@shared_task
def do_import(shop_id, yaml_text):
    """
    Импорт прайса магазина из текста YAML.

    Возвращает словарь с количеством категорий и товаров и списком предупреждений.
    Текст YAML передаётся строкой: файл из админки не сохраняется на диск,
    а воркер может работать в другом процессе или на другом хосте.
    """
    shop = Shop.objects.get(pk=shop_id)
    data = yaml.safe_load(yaml_text)
    result = import_shop_data(data, shop)
    return {
        'categories': result.categories,
        'goods': result.goods,
        'warnings': result.warnings,
    }
