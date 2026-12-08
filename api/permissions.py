from rest_framework.permissions import BasePermission


class IsShop(BasePermission):
    def has_permission(self, request, view):
        if request.user.is_authenticated and request.user.type == "shop":
            return True
        return False