import yaml
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from api.models import Shop
from api.services.import_data import ImportFailed, import_shop_data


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

        try:
            result = import_shop_data(data, shop)
        except ImportFailed as e:
            raise CommandError(str(e))

        for warning in result.warnings:
            self.stderr.write(self.style.WARNING(warning))

        self.stdout.write(f'Categories: {result.categories}')
        self.stdout.write(self.style.SUCCESS(f'Imported {result.goods} goods'))
