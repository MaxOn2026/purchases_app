from django.contrib.auth.password_validation import validate_password
from django.core.mail import send_mail
from rest_framework import serializers

from .models import (
    STATE_CHOICES, ConfirmEmailToken, Contact, Order, OrderItem, ProductInfo, ProductParameter, Shop, User,
)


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


class ProductInfoAdminSerializer(ProductInfoSerializer):
    """Склад: администратор меняет остаток и цены, остальные поля только для чтения."""

    class Meta(ProductInfoSerializer.Meta):
        read_only_fields = ('model', 'description')


class ShopStateSerializer(serializers.ModelSerializer):
    class Meta:
        model = Shop
        fields = ('state',)


class ShopOrderItemSerializer(serializers.ModelSerializer):
    name = serializers.CharField(source='product_info.product.name', read_only=True)
    price = serializers.IntegerField(source='product_info.price', read_only=True)

    class Meta:
        model = OrderItem
        fields = ('id', 'name', 'price', 'quantity')


class ShopOrderSerializer(serializers.ModelSerializer):
    items = serializers.SerializerMethodField()

    class Meta:
        model = Order
        fields = ('id', 'dt', 'state', 'items')

    def get_items(self, order):
        shop = self.context['shop']
        items = order.ordered_items.filter(product_info__shop=shop).select_related('product_info__product')
        return ShopOrderItemSerializer(items, many=True).data


class OrderItemSerializer(serializers.ModelSerializer):
    """Позиция заказа: название, магазин, цена за штуку, количество и сумма по позиции."""
    name = serializers.CharField(source='product_info.product.name', read_only=True)
    shop = serializers.CharField(source='product_info.shop.name', read_only=True)
    price = serializers.IntegerField(source='product_info.price', read_only=True)
    sum = serializers.SerializerMethodField()

    class Meta:
        model = OrderItem
        fields = ('id', 'name', 'shop', 'price', 'quantity', 'sum')

    def get_sum(self, item):
        # Сумма по позиции: цена за штуку умножается на количество
        return item.quantity * item.product_info.price


class BasketItemSerializer(OrderItemSerializer):
    """Позиция корзины: как позиция заказа, но с идентификатором товара для изменения."""

    class Meta:
        model = OrderItem
        fields = ('id', 'product_info', 'name', 'shop', 'price', 'quantity', 'sum')


class BasketAddSerializer(serializers.Serializer):
    product_info = serializers.PrimaryKeyRelatedField(queryset=ProductInfo.objects.all())
    quantity = serializers.IntegerField(min_value=1)


class BasketQuantitySerializer(serializers.Serializer):
    quantity = serializers.IntegerField(min_value=1)


class ContactSerializer(serializers.ModelSerializer):
    class Meta:
        model = Contact
        fields = (
            'id', 'first_name', 'last_name', 'middle_name', 'email',
            'city', 'street', 'house', 'structure', 'building', 'apartment', 'phone',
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


class OrderConfirmSerializer(serializers.Serializer):
    """Подтверждение заказа: корзина и адрес доставки текущего пользователя."""
    basket_id = serializers.IntegerField()
    contact_id = serializers.IntegerField()

    def validate(self, attrs):
        user = self.context['request'].user

        # Корзина и адрес ищутся только среди объектов текущего пользователя
        basket = Order.objects.filter(id=attrs['basket_id'], user=user, state='basket').first()
        if basket is None:
            raise serializers.ValidationError({'basket_id': 'Корзина не найдена'})

        contact = Contact.objects.filter(id=attrs['contact_id'], user=user).first()
        if contact is None:
            raise serializers.ValidationError({'contact_id': 'Адрес доставки не найден'})

        items = list(basket.ordered_items.select_related('product_info__product', 'product_info__shop'))
        if not items:
            raise serializers.ValidationError({'basket_id': 'Корзина пуста'})

        # Предварительная проверка остатков; окончательная проверка выполняется в сервисе под блокировкой
        for item in items:
            if item.quantity > item.product_info.quantity:
                raise serializers.ValidationError({
                    'basket_id': (
                        f'Недостаточно товара «{item.product_info.product.name}»: '
                        f'доступно {item.product_info.quantity}'
                    ),
                })

        attrs['basket'] = basket
        attrs['contact'] = contact
        return attrs


class OrderListSerializer(serializers.ModelSerializer):
    """Заказ в списке покупателя: без корзины, с человекочитаемым статусом и итогом."""
    state = serializers.CharField(source='get_state_display', read_only=True)
    total_price = serializers.IntegerField(read_only=True)

    class Meta:
        model = Order
        fields = ('id', 'dt', 'state', 'total_price')


class OrderStaffListSerializer(OrderListSerializer):
    """Заказ в списке администратора: дополнительно email покупателя."""

    user = serializers.EmailField(source='user.email', read_only=True)

    class Meta(OrderListSerializer.Meta):
        fields = ('id', 'dt', 'state', 'total_price', 'user')


class OrderDetailSerializer(OrderListSerializer):
    """Заказ с позициями и адресом доставки."""
    items = OrderItemSerializer(source='ordered_items', many=True, read_only=True)
    contact = ContactSerializer(read_only=True)

    class Meta:
        model = Order
        fields = ('id', 'dt', 'state', 'total_price', 'items', 'contact')


class OrderStateSerializer(serializers.ModelSerializer):
    """Смена статуса заказа администратором: допустимы все статусы, кроме корзины."""
    state = serializers.ChoiceField(
        choices=[choice for choice in STATE_CHOICES if choice[0] != 'basket'],
        error_messages={'invalid_choice': 'Недопустимый статус: {input}'},
    )

    class Meta:
        model = Order
        fields = ('state',)
