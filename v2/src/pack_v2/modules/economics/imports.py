import csv
import io
import re
from decimal import ROUND_HALF_UP, Decimal
from itertools import islice
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile, ZipFile

from defusedxml.common import DefusedXmlException
from openpyxl import load_workbook
from openpyxl.utils import column_index_from_string
from openpyxl.utils.exceptions import InvalidFileException
from pydantic import ValidationError

from pack_v2.shared.errors import DomainError

from .contracts import MAX_AMOUNT, MAX_ROWS, Entry

MAX_BYTES = 5 * 1024 * 1024
MAX_SOURCE_ROWS = 10_000


def _amount(value):
    if isinstance(value, str):
        text = re.sub(r"[\s₽]", "", value).replace(",", ".")
        if not re.fullmatch(r"\d{1,14}(\.\d{1,2})?", text, re.ASCII):
            raise ValueError()
    elif type(value) in (int, float):
        text = str(value)
    else:
        raise ValueError()
    amount = Decimal(text)
    if not amount.is_finite() or not 0 <= amount <= Decimal(MAX_AMOUNT) / 100:
        raise ValueError()
    return int((amount * 100).to_integral_value(rounding=ROUND_HALF_UP))


def _collect(source, first_row, kind):
    rows, errors = [], []
    for number, (name, amount) in enumerate(source, first_row):
        if number > MAX_SOURCE_ROWS:
            raise DomainError(f"В листе больше {MAX_SOURCE_ROWS} строк. Разделите таблицу")
        if name in (None, "") and amount in (None, ""):
            continue
        try:
            row = Entry(type=kind, name=str(name) if name is not None else "", amount=_amount(amount))
        except (ValueError, ValidationError):
            errors.append(number)
            continue
        rows.append(row.model_dump())
        if len(rows) > MAX_ROWS:
            raise DomainError(f"В выбранных столбцах больше {MAX_ROWS} записей")
    return {"rows": rows, "invalid_rows": errors}


def _csv(data, name_column, amount_column, first_row, kind):
    try:
        source = data.decode("utf-8-sig")
        try:
            delimiter = csv.Sniffer().sniff(source[:4096], delimiters=",;\t").delimiter
        except csv.Error:
            delimiter = ";" if ";" in source.partition("\n")[0] else ","
        rows = islice(
            csv.reader(io.StringIO(source, newline=""), delimiter=delimiter, strict=True), first_row - 1, None
        )
        values = (
            tuple(row[column] if column < len(row) else None for column in (name_column, amount_column))
            for row in rows
        )
        return {"sheets": [], **_collect(values, first_row, kind)}
    except (csv.Error, UnicodeError):
        raise DomainError("Не удалось прочитать CSV. Сохраните таблицу в кодировке UTF-8") from None


def _xlsx(data, name_column, amount_column, first_row, sheet_number, kind):
    book = None
    try:
        with ZipFile(io.BytesIO(data)) as archive:
            parts = archive.infolist()
            if len(parts) > 1000 or sum(part.file_size for part in parts) > 20 * 1024 * 1024:
                raise DomainError("Таблица слишком объёмная. Разделите её на меньшие файлы")
            if any("vbaproject" in part.filename.lower() for part in parts):
                raise DomainError("Выберите XLSX без макросов")
        book = load_workbook(io.BytesIO(data), read_only=True, data_only=True, keep_links=False)
        if not 1 <= sheet_number <= len(book.worksheets):
            raise DomainError("Выбранного листа нет в таблице")
        sheet = book.worksheets[sheet_number - 1]
        sheet.reset_dimensions()
        left, right = sorted((name_column, amount_column))
        rows = sheet.iter_rows(min_row=first_row, min_col=left + 1, max_col=right + 1, values_only=True)
        values = ((row[name_column - left], row[amount_column - left]) for row in rows)
        sheets = [item.title for item in book.worksheets]
        try:
            return {"sheets": sheets, **_collect(values, first_row, kind)}
        except DomainError as error:
            return {"sheets": sheets, "rows": [], "invalid_rows": [], "error": str(error)}
    except (BadZipFile, ParseError, DefusedXmlException, InvalidFileException, KeyError, ValueError, OSError):
        raise DomainError("Не удалось прочитать XLSX. Проверьте формат таблицы") from None
    finally:
        if book is not None:
            book.close()


def preview(data, filename, kind, name, amount, first_row, sheet):
    if not data or len(data) > MAX_BYTES:
        raise DomainError("Выберите файл XLSX или CSV размером до 5 МБ")
    columns = []
    for column in (name, amount):
        column = column.strip().upper()
        if not re.fullmatch(r"[A-Z]{1,2}", column):
            raise DomainError("Укажите столбцы от A до ZZ, например A и B")
        columns.append(column_index_from_string(column) - 1)
    if columns[0] == columns[1]:
        raise DomainError("Наименование и сумма должны быть в разных столбцах")
    if filename.lower().endswith(".csv"):
        return _csv(data, *columns, first_row, kind)
    if filename.lower().endswith(".xlsx"):
        return _xlsx(data, *columns, first_row, sheet, kind)
    raise DomainError("Поддерживаются файлы XLSX и CSV")
