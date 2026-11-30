from django.shortcuts import render
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework_simplejwt.views import TokenObtainPairView


@api_view(['GET'])
def hello_world(request):
    return Response({"message": "Hello World!"})


# Endpoint for obtaining a JWT token pair (access + refresh) using email + password.
# POST /api/token/  {"email": "...", "password": "..."}
class CustomTokenObtainPairView(TokenObtainPairView):
    # Our User model uses email as the login field instead of username
    username_field = "email"


# Endpoint for refreshing an expired access token using a refresh token.
# POST /api/token/refresh/  {"refresh": "..."}
# We can reuse the default TokenRefreshView directly in urls.py.


# Endpoint for verifying that a token is valid.
# POST /api/token/verify/  {"token": "..."}
# We can reuse the default TokenVerifyView directly in urls.py.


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

