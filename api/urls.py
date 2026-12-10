from django.urls import include, path
from rest_framework.routers import DefaultRouter
from rest_framework_simplejwt.views import TokenRefreshView, TokenVerifyView
from .views import confirm_email, hello_world, me, register, CustomTokenObtainPairView, ProductInfoViewSet


router = DefaultRouter()
router.register('products', ProductInfoViewSet, basename='product')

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
]