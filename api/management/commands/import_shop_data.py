import yaml
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from api.models import Category, Parameter, Product, ProductInfo, ProductParameter, Shop


class Command(BaseCommand):
    help = 'Import shop data (shop, categories, goods) from a YAML file into the database'

    def add_arguments(self, parser):
        parser.add_argument(
            'yaml_file',
            help='Path to the YAML file with shop data (e.g. data/shop1.yaml)',
        )

    @transaction.atomic
    def handle(self, *args, **options):
        yaml_path = options['yaml_file']

        try:
            with open(yaml_path, 'r', encoding='utf-8') as f:
                data = yaml.safe_load(f)
        except FileNotFoundError:
            raise CommandError(f'File not found: {yaml_path}')
        except yaml.YAMLError as e:
            raise CommandError(f'Invalid YAML: {e}')

        if not data or 'shop' not in data:
            raise CommandError('YAML file must contain a "shop" key')

        shop, _ = Shop.objects.get_or_create(name=data['shop'])
        self.stdout.write(f'Shop: {shop.name} (id={shop.id})')

        categories = {}
        for cat_data in data.get('categories') or []:
            category, _ = Category.objects.get_or_create(name=cat_data['name'])
            category.shops.add(shop)
            categories[cat_data['id']] = category
        self.stdout.write(f'Categories: {len(categories)}')

        goods_count = 0
        for good in data.get('goods') or []:
            category = categories.get(good.get('category'))
            if category is None:
                self.stderr.write(
                    self.style.WARNING(
                        f'Good {good.get("id")}: category {good.get("category")} not found in categories, skipping'
                    )
                )
                continue

            product, _ = Product.objects.get_or_create(
                name=good['name'],
                category=category,
            )

            product_info, _ = ProductInfo.objects.update_or_create(
                product=product,
                shop=shop,
                external_id=good['id'],
                defaults={
                    'model': good.get('model', ''),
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

            goods_count += 1

        self.stdout.write(self.style.SUCCESS(f'Imported {goods_count} goods'))
