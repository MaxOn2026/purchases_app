# purchases_app

Backend сервис автоматизации закупок для розничной сети. Всё взаимодействие идёт через REST API:
покупатели собирают корзину, выбирают адрес доставки и оформляют заказы, поставщики загружают
прайс-листы в YAML и управляют приёмом заказов, администратор меняет статусы заказов.

## Стек

- Python 3.14 (версия закреплена в `.python-version`), зависимости управляются через `uv` (`pyproject.toml`, `uv.lock`)
- Django 6.1 и Django REST Framework
- JWT-аутентификация: `djangorestframework-simplejwt`; сессии оставлены для админки
- `django-filter` и `SearchFilter` — фильтрация и поиск в каталоге
- `django-rest-passwordreset` — сброс пароля по email
- `PyYAML` — импорт и экспорт прайс-листов поставщиков
- `Celery` с брокером Redis — фоновые задачи: отправка писем и импорт прайса из админки
- SQLite (`db.sqlite3`)

## Требования

- Python 3.14
- менеджер зависимостей [uv](https://docs.astral.sh/uv/)
- Docker с плагином Compose — необязательно, для запуска в контейнерах (см. «Запуск в Docker»)

## Установка и запуск

Команды выполняются из корня проекта:

```bash
uv sync                                                      # создать .venv и установить зависимости
.venv/bin/python manage.py migrate                           # применить миграции
.venv/bin/python manage.py import_shop_data data/shop1.yaml  # загрузить пример прайса (необязательно)
.venv/bin/python manage.py createsuperuser                   # администратор для /admin/ и смены статусов
.venv/bin/python manage.py runserver                         # сервер разработки
```

API доступен по адресу `http://127.0.0.1:8000/api/`, админка — `http://127.0.0.1:8000/admin/`.

Прайс поставщика можно загрузить и через API: `POST /api/shop/price/` (см. раздел «Поставщик»).
Формат YAML-файла показан в `data/shop1.yaml`: ключи `shop`, `categories` (`id`, `name`) и
`goods` (`id`, `category`, `model`, `name`, `price`, `price_rrc`, `quantity`, `parameters`).
Повторный импорт обновляет существующие категории и товары (`get_or_create` и `update_or_create`).

## Запуск в Docker

В корне проекта лежат `Dockerfile` (образ на `python:3.14-slim`, зависимости ставятся через `uv`
по `uv.lock`) и `docker-compose.yml` с тремя сервисами: `web` (Django), `worker` (Celery) и
`redis` (брокер). Нужен установленный Docker с плагином Compose (`docker compose version`).

```bash
docker compose up --build                                    # собрать образ и запустить сервисы
docker compose exec web python manage.py createsuperuser     # администратор для /admin/
docker compose exec web python manage.py import_shop_data data/shop1.yaml  # пример прайса
docker compose logs worker                                   # письма и задачи Celery
docker compose down                                          # остановить (том с базой сохраняется)
```

- API — `http://127.0.0.1:8000/api/`, админка — `http://127.0.0.1:8000/admin/`;
- `web` при старте применяет миграции (`manage.py migrate --noinput`) и запускает `runserver`
  на `0.0.0.0:8000`; это режим разработки (`DJANGO_DEBUG=1`), поэтому статика админки отдаётся
  без дополнительной настройки;
- `worker` выполняет задачи `send_email` и `do_import`: в compose включена настоящая очередь
  (`CELERY_TASK_ALWAYS_EAGER=0`), брокер — `redis://redis:6379/0`, результаты — база 1;
- файл SQLite лежит в томе `sqlite_data`, путь к нему задаёт `DJANGO_SQLITE_PATH=/app/db/db.sqlite3`:
  пользователи, товары и заказы сохраняются между запусками, а `docker compose down -v` удаляет
  и базу;
- письма по умолчанию печатаются в лог контейнера (консольный `EMAIL_BACKEND`) — смотрите
  `docker compose logs worker`; для реальной отправки задайте переменные `EMAIL_*`
  в `docker-compose.yml`;
- порт Redis (6379) не публикуется, снаружи открыт только `8000`;
- в образ не попадают `.venv`, `db.sqlite3` и служебные файлы — они перечислены в `.dockerignore`.

## Экспорт прайса

Прайс магазина выгружается в YAML командой управления. Формат совпадает с форматом импорта,
поэтому файл можно снова загрузить через `import_shop_data` или `POST /api/shop/price/`:

```bash
.venv/bin/python manage.py export_shop_data "Связной"                     # YAML в стандартный вывод
.venv/bin/python manage.py export_shop_data "Связной" data/svyaznoy.yaml  # запись в файл
```

- выгружаются только товары указанного магазина, порядок — по `external_id`;
- категории нумеруются заново (`1`, `2`, ...): внешних id категорий в БД нет;
- `model`, `name`, `price`, `price_rrc`, `quantity` и характеристики (`parameters`) берутся из БД,
  кириллица записывается в YAML без экранирования;
- без второго аргумента YAML печатается в стандартный вывод, с файлом печатается строка
  «Экспортировано товаров: N → путь»;
- если магазина с таким названием нет или название неоднозначно, команда завершается ошибкой.

## Асинхронные задачи (Celery)

Письма (`send_email`) и импорт прайса из админки (`do_import`) выполняются задачами Celery
(`api/tasks.py`). По умолчанию включён eager-режим: задачи выполняются сразу в том же процессе,
поэтому для разработки и тестов Redis и воркер не нужны (`CELERY_TASK_ALWAYS_EAGER=1`).

Чтобы задачи выполнялись через очередь:

```bash
sudo apt install redis-server                  # или: docker run -p 6379:6379 redis
export CELERY_TASK_ALWAYS_EAGER=0
.venv/bin/celery -A purchases worker -l info   # воркер в отдельном терминале
```

- брокер — Redis (`CELERY_BROKER_URL`, по умолчанию `redis://localhost:6379/0`),
  результаты — база 1 (`CELERY_RESULT_BACKEND`);
- сообщения и результаты сериализуются в JSON, аргументы задач — только простые типы;
- страница импорта прайса в админке (`/admin/api/shop/import/`) в eager-режиме сразу показывает
  число импортированных категорий и товаров, а при работе через очередь — id поставленной задачи;
- при ошибке SMTP в eager-режиме исключение доходит до вызывающего кода, поэтому ответы API
  по-прежнему содержат поле `warnings`; при работе через очередь ошибка остаётся в логе воркера.

## Переменные окружения

Настройки читаются из переменных окружения (`purchases/settings.py`). Значения по умолчанию
подходят для локальной разработки, поэтому запускать проект можно без дополнительных настроек.

| Переменная | По умолчанию | Назначение |
| --- | --- | --- |
| `DJANGO_SECRET_KEY` | небезопасный ключ для разработки из `settings.py` | секретный ключ Django; в продакшене обязателен |
| `DJANGO_DEBUG` | `True` | режим отладки; истина — `1`, `true`, `yes`, `on` |
| `DJANGO_ALLOWED_HOSTS` | пусто | разрешённые хосты через запятую |
| `DJANGO_SQLITE_PATH` | `db.sqlite3` в корне проекта | путь к файлу базы SQLite (в Docker — файл в томе) |
| `EMAIL_BACKEND` | `django.core.mail.backends.console.EmailBackend` | бэкенд отправки писем |
| `EMAIL_HOST` | `localhost` | хост SMTP-сервера |
| `EMAIL_PORT` | `25` | порт SMTP-сервера |
| `EMAIL_HOST_USER` | пусто | логин SMTP |
| `EMAIL_HOST_PASSWORD` | пусто | пароль SMTP |
| `EMAIL_USE_TLS` | `False` | использовать TLS для SMTP |
| `DEFAULT_FROM_EMAIL` | `noreply@purchases.local` | адрес отправителя писем |
| `ADMIN_EMAIL` | `admin@purchases.local` | получатель накладной по заказу |
| `CELERY_BROKER_URL` | `redis://localhost:6379/0` | брокер задач Celery |
| `CELERY_RESULT_BACKEND` | `redis://localhost:6379/1` | хранилище результатов задач |
| `CELERY_TASK_ALWAYS_EAGER` | `True` | выполнять задачи синхронно, без брокера и воркера |

Пример настроек для продакшена:

```bash
export DJANGO_SECRET_KEY='длинный-случайный-ключ'
export DJANGO_DEBUG=0
export DJANGO_ALLOWED_HOSTS=example.com,www.example.com
```

Файл `.env` добавлен в `.gitignore`. Настройки читаются только из окружения, поэтому `.env`
нужно загрузить в текущую оболочку: `set -a; source .env; set +a` перед запуском `manage.py`.

## Настройка email

По умолчанию используется консольный бэкенд: письма печатаются в консоль, где запущен `runserver`.
Сервис отправляет письма:

- подтверждение регистрации — токен `ConfirmEmailToken`;
- сброс пароля — `django-rest-passwordreset`;
- подтверждение заказа — покупателю, с составом заказа и адресом доставки;
- накладная по заказу — на `ADMIN_EMAIL`, позиции сгруппированы по магазинам.

Для реальной отправки включите SMTP-бэкенд и укажите параметры сервера:

```bash
export EMAIL_BACKEND=django.core.mail.backends.smtp.EmailBackend
export EMAIL_HOST=smtp.example.com
export EMAIL_PORT=587
export EMAIL_HOST_USER=user@example.com
export EMAIL_HOST_PASSWORD=пароль
export EMAIL_USE_TLS=1
export DEFAULT_FROM_EMAIL=noreply@example.com
export ADMIN_EMAIL=admin@example.com
```

Ошибка почты не отменяет подтверждение заказа: заказ остаётся подтверждённым, а в ответе
`POST /api/order/` появляется поле `warnings` с текстами ошибок отправки.

## Роли пользователей

- **Покупатель** (`type='buyer'`, значение по умолчанию) — каталог, корзина, адреса доставки,
  оформление и просмотр своих заказов.
- **Поставщик** (`type='shop'`, должен быть связан с магазином `Shop`) — статус приёма заказов,
  загрузка прайса, просмотр заказов со своими товарами. Доступ проверяет класс `IsShop`.
- **Администратор** (`is_staff=True`) — просмотр всех заказов, смена их статуса с уведомлением
  клиента, управление остатками и ценами (склад), админка Django.

Покупатель регистрируется через `POST /api/register/` и подтверждает email. Пользователя
с типом `shop` и администратора создают через `manage.py createsuperuser`, `manage.py shell` или админку.

## Аутентификация

Основной способ — JWT. Токен передаётся заголовком `Authorization: Bearer <access>`.
По умолчанию все эндпоинты требуют аутентификации (`IsAuthenticated` в `DEFAULT_PERMISSION_CLASSES`).
Отказы в правах возвращаются в формате DRF: `401` для анонимного пользователя и `403` для
пользователя без нужной роли, тело ответа — `{"detail": "..."}`.

| Метод и путь | Тело запроса | Ответ |
| --- | --- | --- |
| `POST /api/register/` | `first_name`, `last_name`, `email`, `password` | `201`; пользователь создаётся неактивным, на email уходит токен |
| `POST /api/confirm-email/` | `email`, `token` | `200`; пользователь становится активным |
| `POST /api/login/` или `POST /api/token/` | `email`, `password` | `200` с полями `access` и `refresh` |
| `POST /api/token/refresh/` | `refresh` | `200` с новым `access` |
| `POST /api/token/verify/` | `token` | `200`, если токен действителен |
| `POST /api/password_reset/` | `email` | `200`; письмо с токеном отправляется на email |
| `POST /api/password_reset/validate_token/` | `token` | `200`, если токен действителен |
| `POST /api/password_reset/confirm/` | `password`, `token` | `200`, пароль изменён |
| `GET /api/me/` | — | текущий пользователь: `id`, `email`, `first_name`, `last_name`, `type` |

Токен сброса пароля — случайная строка длиной 20–30 символов. Запросы сброса ограничены
throttling (`django-rest-passwordreset`). Неверный пароль при входе возвращает `401`.

## Эндпоинты

Все пути указаны относительно `/api/`. Если явно не сказано иное, требуется аутентификация,
а выборка ограничена объектами текущего пользователя: чужие объекты возвращают `404`.
Исключение — администратор (`is_staff`): он видит все заказы и может менять остатки товаров.

### Каталог

| Метод и путь | Описание |
| --- | --- |
| `GET /api/products/` | список товаров с ценами и остатками |
| `GET /api/products/<id>/` | один товар |
| `PATCH /api/products/<id>/` | `200`: изменение остатка и цен, только администратор (`is_staff`) |

Параметры списка: `shop` — id магазина, `product__category` — id категории, `price` — цена,
`search` — поиск по названию товара и модели. Пагинации нет: возвращается массив объектов
с полями `id`, `name`, `category`, `shop`, `model`, `description`, `quantity`, `price`,
`price_rrc`, `parameters` (список `{"name": ..., "value": ...}`).

Склад: `PATCH /api/products/<id>/` принимает `quantity`, `price`, `price_rrc`. Остальные поля
(`model`, `description`, `name`, `shop`, `category`) только для чтения и молча игнорируются.
Ответ — полная карточка товара, как в `GET /api/products/<id>/`. Покупатель получает `403`
с текстом «Недостаточно прав для изменения».

### Корзина

| Метод и путь | Тело запроса | Описание |
| --- | --- | --- |
| `GET /api/basket/` | — | позиции корзины; корзина создаётся при первом обращении |
| `POST /api/basket/` | `product_info`, `quantity` | `201`: позиция добавлена; у существующей количество увеличивается |
| `PATCH /api/basket/<item_id>/` | `quantity` | `200`: количество заменено на переданное |
| `DELETE /api/basket/<item_id>/` | — | `204`: позиция удалена |

Позиция корзины: `id`, `product_info` (id для последующих запросов), `name`, `shop`, `price`,
`quantity`, `sum`, где `sum = price * quantity`. Если количество превышает остаток на складе,
возвращается `400` с `{"error": "Недостаточно товара на складе: доступно N"}`.

### Адреса доставки

| Метод и путь | Описание |
| --- | --- |
| `GET /api/contacts/` | список адресов пользователя |
| `POST /api/contacts/` | `201`: новый адрес |
| `DELETE /api/contacts/<id>/` | `204`: адрес удалён |

Обязательные поля: `first_name`, `last_name`, `city`, `street`, `phone`.
Необязательные: `middle_name`, `email`, `house`, `structure`, `building`, `apartment`.
Удаление адреса не удаляет оформленные заказы: ссылка `Order.contact` обнуляется (`SET_NULL`).

### Заказы

| Метод и путь | Тело запроса | Описание |
| --- | --- | --- |
| `POST /api/order/` | `basket_id`, `contact_id` | `201`: корзина подтверждена, остатки списаны, статус `new` |
| `GET /api/order/` | — | список подтверждённых заказов пользователя (корзина не входит); администратору — все заказы с полем `user` |
| `GET /api/order/<id>/` | — | детали заказа: позиции (`id`, `name`, `shop`, `price`, `quantity`, `sum`), `contact`, `total_price`; администратору доступен любой заказ |
| `PATCH /api/order/<id>/` | `state` | `200`: смена статуса, только администратор (`is_staff`); клиенту уходит письмо, ошибки почты — в `warnings` |

Статусы заказа: `new` (Новый), `confirmed` (Подтвержден), `assembled` (Собран), `sent` (Отправлен),
`delivered` (Доставлен), `canceled` (Отменен); `basket` — служебный статус корзины.
В ответах `GET /api/order/` и `GET /api/order/<id>/` поле `state` отдаётся по-русски
(человекочитаемое название), а `PATCH` принимает код статуса. Статус `basket` через `PATCH`
установить нельзя.

Список заказов администратора: в каждом элементе дополнительно есть `user` (email покупателя).
Необязательный параметр `?state=sent` фильтрует заказы по коду статуса (кроме `basket`),
неизвестный статус возвращает `400` с `{"error": "Недопустимый статус: ..."}`. Для покупателя
ответ `GET /api/order/` не меняется: только его заказы и без поля `user`.

Подтверждение заказа (`POST /api/order/`):

- корзина и адрес ищутся только среди объектов текущего пользователя, иначе `400`;
- пустая корзина и нехватка остатков возвращают `400` с `{"error": "..."}`;
- остатки проверяются и списываются в одной транзакции под `select_for_update()`,
  поэтому параллельные заказы не могут уйти в минус;
- письмо покупателю и накладная администратору отправляются после фиксации транзакции;
  ошибка почты не отменяет заказ, её текст возвращается в поле `warnings`;
- после смены статуса администратором клиенту отправляется письмо «Статус заказа №N изменён»
  со старым и новым статусом; если статус не изменился, письма нет; ошибка почты не отменяет
  смену статуса, её текст возвращается в поле `warnings` ответа `PATCH /api/order/<id>/`.

### Поставщик

Все эндпоинты требуют пользователя с `type='shop'`, связанного с магазином `Shop`
(класс `IsShop`). Покупатель получает `403`, анонимный пользователь — `401`.

| Метод и путь | Тело запроса | Описание |
| --- | --- | --- |
| `PATCH /api/shop/state/` | `state` (`true` / `false`) | `200`: магазин принимает или не принимает новые заказы |
| `POST /api/shop/price/` | `multipart/form-data`, поле `file` | `200`: прайс загружен, ответ `{"categories": N, "goods": M, "warnings": [...]}` |
| `GET /api/shop/orders/` | — | заказы, в которых есть товары магазина (корзина не входит) |

Заказ поставщика: `id`, `dt`, `state` (код статуса), `items` — только позиции его магазина
(`id`, `name`, `price`, `quantity`). Если к пользователю не привязан магазин, возвращается
`400` с `{"error": "К данному пользователю не привязан магазин"}`.

Пример загрузки прайса:

```bash
curl -X POST http://127.0.0.1:8000/api/shop/price/ \
  -H "Authorization: Bearer $ACCESS" \
  -F file=@data/shop1.yaml
```

### Админка Django

Доступна по `/admin/` пользователям с `is_staff=True` (суперпользователь создаётся командой
`manage.py createsuperuser`, вход по email). Зарегистрированы все модели: `User`, `Shop`,
`Category`, `Product`, `ProductInfo` (характеристики — inline), `Parameter`, `Contact`,
`Order` (позиции — inline), `ConfirmEmailToken`.

- склад: остаток и цены (`quantity`, `price`, `price_rrc`) правятся в карточке `ProductInfo`;
- заказы: смена статуса в карточке `Order` отправляет клиенту такое же письмо, как
  `PATCH /api/order/<id>/`; при ошибке почты администратор видит предупреждение, статус сохраняется;
- пользователи: в карточке задаются пароль, тип и `is_staff`; при создании `username`
  заполняется из email;
- импорт прайса: страница «Импорт прайса» (`/admin/api/shop/import/`, ссылка есть в списке
  магазинов) загружает YAML-файл задачей `do_import`; YAML проверяется до постановки задачи
  (синтаксис, словарь на верхнем уровне, совпадение поля `shop` с выбранным магазином).

### Формат ошибок

- `400` и `404`, сформированные представлением: `{"error": "текст"}`;
- ошибки валидации сериализаторов: стандартный формат DRF по полям, например
  `{"quantity": ["Ensure this value is greater than or equal to 1."]}`;
  для `POST /api/order/` ошибки приводятся к `{"error": "..."}`;
- отказы в правах: `401` для анонимного пользователя и `403` для пользователя без нужной роли,
  тело ответа — `{"detail": "..."}`; при `PATCH /api/order/<id>/` покупатель получает
  `403` с текстом «Недостаточно прав для смены статуса», при `PATCH /api/products/<id>/` —
  «Недостаточно прав для изменения».

### Тесты

```bash
.venv/bin/python manage.py test api --noinput --keepdb
```

Тесты лежат в `api/tests.py` и покрывают вход и регистрацию, подтверждение email, сброс пароля
с throttling, права доступа (`IsShop`, `IsAdminOrReadOnly`), каталог с фильтрами и поиском,
корзину, адреса доставки, подтверждение заказа (включая сбой почты), список, детали и смену
статуса заказа, уведомление клиента о смене статуса, админский доступ к заказам, складу
и Django admin, загрузку прайса, экспорт прайса в YAML с повторным импортом (round-trip),
сохранение заказа при удалении адреса, а также задачи Celery (`send_email`, `do_import`)
и страницу импорта прайса в админке.

### Структура проекта

- `purchases/` — настройки (`settings.py`), корневые маршруты и конфигурация Celery (`celery.py`);
- `api/models.py` — `User`, `Shop`, `Category`, `Product`, `ProductInfo`, `Parameter`,
  `ProductParameter`, `Contact`, `Order`, `OrderItem`, `ConfirmEmailToken`;
- `api/serializers.py` — сериализаторы запросов и ответов;
- `api/views.py` — представления, `api/urls.py` — маршруты;
- `api/permissions.py` — классы прав `IsShop`, `IsAdminOrReadOnly`, `IsAdminOrderStateOrReadOnly`;
- `api/admin.py` — админка Django: склад, заказы, пользователи, импорт прайса из YAML;
- `api/tasks.py` — задачи Celery `send_email` и `do_import`;
- `api/templates/admin/api/shop/` — шаблоны страницы импорта прайса;
- `api/services/import_data.py` — импорт прайса, `api/services/export_data.py` — экспорт прайса в YAML,
  `api/services/orders.py` — подтверждение заказа, письма и уведомление о смене статуса;
- `api/management/commands/import_shop_data.py` и `export_shop_data.py` — команды импорта и экспорта YAML;
- `api/signals.py` — письмо со сбросом пароля (через задачу `send_email`);
- `api/tests.py` — тесты;
- `data/shop1.yaml` — пример прайса поставщика.

