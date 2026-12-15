"""Read only shipment/product fields of the Ozon per-order realization workbook."""

import hashlib
import io
import re
from dataclasses import dataclass
from datetime import date, datetime
from zipfile import ZipFile

from openpyxl import load_workbook

from pack_v2.shared.errors import DomainError

MAX_BYTES = 5 * 1024 * 1024
MAX_ROWS = 50_000
DATE = r"\d{2}\.\d{2}\.\d{4}"


@dataclass(frozen=True)
class Report:
    number: str
    issued_on: date
    since: date
    until: date
    digest: str
    lines: list[dict]


def _date(value):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return datetime.strptime(str(value).strip(), "%d.%m.%Y").date()


def _text(value, limit=512):
    if value is None:
        return ""
    result = " ".join(str(value).split())
    if len(result) > limit or "\x00" in result:
        raise ValueError()
    return result


def _quantity(value):
    if value in ("", None):
        return 0
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if not re.fullmatch(r"[0-9]{1,8}", str(value).strip()):
        raise ValueError()
    return int(value)


def _parse(sheet, digest):
    # Row 15 of the standard export contains ordinal column numbers, not an order.
    if sheet.max_row and sheet.max_row > MAX_ROWS + 100:
        raise DomainError("Отчёт слишком большой. Допустимо до 50 000 строк товаров")
    rows = sheet.iter_rows(max_col=15, max_row=MAX_ROWS + 101)
    number = period = issued_on = None
    for index, cells in enumerate(rows, 1):
        values = [_text(c.value).lower().replace("ё", "е") for c in cells]
        if index > 40:
            break
        title = re.search(rf"отчет о реализации\s*№\s*([0-9]{{1,64}})\s+от\s+({DATE})\b", values[4])
        dates = re.search(rf"период с ({DATE}) по ({DATE})", values[4])
        if title:
            number, issued_on = title[1], _date(title[2])
        if dates:
            period = (_date(dates[1]), _date(dates[2]))
        if values[1:5] == ["название товара", "артикул", "sku", "штрих-код товара"] and (
            values[5],
            values[9],
            values[13],
        ) == ("реализовано", "возвращено клиентом", "отправление"):
            sub = [_text(c.value).lower() for c in next(rows)]
            if (sub[7], sub[11], sub[13], sub[14]) == ("кол-во", "кол-во", "номер", "дата"):
                return _body(rows, index + 2, number, issued_on, period, digest)
            break
    raise DomainError("Нужен позаказный отчёт Ozon с блоками «Реализовано» и «Возвращено клиентом»")


def _body(rows, start, number, issued_on, period, digest):
    if not number or not period or period[0] > period[1]:
        raise DomainError("В шапке отчёта Ozon отсутствует номер, дата или корректный период")
    grouped = {}
    row_count = 0
    for index, cells in enumerate(rows, start):
        if index > MAX_ROWS + 100:
            raise DomainError("Слишком много строк в отчёте")
        values = [c.value for c in cells]
        if index == start and [str(v) for v in values[1:]] == [str(i) for i in range(1, 15)]:
            continue
        if not any(values[i] is not None for i in (3, 7, 11, 13)) and not isinstance(values[0], int):
            continue  # summaries and signatures have no product columns
        row_count += 1
        if row_count > MAX_ROWS:
            raise DomainError("Допустимо до 50 000 строк товаров")
        try:
            if any(c.data_type in ("f", "e") for c in cells):
                raise ValueError()
            posting = _text(values[13], 256)
            sku = _text(values[3], 64)
            if not re.fullmatch(r"[0-9]+-[0-9]+-[0-9]+", posting) or not re.fullmatch(r"[0-9]+", sku):
                raise ValueError()
            sold, returned = _quantity(values[7]), _quantity(values[11])
            if not (sold or returned):
                raise ValueError()
            day = _date(values[14])
            key = (posting, sku)
            line = grouped.setdefault(
                key,
                dict(
                    number=posting,
                    sku=sku,
                    name=_text(values[1], 1000),
                    article=_text(values[2]),
                    barcode=_text(values[4]),
                    sent_on=day,
                    sold=0,
                    returned=0,
                ),
            )
            if line["sent_on"] != day:
                raise ValueError()
            line["sold"] += sold
            line["returned"] += returned
            if max(line["sold"], line["returned"]) > 2_147_483_647:
                raise ValueError()
        except (TypeError, ValueError, OverflowError) as exc:
            raise DomainError(
                f"Строка {index}. Проверьте номер отправления, SKU, дату и количество в отчёте"
            ) from exc
    if not grouped:
        raise DomainError("В отчёте нет строк реализации или возврата")
    return Report(number, issued_on, *period, digest, list(grouped.values()))


def read(data: bytes) -> Report:
    if not data or len(data) > MAX_BYTES:
        raise DomainError("Выберите файл XLSX размером до 5 МБ")
    try:
        with ZipFile(io.BytesIO(data)) as archive:
            parts = archive.infolist()
            if len(parts) > 1000 or sum(p.file_size for p in parts) > 40 * 1024 * 1024:
                raise DomainError("Превышен допустимый объём распакованного отчёта")
            if any("vbaproject" in p.filename.lower() for p in parts):
                raise DomainError("Используйте XLSX без макросов")
        book = load_workbook(io.BytesIO(data), read_only=True, keep_links=False, data_only=False)
        try:
            sheets = [
                s
                for s in book.worksheets
                if s.title.strip().lower().replace("ё", "е") == "отчет о реализации"
            ]
            if len(sheets) != 1:
                raise DomainError("В файле должен быть один лист «Отчет о реализации»")
            return _parse(sheets[0], hashlib.sha256(data).hexdigest())
        finally:
            book.close()
    except DomainError:
        raise
    except Exception as exc:
        raise DomainError(
            "Не удалось прочитать файл. Загрузите исходный позаказный отчёт Ozon в формате XLSX"
        ) from exc
