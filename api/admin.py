import yaml
from django import forms
from django.conf import settings
from django.contrib import admin, messages
from django.shortcuts import redirect
from django.template.response import TemplateResponse
from django.urls import path

from .models import (
    Category, ConfirmEmailToken, Contact, Order, OrderItem, Parameter, Product, ProductInfo,
    ProductParameter, Shop, User,
)
from .services.import_data import ImportFailed
from .services.orders import notify_state_changed
from .tasks import do_import


class UserCreationForm(forms.ModelForm):
    """Создание пользователя в админке: email и пароль, username модель заполняет из email."""
    password1 = forms.CharField(label='Пароль', widget=forms.PasswordInput)
    password2 = forms.CharField(label='Повтор пароля', widget=forms.PasswordInput)

    class Meta:
        model = User
        fields = ('email', 'first_name', 'last_name', 'type', 'is_staff', 'is_active')

    def clean(self):
        cleaned = super().clean()
        if cleaned.get('password1') and cleaned.get('password1') != cleaned.get('password2'):
            self.add_error('password2', 'Пароли не совпадают')
        return cleaned

    def save(self, commit=True):
        user = super().save(commit=False)
        user.set_password(self.cleaned_data['password1'])
        if commit:
            user.save()
        return user


class UserChangeForm(forms.ModelForm):
    """Правка пользователя: пароль меняется, только если поле заполнено."""
    password = forms.CharField(
        label='Новый пароль', required=False, widget=forms.PasswordInput,
        help_text='Оставьте пустым, чтобы не менять пароль',
    )

    class Meta:
        model = User
        fields = (
            'email', 'first_name', 'last_name', 'company', 'position', 'type',
            'is_active', 'is_staff', 'is_superuser',
        )

    def save(self, commit=True):
        user = super().save(commit=False)
        if self.cleaned_data.get('password'):
            user.set_password(self.cleaned_data['password'])
        if commit:
            user.save()
        return user


@admin.register(User)
class UserAdmin(admin.ModelAdmin):
    """Пользователи: вход в админку по email, пароль задаётся в карточке."""
    form = UserChangeForm
    add_form = UserCreationForm
    list_display = ('email', 'first_name', 'last_name', 'type', 'is_staff', 'is_active')
    list_filter = ('type', 'is_staff', 'is_active')
    search_fields = ('email', 'first_name', 'last_name')
    ordering = ('email',)
    fieldsets = (
        (None, {'fields': ('email', 'password')}),
        ('Личные данные', {'fields': ('first_name', 'last_name', 'company', 'position')}),
        ('Доступ', {'fields': ('type', 'is_active', 'is_staff', 'is_superuser')}),
    )
    add_fieldsets = (
        (None, {
            'classes': ('wide',),
            'fields': (
                'email', 'password1', 'password2', 'first_name', 'last_name',
                'type', 'is_staff', 'is_active',
            ),
        }),
    )

    def get_fieldsets(self, request, obj=None):
        # При создании показываем поля с паролем, при правке — обычные
        if obj is None:
            return self.add_fieldsets
        return super().get_fieldsets(request, obj)

    def get_form(self, request, obj=None, change=False, **kwargs):
        if obj is None:
            kwargs['form'] = self.add_form
        return super().get_form(request, obj, change=change, **kwargs)


class ImportPriceForm(forms.Form):
    """Форма запуска импорта прайса из админки: магазин и YAML-файл."""
    shop = forms.ModelChoiceField(queryset=Shop.objects.all(), label='Магазин')
    yaml_file = forms.FileField(label='Файл прайса (YAML)')


@admin.register(Shop)
class ShopAdmin(admin.ModelAdmin):
    """Магазины: статус приёма заказов, привязанный пользователь и импорт прайса из админки."""
    list_display = ('name', 'url', 'user', 'state')
    list_filter = ('state',)
    search_fields = ('name',)
    change_list_template = 'admin/api/shop/change_list.html'

    def get_urls(self):
        # Своя страница импорта: /admin/api/shop/import/ (ссылка есть на списке магазинов)
        custom_urls = [
            path('import/', self.admin_site.admin_view(self.import_price), name='api_shop_import_price'),
        ]
        return custom_urls + super().get_urls()

    def import_price(self, request):
        """
        Импорт прайса из YAML-файла через Celery-задачу do_import.

        В eager-режиме (по умолчанию) импорт выполняется сразу и администратор видит итог;
        при запущенном брокере задача ставится в очередь и страница показывает её id.
        """
        if request.method == 'POST':
            form = ImportPriceForm(request.POST, request.FILES)
            if form.is_valid():
                shop = form.cleaned_data['shop']
                try:
                    yaml_text = form.cleaned_data['yaml_file'].read().decode('utf-8')
                except UnicodeDecodeError:
                    messages.error(request, 'Файл прайса должен быть в кодировке UTF-8')
                else:
                    error = self._validate_price_yaml(yaml_text, shop)
                    if error:
                        messages.error(request, error)
                    else:
                        self._run_import(request, shop, yaml_text)
                        return redirect('admin:api_shop_import_price')
        else:
            form = ImportPriceForm()

        context = {
            **self.admin_site.each_context(request),
            'title': 'Импорт прайса',
            'form': form,
            'opts': self.model._meta,
        }
        return TemplateResponse(request, 'admin/api/shop/import_price.html', context)

    @staticmethod
    def _validate_price_yaml(yaml_text, shop):
        """Проверяет YAML до постановки задачи. Возвращает текст ошибки или None."""
        try:
            data = yaml.safe_load(yaml_text)
        except yaml.YAMLError as e:
            return f'Некорректный YAML: {e}'
        if not isinstance(data, dict):
            return 'YAML должен содержать словарь на верхнем уровне'
        file_shop = data.get('shop')
        if file_shop and file_shop != shop.name:
            return f'В файле указан магазин «{file_shop}», а выбран «{shop.name}»'
        return None

    @staticmethod
    def _run_import(request, shop, yaml_text):
        """Ставит задачу импорта и показывает администратору итог импорта или id задачи."""
        try:
            task = do_import.delay(shop.id, yaml_text)
        except ImportFailed as e:
            messages.error(request, f'Импорт не выполнен: {e}')
            return
        if settings.CELERY_TASK_ALWAYS_EAGER:
            # Задача выполнена сразу, поэтому результат уже доступен
            result = task.result
            messages.success(
                request,
                f'Импорт выполнен: категорий — {result["categories"]}, товаров — {result["goods"]}',
            )
            for warning in result['warnings']:
                messages.warning(request, warning)
        else:
            messages.success(request, f'Задача импорта поставлена в очередь (id: {task.id})')


@admin.register(Category)
class CategoryAdmin(admin.ModelAdmin):
    list_display = ('name',)
    search_fields = ('name',)
    filter_horizontal = ('shops',)


@admin.register(Product)
class ProductAdmin(admin.ModelAdmin):
    list_display = ('name', 'category')
    list_filter = ('category',)
    search_fields = ('name',)


class ProductParameterInline(admin.TabularInline):
    """Характеристики товара в карточке склада."""
    model = ProductParameter
    extra = 0


@admin.register(ProductInfo)
class ProductInfoAdmin(admin.ModelAdmin):
    """Склад: остаток и цены товара в разрезе магазина."""
    list_display = ('product', 'shop', 'model', 'quantity', 'price', 'price_rrc')
    list_filter = ('shop', 'product__category')
    search_fields = ('product__name', 'model')
    inlines = (ProductParameterInline,)


@admin.register(Parameter)
class ParameterAdmin(admin.ModelAdmin):
    list_display = ('name',)
    search_fields = ('name',)


@admin.register(Contact)
class ContactAdmin(admin.ModelAdmin):
    list_display = ('user', 'first_name', 'last_name', 'city', 'street', 'phone')
    search_fields = ('user__email', 'last_name')


class OrderItemInline(admin.TabularInline):
    """Позиции заказа в карточке заказа."""
    model = OrderItem
    extra = 0


@admin.register(Order)
class OrderAdmin(admin.ModelAdmin):
    """Заказы: смена статуса в админке так же уведомляет клиента, как и через API."""
    list_display = ('id', 'user', 'state', 'dt')
    list_filter = ('state',)
    search_fields = ('user__email',)
    inlines = (OrderItemInline,)

    def save_model(self, request, obj, form, change):
        # Прежний статус нужен, чтобы понять, изменил ли его администратор в форме
        old_state = None
        if change:
            old_state = Order.objects.filter(pk=obj.pk).values_list('state', flat=True).first()
        super().save_model(request, obj, form, change)
        if old_state is not None and old_state != obj.state and obj.state != 'basket':
            # Ошибка почты не откатывает статус: администратор видит предупреждение в админке
            for error in notify_state_changed(obj, old_state, obj.state):
                self.message_user(request, error, level=messages.WARNING)


@admin.register(ConfirmEmailToken)
class ConfirmEmailTokenAdmin(admin.ModelAdmin):
    list_display = ('user', 'key', 'created_at')
    readonly_fields = ('key', 'created_at')
    search_fields = ('user__email',)

