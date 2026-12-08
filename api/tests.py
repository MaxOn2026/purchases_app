from django.core import mail
from django.test import TestCase
from django.urls import reverse
from django_rest_passwordreset.models import ResetPasswordToken

from api.models import ConfirmEmailToken, User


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
