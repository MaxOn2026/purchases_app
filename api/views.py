import yaml
from django.shortcuts import render
from rest_framework import viewsets, status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework_simplejwt.views import TokenObtainPairView

from .models import ConfirmEmailToken, Order, ProductInfo, Shop
from .permissions import IsShop
from .serializers import (
    ConfirmEmailSerializer, ProductInfoSerializer, RegisterSerializer,
    ShopOrderSerializer, ShopStateSerializer,
)
from .services.import_data import ImportFailed, import_shop_data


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


class ProductInfoViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = ProductInfo.objects.select_related('product__category', 'shop').prefetch_related(
        'product_parameters__parameter',
    )
    serializer_class = ProductInfoSerializer
    permission_classes = [IsAuthenticated]
    filterset_fields = ('shop', 'product__category', 'price')
    search_fields = ('product__name', 'model')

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
