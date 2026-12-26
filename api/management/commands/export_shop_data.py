from django.core.management.base import BaseCommand, CommandError

from api.models import Shop
from api.services.export_data import dump_shop_data, export_shop_data


class Command(BaseCommand):
    help = 'Export the goods of a shop to YAML in the same format as the price import'

    def add_arguments(self, parser):
        parser.add_argument(
            'shop_name',
            help='Shop name (e.g. Связной)',
        )
        parser.add_argument(
            'yaml_file',
            nargs='?',
            default=None,
            help='Path to the output YAML file; without it the price is printed to stdout',
        )

    def handle(self, *args, **options):
        shop_name = options['shop_name']

        # Название магазина не уникально в модели, поэтому оба случая — понятная ошибка команды
        try:
            shop = Shop.objects.get(name=shop_name)
        except Shop.DoesNotExist:
            raise CommandError(f'Магазин не найден: {shop_name}')
        except Shop.MultipleObjectsReturned:
            raise CommandError(f'Найдено несколько магазинов с названием: {shop_name}')

        data = export_shop_data(shop)
        text = dump_shop_data(data)

        yaml_path = options['yaml_file']
        if yaml_path is None:
            # Без файла YAML идёт в stdout: его можно перенаправить в файл средствами shell
            self.stdout.write(text, ending='')
        else:
            with open(yaml_path, 'w', encoding='utf-8') as f:
                f.write(text)
            self.stdout.write(self.style.SUCCESS(
                f'Экспортировано товаров: {len(data["goods"])} → {yaml_path}'
            ))
