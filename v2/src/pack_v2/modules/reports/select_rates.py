"""Read the seven-column Ozon Select rate card."""

from decimal import Decimal
from io import BytesIO
from zipfile import ZipFile

from openpyxl import load_workbook

from pack_v2.shared.errors import DomainError

LIMIT = 5 * 1024 * 1024
HEADERS = ("Основная категория", "Категория", "Тип товара", "FBO", "FBO ПВЗ", "FBS", "RFBS")


def normalize(value):
    return " ".join(value.casefold().split()) if isinstance(value, str) else ""


def rate(cell, line):
    value = cell.value
    if isinstance(value, str):
        value = value.strip().removesuffix("%").strip().replace(",", ".")
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        if "%" in cell.number_format or 0 < value < 1:
            value = value * 100
    try:
        n = Decimal(str(value))
        if n.is_finite() and 0 <= n <= 100:
            return format(n.quantize(Decimal("0.0001")), "f")
    except ArithmeticError:
        pass
    raise DomainError(f"Строка {line}. Проверьте комиссии от 0 до 100%.")


def read(data):
    if not data or len(data) > LIMIT:
        raise DomainError("Выберите файл XLSX до 5 МБ.")
    book = None
    try:
        with ZipFile(BytesIO(data)) as archive:
            parts = archive.infolist()
            if (
                len(parts) > 1000
                or sum(p.file_size for p in parts) > 32 * 1024 * 1024
                or any("vbaproject" in p.filename.lower() for p in parts)
            ):
                raise DomainError("Нужна обычная таблица XLSX без макросов.")
        book = load_workbook(BytesIO(data), read_only=True, keep_links=False)
        sheet = book["Прайс Селект (БЗ)"] if "Прайс Селект (БЗ)" in book else book.active
        sheet.reset_dimensions()
        rows = sheet.iter_rows(max_col=7)
        if tuple(normalize(c.value) for c in next(rows, ())) != tuple(map(normalize, HEADERS)):
            raise DomainError(
                "Ожидаются столбцы «Основная категория», «Категория», «Тип товара», FBO, FBO ПВЗ, FBS, RFBS."
            )
        result = {}
        for line, row in enumerate(rows, 2):
            if line > 30001:
                raise DomainError("Допустимо до 30 000 строк.")
            if all(c.value is None for c in row):
                continue
            key = tuple(normalize(c.value) for c in row[:3])
            if not all(key) or any(len(k) > 300 for k in key) or any(c.data_type == "f" for c in row):
                raise DomainError(f"Строка {line}. Проверьте категорию, тип и отсутствие формул.")
            if key in result:
                raise DomainError(f"Строка {line}. Повтор категории и типа товара.")
            result[key] = [rate(c, line) for c in row[3:]]
        if not result:
            raise DomainError("Таблица не содержит ставок.")
        return [[*key, *rates] for key, rates in result.items()]
    except DomainError:
        raise
    except Exception as exc:
        raise DomainError("Не удалось прочитать XLSX с комиссиями Селект.") from exc
    finally:
        if book:
            book.close()


def apply(prices, categories, rows):
    index = {tuple(row[:3]): row[3:] for row in rows}
    matched = 0
    for pid, path in categories.items():
        rates = index.get(tuple(map(normalize, path)))
        if rates:
            prices[pid]["values_json"]["select_rates"] = dict(
                zip(("fbo", "fbo_pvz", "fbs", "rfbs"), rates, strict=True)
            )
            matched += 1
    return matched
