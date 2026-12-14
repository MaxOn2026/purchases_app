from django.core import mail
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse
from django_rest_passwordreset.models import ResetPasswordToken
from rest_framework.request import Request
from rest_framework.test import APIRequestFactory, force_authenticate

from api.models import (
    Category, ConfirmEmailToken, Contact, Order, OrderItem, Parameter, Product, ProductInfo, ProductParameter, Shop, User,
)
from api.permissions import IsShop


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
