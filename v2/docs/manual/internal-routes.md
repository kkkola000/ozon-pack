# Полный реестр внутренних HTTP-маршрутов

[Содержание](README.md) · [Кнопки](ui-reference.md) · [Внешние API](external-api.md)

Срез **2.0.0a52 / 10.12.2026**. Реестр извлечён из декораторов маршрутов Python, с учётом префикса печати: **141 сочетание метода и пути**. Он описывает запросы **к самой панели**, а не к маркетплейсам. Параметры `{id}` и другие имена в фигурных скобках — параметры пути; фильтры, CSRF, JSON и одноразовые разрешения определяются обработчиком.

В последней колонке — функция, принимающая запрос; ссылка на источник позволяет проверить ограничения и передаваемый сервису пакет. Пользовательская последовательность раскрыта в [справочнике интерфейса](ui-reference.md), фоновая — в [процессах](processes.md).

Автоматические файлы `/static-v2/*` обслуживаются StaticFiles и не входят в число 141. Swagger/ReDoc/OpenAPI публично отключены конфигурацией приложения. Динамический цикл регистрации пустых разделов в оболочке не добавляет маршрутов для уже реализованных разделов этого среза.

## Счётчики верхнего меню

| Метод | Путь | Доступ и назначение | Обработчик |
|---|---|---|---|
| GET | `/api/v2/navigation/counts` | Авторизованный сотрудник; только разрешённые разделы `pack`, `orders`, `returns`. Числа из локальной базы, `Cache-Control: no-store`; без фильтров страницы и внешнего API | `web.routes.navigation_counts` → `web.navigation.Navigation.counts` |

## Состояние приложения

Без пользовательской кнопки. `/healthz` — процесс/версия; `/readyz` — соединение с БД и соответствие схемы.

Источник: [bootstrap/app.py](../../src/pack_v2/bootstrap/app.py).

| Метод | Путь | Обработчик |
|---|---|---|
| `GET` | `/healthz` | `health` |
| `GET` | `/readyz` | `readiness` |

## Вход, оболочка, текущий пользователь

Формы входа/выхода, настройки, служебные сведения и создание сотрудника. Права проверяются по конкретной операции.

Источник: [web/routes.py](../../src/pack_v2/web/routes.py).

| Метод | Путь | Обработчик |
|---|---|---|
| `GET` | `/login` | `login_page` |
| `POST` | `/login` | `login` |
| `POST` | `/logout` | `logout` |
| `GET` | `/` | `home` |
| `GET` | `/settings` | `settings` |
| `GET` | `/settings/printing` | `printing` |
| `GET` | `/api/v2/me` | `me` |
| `GET` | `/api/v2/modules` | `modules` |
| `POST` | `/api/v2/users` | `create_user` |

## Кабинеты

Владелец/администратор; изменяющие запросы с CSRF и ревизией, где она предусмотрена. Формы и JSON — два входа в сервис кабинетов.

Источник: [integrations/api.py](../../src/pack_v2/integrations/api.py).

| Метод | Путь | Обработчик |
|---|---|---|
| `GET` | `/api/v2/accounts` | `accounts` |
| `POST` | `/api/v2/accounts` | `create` |
| `PATCH` | `/api/v2/accounts/{account_id}` | `update` |
| `POST` | `/api/v2/accounts/{account_id}/active` | `active` |
| `POST` | `/api/v2/accounts/{account_id}/check` | `check` |
| `POST` | `/settings/accounts` | `create_form` |
| `POST` | `/settings/accounts/{account_id}/edit` | `edit_form` |
| `POST` | `/settings/accounts/{account_id}/active` | `active_form` |
| `POST` | `/settings/accounts/{account_id}/check` | `check_form` |
| `POST` | `/settings/accounts/{account_id}/warehouses` | `warehouse_form` |

## Сотрудники

Настройки владельца/администратора, защита владельца и отзыв сессий при изменении.

Источник: [modules/identity/api.py](../../src/pack_v2/modules/identity/api.py).

| Метод | Путь | Обработчик |
|---|---|---|
| `GET` | `/api/v2/users` | `users` |
| `PATCH` | `/api/v2/users/{user_id}` | `edit` |

## Каталог и его синхронизация

Просмотр — `products`; запуск загрузки — права управления настройками. Маршруты складского каталога подключены вложенным роутером ниже.

Источник: [modules/catalog/api.py](../../src/pack_v2/modules/catalog/api.py).

| Метод | Путь | Обработчик |
|---|---|---|
| `GET` | `/products` | `products` |
| `GET` | `/api/v2/products` | `product_data` |
| `GET` | `/api/v2/catalog/sync` | `sync_status` |
| `POST` | `/api/v2/catalog/sync` | `sync` |
| `POST` | `/products/sync` | `sync_form` |

## Товары склада, сопоставления и составы

Таблица XLSX требует раздела `products` и прав владельца/администратора;
два POST также проверяют CSRF. Источник: `modules/catalog/matching_table_api.py`.

| Метод | Путь | Обработчик |
|---|---|---|
| `GET` | `/api/v2/catalog/matching-table.xlsx` | `export` |
| `POST` | `/api/v2/catalog/matching-table/preview` | `preview` |
| `POST` | `/api/v2/catalog/matching-table/apply` | `apply` |
| `GET` | `/api/v2/catalog/matching-table/commands/{command_id}` | `result` |

Просмотр — `products`; запись — владелец/администратор, command UUID и ревизии записей. Ничего не публикует в карточки площадки.

Источник: [modules/catalog/workspace_api.py](../../src/pack_v2/modules/catalog/workspace_api.py).

| Метод | Путь | Обработчик |
|---|---|---|
| `GET` | `/api/v2/catalog/warehouse` | `listing` |
| `GET` | `/api/v2/catalog/offers` | `offers` |
| `GET` | `/api/v2/catalog/matches` | `matches` |
| `GET` | `/api/v2/catalog/items/{product_id}` | `detail` |
| `POST` | `/api/v2/catalog/items` | `create` |
| `PATCH` | `/api/v2/catalog/items/{product_id}` | `save` |
| `POST` | `/api/v2/catalog/links` | `link` |
| `POST` | `/api/v2/catalog/items/{product_id}/detach` | `detach` |
| `PUT` | `/api/v2/catalog/items/{product_id}/composition` | `composition` |
| `POST` | `/api/v2/catalog/matches/skip` | `skip` |
| `GET` | `/products/new` | `new` |
| `GET` | `/products/offers/{offer_id}` | `offer` |
| `GET` | `/products/items/{product_id}` | `product` |
| `GET` | `/products/items/{product_id}/composition` | `composition_editor` |

## Заказы

Списки/детали и статусы синхронизации — `orders`; запись проверяет CSRF и права сервиса.

Источник: [modules/orders/api.py](../../src/pack_v2/modules/orders/api.py).

| Метод | Путь | Обработчик |
|---|---|---|
| `GET` | `/orders` | `orders` |
| `GET` | `/orders/{shipment_id}` | `detail` |
| `GET` | `/api/v2/orders` | `data` |
| `GET` | `/api/v2/orders/sync` | `status` |
| `GET` | `/api/v2/orders/{shipment_id}` | `data_detail` |
| `POST` | `/api/v2/orders/sync` | `sync` |
| `POST` | `/orders/sync` | `sync_form` |

## Массовые операции заказов

`orders`, CSRF даже для POST-проверок; партия до 100 отправлений. Чтение статуса операции не означает физического завершения.

Источник: [modules/operations/api.py](../../src/pack_v2/modules/operations/api.py).

| Метод | Путь | Обработчик |
|---|---|---|
| `POST` | `/api/v2/order-operations` | `batch` |
| `POST` | `/api/v2/order-operations/status` | `status` |
| `POST` | `/api/v2/order-operations/recheck` | `recheck` |
| `POST` | `/api/v2/order-operations/labels/prepare` | `prepare_labels` |
| `POST` | `/api/v2/order-operations/labels/status` | `label_status` |
| `POST` | `/api/v2/order-operations/labels.pdf` | `labels` |

## Сборка

`pack`; команды проверяют CSRF, сессию, аренду и ревизию. `activate`, `prepare`, `heartbeat`, квитанции и опросы служебные, не дополнительные кнопки. У `GET /api/v2/assembly/board` повторяемый параметр `run_id` возвращает квитанции конкретных запусков `assembly` (до 100 UUID), чтобы последующее задание кабинета не заменяло результат ожидаемого.

Источник: [modules/assembly/api.py](../../src/pack_v2/modules/assembly/api.py).

| Метод | Путь | Обработчик |
|---|---|---|
| `POST` | `/api/v2/assembly/{session_id}/layout` | `layout` |
| `GET` | `/pack` | `page` |
| `GET` | `/api/v2/assembly/board` | `board` |
| `POST` | `/api/v2/assembly/refresh` | `refresh` |
| `GET` | `/pack/orders-sheet` | `sheet` |
| `GET` | `/pack/completed-today` | `completed_today`, список собранных за день по МСК |
| `POST` | `/api/v2/assembly/completed/{session_id}/reset` | `reset_completed`, локальный сброс с аудитом и CSRF |
| `GET` | `/pack/orders-sheet.pdf` | `sheet_pdf` |
| `GET` | `/api/v2/assembly/current` | `active` |
| `GET` | `/api/v2/assembly/commands/{command_id}` | `result` |
| `POST` | `/api/v2/assembly/open` | `open_session` |
| `GET` | `/api/v2/assembly/{session_id}` | `session` |
| `GET` | `/api/v2/assembly/{session_id}/labels.zip` | `labels_zip` |
| `POST` | `/api/v2/assembly/{session_id}/scan` | `scan` |
| `POST` | `/api/v2/assembly/{session_id}/activate` | `activate` |
| `POST` | `/api/v2/assembly/{session_id}/verify` | `verify` |
| `POST` | `/api/v2/assembly/{session_id}/complete` | `complete` |
| `POST` | `/api/v2/assembly/{session_id}/prepare` | `prepare` |
| `POST` | `/api/v2/assembly/{session_id}/check_ready` | `check_ready` |
| `POST` | `/api/v2/assembly/{session_id}/cancel` | `cancel` |
| `POST` | `/api/v2/assembly/{session_id}/retry` | `retry` |
| `POST` | `/api/v2/assembly/{session_id}/heartbeat` | `heartbeat` |
| `POST` | `/api/v2/assembly/{session_id}/gtd` | `gtd` |
| `POST` | `/api/v2/assembly/{session_id}/extra` | `extra` |
| `POST` | `/api/v2/assembly/{session_id}/retry_label` | `retry_label` |
| `POST` | `/api/v2/assembly/{session_id}/check_data` | `check_data` |

## Оригиналы документов

Выдача актуального поколения PDF с проверкой прав. Это архив панели, не внешний API.

Источник: [modules/documents/api.py](../../src/pack_v2/modules/documents/api.py).

| Метод | Путь | Обработчик |
|---|---|---|
| `GET` | `/api/v2/documents/labels/{label_id}/{generation}/pdf` | `pdf` |

## Архив стикеров и маркировка

`stickers`; поиск полных кодов через POST, а не сырой код в URL. Отвязка только owner/admin и с проверкой назначения.

Источник: [modules/documents/archive_api.py](../../src/pack_v2/modules/documents/archive_api.py).

| Метод | Путь | Обработчик |
|---|---|---|
| `GET` | `/reports/stickers` | `page` |
| `POST` | `/reports/stickers/search` | `search` |
| `GET` | `/api/v2/stickers/{label_id}/marking` | `marking` |
| `POST` | `/api/v2/stickers/zip` | `zip_files` |
| `POST` | `/api/v2/stickers/{label_id}/marking/{assignment_id}/unbind` | `unbind` |
| `POST` | `/api/v2/stickers/{label_id}/retry` | `retry` |
| `GET` | `/api/v2/stickers/{label_id}/pdf` | `pdf` |

## Печать

Префикс роутера `/api/v2/printing` уже включён в пути. Настройки доступны вошедшим сотрудникам; каждый документ/задание дополнительно проверяет раздел, автора, основание и состояние отправки.

Источник: [modules/printing/api.py](../../src/pack_v2/modules/printing/api.py).

| Метод | Путь | Обработчик |
|---|---|---|
| `GET` | `/api/v2/printing/settings` | `setup` |
| `POST` | `/api/v2/printing/settings` | `save` |
| `POST` | `/api/v2/printing/assembly/{session_id}` | `plan` |
| `POST` | `/api/v2/printing/label` | `label` |
| `POST` | `/api/v2/printing/marking` | `marking` |
| `POST` | `/api/v2/printing/test` | `test` |
| `POST` | `/api/v2/printing/document` | `document` |
| `GET` | `/api/v2/printing/jobs/{job_id}/document` | `html` |
| `GET` | `/api/v2/printing/jobs/{job_id}/pdf` | `pdf` |
| `POST` | `/api/v2/printing/jobs/{job_id}/start` | `start` |
| `POST` | `/api/v2/printing/jobs/{job_id}/finish` | `finish` |
| `GET` | `/api/v2/printing/jobs/{job_id}` | `status` |
| `GET` | `/api/v2/printing/qz/certificate` | `certificate` |
| `POST` | `/api/v2/printing/qz/sign` | `sign` |

## Возвраты и акты

`returns`, CSRF для записей; настройки возвратов owner/admin; reopen/void — owner. Доступ к печатной копии не отменяет проверку права на акт.

Источник: [modules/returns/api.py](../../src/pack_v2/modules/returns/api.py).

| Метод | Путь | Обработчик |
|---|---|---|
| `GET` | `/returns` | `page` |
| `GET` | `/api/v2/returns/daily-preview` | `daily_preview` |
| `GET` | `/returns/acts/{act_id}/receive/{return_id}` | `receipt_page` |
| `GET` | `/api/v2/returns` | `records` |
| `GET` | `/returns/ozon/{account_id}/giveout.pdf` | `giveout` |
| `POST` | `/api/v2/returns/sync` | `sync` |
| `POST` | `/api/v2/returns/settings` | `settings` |
| `POST` | `/api/v2/returns/scan` | `scan_return` |
| `POST` | `/api/v2/returns/{record_id}/receive` | `receive` |
| `GET` | `/api/v2/returns/sync` | `status` |
| `GET` | `/api/v2/returns/commands/{command_id}` | `receipt` |
| `POST` | `/api/v2/returns/acts` | `create` |
| `POST` | `/api/v2/returns/daily-acts` | `daily` |
| `GET` | `/returns/acts/{act_id}` | `act_page` |
| `GET` | `/returns/acts/{act_id}/print` | `print_act` |
| `GET` | `/returns/acts/{act_id}/document.pdf` | `act_pdf` |
| `GET` | `/returns/trip.pdf` | `trip_pdf` |
| `GET` | `/returns/trip/print` | `trip_print` |
| `POST` | `/api/v2/returns/acts/{act_id}` | `command` |
| `POST` | `/api/v2/returns/acts/{act_id}/retry-release` | `retry` |
| `GET` | `/api/v2/returns/acts/{act_id}` | `detail` |

## Отчёты и журнал

`reports` или `logs` по экрану; изменение отчётной отсечки — owner/admin. Ссылки отправлений дополнительно требуют `orders`.

См. [modules/reports/api.py](../../src/pack_v2/modules/reports/api.py) и [modules/reconciliation/api.py](../../src/pack_v2/modules/reconciliation/api.py). Для сверки проверяются право `reports` и доступ к выбранному кабинету Ozon. Все POST требуют CSRF.

| Метод | Путь | Обработчик |
|---|---|---|
| `GET` | `/reports` | `reports_redirect` на `/reports/shipped` с текущими фильтрами |
| `GET` | `/reports/shipped` | `shipped` |
| `GET` | `/reports/reconciliation` | `index` — отправления, фильтры, счётчики и отчёты |
| `POST` | `/api/v2/reconciliation/sync` | `load` — ручной запрос заказов за период |
| `GET` | `/api/v2/reconciliation/sync` | `status` — ход последней загрузки |
| `POST` | `/api/v2/reconciliation/import` | `upload` — импорт XLSX |
| `POST` | `/api/v2/reconciliation/status` | `edit_status` — изменение или сброс подписи из отчёта по версии строки либо отдельной отметки по отправлению, SKU и операции |
| `GET` | `/api/v2/reconciliation/clear-orders/preview` | `preview_clear_orders` — количество отправлений и данные для подтверждения очистки за период и за всё время |
| `POST` | `/api/v2/reconciliation/clear-orders` | `clear_orders` — очистка заказов Ozon в сверке выбранного кабинета с проверкой подтверждения |
| `POST` | `/api/v2/reconciliation/clear` | `clear` — очистка выбранного отчёта по номеру и отпечатку файла |
| `GET` | `/reports/export.csv` | `export` |
| `GET` | `/reports/returns` | `return_acts` |
| `GET` | `/reports/returns/{act_id}` | `return_act` |
| `GET` | `/reports/returns/{act_id}/print` | `print_act` |
| `GET` | `/reports/returns/{act_id}/document.pdf` | `act_pdf` |
| `GET` | `/logs` | `logs` |
| `GET` | `/api/v2/reports/settings` | `settings` |
| `PUT` | `/api/v2/reports/settings` | `save` |
| `GET` | `/reports/economics?year=…&month=…` | `economics.page`, отчёт за месяц и график за выбранный год |
| `PUT` | `/api/v2/economics/{year}/{month}` | `economics.save`, сохранение строк и их детализации с проверкой ревизии |
| `POST` | `/api/v2/economics/calculate` | `economics.preview_formulas`, расчёт позиций, формул и итогов черновика |
| `POST` | `/api/v2/economics/import` | `economics.preview`, предпросмотр XLSX или CSV |

Просмотр экономики требует `economics` или `economics_edit`. Сохранение, расчёт формул и импорт
требуют `economics_edit` и действительный токен CSRF.

## Архив основной панели

Чтение исторических категорий по их правам. Здесь нет маршрута запуска импорта или повторного исполнения старых команд.

Источник: [modules/legacy_import/api.py](../../src/pack_v2/modules/legacy_import/api.py).

| Метод | Путь | Обработчик |
|---|---|---|
| `GET` | `/reports/legacy` | `page` |
| `GET` | `/reports/legacy/stickers/{record_id}.pdf` | `pdf` |

## Обновление панели

Только владелец. POST требует CSRF и UUID команды. Запрос передаётся отдельной
службе через файлы состояния и systemd.path; внешних методов площадок нет.

Источник: [modules/system_update/api.py](../../src/pack_v2/modules/system_update/api.py).

| Метод | Путь | Обработчик |
|---|---|---|
| `GET` | `/api/v2/system-update` | `status` |
| `POST` | `/api/v2/system-update` | `start` |

## Мобильное приложение Android

JSON-адаптер использует существующую авторизацию, ограничения попыток входа,
права кабинетов и публичные сервисы v2. Не добавляет запросов к маркетплейсам.
Вход выдаёт токен и CSRF без Set-Cookie, не заменяя браузерный сеанс.
Нативный клиент передаёт токен в cookie и CSRF в заголовке изменяющих запросов.
Рабочие операции используют прежние маршруты сборки, возвратов и печати.

Источник: [mobile/api.py](../../src/pack_v2/modules/mobile/api.py).

| Метод | Путь | Обработчик |
|---|---|---|
| `POST` | `/api/v2/mobile/login` | `login` |
| `POST` | `/api/v2/mobile/logout` | `logout` |
| `GET` | `/api/v2/mobile/bootstrap` | `bootstrap` |
| `GET` | `/api/v2/mobile/returns` | `returns` |
