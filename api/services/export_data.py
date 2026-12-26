"""Экспорт товаров магазина в YAML в формате, совместимом с импортом прайса."""

import yaml

from api.models import ProductInfo


def export_shop_data(shop) -> dict:
    """
    Собирает прайс магазина в структуру того же вида, что принимает import_shop_data:
    shop, categories (id, name) и goods (id, category, model, name, price, price_rrc,
    quantity, parameters). Экспортированный YAML можно снова загрузить импортом.

    Внешних id категорий в БД нет, поэтому категории нумеруются заново: 1, 2, ...
    В выгрузку попадают только товары указанного магазина, порядок — по external_id.
    """
    infos = (
        ProductInfo.objects.filter(shop=shop)
        .select_related('product__category')
        .prefetch_related('product_parameters__parameter')
        .order_by('external_id')
    )

    categories = []      # [{'id': 1, 'name': 'Смартфоны'}, ...] в порядке появления товаров
    category_ids = {}    # id категории в БД → её id в YAML
    goods = []

    for info in infos:
        category = info.product.category
        if category.id not in category_ids:
            category_ids[category.id] = len(categories) + 1
            categories.append({'id': category_ids[category.id], 'name': category.name})

        # Значения характеристик в БД хранятся строками; порядок фиксируем по имени параметра
        parameters = {
            product_parameter.parameter.name: product_parameter.value
            for product_parameter in sorted(
                info.product_parameters.all(), key=lambda item: item.parameter.name,
            )
        }

        goods.append({
            'id': info.external_id,
            'category': category_ids[category.id],
            'model': info.model,
            'name': info.product.name,
            'price': info.price,
            'price_rrc': info.price_rrc,
            'quantity': info.quantity,
            'parameters': parameters,
        })

    return {'shop': shop.name, 'categories': categories, 'goods': goods}


def dump_shop_data(data: dict) -> str:
    """YAML-текст прайса: кириллица без экранирования, порядок ключей как в словаре."""
    return yaml.safe_dump(data, allow_unicode=True, sort_keys=False)
