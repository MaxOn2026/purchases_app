from django.contrib.auth.password_validation import validate_password
from django.core.mail import send_mail
from rest_framework import serializers

from .models import ConfirmEmailToken, ProductInfo, ProductParameter, User


class RegisterSerializer(serializers.ModelSerializer):
    password = serializers.CharField(write_only=True, validators=[validate_password])

    class Meta:
        model = User
        fields = ('first_name', 'last_name', 'email', 'password')

    def create(self, validated_data):
        user = User.objects.create_user(is_active=False, **validated_data)
        token = ConfirmEmailToken.objects.create(user=user)
        send_mail(
            subject='Подтверждение регистрации',
            message=f'Токен для подтверждения email: {token.key}',
            from_email=None,
            recipient_list=[user.email],
        )
        return user


class ProductParameterSerializer(serializers.ModelSerializer):
    name = serializers.CharField(source='parameter.name', read_only=True)

    class Meta:
        model = ProductParameter
        fields = ('name', 'value')


class ProductInfoSerializer(serializers.ModelSerializer):
    name = serializers.CharField(source='product.name', read_only=True)
    category = serializers.CharField(source='product.category.name', read_only=True)
    shop = serializers.CharField(source='shop.name', read_only=True)
    parameters = ProductParameterSerializer(source='product_parameters', many=True, read_only=True)

    class Meta:
        model = ProductInfo
        fields = (
            'id', 'name', 'category', 'shop', 'model', 'description',
            'quantity', 'price', 'price_rrc', 'parameters',
        )


class ConfirmEmailSerializer(serializers.Serializer):
    email = serializers.EmailField()
    token = serializers.CharField()

    def validate(self, attrs):
        try:
            confirm_token = ConfirmEmailToken.objects.select_related('user').get(
                key=attrs['token'],
                user__email=attrs['email'],
            )
        except ConfirmEmailToken.DoesNotExist:
            raise serializers.ValidationError('Неверный email или токен')
        attrs['confirm_token'] = confirm_token
        return attrs
