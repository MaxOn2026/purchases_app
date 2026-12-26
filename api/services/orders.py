import smtplib

from django.conf import settings
from django.db import transaction
from django.db.models import F

from api.models import STATE_CHOICES, ProductInfo
from api.tasks import send_email


class OrderFailed(Exception):
    """Заказ нельзя подтвердить. Текст сообщения передаётся клиенту как есть."""


def _format_address(contact):
    """Адрес доставки одной строкой для писем."""
    parts = [contact.city, f'ул. {contact.street}']
    if contact.house:
        parts.append(f'дом {contact.house}')
    if contact.structure:
        parts.append(f'корп. {contact.structure}')
    if contact.building:
        parts.append(f'стр. {contact.building}')
    if contact.apartment:
        parts.append(f'кв. {contact.apartment}')
    return ', '.join(parts)


def _format_item_line(item):
    """Строка позиции: название, количество, цена и сумма."""
    return (
        f'{item.product_info.product.name} — {item.quantity} шт. × {item.product_info.price} '
        f'= {item.quantity * item.product_info.price}'
    )


def _send_order_emails(order_id, customer_email, customer_text, invoice_text):
    """
    Письмо клиенту и накладная администратору.
    Возвращает список текстов ошибок отправки; заказ при этом уже подтверждён и не откатывается.
    Второе письмо отправляется, даже если первое не ушло.
    """
    errors = []
    try:
        send_email.delay(
            subject=f'Подтверждение заказа №{order_id}',
            message=customer_text,
            from_email=None,
            recipient_list=[customer_email],
        )
    except (smtplib.SMTPException, OSError) as e:
        errors.append(f'Письмо клиенту не отправлено: {e}')
    try:
        send_email.delay(
            subject=f'Накладная по заказу №{order_id}',
            message=invoice_text,
            from_email=None,
            recipient_list=[settings.ADMIN_EMAIL],
        )
    except (smtplib.SMTPException, OSError) as e:
        errors.append(f'Накладная администратору не отправлена: {e}')
    return errors


def confirm_order(basket, contact):
    """
    Подтверждает корзину: проверяет остатки, списывает их, переводит заказ в статус new
    и привязывает адрес доставки. Письма отправляются после коммита.

    basket — Order со state='basket' текущего пользователя, contact — его Contact.
    Возвращает кортеж (basket, mail_errors): mail_errors — список ошибок отправки писем.
    Бросает OrderFailed с понятным текстом, если заказ нельзя подтвердить.
    """
    with transaction.atomic():
        items = list(basket.ordered_items.select_related('product_info__product', 'product_info__shop'))
        if not items:
            raise OrderFailed('Корзина пуста')

        # Блокируем строки товаров до конца транзакции, чтобы параллельные заказы не превысили остаток.
        # Блокировка без select_related и с сортировкой по id: одинаковый порядок защищает от дедлоков.
        product_ids = sorted(item.product_info_id for item in items)
        locked = {
            info.id: info
            for info in ProductInfo.objects.select_for_update().filter(id__in=product_ids).order_by('id')
        }

        for item in items:
            info = locked[item.product_info_id]
            if item.quantity > info.quantity:
                raise OrderFailed(
                    f'Недостаточно товара «{item.product_info.product.name}»: доступно {info.quantity}'
                )

        # Списываем остатки атомарным UPDATE с выражением F, а не через Python-вычисления
        for item in items:
            ProductInfo.objects.filter(id=item.product_info_id).update(quantity=F('quantity') - item.quantity)

        basket.state = 'new'
        basket.contact = contact
        basket.save(update_fields=['state', 'contact'])

        # Тексты писем собираем здесь, пока данные загружены: в callback обращаться к БД не нужно
        total = sum(item.quantity * item.product_info.price for item in items)
        address = _format_address(contact)
        customer_text = (
            f'Заказ №{basket.id} подтверждён.\n\n'
            + '\n'.join(_format_item_line(item) for item in items)
            + f'\n\nИтого: {total}\nАдрес доставки: {address}\n'
        )

        # Накладная группирует позиции по магазинам, чтобы поставщик видел свою часть заказа
        shop_items = {}
        for item in items:
            shop_items.setdefault(item.product_info.shop.name, []).append(item)
        invoice_parts = []
        for shop_name, shop_list in shop_items.items():
            invoice_parts.append(f'Магазин: {shop_name}')
            invoice_parts.extend(_format_item_line(item) for item in shop_list)
            invoice_parts.append('')
        invoice_text = (
            f'Заказ №{basket.id}, покупатель: {basket.user.email}\n'
            f'Адрес доставки: {address}\n'
            f'Телефон: {contact.phone}\n\n'
            + '\n'.join(invoice_parts)
            + f'\nИтого: {total}\n'
        )

    # Письма отправляем после выхода из atomic(): заказ уже закоммичен, ошибка почты его не откатывает
    mail_errors = _send_order_emails(basket.id, basket.user.email, customer_text, invoice_text)
    return basket, mail_errors


def _format_state_change(order_id, old_state, new_state):
    """Текст письма о смене статуса: старый и новый статус по-русски."""
    states = dict(STATE_CHOICES)
    old_display = states.get(old_state, old_state)
    new_display = states.get(new_state, new_state)
    return f'Статус заказа №{order_id} изменён: «{old_display}» → «{new_display}».\n'


def notify_state_changed(order, old_state, new_state):
    """
    Письмо клиенту о смене статуса заказа.
    Возвращает список ошибок отправки: статус уже изменён, ошибка почты его не откатывает.
    """
    if old_state == new_state:
        return []
    try:
        send_email.delay(
            subject=f'Статус заказа №{order.id} изменён',
            message=_format_state_change(order.id, old_state, new_state),
            from_email=None,
            recipient_list=[order.user.email],
        )
    except (smtplib.SMTPException, OSError) as e:
        return [f'Письмо клиенту не отправлено: {e}']
    return []


def change_order_state(order, new_state):
    """Меняет статус заказа и уведомляет клиента письмом. Возвращает список ошибок отправки."""
    old_state = order.state
    if old_state == new_state:
        return []
    order.state = new_state
    order.save(update_fields=['state'])
    return notify_state_changed(order, old_state, new_state)
