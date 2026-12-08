from django.test import TestCase
from django.urls import reverse

from api.models import User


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
