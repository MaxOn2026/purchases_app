from django.shortcuts import render
from rest_framework import viewsets
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework_simplejwt.views import TokenObtainPairView

from .models import ConfirmEmailToken, ProductInfo
from .serializers import ConfirmEmailSerializer, ProductInfoSerializer, RegisterSerializer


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

