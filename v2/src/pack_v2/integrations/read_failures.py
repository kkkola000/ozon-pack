"""Allowlisted explanations and diagnostics; never interpolate provider values."""

from .contracts import market_title

OPERATIONS = {
    "/v5/product/info/prices": "Загрузка цен и комиссий Ozon",
    "/v1/product/prices/details": "Загрузка цен покупателей Ozon",
    "/v1/product/visibility/info": "Витрина Ozon",
    "/v1/description-category/tree": "Категории Ozon",
    "shipment.read": "Получение отправления",
    "/content/v2/get/cards/list": "Загрузка каталога Wildberries (категория «Контент»)",
    "/api/v3/dbs/orders/new": "Новые задания Wildberries eDBS",
    "/api/v3/dbs/orders": "История заданий Wildberries eDBS",
    "/api/v3/dbs/orders/delivery-date": "Срок доставки Wildberries",
    "/api/marketplace/v3/dbs/orders/status/info": "Статусы заданий Wildberries",
    "/api/marketplace/v3/dbs/orders/meta/details": "Требования Wildberries к товару",
    "/api/analytics/v1/item-returns": "Возвраты Wildberries (категория «Аналитика»)",
    "/ping": "Доступ Wildberries к категории «Аналитика»",
    "instances.discover": "Получение требований Честного знака и ГТД",
    "instances.submit": "Передача и проверка дополнительных данных",
    "/v3/posting/fbs/get": "Получение отправления",
    "/v2/posting/fbs/get-by-barcode": "Поиск отправления по стикеру",
    "/v4/posting/fbs/list": "Получение списка заказов",
    "/v1/returns/list": "Получение возвратов Ozon",
    "/v6/fbs/posting/product/exemplar/create-or-get": "Получение требований Честного знака и ГТД",
    "/v5/fbs/posting/product/exemplar/validate": "Проверка данных экземпляров",
    "/v6/fbs/posting/product/exemplar/set": "Передача данных экземпляров",
    "/v5/fbs/posting/product/exemplar/status": "Получение результата проверки экземпляров",
    "/v1/fbs/posting/product/exemplar/update": "Сохранение данных готового отправления",
}

FIELDS = {
    "id": "ID задания",
    "orderId": "ID задания",
    "orders": "список заданий",
    "next": "курсор следующей страницы",
    "nmId": "артикул Wildberries",
    "article": "артикул продавца",
    "skus": "штрихкоды размера",
    "requiredMeta": "требования к маркировке",
    "options": "опции задания",
    "createdAt": "дата создания задания",
    "warehouseId": "склад продавца",
    "address": "адрес доставки",
    "orderUid": "ID корзины",
    "rid": "ID заказа Wildberries",
    "errors": "ошибки задания",
    "supplierStatus": "статус продавца",
    "wbStatus": "статус Wildberries",
    "report": "строки отчёта по возвратам",
    "count": "число возвратов",
    "srid": "ID возврата",
    "returnStatus": "статус возврата",
    "readyToReturnDt": "дата готовности к выдаче",
    "completedDt": "дата получения продавцом",
    "expiredDt": "срок хранения",
    "posting_number": "номер отправления",
    "products": "состав товаров",
    "product_id": "идентификатор товара",
    "quantity": "количество товара",
    "multi_box_qty": "количество грузомест",
    "exemplars": "список экземпляров товара",
    "exemplar_id": "идентификатор экземпляра",
    "is_mandatory_mark_needed": "Нужен Честный знак",
    "is_mandatory_mark_possible": "Можно передать Честный знак",
    "is_gtd_needed": "Нужна ГТД",
    "is_rnpt_needed": "Нужен РНПТ",
    "is_weight_needed": "Нужен вес",
    "has_imei": "Нужен IMEI",
    "is_jw_uin_needed": "Требования к ювелирному изделию",
    "weight_min": "минимальный вес",
    "weight_max": "максимальный вес",
    "weight": "вес экземпляра",
    "marks": "маркировки экземпляра",
    "mark": "код маркировки",
    "mark_type": "тип маркировки",
    "gtd": "ГТД",
    "is_gtd_absent": "ГТД отсутствует",
    "rnpt": "РНПТ",
    "is_rnpt_absent": "РНПТ отсутствует",
    "requirements": "обязательные дополнительные данные",
    "optional": "дополнительные данные",
}

REASONS = {
    "empty_response": "{market} вернул пустой ответ. Повторите скан для проверки.",
    "invalid_json": "Ответ {market} не удалось прочитать. Повторите скан; если ошибка повторяется, сообщите администратору.",
    "response_too_large": "Ответ {market} превышает допустимый размер. Сообщите администратору панели.",
    "response_format": "{market} вернул ответ в неподдерживаемом формате. Повторите скан; если ошибка повторяется, сообщите администратору.",
    "api_error": "{market} сообщил об ошибке обработки запроса. Проверьте заказ в кабинете площадки и повторите скан.",
    "timeout": "{market} не ответил за отведённое время. Подождите и повторите проверку.",
    "connection": "Не удалось установить соединение с {market}. Повторите проверку позже; если связи нет, сообщите администратору.",
    "posting_mismatch": "{market} вернул данные другого отправления. Обновите заказы и повторите скан.",
    "source_mismatch": "Полученные данные не относятся к выбранному кабинету. Откройте заказ заново; если ошибка повторяется, сообщите администратору.",
    "local_changed": "Данные заказа изменились в панели во время проверки. Повторите скан для актуальной сверки.",
    "products_missing": "{market} не вернул список товаров. Повторите скан для получения состава.",
    "duplicate_product": "{market} вернул повторяющиеся позиции товара. Обновите заказы; если ошибка повторяется, сообщите администратору.",
    "quantity_missing": "{market} не вернул количество товара. Повторите скан для получения состава.",
    "exemplars_missing": "{market} не вернул экземпляры товара. Повторите скан для получения данных.",
    "exemplar_count": "Количество экземпляров {market} не совпадает с количеством товара. Обновите заказы и повторите скан.",
    "exemplar_id_missing": "{market} не вернул идентификатор экземпляра. Повторите скан для получения данных.",
    "duplicate_exemplar": "{market} вернул повторяющиеся идентификаторы экземпляров. Повторите скан; если ошибка повторяется, сообщите администратору.",
    "unsupported_mark_type": "{market} вернул неподдерживаемый тип маркировки. Сверьте данные в кабинете площадки и сообщите администратору панели.",
    "multiple_marks": "{market} вернул несколько кодов Честного знака для одного экземпляра. Сверьте маркировку в кабинете площадки.",
    "field_format": "{market} вернул некорректное поле «{field}». Повторите скан; если ошибка повторяется, сообщите администратору.",
    "weight_range": "{market} вернул противоречивые ограничения веса. Сверьте данные товара в кабинете площадки.",
    "composition_mismatch": "Состав экземпляров {market} не совпадает с отправлением. Обновите заказы и повторите скан.",
}

ACTIONS = {
    "unauthorized": "Проверьте ключ кабинета в настройках панели.",
    "denied": "Выдайте ключу доступ к указанной операции и повторите проверку.",
    "not_found": "Обновите заказы и проверьте номер отправления.",
    "invalid_request": "Сверьте заказ в кабинете площадки; если ошибка повторяется, сообщите администратору.",
    "rate_limited": "Подождите и повторите проверку позже.",
    "unavailable": "Подождите и повторите проверку позже.",
    "invalid_response": "Повторите скан; если ошибка повторяется, сообщите администратору.",
    "incomplete": "Повторите скан для получения данных.",
    "pagination": "Повторите обновление заказов.",
}

BRIEF = {
    "unauthorized": "{market} не принял ключ кабинета",
    "denied": "Ключ кабинета не имеет доступа к этой операции в {market}",
    "not_found": "Отправление не найдено в {market}",
    "invalid_request": "{market} отклонил параметры запроса",
    "rate_limited": "Достигнут лимит запросов {market}",
    "unavailable": "Сервис {market} временно недоступен",
    "invalid_response": "Формат ответа {market} не распознан",
    "incomplete": "Ответ {market} содержит неполные данные",
    "pagination": "Не удалось получить все страницы данных {market}",
}


def explain(default, kind, marketplace, status, operation, reason, field):
    market = market_title(marketplace)
    message = (
        REASONS[reason].format(market=market, field=FIELDS.get(field, "дополнительные данные"))
        if reason
        else default
    )
    if operation:
        if marketplace == "wildberries" and reason == "field_format" and field:
            message = f"Некорректное поле «{FIELDS[field]}» ({field}). Проверьте данные в кабинете WB."
        elif marketplace == "wildberries" and kind in ("incomplete", "pagination"):
            message = "Получены неполные данные. Повторите загрузку позже."
        elif operation == "/v1/returns/list" and kind in ("invalid_response", "incomplete", "pagination"):
            message = "Не удалось проверить все возвраты. Повторите загрузку позже."
        elif not reason:
            message = BRIEF.get(kind, BRIEF["invalid_response"]).format(market=market)
            message += ". " + ACTIONS.get(kind, ACTIONS["invalid_response"])
        if status is not None and "HTTP" not in message:
            message += f" (HTTP {status})"
        message = OPERATIONS[operation] + ": " + message
    return message
