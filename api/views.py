import yaml
from django.shortcuts import render
from rest_framework import mixins, viewsets, status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework_simplejwt.views import TokenObtainPairView

from .models import STATE_CHOICES, ConfirmEmailToken, Contact, Order, OrderItem, ProductInfo, Shop
from .permissions import IsAdminOrderStateOrReadOnly, IsAdminOrReadOnly, IsShop
from .serializers import (
    BasketAddSerializer, BasketItemSerializer, BasketQuantitySerializer,
    ConfirmEmailSerializer, ContactSerializer, OrderConfirmSerializer, OrderDetailSerializer,
    OrderListSerializer, OrderStaffListSerializer, OrderStateSerializer, ProductInfoAdminSerializer,
    ProductInfoSerializer, RegisterSerializer, ShopOrderSerializer, ShopStateSerializer,
)
from .services.import_data import ImportFailed, import_shop_data
from .services.orders import OrderFailed, change_order_state, confirm_order


@api_view(['GET'])
def hello_world(request):
    return Response({"message": "Hello World!"})




# Endpoint for obtaining a JWT token pair (access + refresh) using email + password.
# POST /api/token/  {"email": "...", "password": "..."}
class CustomTokenObtainPairView(TokenObtainPairView):
    # Our User model uses email as the login field instead of username
    username_field = "email"

@api_view(['POST'])
@permission_classes([AllowAny])
def register(request):
    """Create an inactive user and send an email confirmation token."""
    serializer = RegisterSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    serializer.save()
    return Response({'message': 'Письмо с токеном отправлено на email'}, status=201)


@api_view(['POST'])
@permission_classes([AllowAny])
def confirm_email(request):
    """Activate the user whose email confirmation token matches."""
    serializer = ConfirmEmailSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    user = serializer.validated_data['confirm_token'].user
    user.is_active = True
    user.save(update_fields=['is_active'])
    ConfirmEmailToken.objects.filter(user=user).delete()
    return Response({'message': 'Email подтвержден'})


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def me(request):
    """Return information about the currently authenticated user."""
    user = request.user
    return Response({
        "id": user.id,
        "email": user.email,
        "first_name": user.first_name,
        "last_name": user.last_name,
        "type": user.type,
    })


class ProductInfoViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, mixins.UpdateModelMixin, viewsets.GenericViewSet):
    """Каталог: чтение доступно всем аутентифицированным, изменение остатка и цен — администратору."""
    queryset = ProductInfo.objects.select_related('product__category', 'shop').prefetch_related(
        'product_parameters__parameter',
    )
    permission_classes = [IsAdminOrReadOnly]
    filterset_fields = ('shop', 'product__category', 'price')
    search_fields = ('product__name', 'model')

    def get_serializer_class(self):
        # На изменение (PATCH/PUT) отдаём сериализатор склада: меняются только остаток и цены
        if self.action in ('update', 'partial_update'):
            return ProductInfoAdminSerializer
        return ProductInfoSerializer

def _current_shop(request):
    try:
        return request.user.shop
    except Shop.DoesNotExist:
        return None


@api_view(['PATCH'])
@permission_classes([IsShop])
def update_shop_state(request):
    """Toggle whether the shop accepts new orders."""
    shop = _current_shop(request)
    if shop is None:
        return Response({'error': 'К данному пользователю не привязан магазин'}, status=status.HTTP_400_BAD_REQUEST)
    serializer = ShopStateSerializer(shop, data=request.data, partial=True)
    serializer.is_valid(raise_exception=True)
    serializer.save()
    return Response(serializer.data)


@api_view(['POST'])
@permission_classes([IsShop])
def upload_price(request):
    """Import a price list (YAML file) for the current supplier's shop."""
    file = request.FILES.get('file')
    if file is None:
        return Response({'error': 'Файл не передан, ожидается поле file'}, status=status.HTTP_400_BAD_REQUEST)

    try:
        data = yaml.safe_load(file.read())
    except yaml.YAMLError as e:
        return Response({'error': f'Некорректный YAML: {e}'}, status=status.HTTP_400_BAD_REQUEST)

    shop = _current_shop(request)
    if shop is None:
        return Response({'error': 'К данному пользователю не привязан магазин'}, status=status.HTTP_400_BAD_REQUEST)
    try:
        result = import_shop_data(data, shop)
    except ImportFailed as e:
        return Response({'error': str(e)}, status=status.HTTP_400_BAD_REQUEST)

    return Response({
        'categories': result.categories,
        'goods': result.goods,
        'warnings': result.warnings,
    })


@api_view(['GET'])
@permission_classes([IsShop])
def shop_orders(request):
    """Orders that contain at least one item of the current supplier's shop."""
    shop = _current_shop(request)
    if shop is None:
        return Response({'error': 'К данному пользователю не привязан магазин'}, status=status.HTTP_400_BAD_REQUEST)
    orders = (
        Order.objects.filter(ordered_items__product_info__shop=shop)
        .exclude(state='basket')
        .distinct()
        .prefetch_related('ordered_items__product_info__product')
    )
    serializer = ShopOrderSerializer(orders, many=True, context={'shop': shop})
    return Response(serializer.data)


@api_view(['GET', 'POST'])
@permission_classes([IsAuthenticated])
def basket(request):
    """GET returns the current basket; POST adds a product or increases its quantity."""
    basket_order, _ = Order.objects.get_or_create(user=request.user, state='basket')

    if request.method == 'GET':
        items = basket_order.ordered_items.select_related('product_info__product', 'product_info__shop')
        return Response(BasketItemSerializer(items, many=True).data)

    serializer = BasketAddSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    product_info = serializer.validated_data['product_info']
    quantity = serializer.validated_data['quantity']

    item = OrderItem.objects.filter(order=basket_order, product_info=product_info).first()
    current_quantity = item.quantity if item else 0
    new_quantity = current_quantity + quantity
    if new_quantity > product_info.quantity:
        return Response(
            {'error': f'Недостаточно товара на складе: доступно {product_info.quantity}'},
            status=status.HTTP_400_BAD_REQUEST,
        )
    if item is None:
        item = OrderItem.objects.create(order=basket_order, product_info=product_info, quantity=new_quantity)
    else:
        item.quantity = new_quantity
        item.save(update_fields=['quantity'])
    return Response(BasketItemSerializer(item).data, status=status.HTTP_201_CREATED)


@api_view(['GET', 'POST'])
@permission_classes([IsAuthenticated])
def order(request):
    """GET возвращает заказы пользователя (корзина не входит), администратору — все заказы; POST подтверждает корзину."""
    if request.method == 'GET':
        orders = Order.objects.exclude(state='basket')
        if request.user.is_staff:
            # Администратор видит все заказы и email покупателя в каждом из них
            orders = orders.select_related('user')
            serializer_class = OrderStaffListSerializer
        else:
            orders = orders.filter(user=request.user)
            serializer_class = OrderListSerializer

        # Необязательный фильтр по статусу: ?state=sent
        state = request.query_params.get('state')
        if state:
            allowed_states = [code for code, _ in STATE_CHOICES if code != 'basket']
            if state not in allowed_states:
                return Response({'error': f'Недопустимый статус: {state}'}, status=status.HTTP_400_BAD_REQUEST)
            orders = orders.filter(state=state)

        orders = orders.prefetch_related('ordered_items__product_info__product')
        return Response(serializer_class(orders, many=True).data)

    serializer = OrderConfirmSerializer(data=request.data, context={'request': request})
    if not serializer.is_valid():
        # Ошибки валидации приводим к формату {'error': ...}, как в остальных эндпоинтах
        first_error = next(iter(serializer.errors.values()))[0]
        return Response({'error': str(first_error)}, status=status.HTTP_400_BAD_REQUEST)
    try:
        confirmed, mail_errors = confirm_order(
            serializer.validated_data['basket'], serializer.validated_data['contact'],
        )
    except OrderFailed as e:
        return Response({'error': str(e)}, status=status.HTTP_400_BAD_REQUEST)

    data = OrderDetailSerializer(confirmed).data
    # Заказ подтверждён, но письма могли не уйти: клиент получает список предупреждений
    data['warnings'] = mail_errors
    return Response(data, status=status.HTTP_201_CREATED)


@api_view(['GET', 'PATCH'])
@permission_classes([IsAdminOrderStateOrReadOnly])
def order_detail(request, order_id):
    """GET возвращает заказ пользователя (администратору — любой); PATCH меняет статус и уведомляет клиента."""
    orders = Order.objects.exclude(state='basket')
    if request.method == 'GET' and not request.user.is_staff:
        # Чтение доступно только владельцу; администратор читает и меняет статус любого заказа
        orders = orders.filter(user=request.user)
    try:
        order_obj = (
            orders.prefetch_related('ordered_items__product_info__product', 'ordered_items__product_info__shop')
            .select_related('contact')
            .get(id=order_id)
        )
    except Order.DoesNotExist:
        return Response({'error': 'Заказ не найден'}, status=status.HTTP_404_NOT_FOUND)

    if request.method == 'GET':
        return Response(OrderDetailSerializer(order_obj).data)

    serializer = OrderStateSerializer(order_obj, data=request.data, partial=True)
    serializer.is_valid(raise_exception=True)
    mail_errors = change_order_state(order_obj, serializer.validated_data['state'])
    data = OrderDetailSerializer(order_obj).data
    # Статус изменён, но письмо могло не уйти: клиент получает список предупреждений
    data['warnings'] = mail_errors
    return Response(data)


class ContactViewSet(mixins.ListModelMixin, mixins.CreateModelMixin, mixins.DestroyModelMixin, viewsets.GenericViewSet):
    """The current user's delivery addresses: list, create, delete."""
    serializer_class = ContactSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        return Contact.objects.filter(user=self.request.user)

    def perform_create(self, serializer):
        serializer.save(user=self.request.user)


@api_view(['PATCH', 'DELETE'])
@permission_classes([IsAuthenticated])
def basket_item(request, item_id):
    """PATCH changes the quantity of a basket item; DELETE removes it."""
    try:
        item = OrderItem.objects.select_related('product_info').get(
            id=item_id, order__user=request.user, order__state='basket',
        )
    except OrderItem.DoesNotExist:
        return Response({'error': 'Позиция не найдена'}, status=status.HTTP_404_NOT_FOUND)

    if request.method == 'DELETE':
        item.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)

    serializer = BasketQuantitySerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    quantity = serializer.validated_data['quantity']
    if quantity > item.product_info.quantity:
        return Response(
            {'error': f'Недостаточно товара на складе: доступно {item.product_info.quantity}'},
            status=status.HTTP_400_BAD_REQUEST,
        )
    item.quantity = quantity
    item.save(update_fields=['quantity'])
    return Response(BasketItemSerializer(item).data)
