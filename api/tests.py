import io
import os
import smtplib
import tempfile
from unittest.mock import patch

import yaml
from django.conf import settings
from django.contrib import admin
from django.core import mail
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import Client, TestCase
from django.urls import reverse
from django_rest_passwordreset.models import ResetPasswordToken
from rest_framework.request import Request
from rest_framework.test import APIRequestFactory, force_authenticate

from api.models import (
    Category, ConfirmEmailToken, Contact, Order, OrderItem, Parameter, Product, ProductInfo, ProductParameter, Shop, User,
)
from api.permissions import IsAdminOrReadOnly, IsShop
from api.serializers import (
    BasketItemSerializer, OrderConfirmSerializer, OrderDetailSerializer,
    OrderItemSerializer, OrderListSerializer, OrderStateSerializer,
)
from api.services.export_data import dump_shop_data, export_shop_data
from api.services.import_data import import_shop_data
from api.tasks import do_import, send_email


class LoginTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(email='buyer@example.com', password='StrongPass123', is_active=True)

    def test_login_returns_tokens(self):
        response = self.client.post(
            reverse('api:login'),
            {'email': 'buyer@example.com', 'password': 'StrongPass123'},
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn('access', response.json())
        self.assertIn('refresh', response.json())

    def test_login_wrong_password_returns_401(self):
        response = self.client.post(
            reverse('api:login'),
            {'email': 'buyer@example.com', 'password': 'wrong'},
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 401)


class RegisterTest(TestCase):
    def test_register_creates_inactive_user_and_sends_token(self):
        response = self.client.post(
            reverse('api:register'),
            {
                'first_name': 'Ivan',
                'last_name': 'Petrov',
                'email': 'ivan@example.com',
                'password': 'StrongPass123!',
            },
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 201)
        user = User.objects.get(email='ivan@example.com')
        self.assertFalse(user.is_active)
        self.assertTrue(ConfirmEmailToken.objects.filter(user=user).exists())
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ['ivan@example.com'])


class ConfirmEmailTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(email='ivan@example.com', password='StrongPass123!', is_active=False)
        self.token = ConfirmEmailToken.objects.create(user=self.user)

    def test_valid_token_activates_user(self):
        response = self.client.post(
            reverse('api:confirm_email'),
            {'email': 'ivan@example.com', 'token': self.token.key},
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 200)
        self.user.refresh_from_db()
        self.assertTrue(self.user.is_active)
        self.assertFalse(ConfirmEmailToken.objects.filter(user=self.user).exists())

    def test_wrong_token_returns_400(self):
        response = self.client.post(
            reverse('api:confirm_email'),
            {'email': 'ivan@example.com', 'token': 'wrong'},
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 400)
        self.user.refresh_from_db()
        self.assertFalse(self.user.is_active)


class PasswordResetTest(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user(email='buyer@example.com', password='OldPass12345', is_active=True)

    def test_reset_request_sends_email_with_token(self):
        response = self.client.post(
            reverse('password_reset:reset-password-request'),
            {'email': 'buyer@example.com'},
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 200)
        token = ResetPasswordToken.objects.get(user=self.user)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ['buyer@example.com'])
        self.assertIn(token.key, mail.outbox[0].body)

    def test_reset_confirm_changes_password_and_allows_login(self):
        self.client.post(
            reverse('password_reset:reset-password-request'),
            {'email': 'buyer@example.com'},
            content_type='application/json',
        )
        token = ResetPasswordToken.objects.get(user=self.user)

        response = self.client.post(
            reverse('password_reset:reset-password-confirm'),
            {'token': token.key, 'password': 'NewPass67890'},
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 200)

        login = self.client.post(
            reverse('api:login'),
            {'email': 'buyer@example.com', 'password': 'NewPass67890'},
            content_type='application/json',
        )
        self.assertEqual(login.status_code, 200)

    def test_validate_token_accepts_valid_token(self):
        self.client.post(
            reverse('password_reset:reset-password-request'),
            {'email': 'buyer@example.com'},
            content_type='application/json',
        )
        token = ResetPasswordToken.objects.get(user=self.user)

        response = self.client.post(
            reverse('password_reset:reset-password-validate'),
            {'token': token.key},
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['status'], 'OK')

    def test_validate_token_rejects_unknown_token(self):
        response = self.client.post(
            reverse('password_reset:reset-password-validate'),
            {'token': 'unknown-token'},
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 404)

    def test_reset_request_for_unknown_email_sends_nothing(self):
        response = self.client.post(
            reverse('password_reset:reset-password-request'),
            {'email': 'nobody@example.com'},
            content_type='application/json',
        )
        self.assertIn(response.status_code, (200, 400))
        self.assertEqual(len(mail.outbox), 0)

    def test_reset_request_is_throttled_after_limit(self):
        for _ in range(3):
            self.client.post(
                reverse('password_reset:reset-password-request'),
                {'email': 'buyer@example.com'},
                content_type='application/json',
            )
        response = self.client.post(
            reverse('password_reset:reset-password-request'),
            {'email': 'buyer@example.com'},
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 429)


class IsShopPermissionTest(TestCase):
    def setUp(self):
        self.factory = APIRequestFactory()
        self.shop_user = User.objects.create_user(
            email='shop@example.com', password='StrongPass123!', is_active=True, type='shop',
        )
        self.buyer_user = User.objects.create_user(
            email='buyer@example.com', password='StrongPass123!', is_active=True, type='buyer',
        )

    def _make_request(self, user=None):
        django_request = self.factory.get('/')
        if user is not None:
            force_authenticate(django_request, user=user)
        return Request(django_request)

    def test_anonymous_user_is_denied(self):
        request = self._make_request()
        self.assertFalse(IsShop().has_permission(request, None))

    def test_buyer_is_denied(self):
        request = self._make_request(self.buyer_user)
        self.assertFalse(IsShop().has_permission(request, None))

    def test_shop_is_allowed(self):
        request = self._make_request(self.shop_user)
        self.assertTrue(IsShop().has_permission(request, None))


class IsAdminOrReadOnlyPermissionTest(TestCase):
    def setUp(self):
        self.factory = APIRequestFactory()
        self.buyer_user = User.objects.create_user(
            email='buyer@example.com', password='StrongPass123!', is_active=True, type='buyer',
        )
        self.admin_user = User.objects.create_user(
            email='admin@example.com', password='StrongPass123!', is_active=True, type='buyer', is_staff=True,
        )

    def _make_request(self, method, user=None):
        django_request = getattr(self.factory, method)('/')
        if user is not None:
            force_authenticate(django_request, user=user)
        return Request(django_request)

    def test_anonymous_user_is_denied(self):
        request = self._make_request('get')
        self.assertFalse(IsAdminOrReadOnly().has_permission(request, None))

    def test_buyer_can_read(self):
        request = self._make_request('get', self.buyer_user)
        self.assertTrue(IsAdminOrReadOnly().has_permission(request, None))

    def test_buyer_cannot_change(self):
        request = self._make_request('patch', self.buyer_user)
        self.assertFalse(IsAdminOrReadOnly().has_permission(request, None))

    def test_admin_can_change(self):
        request = self._make_request('patch', self.admin_user)
        self.assertTrue(IsAdminOrReadOnly().has_permission(request, None))


class ProductCatalogTest(TestCase):
    def setUp(self):
        self.buyer = User.objects.create_user(email='buyer@example.com', password='StrongPass123!', is_active=True)
        self.shop_a = Shop.objects.create(name='Shop A')
        self.shop_b = Shop.objects.create(name='Shop B')
        self.category = Category.objects.create(name='Phones')
        self.product = Product.objects.create(name='Galaxy', category=self.category)
        self.info_a = ProductInfo.objects.create(
            product=self.product, shop=self.shop_a, external_id=1, model='S24',
            quantity=5, price=100, price_rrc=120,
        )
        self.info_b = ProductInfo.objects.create(
            product=self.product, shop=self.shop_b, external_id=2, model='S24',
            quantity=3, price=90, price_rrc=120,
        )
        parameter = Parameter.objects.create(name='Color')
        ProductParameter.objects.create(product_info=self.info_a, parameter=parameter, value='Black')
        self.client.force_login(self.buyer)

    def test_list_requires_authentication(self):
        self.client.logout()
        response = self.client.get(reverse('api:product-list'))
        self.assertEqual(response.status_code, 401)

    def test_list_returns_all_offers(self):
        response = self.client.get(reverse('api:product-list'))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.json()), 2)

    def test_detail_includes_parameters(self):
        response = self.client.get(reverse('api:product-detail', args=[self.info_a.id]))
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data['name'], 'Galaxy')
        self.assertEqual(data['shop'], 'Shop A')
        self.assertEqual(data['parameters'], [{'name': 'Color', 'value': 'Black'}])

    def test_filter_by_shop(self):
        response = self.client.get(reverse('api:product-list'), {'shop': self.shop_b.id})
        results = response.json()
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]['shop'], 'Shop B')

    def test_search_by_name(self):
        response = self.client.get(reverse('api:product-list'), {'search': 'Galaxy'})
        self.assertEqual(len(response.json()), 2)
        response = self.client.get(reverse('api:product-list'), {'search': 'Nokia'})
        self.assertEqual(len(response.json()), 0)


class SupplierEndpointsTest(TestCase):
    def setUp(self):
        self.supplier = User.objects.create_user(
            email='supplier@example.com', password='StrongPass123!', is_active=True, type='shop',
        )
        self.shop = Shop.objects.create(name='Shop A', user=self.supplier)
        self.buyer = User.objects.create_user(
            email='buyer@example.com', password='StrongPass123!', is_active=True, type='buyer',
        )
        self.client.force_login(self.supplier)

    def test_supplier_can_toggle_shop_state(self):
        response = self.client.patch(
            reverse('api:shop_state'), {'state': False}, content_type='application/json',
        )
        self.assertEqual(response.status_code, 200)
        self.shop.refresh_from_db()
        self.assertFalse(self.shop.state)

    def test_buyer_cannot_toggle_shop_state(self):
        self.client.force_login(self.buyer)
        response = self.client.patch(
            reverse('api:shop_state'), {'state': False}, content_type='application/json',
        )
        self.assertEqual(response.status_code, 403)
        self.shop.refresh_from_db()
        self.assertTrue(self.shop.state)

    def test_supplier_without_shop_gets_error(self):
        orphan = User.objects.create_user(
            email='orphan@example.com', password='StrongPass123!', is_active=True, type='shop',
        )
        self.client.force_login(orphan)
        response = self.client.patch(
            reverse('api:shop_state'), {'state': False}, content_type='application/json',
        )
        self.assertEqual(response.status_code, 400)

    def test_supplier_uploads_price_file(self):
        yaml_content = (
            b'shop: Shop A\n'
            b'categories:\n'
            b'  - id: 1\n'
            b'    name: Phones\n'
            b'goods:\n'
            b'  - id: 10\n'
            b'    category: 1\n'
            b'    name: Galaxy\n'
            b'    price: 100\n'
            b'    price_rrc: 120\n'
            b'    quantity: 5\n'
        )
        upload = SimpleUploadedFile('price.yaml', yaml_content, content_type='application/x-yaml')
        response = self.client.post(reverse('api:shop_price'), {'file': upload})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['goods'], 1)
        self.assertTrue(ProductInfo.objects.filter(shop=self.shop, external_id=10).exists())

    def test_upload_without_file_returns_400(self):
        response = self.client.post(reverse('api:shop_price'), {})
        self.assertEqual(response.status_code, 400)

    def test_upload_with_invalid_yaml_returns_400(self):
        upload = SimpleUploadedFile('bad.yaml', b'shop: [unclosed', content_type='application/x-yaml')
        response = self.client.post(reverse('api:shop_price'), {'file': upload})
        self.assertEqual(response.status_code, 400)

    def test_orders_show_only_own_shop_items(self):
        category = Category.objects.create(name='Phones')
        product = Product.objects.create(name='Galaxy', category=category)
        other_shop = Shop.objects.create(name='Shop B')
        mine = ProductInfo.objects.create(
            product=product, shop=self.shop, external_id=1, quantity=5, price=100, price_rrc=120,
        )
        theirs = ProductInfo.objects.create(
            product=product, shop=other_shop, external_id=2, quantity=5, price=90, price_rrc=120,
        )
        order = Order.objects.create(user=self.buyer, state='new')
        OrderItem.objects.create(order=order, product_info=mine, quantity=2)
        OrderItem.objects.create(order=order, product_info=theirs, quantity=3)
        Order.objects.create(user=self.buyer, state='basket')

        response = self.client.get(reverse('api:shop_orders'))
        self.assertEqual(response.status_code, 200)
        orders = response.json()
        self.assertEqual(len(orders), 1)
        self.assertEqual(orders[0]['id'], order.id)
        self.assertEqual(len(orders[0]['items']), 1)
        self.assertEqual(orders[0]['items'][0]['quantity'], 2)

    def test_buyer_cannot_see_shop_orders(self):
        self.client.force_login(self.buyer)
        response = self.client.get(reverse('api:shop_orders'))
        self.assertEqual(response.status_code, 403)


class BasketTest(TestCase):
    def setUp(self):
        self.buyer = User.objects.create_user(
            email='buyer@example.com', password='StrongPass123!', is_active=True, type='buyer',
        )
        self.other_buyer = User.objects.create_user(
            email='other@example.com', password='StrongPass123!', is_active=True, type='buyer',
        )
        shop = Shop.objects.create(name='Shop A')
        category = Category.objects.create(name='Phones')
        product = Product.objects.create(name='Galaxy', category=category)
        self.info = ProductInfo.objects.create(
            product=product, shop=shop, external_id=1, quantity=5, price=100, price_rrc=120,
        )
        self.client.force_login(self.buyer)

    def _add(self, quantity):
        return self.client.post(
            reverse('api:basket'),
            {'product_info': self.info.id, 'quantity': quantity},
            content_type='application/json',
        )

    def test_add_creates_basket_and_item(self):
        response = self._add(2)
        self.assertEqual(response.status_code, 201)
        basket = Order.objects.get(user=self.buyer, state='basket')
        self.assertEqual(basket.ordered_items.get().quantity, 2)

    def test_add_same_product_increases_quantity(self):
        self._add(2)
        self._add(1)
        item = OrderItem.objects.get(product_info=self.info)
        self.assertEqual(item.quantity, 3)
        self.assertEqual(Order.objects.filter(user=self.buyer, state='basket').count(), 1)

    def test_add_more_than_stock_returns_400(self):
        response = self._add(6)
        self.assertEqual(response.status_code, 400)
        self.assertFalse(OrderItem.objects.exists())

    def test_add_sum_over_stock_returns_400(self):
        self._add(4)
        response = self._add(2)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(OrderItem.objects.get(product_info=self.info).quantity, 4)

    def test_get_returns_basket_items(self):
        self._add(2)
        response = self.client.get(reverse('api:basket'))
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(len(data), 1)
        self.assertEqual(data[0]['name'], 'Galaxy')
        self.assertEqual(data[0]['quantity'], 2)

    def test_patch_changes_quantity(self):
        self._add(1)
        item = OrderItem.objects.get(product_info=self.info)
        response = self.client.patch(
            reverse('api:basket_item', args=[item.id]), {'quantity': 4}, content_type='application/json',
        )
        self.assertEqual(response.status_code, 200)
        item.refresh_from_db()
        self.assertEqual(item.quantity, 4)

    def test_patch_over_stock_returns_400(self):
        self._add(1)
        item = OrderItem.objects.get(product_info=self.info)
        response = self.client.patch(
            reverse('api:basket_item', args=[item.id]), {'quantity': 9}, content_type='application/json',
        )
        self.assertEqual(response.status_code, 400)

    def test_delete_removes_item(self):
        self._add(1)
        item = OrderItem.objects.get(product_info=self.info)
        response = self.client.delete(reverse('api:basket_item', args=[item.id]))
        self.assertEqual(response.status_code, 204)
        self.assertFalse(OrderItem.objects.filter(id=item.id).exists())

    def test_cannot_modify_other_users_item(self):
        self._add(1)
        item = OrderItem.objects.get(product_info=self.info)
        self.client.force_login(self.other_buyer)
        response = self.client.patch(
            reverse('api:basket_item', args=[item.id]), {'quantity': 2}, content_type='application/json',
        )
        self.assertEqual(response.status_code, 404)
        response = self.client.delete(reverse('api:basket_item', args=[item.id]))
        self.assertEqual(response.status_code, 404)
        self.assertTrue(OrderItem.objects.filter(id=item.id).exists())


class ContactTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            email='buyer@example.com', password='StrongPass123!', is_active=True, type='buyer',
        )
        self.other = User.objects.create_user(
            email='other@example.com', password='StrongPass123!', is_active=True, type='buyer',
        )
        self.client.force_login(self.user)
        self.payload = {
            'first_name': 'Ivan', 'last_name': 'Petrov', 'email': 'ivan@example.com',
            'city': 'Moscow', 'street': 'Lenina', 'house': '1', 'phone': '+70000000000',
        }

    def test_create_binds_contact_to_current_user(self):
        response = self.client.post(reverse('api:contact-list'), self.payload, content_type='application/json')
        self.assertEqual(response.status_code, 201)
        contact = Contact.objects.get()
        self.assertEqual(contact.user, self.user)
        self.assertEqual(contact.email, 'ivan@example.com')

    def test_create_ignores_user_from_body(self):
        payload = {**self.payload, 'user': self.other.id}
        self.client.post(reverse('api:contact-list'), payload, content_type='application/json')
        self.assertEqual(Contact.objects.get().user, self.user)

    def test_list_shows_only_own_contacts(self):
        Contact.objects.create(user=self.user, **self.payload)
        Contact.objects.create(user=self.other, **self.payload)
        response = self.client.get(reverse('api:contact-list'))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.json()), 1)

    def test_delete_own_contact(self):
        contact = Contact.objects.create(user=self.user, **self.payload)
        response = self.client.delete(reverse('api:contact-detail', args=[contact.id]))
        self.assertEqual(response.status_code, 204)
        self.assertFalse(Contact.objects.filter(id=contact.id).exists())

    def test_cannot_delete_other_users_contact(self):
        contact = Contact.objects.create(user=self.other, **self.payload)
        response = self.client.delete(reverse('api:contact-detail', args=[contact.id]))
        self.assertEqual(response.status_code, 404)
        self.assertTrue(Contact.objects.filter(id=contact.id).exists())


class ContactDeleteTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            email='buyer@example.com', password='StrongPass123!', is_active=True, type='buyer',
        )
        self.contact = Contact.objects.create(
            user=self.user, first_name='Ivan', last_name='Petrov', email='ivan@example.com',
            city='Moscow', street='Lenina', house='1', phone='+70000000000',
        )
        shop = Shop.objects.create(name='Shop A')
        category = Category.objects.create(name='Phones')
        product = Product.objects.create(name='Galaxy', category=category)
        self.info = ProductInfo.objects.create(
            product=product, shop=shop, external_id=1, quantity=5, price=100, price_rrc=120,
        )
        self.client.force_login(self.user)

    def test_delete_contact_keeps_order_and_clears_contact(self):
        # Заказ с адресом должен пережить удаление адреса (on_delete=SET_NULL)
        order = Order.objects.create(user=self.user, state='new', contact=self.contact)
        OrderItem.objects.create(order=order, product_info=self.info, quantity=1)
        response = self.client.delete(reverse('api:contact-detail', args=[self.contact.id]))
        self.assertEqual(response.status_code, 204)
        self.assertFalse(Contact.objects.filter(id=self.contact.id).exists())
        order.refresh_from_db()
        self.assertIsNone(order.contact)
        self.assertEqual(order.ordered_items.count(), 1)


class OrderItemSerializerTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            email='buyer@example.com', password='StrongPass123!', is_active=True, type='buyer',
        )
        shop = Shop.objects.create(name='Shop A')
        category = Category.objects.create(name='Phones')
        product = Product.objects.create(name='Galaxy', category=category)
        self.info = ProductInfo.objects.create(
            product=product, shop=shop, external_id=1, quantity=5, price=100, price_rrc=120,
        )
        self.order = Order.objects.create(user=self.user, state='new')
        self.item = OrderItem.objects.create(order=self.order, product_info=self.info, quantity=3)

    def test_order_item_fields_and_sum(self):
        data = OrderItemSerializer(self.item).data
        self.assertEqual(data['name'], 'Galaxy')
        self.assertEqual(data['shop'], 'Shop A')
        self.assertEqual(data['price'], 100)
        self.assertEqual(data['quantity'], 3)
        self.assertEqual(data['sum'], 300)

    def test_basket_item_has_product_info_and_sum(self):
        data = BasketItemSerializer(self.item).data
        self.assertEqual(data['product_info'], self.info.id)
        self.assertEqual(data['sum'], 300)


class OrderConfirmSerializerTest(TestCase):
    def setUp(self):
        self.factory = APIRequestFactory()
        self.user = User.objects.create_user(
            email='buyer@example.com', password='StrongPass123!', is_active=True, type='buyer',
        )
        self.other = User.objects.create_user(
            email='other@example.com', password='StrongPass123!', is_active=True, type='buyer',
        )
        shop = Shop.objects.create(name='Shop A')
        category = Category.objects.create(name='Phones')
        product = Product.objects.create(name='Galaxy', category=category)
        self.info = ProductInfo.objects.create(
            product=product, shop=shop, external_id=1, quantity=5, price=100, price_rrc=120,
        )
        self.basket = Order.objects.create(user=self.user, state='basket')
        OrderItem.objects.create(order=self.basket, product_info=self.info, quantity=2)
        self.contact = Contact.objects.create(
            user=self.user, first_name='Ivan', last_name='Petrov', email='ivan@example.com',
            city='Moscow', street='Lenina', house='1', phone='+70000000000',
        )
        self.other_contact = Contact.objects.create(
            user=self.other, first_name='Oleg', last_name='Sidorov', email='oleg@example.com',
            city='Kazan', street='Pushkina', house='2', phone='+71111111111',
        )

    def _validate(self, user, basket_id, contact_id):
        django_request = self.factory.post('/')
        force_authenticate(django_request, user=user)
        serializer = OrderConfirmSerializer(
            data={'basket_id': basket_id, 'contact_id': contact_id},
            context={'request': Request(django_request)},
        )
        return serializer.is_valid(), serializer

    def test_valid_data_passes(self):
        is_valid, serializer = self._validate(self.user, self.basket.id, self.contact.id)
        self.assertTrue(is_valid, serializer.errors)
        self.assertEqual(serializer.validated_data['basket'], self.basket)
        self.assertEqual(serializer.validated_data['contact'], self.contact)

    def test_empty_basket_is_rejected(self):
        self.basket.ordered_items.all().delete()
        is_valid, serializer = self._validate(self.user, self.basket.id, self.contact.id)
        self.assertFalse(is_valid)
        self.assertIn('basket_id', serializer.errors)

    def test_foreign_contact_is_rejected(self):
        is_valid, serializer = self._validate(self.user, self.basket.id, self.other_contact.id)
        self.assertFalse(is_valid)
        self.assertIn('contact_id', serializer.errors)

    def test_foreign_basket_is_rejected(self):
        is_valid, serializer = self._validate(self.other, self.basket.id, self.contact.id)
        self.assertFalse(is_valid)
        self.assertIn('basket_id', serializer.errors)

    def test_not_enough_stock_is_rejected(self):
        # Остаток уменьшился после добавления в корзину
        self.info.quantity = 1
        self.info.save(update_fields=['quantity'])
        is_valid, serializer = self._validate(self.user, self.basket.id, self.contact.id)
        self.assertFalse(is_valid)
        self.assertIn('basket_id', serializer.errors)
        self.assertIn('Galaxy', str(serializer.errors['basket_id']))


class OrderListSerializerTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            email='buyer@example.com', password='StrongPass123!', is_active=True, type='buyer',
        )
        shop = Shop.objects.create(name='Shop A')
        category = Category.objects.create(name='Phones')
        product = Product.objects.create(name='Galaxy', category=category)
        self.info = ProductInfo.objects.create(
            product=product, shop=shop, external_id=1, quantity=5, price=100, price_rrc=120,
        )
        self.order = Order.objects.create(user=self.user, state='new')
        OrderItem.objects.create(order=self.order, product_info=self.info, quantity=2)

    def test_list_fields_and_display_state(self):
        data = OrderListSerializer(self.order).data
        self.assertEqual(set(data), {'id', 'dt', 'state', 'total_price'})
        self.assertEqual(data['state'], 'Новый')
        self.assertEqual(data['total_price'], 200)

    def test_detail_contains_items_and_contact(self):
        contact = Contact.objects.create(
            user=self.user, first_name='Ivan', last_name='Petrov', email='ivan@example.com',
            city='Moscow', street='Lenina', house='1', phone='+70000000000',
        )
        self.order.contact = contact
        self.order.save(update_fields=['contact'])
        data = OrderDetailSerializer(self.order).data
        self.assertEqual(len(data['items']), 1)
        self.assertEqual(data['items'][0]['sum'], 200)
        self.assertEqual(data['contact']['city'], 'Moscow')


class OrderStateSerializerTest(TestCase):
    def test_valid_state_is_accepted(self):
        serializer = OrderStateSerializer(data={'state': 'sent'})
        self.assertTrue(serializer.is_valid(), serializer.errors)

    def test_basket_state_is_rejected(self):
        serializer = OrderStateSerializer(data={'state': 'basket'})
        self.assertFalse(serializer.is_valid())
        self.assertIn('state', serializer.errors)

    def test_unknown_state_is_rejected_with_russian_message(self):
        serializer = OrderStateSerializer(data={'state': 'unknown'})
        self.assertFalse(serializer.is_valid())
        self.assertIn('Недопустимый статус', str(serializer.errors['state']))
class OrderConfirmTest(TestCase):
    def setUp(self):
        self.buyer = User.objects.create_user(
            email='buyer@example.com', password='StrongPass123!', is_active=True, type='buyer',
        )
        self.other = User.objects.create_user(
            email='other@example.com', password='StrongPass123!', is_active=True, type='buyer',
        )
        shop = Shop.objects.create(name='Shop A')
        category = Category.objects.create(name='Phones')
        product = Product.objects.create(name='Galaxy', category=category)
        self.info = ProductInfo.objects.create(
            product=product, shop=shop, external_id=1, quantity=5, price=100, price_rrc=120,
        )
        self.contact = Contact.objects.create(
            user=self.buyer, first_name='Ivan', last_name='Petrov', email='ivan@example.com',
            city='Moscow', street='Lenina', house='1', phone='+70000000000',
        )
        self.basket = Order.objects.create(user=self.buyer, state='basket')
        OrderItem.objects.create(order=self.basket, product_info=self.info, quantity=2)
        self.client.force_login(self.buyer)

    def _confirm(self, basket_id, contact_id):
        return self.client.post(
            reverse('api:order'),
            {'basket_id': basket_id, 'contact_id': contact_id},
            content_type='application/json',
        )

    def test_confirm_sets_state_contact_and_decreases_stock(self):
        response = self._confirm(self.basket.id, self.contact.id)
        self.assertEqual(response.status_code, 201)
        self.basket.refresh_from_db()
        self.assertEqual(self.basket.state, 'new')
        self.assertEqual(self.basket.contact, self.contact)
        self.info.refresh_from_db()
        self.assertEqual(self.info.quantity, 3)
        self.assertEqual(response.json()['warnings'], [])

    def test_confirm_sends_customer_and_admin_emails(self):
        self._confirm(self.basket.id, self.contact.id)
        self.assertEqual(len(mail.outbox), 2)
        self.assertEqual(mail.outbox[0].to, ['buyer@example.com'])
        self.assertEqual(mail.outbox[1].to, [settings.ADMIN_EMAIL])

    def test_empty_basket_returns_400(self):
        self.basket.ordered_items.all().delete()
        response = self._confirm(self.basket.id, self.contact.id)
        self.assertEqual(response.status_code, 400)
        self.assertIn('error', response.json())

    def test_foreign_contact_returns_400(self):
        other_contact = Contact.objects.create(
            user=self.other, first_name='Oleg', last_name='Sidorov', email='oleg@example.com',
            city='Kazan', street='Pushkina', house='2', phone='+71111111111',
        )
        response = self._confirm(self.basket.id, other_contact.id)
        self.assertEqual(response.status_code, 400)
        self.basket.refresh_from_db()
        self.assertEqual(self.basket.state, 'basket')

    def test_not_enough_stock_returns_400_and_keeps_basket(self):
        self.info.quantity = 1
        self.info.save(update_fields=['quantity'])
        response = self._confirm(self.basket.id, self.contact.id)
        self.assertEqual(response.status_code, 400)
        self.assertIn('Galaxy', response.json()['error'])
        self.basket.refresh_from_db()
        self.assertEqual(self.basket.state, 'basket')
        self.info.refresh_from_db()
        self.assertEqual(self.info.quantity, 1)
        self.assertEqual(len(mail.outbox), 0)

    def test_mail_failure_keeps_order_and_returns_warnings(self):
        # Ошибка отправки не откатывает заказ; клиент получает список предупреждений
        with patch('api.tasks.send_mail', side_effect=smtplib.SMTPException('down')):
            response = self._confirm(self.basket.id, self.contact.id)
        self.assertEqual(response.status_code, 201)
        self.assertEqual(len(response.json()['warnings']), 2)
        self.basket.refresh_from_db()
        self.assertEqual(self.basket.state, 'new')

    def test_anonymous_user_is_denied(self):
        self.client.logout()
        response = self._confirm(self.basket.id, self.contact.id)
        self.assertEqual(response.status_code, 401)



class OrderListTest(TestCase):
    def setUp(self):
        self.buyer = User.objects.create_user(
            email='buyer@example.com', password='StrongPass123!', is_active=True, type='buyer',
        )
        self.other = User.objects.create_user(
            email='other@example.com', password='StrongPass123!', is_active=True, type='buyer',
        )
        shop = Shop.objects.create(name='Shop A')
        category = Category.objects.create(name='Phones')
        product = Product.objects.create(name='Galaxy', category=category)
        self.info = ProductInfo.objects.create(
            product=product, shop=shop, external_id=1, quantity=5, price=100, price_rrc=120,
        )
        Order.objects.create(user=self.buyer, state='basket')
        self.order = Order.objects.create(user=self.buyer, state='new')
        OrderItem.objects.create(order=self.order, product_info=self.info, quantity=2)
        Order.objects.create(user=self.other, state='new')
        self.client.force_login(self.buyer)

    def test_list_excludes_basket_and_other_users(self):
        response = self.client.get(reverse('api:order'))
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(len(data), 1)
        self.assertEqual(data[0]['id'], self.order.id)
        self.assertEqual(data[0]['state'], 'Новый')
        self.assertEqual(data[0]['total_price'], 200)

    def test_anonymous_user_is_denied(self):
        self.client.logout()
        response = self.client.get(reverse('api:order'))
        self.assertEqual(response.status_code, 401)


class OrderDetailTest(TestCase):
    def setUp(self):
        self.buyer = User.objects.create_user(
            email='buyer@example.com', password='StrongPass123!', is_active=True, type='buyer',
        )
        self.other = User.objects.create_user(
            email='other@example.com', password='StrongPass123!', is_active=True, type='buyer',
        )
        shop = Shop.objects.create(name='Shop A')
        category = Category.objects.create(name='Phones')
        product = Product.objects.create(name='Galaxy', category=category)
        self.info = ProductInfo.objects.create(
            product=product, shop=shop, external_id=1, quantity=5, price=100, price_rrc=120,
        )
        self.contact = Contact.objects.create(
            user=self.buyer, first_name='Ivan', last_name='Petrov', email='ivan@example.com',
            city='Moscow', street='Lenina', house='1', phone='+70000000000',
        )
        self.order = Order.objects.create(user=self.buyer, state='new', contact=self.contact)
        OrderItem.objects.create(order=self.order, product_info=self.info, quantity=2)
        self.foreign_order = Order.objects.create(user=self.other, state='new')
        self.client.force_login(self.buyer)

    def test_detail_returns_items_and_contact(self):
        response = self.client.get(reverse('api:order_detail', args=[self.order.id]))
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data['items'][0]['name'], 'Galaxy')
        self.assertEqual(data['items'][0]['sum'], 200)
        self.assertEqual(data['contact']['city'], 'Moscow')

    def test_foreign_order_returns_404(self):
        response = self.client.get(reverse('api:order_detail', args=[self.foreign_order.id]))
        self.assertEqual(response.status_code, 404)

    def test_basket_order_returns_404(self):
        basket = Order.objects.create(user=self.buyer, state='basket')
        response = self.client.get(reverse('api:order_detail', args=[basket.id]))
        self.assertEqual(response.status_code, 404)


class OrderStateTest(TestCase):
    def setUp(self):
        self.buyer = User.objects.create_user(
            email='buyer@example.com', password='StrongPass123!', is_active=True, type='buyer',
        )
        self.admin = User.objects.create_user(
            email='admin@example.com', password='StrongPass123!', is_active=True, type='buyer',
            is_staff=True,
        )
        self.order = Order.objects.create(user=self.buyer, state='new')

    def _patch(self, state):
        return self.client.patch(
            reverse('api:order_detail', args=[self.order.id]),
            {'state': state},
            content_type='application/json',
        )

    def test_buyer_cannot_change_state(self):
        self.client.force_login(self.buyer)
        response = self._patch('sent')
        self.assertEqual(response.status_code, 403)
        self.assertIn('Недостаточно прав', response.json()['detail'])
        self.order.refresh_from_db()
        self.assertEqual(self.order.state, 'new')

    def test_anonymous_cannot_change_state(self):
        response = self._patch('sent')
        self.assertEqual(response.status_code, 401)
        self.order.refresh_from_db()
        self.assertEqual(self.order.state, 'new')

    def test_admin_changes_state(self):
        self.client.force_login(self.admin)
        response = self._patch('sent')
        self.assertEqual(response.status_code, 200)
        self.order.refresh_from_db()
        self.assertEqual(self.order.state, 'sent')

    def test_admin_invalid_state_returns_400(self):
        self.client.force_login(self.admin)
        response = self._patch('basket')
        self.assertEqual(response.status_code, 400)
        self.order.refresh_from_db()
        self.assertEqual(self.order.state, 'new')


class OrderStateNotificationTest(TestCase):
    """Смена статуса администратором: письмо клиенту и предупреждения при сбое почты."""

    def setUp(self):
        self.buyer = User.objects.create_user(
            email='buyer@example.com', password='StrongPass123!', is_active=True, type='buyer',
        )
        self.admin = User.objects.create_user(
            email='admin@example.com', password='StrongPass123!', is_active=True, type='buyer',
            is_staff=True,
        )
        self.order = Order.objects.create(user=self.buyer, state='new')

    def _patch(self, state):
        return self.client.patch(
            reverse('api:order_detail', args=[self.order.id]),
            {'state': state},
            content_type='application/json',
        )

    def test_state_change_sends_email_to_customer(self):
        self.client.force_login(self.admin)
        response = self._patch('sent')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['warnings'], [])
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ['buyer@example.com'])
        self.assertIn(f'Статус заказа №{self.order.id} изменён', mail.outbox[0].subject)
        self.assertIn('Новый', mail.outbox[0].body)
        self.assertIn('Отправлен', mail.outbox[0].body)

    def test_same_state_sends_no_email(self):
        self.client.force_login(self.admin)
        response = self._patch('new')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(mail.outbox), 0)

    def test_mail_failure_keeps_state_and_returns_warnings(self):
        self.client.force_login(self.admin)
        with patch('api.tasks.send_mail', side_effect=smtplib.SMTPException('down')):
            response = self._patch('sent')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.json()['warnings']), 1)
        self.order.refresh_from_db()
        self.assertEqual(self.order.state, 'sent')

    def test_buyer_gets_403_without_email(self):
        self.client.force_login(self.buyer)
        response = self._patch('sent')
        self.assertEqual(response.status_code, 403)
        self.assertEqual(len(mail.outbox), 0)


class AdminOrderListTest(TestCase):
    """Список заказов администратора: все заказы, email покупателя и фильтр по статусу."""

    def setUp(self):
        self.buyer = User.objects.create_user(
            email='buyer@example.com', password='StrongPass123!', is_active=True, type='buyer',
        )
        self.other = User.objects.create_user(
            email='other@example.com', password='StrongPass123!', is_active=True, type='buyer',
        )
        self.admin = User.objects.create_user(
            email='admin@example.com', password='StrongPass123!', is_active=True, type='buyer',
            is_staff=True,
        )
        shop = Shop.objects.create(name='Shop A')
        category = Category.objects.create(name='Phones')
        product = Product.objects.create(name='Galaxy', category=category)
        self.info = ProductInfo.objects.create(
            product=product, shop=shop, external_id=1, quantity=5, price=100, price_rrc=120,
        )
        self.order = Order.objects.create(user=self.buyer, state='new')
        OrderItem.objects.create(order=self.order, product_info=self.info, quantity=2)
        self.other_order = Order.objects.create(user=self.other, state='sent')
        # Корзина в список заказов не попадает
        Order.objects.create(user=self.buyer, state='basket')

    def test_admin_sees_all_orders_with_buyer_email(self):
        self.client.force_login(self.admin)
        response = self.client.get(reverse('api:order'))
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(len(data), 2)
        by_id = {item['id']: item for item in data}
        self.assertEqual(by_id[self.order.id]['user'], 'buyer@example.com')
        self.assertEqual(by_id[self.other_order.id]['user'], 'other@example.com')

    def test_buyer_sees_only_own_orders_without_user_field(self):
        self.client.force_login(self.buyer)
        response = self.client.get(reverse('api:order'))
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual([item['id'] for item in data], [self.order.id])
        self.assertNotIn('user', data[0])

    def test_admin_filters_orders_by_state(self):
        self.client.force_login(self.admin)
        response = self.client.get(reverse('api:order'), {'state': 'sent'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual([item['id'] for item in response.json()], [self.other_order.id])

    def test_invalid_state_filter_returns_400(self):
        self.client.force_login(self.admin)
        response = self.client.get(reverse('api:order'), {'state': 'basket'})
        self.assertEqual(response.status_code, 400)
        self.assertIn('error', response.json())


class AdminOrderDetailTest(TestCase):
    """Администратор читает детали любого заказа, покупатель — только своего."""

    def setUp(self):
        self.buyer = User.objects.create_user(
            email='buyer@example.com', password='StrongPass123!', is_active=True, type='buyer',
        )
        self.other = User.objects.create_user(
            email='other@example.com', password='StrongPass123!', is_active=True, type='buyer',
        )
        self.admin = User.objects.create_user(
            email='admin@example.com', password='StrongPass123!', is_active=True, type='buyer',
            is_staff=True,
        )
        shop = Shop.objects.create(name='Shop A')
        category = Category.objects.create(name='Phones')
        product = Product.objects.create(name='Galaxy', category=category)
        info = ProductInfo.objects.create(
            product=product, shop=shop, external_id=1, quantity=5, price=100, price_rrc=120,
        )
        self.foreign_order = Order.objects.create(user=self.other, state='new')
        OrderItem.objects.create(order=self.foreign_order, product_info=info, quantity=2)

    def test_admin_reads_foreign_order(self):
        self.client.force_login(self.admin)
        response = self.client.get(reverse('api:order_detail', args=[self.foreign_order.id]))
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data['id'], self.foreign_order.id)
        self.assertEqual(data['items'][0]['name'], 'Galaxy')

    def test_buyer_cannot_read_foreign_order(self):
        self.client.force_login(self.buyer)
        response = self.client.get(reverse('api:order_detail', args=[self.foreign_order.id]))
        self.assertEqual(response.status_code, 404)


class ProductStockUpdateTest(TestCase):
    """Склад: администратор меняет остаток и цены через PATCH /api/products/<id>/."""

    def setUp(self):
        self.buyer = User.objects.create_user(
            email='buyer@example.com', password='StrongPass123!', is_active=True, type='buyer',
        )
        self.admin = User.objects.create_user(
            email='admin@example.com', password='StrongPass123!', is_active=True, type='buyer',
            is_staff=True,
        )
        shop = Shop.objects.create(name='Shop A')
        category = Category.objects.create(name='Phones')
        product = Product.objects.create(name='Galaxy', category=category)
        self.info = ProductInfo.objects.create(
            product=product, shop=shop, external_id=1, model='S24', quantity=5, price=100, price_rrc=120,
        )

    def _patch(self, data):
        return self.client.patch(
            reverse('api:product-detail', args=[self.info.id]), data, content_type='application/json',
        )

    def test_admin_updates_quantity_and_prices(self):
        self.client.force_login(self.admin)
        response = self._patch({'quantity': 10, 'price': 95, 'price_rrc': 130})
        self.assertEqual(response.status_code, 200)
        self.info.refresh_from_db()
        self.assertEqual(self.info.quantity, 10)
        self.assertEqual(self.info.price, 95)
        self.assertEqual(self.info.price_rrc, 130)
        # Ответ — полная карточка товара, как в GET /api/products/<id>/
        self.assertEqual(response.json()['name'], 'Galaxy')
        self.assertEqual(response.json()['quantity'], 10)

    def test_admin_cannot_change_model_and_description(self):
        self.client.force_login(self.admin)
        response = self._patch({'quantity': 7, 'model': 'Hacked', 'description': 'Hacked'})
        self.assertEqual(response.status_code, 200)
        self.info.refresh_from_db()
        self.assertEqual(self.info.quantity, 7)
        self.assertEqual(self.info.model, 'S24')
        self.assertEqual(self.info.description, '')

    def test_buyer_cannot_update_stock(self):
        self.client.force_login(self.buyer)
        response = self._patch({'quantity': 0})
        self.assertEqual(response.status_code, 403)
        self.info.refresh_from_db()
        self.assertEqual(self.info.quantity, 5)

    def test_anonymous_cannot_update_stock(self):
        response = self._patch({'quantity': 0})
        self.assertEqual(response.status_code, 401)

    def test_negative_quantity_returns_400(self):
        self.client.force_login(self.admin)
        response = self._patch({'quantity': -1})
        self.assertEqual(response.status_code, 400)
        self.info.refresh_from_db()
        self.assertEqual(self.info.quantity, 5)


class AdminSiteTest(TestCase):
    """Django admin: модели склада и заказов зарегистрированы, смена статуса уведомляет клиента."""

    def setUp(self):
        self.admin = User.objects.create_superuser(email='root@example.com', password='StrongPass123!')
        self.buyer = User.objects.create_user(
            email='buyer@example.com', password='StrongPass123!', is_active=True, type='buyer',
        )
        shop = Shop.objects.create(name='Shop A')
        category = Category.objects.create(name='Phones')
        product = Product.objects.create(name='Galaxy', category=category)
        self.info = ProductInfo.objects.create(
            product=product, shop=shop, external_id=1, quantity=5, price=100, price_rrc=120,
        )
        self.order = Order.objects.create(user=self.buyer, state='new')

    def test_models_are_registered(self):
        models = (User, Shop, Category, Product, ProductInfo, Parameter, Contact, Order, ConfirmEmailToken)
        for model in models:
            self.assertTrue(admin.site.is_registered(model), model.__name__)

    def test_admin_pages_are_available(self):
        self.client.force_login(self.admin)
        urls = (
            '/admin/api/order/',
            f'/admin/api/order/{self.order.id}/change/',
            '/admin/api/productinfo/',
            f'/admin/api/productinfo/{self.info.id}/change/',
            '/admin/api/user/',
            '/admin/api/user/add/',
        )
        for url in urls:
            self.assertEqual(self.client.get(url).status_code, 200, url)

    def test_state_change_in_admin_sends_email(self):
        self.client.force_login(self.admin)
        response = self.client.post(f'/admin/api/order/{self.order.id}/change/', {
            'user': self.buyer.id,
            'state': 'sent',
            'contact': '',
            'ordered_items-TOTAL_FORMS': '0',
            'ordered_items-INITIAL_FORMS': '0',
            'ordered_items-MIN_NUM_FORMS': '0',
            'ordered_items-MAX_NUM_FORMS': '1000',
        })
        self.assertEqual(response.status_code, 302)
        self.order.refresh_from_db()
        self.assertEqual(self.order.state, 'sent')
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ['buyer@example.com'])

    def test_user_add_form_creates_active_user(self):
        self.client.force_login(self.admin)
        response = self.client.post('/admin/api/user/add/', {
            'email': 'new@example.com',
            'password1': 'StrongPass123!',
            'password2': 'StrongPass123!',
            'first_name': 'Ivan',
            'last_name': 'Petrov',
            'type': 'buyer',
            'is_active': 'on',
        })
        self.assertEqual(response.status_code, 302)
        user = User.objects.get(email='new@example.com')
        self.assertTrue(user.check_password('StrongPass123!'))
        # username в модели обязателен: админка заполняет его из email
        self.assertEqual(user.username, 'new@example.com')


class EndToEndScenarioTest(TestCase):
    """
    Сквозной сценарий из раздела 1 PLAN.md: регистрация → письмо → подтверждение email →
    вход по JWT → корзина с товарами двух магазинов → адрес доставки → подтверждение заказа →
    письма клиенту и администратору → список и детали заказа.
    Все шаги идут через HTTP, как у внешнего клиента, а не через прямые вызовы сервисов.
    """

    PASSWORD = 'StrongPass123!'
    BUYER_EMAIL = 'buyer@example.com'

    def setUp(self):
        # Два магазина с товарами: заказ должен собираться из разных поставщиков
        category = Category.objects.create(name='Смартфоны')
        shop_a = Shop.objects.create(name='Связной')
        shop_b = Shop.objects.create(name='М.Видео')
        phone = Product.objects.create(name='iPhone XS Max', category=category)
        charger = Product.objects.create(name='Зарядное устройство', category=category)
        self.phone_info = ProductInfo.objects.create(
            product=phone, shop=shop_a, external_id=1, quantity=5, price=110000, price_rrc=116990,
        )
        self.charger_info = ProductInfo.objects.create(
            product=charger, shop=shop_b, external_id=2, quantity=3, price=1500, price_rrc=2000,
        )

    def _register_and_login(self):
        """Шаг 1: регистрация, токен из письма, подтверждение email и вход по JWT."""
        response = self.client.post(
            reverse('api:register'),
            {
                'first_name': 'Ivan', 'last_name': 'Petrov',
                'email': self.BUYER_EMAIL, 'password': self.PASSWORD,
            },
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 201)
        self.assertEqual(len(mail.outbox), 1)

        # Токен берём из тела письма, как это делает настоящий пользователь
        confirmation_token = mail.outbox[0].body.split(': ')[-1].strip()
        response = self.client.post(
            reverse('api:confirm_email'),
            {'email': self.BUYER_EMAIL, 'token': confirmation_token},
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 200)

        response = self.client.post(
            reverse('api:login'),
            {'email': self.BUYER_EMAIL, 'password': self.PASSWORD},
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 200)
        tokens = response.json()
        # Дальше запросы идут так же, как у внешнего клиента, — с токеном в заголовке
        self.client = Client(headers={'Authorization': f"Bearer {tokens['access']}"})
        mail.outbox.clear()
        return tokens

    def _fill_basket(self):
        """Шаг 2: в корзину добавляются товары двух магазинов, возвращается id корзины."""
        for info, quantity in ((self.phone_info, 2), (self.charger_info, 1)):
            response = self.client.post(
                reverse('api:basket'),
                {'product_info': info.id, 'quantity': quantity},
                content_type='application/json',
            )
            self.assertEqual(response.status_code, 201)
        return Order.objects.get(user__email=self.BUYER_EMAIL, state='basket').id

    def _create_contact(self):
        """Шаг 3: адрес доставки создаётся через API, возвращается его id."""
        response = self.client.post(
            reverse('api:contact-list'),
            {
                'first_name': 'Ivan', 'last_name': 'Petrov', 'email': self.BUYER_EMAIL,
                'city': 'Москва', 'street': 'Ленина', 'house': '1', 'apartment': '10',
                'phone': '+70000000000',
            },
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 201)
        return response.json()['id']

    def _confirm_order(self):
        """Проходит шаги 1–3 целиком и возвращает тело ответа POST /api/order/."""
        self._register_and_login()
        response = self.client.post(
            reverse('api:order'),
            {'basket_id': self._fill_basket(), 'contact_id': self._create_contact()},
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 201)
        return response.json()

    def test_registration_email_confirmation_and_login(self):
        tokens = self._register_and_login()
        self.assertIn('refresh', tokens)

        user = User.objects.get(email=self.BUYER_EMAIL)
        self.assertTrue(user.is_active)
        self.assertFalse(ConfirmEmailToken.objects.filter(user=user).exists())

        # Токен из заголовка принимается: /api/me/ возвращает данные покупателя
        response = self.client.get(reverse('api:me'))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['email'], self.BUYER_EMAIL)

    def test_basket_with_products_from_two_shops(self):
        self._register_and_login()
        self._fill_basket()

        response = self.client.get(reverse('api:basket'))
        self.assertEqual(response.status_code, 200)
        items = response.json()
        self.assertEqual(len(items), 2)
        self.assertEqual({item['shop'] for item in items}, {'Связной', 'М.Видео'})
        # 2 × 110000 + 1 × 1500
        self.assertEqual(sum(item['sum'] for item in items), 221500)

    def test_confirm_order_sends_emails_and_decreases_stock(self):
        order = self._confirm_order()
        self.assertEqual(order['warnings'], [])
        self.assertEqual(order['state'], 'Новый')
        self.assertEqual(order['total_price'], 221500)

        # Остатки списаны, корзина перестала быть корзиной
        self.phone_info.refresh_from_db()
        self.charger_info.refresh_from_db()
        self.assertEqual(self.phone_info.quantity, 3)
        self.assertEqual(self.charger_info.quantity, 2)
        self.assertFalse(Order.objects.filter(user__email=self.BUYER_EMAIL, state='basket').exists())

        # Два письма: подтверждение покупателю и накладная администратору
        self.assertEqual(len(mail.outbox), 2)
        customer_mail, admin_mail = mail.outbox
        self.assertEqual(customer_mail.to, [self.BUYER_EMAIL])
        self.assertIn('iPhone XS Max', customer_mail.body)
        self.assertIn('Москва, ул. Ленина, дом 1, кв. 10', customer_mail.body)
        self.assertIn('Итого: 221500', customer_mail.body)
        self.assertEqual(admin_mail.to, [settings.ADMIN_EMAIL])
        # Накладная разбита по магазинам: в заказе товары двух поставщиков
        self.assertIn('Магазин: Связной', admin_mail.body)
        self.assertIn('Магазин: М.Видео', admin_mail.body)
        self.assertIn(self.BUYER_EMAIL, admin_mail.body)

    def test_order_list_and_detail(self):
        confirmed = self._confirm_order()

        response = self.client.get(reverse('api:order'))
        self.assertEqual(response.status_code, 200)
        orders = response.json()
        self.assertEqual(len(orders), 1)
        self.assertEqual(orders[0]['id'], confirmed['id'])
        self.assertEqual(orders[0]['state'], 'Новый')
        self.assertEqual(orders[0]['total_price'], 221500)

        response = self.client.get(reverse('api:order_detail', args=[confirmed['id']]))
        self.assertEqual(response.status_code, 200)
        detail = response.json()
        self.assertEqual(
            {item['name'] for item in detail['items']}, {'iPhone XS Max', 'Зарядное устройство'},
        )
        self.assertEqual(detail['contact']['city'], 'Москва')
        self.assertEqual(detail['total_price'], 221500)


class ExportShopDataServiceTest(TestCase):
    """Экспорт прайса: состав выгрузки, пустой магазин и повторный импорт (round-trip)."""

    def setUp(self):
        self.shop = Shop.objects.create(name='Shop A')
        self.other_shop = Shop.objects.create(name='Shop B')
        phones = Category.objects.create(name='Смартфоны')
        accessories = Category.objects.create(name='Аксессуары')
        phone = Product.objects.create(name='Galaxy', category=phones)
        charger = Product.objects.create(name='Зарядка', category=accessories)
        self.phone_info = ProductInfo.objects.create(
            product=phone, shop=self.shop, external_id=10, model='galaxy-s20',
            quantity=5, price=100, price_rrc=120,
        )
        self.charger_info = ProductInfo.objects.create(
            product=charger, shop=self.shop, external_id=11, quantity=7, price=20, price_rrc=30,
        )
        # Товар другого магазина в выгрузку попасть не должен
        ProductInfo.objects.create(
            product=phone, shop=self.other_shop, external_id=20, quantity=1, price=90, price_rrc=120,
        )
        color = Parameter.objects.create(name='Цвет')
        ProductParameter.objects.create(product_info=self.phone_info, parameter=color, value='черный')

    def test_export_contains_shop_categories_and_goods(self):
        data = export_shop_data(self.shop)
        self.assertEqual(data['shop'], 'Shop A')
        # Категории нумеруются заново: id в YAML — 1, 2, ... в порядке появления товаров
        self.assertEqual(data['categories'], [
            {'id': 1, 'name': 'Смартфоны'},
            {'id': 2, 'name': 'Аксессуары'},
        ])

        # Товары только этого магазина, порядок по external_id
        self.assertEqual([good['id'] for good in data['goods']], [10, 11])
        first = data['goods'][0]
        self.assertEqual(first['name'], 'Galaxy')
        self.assertEqual(first['model'], 'galaxy-s20')
        self.assertEqual(first['price'], 100)
        self.assertEqual(first['price_rrc'], 120)
        self.assertEqual(first['quantity'], 5)
        self.assertEqual(first['category'], 1)
        self.assertEqual(first['parameters'], {'Цвет': 'черный'})
        self.assertEqual(data['goods'][1]['category'], 2)

    def test_export_of_empty_shop_is_empty(self):
        empty_shop = Shop.objects.create(name='Empty')
        data = export_shop_data(empty_shop)
        self.assertEqual(data, {'shop': 'Empty', 'categories': [], 'goods': []})

    def test_exported_yaml_imports_back_without_changes(self):
        text = dump_shop_data(export_shop_data(self.shop))
        # Кириллица в YAML не экранируется
        self.assertIn('Смартфоны', text)

        # Повторный импорт выгрузки не создаёт дублей и сохраняет остатки, цены и характеристики
        result = import_shop_data(yaml.safe_load(text), self.shop)
        self.assertEqual(result.goods, 2)
        self.assertEqual(result.warnings, [])
        self.assertEqual(ProductInfo.objects.filter(shop=self.shop).count(), 2)
        self.phone_info.refresh_from_db()
        self.assertEqual(self.phone_info.quantity, 5)
        self.assertEqual(self.phone_info.price, 100)
        product_parameter = self.phone_info.product_parameters.get()
        self.assertEqual(product_parameter.parameter.name, 'Цвет')
        self.assertEqual(product_parameter.value, 'черный')

        # Тот же YAML загружается и в другой магазин
        new_shop = Shop.objects.create(name='Shop C')
        import_shop_data(yaml.safe_load(text), new_shop)
        self.assertEqual(ProductInfo.objects.filter(shop=new_shop).count(), 2)


class ExportShopDataCommandTest(TestCase):
    """Команда export_shop_data: вывод в stdout, запись в файл и ошибки магазина."""

    def setUp(self):
        self.shop = Shop.objects.create(name='Shop A')
        category = Category.objects.create(name='Смартфоны')
        product = Product.objects.create(name='Galaxy', category=category)
        ProductInfo.objects.create(
            product=product, shop=self.shop, external_id=10, quantity=5, price=100, price_rrc=120,
        )

    def test_command_prints_yaml_to_stdout(self):
        out = io.StringIO()
        call_command('export_shop_data', 'Shop A', stdout=out)
        data = yaml.safe_load(out.getvalue())
        self.assertEqual(data['shop'], 'Shop A')
        self.assertEqual(data['categories'], [{'id': 1, 'name': 'Смартфоны'}])
        self.assertEqual(data['goods'][0]['id'], 10)
        self.assertEqual(data['goods'][0]['name'], 'Galaxy')

    def test_command_writes_yaml_file(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            path = os.path.join(tmp_dir, 'shop_a.yaml')
            out = io.StringIO()
            call_command('export_shop_data', 'Shop A', path, stdout=out)
            self.assertIn('Экспортировано товаров: 1', out.getvalue())
            with open(path, encoding='utf-8') as f:
                data = yaml.safe_load(f.read())
        self.assertEqual(data['shop'], 'Shop A')
        self.assertEqual(data['goods'][0]['id'], 10)

    def test_unknown_shop_raises_command_error(self):
        with self.assertRaises(CommandError):
            call_command('export_shop_data', 'Нет такого магазина', stdout=io.StringIO())

    def test_duplicate_shop_name_raises_command_error(self):
        Shop.objects.create(name='Shop A')
        with self.assertRaises(CommandError):
            call_command('export_shop_data', 'Shop A', stdout=io.StringIO())

PRICE_YAML_TEXT = """shop: Shop A
categories:
  - id: 1
    name: Смартфоны
goods:
  - id: 10
    category: 1
    model: galaxy
    name: Galaxy
    price: 100
    price_rrc: 120
    quantity: 5
    parameters:
      "Цвет": чёрный
"""


class SendEmailTaskTest(TestCase):
    """Celery-задача send_email: письмо уходит через send_mail, в eager-режиме ошибки видны вызывающему."""

    def test_task_sends_email(self):
        result = send_email.delay(subject='Тема', message='Текст', recipient_list=['buyer@example.com'])
        self.assertEqual(result.get(), 1)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].subject, 'Тема')
        self.assertEqual(mail.outbox[0].to, ['buyer@example.com'])

    def test_task_failure_propagates_in_eager_mode(self):
        # В eager-режиме исключение задачи доходит до вызывающего кода,
        # поэтому сервисы заказов по-прежнему возвращают ошибки в warnings
        with patch('api.tasks.send_mail', side_effect=smtplib.SMTPException('down')):
            with self.assertRaises(smtplib.SMTPException):
                send_email.delay(subject='Тема', message='Текст', recipient_list=['buyer@example.com'])
        self.assertEqual(len(mail.outbox), 0)


class DoImportTaskTest(TestCase):
    """Celery-задача do_import: импорт прайса из текста YAML и отчёт о результате."""

    def setUp(self):
        self.shop = Shop.objects.create(name='Shop A')

    def test_task_imports_price(self):
        result = do_import.delay(self.shop.id, PRICE_YAML_TEXT)
        self.assertEqual(result.get(), {'categories': 1, 'goods': 1, 'warnings': []})
        category = Category.objects.get(name='Смартфоны')
        self.assertIn(self.shop, category.shops.all())
        info = ProductInfo.objects.get(shop=self.shop, external_id=10)
        self.assertEqual(info.product.name, 'Galaxy')
        self.assertEqual(info.quantity, 5)
        self.assertEqual(info.product_parameters.get().parameter.name, 'Цвет')

    def test_task_reports_warnings_for_unknown_category(self):
        yaml_text = """categories:
  - id: 1
    name: Смартфоны
goods:
  - id: 10
    category: 99
    name: Galaxy
"""
        result = do_import.delay(self.shop.id, yaml_text).get()
        self.assertEqual(result['categories'], 1)
        self.assertEqual(result['goods'], 0)
        self.assertEqual(len(result['warnings']), 1)
        self.assertIn('99', result['warnings'][0])
        self.assertEqual(ProductInfo.objects.count(), 0)

    def test_repeated_import_does_not_create_duplicates(self):
        do_import.delay(self.shop.id, PRICE_YAML_TEXT)
        result = do_import.delay(self.shop.id, PRICE_YAML_TEXT).get()
        self.assertEqual(result['goods'], 1)
        self.assertEqual(Product.objects.count(), 1)
        self.assertEqual(ProductInfo.objects.count(), 1)

    def test_unknown_shop_raises_does_not_exist(self):
        with self.assertRaises(Shop.DoesNotExist):
            do_import.delay(self.shop.id + 100, PRICE_YAML_TEXT)


class AdminImportPriceViewTest(TestCase):
    """Страница импорта прайса в админке магазина: доступ, импорт через задачу, ошибки YAML."""

    def setUp(self):
        self.admin = User.objects.create_superuser(email='root@example.com', password='StrongPass123!')
        self.buyer = User.objects.create_user(
            email='buyer@example.com', password='StrongPass123!', is_active=True, type='buyer',
        )
        self.shop = Shop.objects.create(name='Shop A')
        self.url = reverse('admin:api_shop_import_price')

    def _post(self, content, shop=None):
        upload = SimpleUploadedFile('price.yaml', content)
        return self.client.post(self.url, {'shop': (shop or self.shop).id, 'yaml_file': upload}, follow=True)

    def test_anonymous_user_is_redirected_to_login(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 302)
        self.assertIn('/admin/login/', response['Location'])

    def test_non_staff_user_has_no_access(self):
        self.client.force_login(self.buyer)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 302)
        self.assertIn('/admin/login/', response['Location'])

    def test_admin_opens_import_page(self):
        self.client.force_login(self.admin)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Импорт прайса из YAML')
        self.assertContains(response, 'yaml_file')

    def test_change_list_has_import_link(self):
        self.client.force_login(self.admin)
        response = self.client.get('/admin/api/shop/')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.url)

    def test_import_runs_task_in_eager_mode(self):
        self.client.force_login(self.admin)
        response = self._post(PRICE_YAML_TEXT.encode('utf-8'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Импорт выполнен: категорий — 1, товаров — 1')
        info = ProductInfo.objects.get(shop=self.shop, external_id=10)
        self.assertEqual(info.product.name, 'Galaxy')
        self.assertEqual(info.quantity, 5)

    def test_import_shows_warning_from_result(self):
        self.client.force_login(self.admin)
        yaml_text = 'categories:\n  - id: 1\n    name: Смартфоны\ngoods:\n  - id: 10\n    category: 99\n    name: Galaxy\n'
        response = self._post(yaml_text.encode('utf-8'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Импорт выполнен: категорий — 1, товаров — 0')
        self.assertContains(response, '99')
        self.assertEqual(ProductInfo.objects.count(), 0)

    def test_invalid_yaml_shows_error(self):
        self.client.force_login(self.admin)
        response = self._post(b'shop: [unclosed')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Некорректный YAML')
        self.assertEqual(ProductInfo.objects.count(), 0)

    def test_non_mapping_yaml_shows_error(self):
        self.client.force_login(self.admin)
        response = self._post(b'- just\n- a list\n')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'YAML должен содержать словарь на верхнем уровне')

    def test_empty_file_is_rejected_by_form(self):
        # Пустой файл не проходит валидацию FileField формы импорта
        self.client.force_login(self.admin)
        response = self._post(b'')
        self.assertEqual(response.status_code, 200)
        self.assertIn('yaml_file', response.context['form'].errors)
        self.assertEqual(ProductInfo.objects.count(), 0)

    def test_whitespace_only_file_shows_error(self):
        self.client.force_login(self.admin)
        response = self._post(b'   \n')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'YAML должен содержать словарь на верхнем уровне')
        self.assertEqual(ProductInfo.objects.count(), 0)

    def test_other_shop_in_file_shows_error(self):
        self.client.force_login(self.admin)
        other_shop = Shop.objects.create(name='Shop B')
        response = self._post(PRICE_YAML_TEXT.encode('utf-8'), shop=other_shop)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'В файле указан магазин «Shop A», а выбран «Shop B»')
        self.assertEqual(ProductInfo.objects.count(), 0)

    def test_non_utf8_file_shows_error(self):
        self.client.force_login(self.admin)
        response = self._post('shop: Магазин'.encode('cp1251'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'должен быть в кодировке UTF-8')
        self.assertEqual(ProductInfo.objects.count(), 0)

    def test_import_failure_shows_error(self):
        # Категория товара не описана в разделе categories — сервис вернёт предупреждение,
        # а ImportFailed проверяется на примере файла без обязательного поля id у товара
        self.client.force_login(self.admin)
        yaml_text = 'categories:\n  - id: 1\n    name: Смартфоны\ngoods:\n  - name: Galaxy\n'
        response = self._post(yaml_text.encode('utf-8'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Импорт не выполнен')
        self.assertEqual(ProductInfo.objects.count(), 0)

