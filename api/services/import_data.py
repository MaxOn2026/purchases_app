from dataclasses import dataclass, field

from django.db import transaction

from api.models import Category, Parameter, Product, ProductInfo, ProductParameter, Shop


class ImportFailed(Exception):
    pass


@dataclass
class ImportResult:
    categories: int = 0
    goods: int = 0
    warnings: list[str] = field(default_factory=list)


def _require_keys(item: dict, keys: tuple[str, ...], where: str) -> None:
    missing = [key for key in keys if key not in item]
    if missing:
        raise ImportFailed(f'{where}: missing keys {", ".join(missing)}')


def import_shop_data(data: dict, shop: Shop) -> ImportResult:
    if not isinstance(data, dict):
        raise ImportFailed('YAML must contain a mapping at the top level')

    result = ImportResult()

    with transaction.atomic():
        categories = {}
        for cat_data in data.get('categories') or []:
            _require_keys(cat_data, ('id', 'name'), 'category')
            category, _ = Category.objects.get_or_create(name=cat_data['name'])
            category.shops.add(shop)
            categories[cat_data['id']] = category
            result.categories += 1

        for good in data.get('goods') or []:
            _require_keys(good, ('id', 'name', 'category'), 'good')

            category = categories.get(good['category'])
            if category is None:
                result.warnings.append(
                    f'Good {good["id"]}: category {good["category"]} not found in categories, skipping'
                )
                continue

            product, _ = Product.objects.get_or_create(name=good['name'], category=category)

            product_info, _ = ProductInfo.objects.update_or_create(
                product=product,
                shop=shop,
                external_id=good['id'],
                defaults={
                    'model': good.get('model', ''),
                    'description': good.get('description', ''),
                    'quantity': good.get('quantity', 0),
                    'price': good.get('price', 0),
                    'price_rrc': good.get('price_rrc', 0),
                },
            )

            for param_name, param_value in (good.get('parameters') or {}).items():
                parameter, _ = Parameter.objects.get_or_create(name=param_name)
                ProductParameter.objects.update_or_create(
                    product_info=product_info,
                    parameter=parameter,
                    defaults={'value': str(param_value)},
                )

            result.goods += 1

    return result
