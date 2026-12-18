from django.urls import include, path
from rest_framework.routers import DefaultRouter
from rest_framework_simplejwt.views import TokenRefreshView, TokenVerifyView
from .views import (
    confirm_email, hello_world, me, register, CustomTokenObtainPairView, ProductInfoViewSet,
    shop_orders, update_shop_state, upload_price, basket, basket_item, ContactViewSet, order, order_detail,
)


router = DefaultRouter()
router.register('products', ProductInfoViewSet, basename='product')
router.register('contacts', ContactViewSet, basename='contact')

app_name = 'api'
urlpatterns = [
    path('', include(router.urls)),
    path('hello/', hello_world),

    # Login with email + password, returns access and refresh tokens
    path('login/', CustomTokenObtainPairView.as_view(), name='login'),

    path('register/', register, name='register'),
    path('confirm-email/', confirm_email, name='confirm_email'),

    # JWT endpoints
    path('token/', CustomTokenObtainPairView.as_view(), name='token_obtain_pair'),   # get access+refresh tokens
    path('token/refresh/', TokenRefreshView.as_view(), name='token_refresh'),        # refresh access token
    path('token/verify/', TokenVerifyView.as_view(), name='token_verify'),           # verify token validity

    # Current user info (requires JWT in Authorization header)
    path('me/', me, name='me'),

    # Supplier endpoints (requires a user with type='shop' linked to a Shop)
    path('shop/state/', update_shop_state, name='shop_state'),
    path('shop/price/', upload_price, name='shop_price'),
    path('shop/orders/', shop_orders, name='shop_orders'),

    # Basket: an Order with state='basket' per user
    path('basket/', basket, name='basket'),
    path('basket/<int:item_id>/', basket_item, name='basket_item'),

    # Orders: POST confirms the basket, GET lists the user's confirmed orders
    path('order/', order, name='order'),
    path('order/<int:order_id>/', order_detail, name='order_detail'),
]