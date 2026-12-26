from rest_framework.permissions import SAFE_METHODS, BasePermission


class IsShop(BasePermission):
    def has_permission(self, request, view):
        if request.user.is_authenticated and request.user.type == "shop":
            return True
        return False


class IsAdminOrReadOnly(BasePermission):
    """Чтение разрешено аутентифицированным пользователям, изменение — только администратору (is_staff)."""

    # Общий текст отказа: подклассы уточняют его под конкретное действие
    message = 'Недостаточно прав для изменения'

    def has_permission(self, request, view):
        if not (request.user and request.user.is_authenticated):
            return False
        if request.method in SAFE_METHODS:
            return True
        return request.user.is_staff


class IsAdminOrderStateOrReadOnly(IsAdminOrReadOnly):
    """Смена статуса заказа: покупатель получает 403 с понятной причиной."""

    message = 'Недостаточно прав для смены статуса'