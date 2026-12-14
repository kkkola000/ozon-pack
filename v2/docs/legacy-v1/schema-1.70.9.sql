-- Pack 1.70.9, SQLite, app.core.db.full_schema() @ 0ec52fd0e74ec44d7e422d53043f7a6909dbf45f
-- Reference only. No data or secrets. Do not run against PostgreSQL.

CREATE TABLE users (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    login         TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    -- owner | admin | packer. Владелец меняет права и пароли всем, включая
    -- других владельцев; администратор — всем, кроме владельцев.
    role          TEXT NOT NULL DEFAULT 'packer',
    -- Разделы, которые человек видит: список ключей в JSON. Пусто — значит не
    -- настраивали, работает умолчание роли (app/access.py). У владельца поле
    -- не читается: ему доступно всё.
    sections      TEXT,
    active        INTEGER NOT NULL DEFAULT 1,
    created_at    TEXT NOT NULL
);

CREATE TABLE accounts (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    marketplace TEXT NOT NULL DEFAULT 'ozon',
    title       TEXT NOT NULL,
    client_id   TEXT,
    api_key     TEXT,
    active      INTEGER NOT NULL DEFAULT 1,
    sort        INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL,
    updated_at  TEXT
);

CREATE TABLE products (
    account_id INTEGER NOT NULL,
    sku        TEXT NOT NULL,
    offer_id   TEXT,
    name       TEXT,
    image      TEXT,
    barcodes   TEXT,
    marking_required INTEGER,
    marking_checked_at TEXT,
    -- Товар в архиве площадки: он не продаётся, и в разделе «Товары» его быть
    -- не должно. Строку при этом не удаляем — её штрихкоды могут понадобиться,
    -- если архивный товар остался в несобранном заказе.
    archived   INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT,
    PRIMARY KEY (account_id, sku)
);

CREATE TABLE product_barcodes (
    account_id INTEGER NOT NULL,
    barcode    TEXT NOT NULL,
    sku        TEXT NOT NULL,
    PRIMARY KEY (account_id, barcode)
);

CREATE TABLE product_links (
    group_id   TEXT NOT NULL,
    account_id INTEGER NOT NULL,
    sku        TEXT NOT NULL,
    is_main    INTEGER NOT NULL DEFAULT 0,
    created_at TEXT,
    created_by TEXT,
    PRIMARY KEY (account_id, sku)
);

CREATE TABLE product_link_skips (
    article    TEXT PRIMARY KEY,
    created_at TEXT,
    created_by TEXT
);

CREATE TABLE product_sets (
    account_id INTEGER NOT NULL,
    sku        TEXT NOT NULL,
    title      TEXT,
    -- 'set' — набор: собирают из частей; 'kit' — комплект: сам товар и то,
    -- что в него вкладывают (core/product_sets.py).
    kind       TEXT NOT NULL DEFAULT 'set',
    active     INTEGER NOT NULL DEFAULT 1,
    created_at TEXT,
    created_by TEXT,
    updated_at TEXT,
    PRIMARY KEY (account_id, sku)
);

CREATE TABLE product_set_items (
    account_id INTEGER NOT NULL,
    set_sku    TEXT NOT NULL,
    -- Ключ части внутри набора: SKU товара либо 'bc:<штрихкод>'. По нему
    -- считается прогресс сборки, поэтому он обязан быть устойчивым.
    part_key   TEXT NOT NULL,
    part_sku   TEXT,
    barcode    TEXT,
    title      TEXT,
    quantity   INTEGER NOT NULL DEFAULT 1,
    sort       INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (account_id, set_sku, part_key)
);

CREATE TABLE pack_state (
    user_id        INTEGER PRIMARY KEY,
    account_id     INTEGER,
    posting_number TEXT,
    scanned        TEXT NOT NULL DEFAULT '{}',
    started_at     TEXT,
    updated_at     TEXT
);

CREATE TABLE events (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    at             TEXT NOT NULL,
    account_id     INTEGER,
    user_id        INTEGER,
    login          TEXT,
    kind           TEXT NOT NULL,
    level          TEXT NOT NULL DEFAULT 'info',
    posting_number TEXT,
    sku            TEXT,
    barcode        TEXT,
    message        TEXT,
    payload        TEXT
);

CREATE TABLE return_acts (
    id           TEXT PRIMARY KEY,
    created_at   TEXT NOT NULL,
    created_by   TEXT,
    -- byday    — полученные за указанное число свёл в акт человек;
    -- nosheet  — возврат пропал из выдачи, а «Получен» по нему не приходил;
    -- received | ozon | upload | account | all — акты прежних версий.
    kind         TEXT NOT NULL DEFAULT 'account',
    account_id   INTEGER,
    -- Число, за которое собран акт (для kind = byday): местная дата получения.
    received_day TEXT,
    -- Номер акта внутри этого числа. За возвратами ездят несколько раз в день,
    -- и два акта, составленные в одну минуту, иначе неотличимы в списке.
    day_seq      INTEGER,
    -- Колонки актов выдачи Ozon. Оставлены ради баз прежних версий: акты о
    -- возвратах площадка не отдаёт, и новые акты их не заполняют.
    giveout_id   TEXT,
    giveout_status TEXT,
    confirmed_at TEXT,
    confirmed_by TEXT
);

CREATE TABLE shipped_items (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id     INTEGER NOT NULL,
    marketplace    TEXT NOT NULL DEFAULT 'ozon',
    posting_number TEXT NOT NULL DEFAULT '',
    -- Ключ единицы товара: sku, либо bc:<штрихкод>, если товар не опознан.
    item_key       TEXT NOT NULL,
    sku            TEXT,
    offer_id       TEXT,
    name           TEXT,
    barcode        TEXT,
    -- Порядковый номер единицы внутри отправления: 1..количество.
    unit_no        INTEGER NOT NULL DEFAULT 1,
    -- ok — пара сошлась; unmatched — штрихкода нет в справочнике (Avito);
    -- error — пересорт: не тот товар или не то отправление.
    status         TEXT NOT NULL DEFAULT 'ok',
    reason         TEXT,
    user_id        INTEGER,
    login          TEXT,
    scanned_at     TEXT NOT NULL,
    report_date    TEXT NOT NULL
);

CREATE TABLE sticker_orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id INTEGER NOT NULL,
    marketplace TEXT NOT NULL,
    shop_title TEXT NOT NULL,
    order_id TEXT NOT NULL,
    order_number TEXT NOT NULL,
    deliver_since TEXT,
    created_at TEXT NOT NULL,
    checked_at TEXT,
    error TEXT,
    UNIQUE(account_id, order_id)
);

CREATE TABLE sticker_aliases (
    archive_id INTEGER NOT NULL,
    account_id INTEGER NOT NULL,
    alias TEXT NOT NULL,
    PRIMARY KEY(archive_id, alias)
);

CREATE TABLE sticker_versions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    archive_id INTEGER NOT NULL,
    account_id INTEGER NOT NULL,
    saved_at TEXT NOT NULL,
    digest TEXT NOT NULL,
    pdf BLOB NOT NULL
);

CREATE TABLE kv (
    key   TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE order_operations (
    account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    order_id TEXT NOT NULL,
    token TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    PRIMARY KEY(account_id, order_id)
);

CREATE TABLE marking_registry (
 fingerprint TEXT PRIMARY KEY,
 account_id INTEGER NOT NULL,
 marketplace TEXT NOT NULL,
 order_id TEXT NOT NULL,
 code_id INTEGER REFERENCES marking_codes(id) ON DELETE SET NULL,
 state TEXT NOT NULL DEFAULT 'bound',
 revision INTEGER NOT NULL DEFAULT 0,
 updated_at TEXT NOT NULL
);

CREATE TABLE marking_releases (
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 archive_id INTEGER NOT NULL REFERENCES sticker_orders(id) ON DELETE CASCADE,
 account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
 fingerprint TEXT NOT NULL,
 item_key TEXT NOT NULL,
 unit_no INTEGER NOT NULL,
 code TEXT NOT NULL,
 gtin TEXT NOT NULL,
 serial TEXT NOT NULL,
 status TEXT NOT NULL,
 created_at TEXT NOT NULL,
 created_by TEXT NOT NULL,
 released_at TEXT NOT NULL,
 released_by TEXT NOT NULL,
 reason TEXT NOT NULL
);

CREATE TABLE marking_return_jobs (
 act_id TEXT NOT NULL,
 account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
 marketplace TEXT NOT NULL,
 order_id TEXT NOT NULL,
 bindings TEXT NOT NULL,
 actor TEXT NOT NULL,
 status TEXT NOT NULL DEFAULT 'pending',
 created_at TEXT NOT NULL,
 checked_at TEXT,
 PRIMARY KEY(act_id,account_id,order_id)
);

CREATE TABLE marking_orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    order_id TEXT NOT NULL,
    archive_id INTEGER NOT NULL REFERENCES sticker_orders(id) ON DELETE CASCADE,
    products TEXT NOT NULL,
    context TEXT NOT NULL,
    details TEXT NOT NULL DEFAULT '',
    field_errors TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'collecting',
    revision INTEGER NOT NULL DEFAULT 0,
    submitted_revision INTEGER,
    error TEXT,
    attempts INTEGER NOT NULL DEFAULT 0,
    checked_at TEXT,
    replacements_checked_at TEXT,
    rescan_requested INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    user_id INTEGER,
    UNIQUE(account_id, order_id)
);

CREATE TABLE marking_codes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    marking_order_id INTEGER NOT NULL REFERENCES marking_orders(id) ON DELETE CASCADE,
    item_key TEXT NOT NULL,
    unit_no INTEGER NOT NULL,
    fingerprint TEXT NOT NULL UNIQUE,
    code TEXT NOT NULL,
    gtin TEXT NOT NULL,
    serial TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT 'saved',
    error TEXT,
    check_status TEXT,
    check_substatus TEXT,
    check_message TEXT,
    created_at TEXT NOT NULL,
    created_by TEXT NOT NULL
);

CREATE TABLE ready_requests (
    account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    order_id TEXT NOT NULL,
    status TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY(account_id,order_id)
);

CREATE TABLE cargo_orders (
 account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
 order_id TEXT NOT NULL, units TEXT NOT NULL, boxes TEXT NOT NULL,
 revision INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL DEFAULT 'draft',
 pending TEXT, checked TEXT NOT NULL DEFAULT '[]', error TEXT, remote_stamp TEXT,
 user_id INTEGER, updated_at TEXT NOT NULL,
 PRIMARY KEY(account_id,order_id)
);

CREATE TABLE cargo_labels (
 account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
 order_id TEXT NOT NULL, box_id TEXT NOT NULL, signature TEXT NOT NULL,
 pdf BLOB NOT NULL, saved_at TEXT NOT NULL,
 PRIMARY KEY(account_id,order_id,box_id)
);

CREATE TABLE cargo_barcodes (
 account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
 order_id TEXT NOT NULL, barcode TEXT NOT NULL, box_id TEXT NOT NULL,
 PRIMARY KEY(account_id,barcode)
);

CREATE TABLE cargo_split_children (
 account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
 parent_id TEXT NOT NULL, child_id TEXT NOT NULL, scanned TEXT NOT NULL DEFAULT '{}',
 source_items TEXT NOT NULL DEFAULT '[]', source_scanned TEXT NOT NULL DEFAULT '{}',
 verified INTEGER NOT NULL DEFAULT 0, marks_verified INTEGER NOT NULL DEFAULT 1,
 user_id INTEGER, created_at TEXT NOT NULL,
 PRIMARY KEY(account_id,parent_id,child_id)
);

CREATE TABLE cargo_split_intents (
 account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
 parent_id TEXT NOT NULL, source_items TEXT NOT NULL, user_id INTEGER NOT NULL,
 created_at TEXT NOT NULL, PRIMARY KEY(account_id,parent_id)
);

CREATE TABLE postings (
    account_id       INTEGER NOT NULL,
    posting_number   TEXT NOT NULL,
    order_id         INTEGER,
    order_number     TEXT,
    status           TEXT,
    substatus        TEXT,
    in_process_at    TEXT,
    shipment_date    TEXT,
    delivering_date  TEXT,
    delivery_method  TEXT,
    warehouse_id     INTEGER,
    warehouse_name   TEXT,
    tpl_provider     TEXT,
    tracking_number  TEXT,
    is_express       INTEGER DEFAULT 0,
    is_multibox      INTEGER DEFAULT 0,
    multi_box_qty    INTEGER DEFAULT 0,
    barcode_upper    TEXT,
    barcode_lower    TEXT,
    -- Штрихкод новой этикетки FBS (поле scanit в ответе Ozon, с осени 2026).
    -- Сканер читает с неё именно его, а не верхний и нижний штрихкоды старой.
    scanit           TEXT,
    region           TEXT,
    city             TEXT,
    delivery_type    TEXT,
    payment_type     TEXT,
    is_premium       INTEGER DEFAULT 0,
    requires_mark    INTEGER DEFAULT 0,
    requires_gtd     INTEGER DEFAULT 0,
    items_count      INTEGER DEFAULT 0,
    positions_count  INTEGER DEFAULT 0,
    cancel_reason    TEXT,
    raw              TEXT,
    local_state      TEXT NOT NULL DEFAULT 'new',
    claim_user_id    INTEGER,
    claim_login      TEXT,
    claim_at         TEXT,
    printed_at       TEXT,
    print_count      INTEGER NOT NULL DEFAULT 0,
    -- Когда стикер выгрузили на компьютер. Самого файла панель не хранит: он
    -- уезжает в браузер и живёт там. Здесь только отметка, и по ней решается,
    -- пускать ли к сканированию: без стикеров сборку начинать нечем.
    label_saved_at   TEXT,
    -- Когда панель впервые увидела заказ в «Ожидает отгрузки» (core/labels.py).
    -- Наклейка считается скачанной, только если её скачали после этого.
    deliver_since    TEXT,
    packed_at        TEXT,
    packed_by        TEXT,
    shipped_at       TEXT,
    first_seen_at    TEXT,
    updated_at       TEXT,
    PRIMARY KEY (account_id, posting_number)
);

CREATE TABLE posting_items (
    account_id     INTEGER NOT NULL,
    posting_number TEXT NOT NULL,
    sku            TEXT NOT NULL,
    offer_id       TEXT,
    name           TEXT,
    quantity       INTEGER NOT NULL DEFAULT 1,
    price          TEXT,
    currency       TEXT,
    mandatory_mark INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (account_id, posting_number, sku)
);

CREATE TABLE returns (
    account_id        INTEGER NOT NULL,
    id                TEXT NOT NULL,
    type              TEXT,
    scheme            TEXT,
    status_sys        TEXT,
    status_name       TEXT,
    order_id          INTEGER,
    order_number      TEXT,
    posting_number    TEXT,
    sku               TEXT,
    offer_id          TEXT,
    product_name      TEXT,
    quantity          INTEGER DEFAULT 1,
    price             TEXT,
    currency          TEXT,
    place_name        TEXT,
    place_address     TEXT,
    target_place_name TEXT,
    return_reason     TEXT,
    return_date       TEXT,
    final_moment      TEXT,
    -- visual.change_moment: когда площадка в последний раз меняла статус. По
    -- нему же строится окно загрузки, а для акта «без статуса» это
    -- единственное известное число — получения у такого акта ещё нет.
    status_changed_at TEXT,
    -- storage.arrived_moment: когда возврат стал готов к выдаче, то есть
    -- доехал до пункта. Видно в списке «К выдаче»: по нему понятно, что лежит
    -- давно, а что привезли только что.
    arrived_at        TEXT,
    storage_until     TEXT,
    storage_sum       TEXT,
    barcode           TEXT,
    is_ready          INTEGER NOT NULL DEFAULT 0,
    raw               TEXT,
    printed_at        TEXT,
    -- Отметка сборщика: возврат приняли ('ok') или не приняли ('bad'), плюс
    -- комментарий. Всё это заводит панель, площадка о таких отметках не знает,
    -- поэтому синхронизация эти колонки не трогает.
    mark              TEXT,
    note              TEXT,
    mark_at           TEXT,
    mark_by           TEXT,
    -- Акт, по которому за возвратом ездили. Ставится один раз и больше не
    -- меняется: это же и защита от повторной загрузки — возврат, уже попавший
    -- в акт, во второй акт не возьмут, даже когда акт подтверждён и закрыт.
    act_id            TEXT,
    -- Когда панель впервые увидела возврат в статусе «Получен». Пишется один
    -- раз: Ozon отдаёт этот статус и дальше, а повторная запись означала бы
    -- второй акт на тот же возврат.
    received_at       TEXT,
    -- Тот же момент местной датой — по ней возвраты грузят «за указанное
    -- число». Считать дату из received_at в запросе нельзя: сдвиг часового
    -- пояса живёт в настройках, а не в SQLite.
    received_day      TEXT,
    first_seen_at     TEXT,
    updated_at        TEXT,
    PRIMARY KEY (account_id, id)
);

CREATE TABLE avito_orders (
    account_id      INTEGER NOT NULL,
    id              TEXT NOT NULL,
    marketplace_id  TEXT,
    status          TEXT,
    service_type    TEXT,
    service_name    TEXT,
    dispatch_number TEXT,
    tracking_number TEXT,
    terminal_code   TEXT,
    terminal_address TEXT,
    -- Имя покупателя нужно на листе возвратов, чтобы найти посылку в ПВЗ.
    -- Телефон панель не хранит: он нигде не показывается, а персональные
    -- данные без цели — лишний риск (см. _drop_buyer_contacts ниже).
    buyer_name      TEXT,
    confirm_till    TEXT,
    ship_till       TEXT,
    delivery_date   TEXT,
    return_status   TEXT,
    return_tracking TEXT,
    price           REAL,
    total           REAL,
    delivery_price  REAL,
    commission      REAL,
    items_count     INTEGER DEFAULT 0,
    positions_count INTEGER DEFAULT 0,
    actions         TEXT,
    created_at_api  TEXT,
    updated_at_api  TEXT,
    raw             TEXT,
    local_state     TEXT NOT NULL DEFAULT 'new',
    confirmed_at    TEXT,
    confirmed_by    TEXT,
    shipped_at      TEXT,
    shipped_by      TEXT,
    printed_at      TEXT,
    print_count     INTEGER NOT NULL DEFAULT 0,
    -- Отметка о выгрузке стикера на компьютер — см. такую же колонку в postings.
    label_saved_at  TEXT,
    -- Когда панель впервые увидела заказ в «Ожидает отгрузки» (core/labels.py).
    -- Наклейка считается скачанной, только если её скачали после этого.
    deliver_since   TEXT,
    -- Сборка на складе: у Avito нет штрихкодов товаров, поэтому отметка
    -- «собран» ставится по факту сканирования стикера и товара, а не площадкой.
    packed_at       TEXT,
    packed_by       TEXT,
    claim_user_id   INTEGER,
    claim_login     TEXT,
    claim_at        TEXT,
    -- Отметка сборщика при получении возврата — см. такие же колонки в returns.
    mark            TEXT,
    note            TEXT,
    mark_at         TEXT,
    mark_by         TEXT,
    act_id          TEXT,
    -- Возврат пропал из пункта выдачи — значит, его забрали. Своего статуса
    -- «получен» у Avito нет, и это единственный признак получения: по нему
    -- возврат попадает в акт, как у Ozon по статусу «Получен». Пишется один
    -- раз: вторая запись означала бы второй акт на ту же работу.
    received_at     TEXT,
    -- Тот же момент местной датой: по ней акты собираются «за указанное число».
    received_day    TEXT,
    first_seen_at   TEXT,
    updated_at      TEXT,
    PRIMARY KEY (account_id, id)
);

CREATE TABLE avito_order_items (
    account_id INTEGER NOT NULL,
    order_id   TEXT NOT NULL,
    avito_id   TEXT NOT NULL,
    seller_id  TEXT,
    title      TEXT,
    quantity   INTEGER NOT NULL DEFAULT 1,
    price      REAL,
    image      TEXT,
    location   TEXT,
    PRIMARY KEY (account_id, order_id, avito_id)
);

CREATE TABLE yandex_orders (
    account_id      INTEGER NOT NULL,
    -- orderId Маркета. Храним строкой: так же, как у других площадок.
    id              TEXT NOT NULL,
    -- Идентификатор магазина. Приходит в самом заказе, в настройках его не
    -- спрашивают — а нужен он для ярлыка одного заказа и сверки отгрузки.
    campaign_id     TEXT,
    external_id     TEXT,
    status          TEXT,
    substatus       TEXT,
    program_type    TEXT,
    delivery_type   TEXT,
    service_name    TEXT,
    -- Дата отгрузки в службу доставки: по ней считается срочность.
    shipment_date   TEXT,
    shipment_id     TEXT,
    buyer_type      TEXT,
    notes           TEXT,
    total           REAL,
    items_count     INTEGER DEFAULT 0,
    positions_count INTEGER DEFAULT 0,
    created_at_api  TEXT,
    updated_at_api  TEXT,
    raw             TEXT,
    local_state     TEXT NOT NULL DEFAULT 'new',
    packed_at       TEXT,
    packed_by       TEXT,
    claim_user_id   INTEGER,
    claim_login     TEXT,
    claim_at        TEXT,
    printed_at      TEXT,
    print_count     INTEGER NOT NULL DEFAULT 0,
    -- Отметка о выгрузке ярлыка на компьютер — см. postings.label_saved_at.
    label_saved_at  TEXT,
    -- Когда панель впервые увидела заказ в «Ожидает отгрузки» (core/labels.py).
    -- Наклейка считается скачанной, только если её скачали после этого.
    deliver_since   TEXT,
    first_seen_at   TEXT,
    updated_at      TEXT,
    PRIMARY KEY (account_id, id)
);

CREATE TABLE yandex_order_items (
    account_id INTEGER NOT NULL,
    order_id   TEXT NOT NULL,
    -- id позиции внутри заказа: у одного артикула бывает несколько строк.
    item_id    TEXT NOT NULL,
    offer_id   TEXT,
    name       TEXT,
    quantity   INTEGER NOT NULL DEFAULT 1,
    price      REAL,
    PRIMARY KEY (account_id, order_id, item_id)
);

CREATE TABLE yandex_returns (
    account_id      INTEGER NOT NULL,
    -- Номер возврата (id из getReturns): он напечатан на посылке, по нему её
    -- выдают в пункте и узнаёт сканер.
    id              TEXT NOT NULL,
    campaign_id     TEXT,
    order_id        TEXT,
    -- UNREDEEMED — невыкуп, RETURN — возврат покупателя.
    return_type     TEXT,
    -- Логистический статус: READY_FOR_PICKUP — в пункте, PICKED — выдан нам.
    shipment_status TEXT,
    refund_status   TEXT,
    place_name      TEXT,
    place_address   TEXT,
    -- pickupTillDate: до какого числа возврат можно забрать.
    pickup_till     TEXT,
    created_at_api  TEXT,
    updated_at_api  TEXT,
    amount          REAL,
    currency        TEXT,
    -- Товары возврата JSON-списком: [{"offer_id", "market_sku", "count"}].
    items           TEXT,
    items_count     INTEGER NOT NULL DEFAULT 0,
    -- Трек-номера через запятую и с запятыми по краям: «,T1,T2,» — чтобы
    -- искать номер целиком, а не кусок чужого.
    tracks          TEXT,
    raw             TEXT,
    printed_at      TEXT,
    -- Отметка, акт и день получения — панели: площадка о них не знает, и
    -- загрузка их не трогает (см. returns у Ozon).
    mark            TEXT,
    note            TEXT,
    mark_at         TEXT,
    mark_by         TEXT,
    act_id          TEXT,
    received_at     TEXT,
    received_day    TEXT,
    first_seen_at   TEXT,
    updated_at      TEXT,
    PRIMARY KEY (account_id, id)
);

CREATE INDEX idx_accounts_active ON accounts(active, sort, id);

CREATE INDEX idx_products_live ON products(account_id, archived);

CREATE INDEX idx_barcodes_sku ON product_barcodes(account_id, sku);

CREATE INDEX idx_barcodes_code ON product_barcodes(barcode);

CREATE INDEX idx_product_links_group ON product_links(group_id);

CREATE INDEX idx_set_items_sku ON product_set_items(account_id, part_sku);

CREATE INDEX idx_set_items_barcode ON product_set_items(account_id, barcode);

CREATE INDEX idx_set_items_code ON product_set_items(barcode);

CREATE INDEX idx_events_at ON events(at DESC);

CREATE INDEX idx_events_posting ON events(posting_number);

CREATE INDEX idx_return_acts_open ON return_acts(confirmed_at, created_at);

CREATE INDEX idx_return_acts_day ON return_acts(kind, account_id, received_day);

CREATE UNIQUE INDEX idx_shipped_unit
    ON shipped_items(account_id, posting_number, item_key, unit_no)
    WHERE status <> 'error';

CREATE INDEX idx_shipped_day ON shipped_items(report_date, account_id, status);

CREATE INDEX idx_shipped_posting ON shipped_items(account_id, posting_number);

CREATE INDEX idx_sticker_aliases_account ON sticker_aliases(account_id);

CREATE INDEX idx_sticker_versions_saved ON sticker_versions(saved_at);

CREATE INDEX idx_sticker_versions_order ON sticker_versions(archive_id, id);

CREATE INDEX idx_marking_release_archive ON marking_releases(archive_id,fingerprint,id);

CREATE INDEX idx_marking_release_gtin ON marking_releases(gtin);

CREATE INDEX idx_marking_return_pending ON marking_return_jobs(status,checked_at);

CREATE UNIQUE INDEX idx_marking_unit ON marking_codes(marking_order_id,item_key,unit_no)
    WHERE active = 1;

CREATE INDEX idx_marking_pending ON marking_orders(status,checked_at);

CREATE INDEX idx_marking_replacement_due ON marking_orders(status,replacements_checked_at);

CREATE INDEX idx_marking_gtin ON marking_codes(gtin) WHERE active = 1;

CREATE INDEX idx_marking_order_history ON marking_codes(marking_order_id,active);

CREATE INDEX idx_postings_status ON postings(account_id, status, local_state);

CREATE INDEX idx_postings_shipment ON postings(account_id, shipment_date);

CREATE INDEX idx_items_sku ON posting_items(account_id, sku);

CREATE INDEX idx_items_offer ON posting_items(account_id, offer_id);

CREATE INDEX idx_returns_ready ON returns(account_id, is_ready, type);

CREATE INDEX idx_returns_act ON returns(act_id);

CREATE INDEX idx_returns_received ON returns(account_id, received_day, act_id);

CREATE INDEX idx_avito_status ON avito_orders(account_id, status);

CREATE INDEX idx_avito_return ON avito_orders(account_id, return_status);

CREATE INDEX idx_yandex_sub ON yandex_orders(account_id, substatus, local_state);

CREATE INDEX idx_yandex_returns_status ON yandex_returns(account_id, shipment_status);

CREATE INDEX idx_yandex_returns_received ON yandex_returns(account_id, received_day, act_id);

CREATE INDEX idx_yandex_returns_act ON yandex_returns(act_id);
