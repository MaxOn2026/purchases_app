from django.core.mail import send_mail
from django.dispatch import receiver
from django_rest_passwordreset.signals import reset_password_token_created


@receiver(reset_password_token_created)
def send_password_reset_token(sender, instance, reset_password_token, **kwargs):
    send_mail(
        subject='Сброс пароля',
        message=f'Токен для сброса пароля: {reset_password_token.key}',
        from_email=None,
        recipient_list=[reset_password_token.user.email],
    )
