from django.urls import path
from rest_framework_simplejwt.views import TokenRefreshView, TokenVerifyView
from .views import hello_world, me, CustomTokenObtainPairView


app_name = 'api'
urlpatterns = [
    path('hello/', hello_world),

    # Login with email + password, returns access and refresh tokens
    path('login/', CustomTokenObtainPairView.as_view(), name='login'),

    # JWT endpoints
    path('token/', CustomTokenObtainPairView.as_view(), name='token_obtain_pair'),   # get access+refresh tokens
    path('token/refresh/', TokenRefreshView.as_view(), name='token_refresh'),        # refresh access token
    path('token/verify/', TokenVerifyView.as_view(), name='token_verify'),           # verify token validity

    # Current user info (requires JWT in Authorization header)
    path('me/', me, name='me'),
]