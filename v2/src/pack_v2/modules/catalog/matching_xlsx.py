"""Bounded XLSX interchange: only grouping and the primary card are editable."""

import io
from uuid import UUID
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile, ZipFile

from defusedxml.common import DefusedXmlException
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.utils.exceptions import InvalidFileException
from openpyxl.worksheet.datavalidation import DataValidation

from pack_v2.shared.errors import DomainError

MAX_BYTES = 4 * 1024 * 1024
MAX_ROWS = 5000
MAX_GROUPS = 100
FORMAT = "PACK_MATCHING_V1"
SHEET = "Сопоставления"
HEADERS = (
    "Код группы",
    "Площадка",
    "Кабинет",
    "SKU / ID",
    "Название",
    "Артикул",
    "Штрихкоды",
    "Основная",
    "ID карточки панели",
    "Версия карточки",
    "ID товара панели",
    "Версия товара",
)


def write(rows):
    book = Workbook()
    sheet = book.active
    sheet.title = SHEET
    sheet.append(HEADERS)
    for row in rows:
        sheet.append([str(value) if value is not None else "" for value in row])
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = f"A1:L{max(1, sheet.max_row)}"
    for row in sheet:
        for cell in row:
            # Excel must preserve leading zeros and must never interpret catalogue text as formulas.
            cell.data_type = "s"
            cell.number_format = "@"
            cell.alignment = Alignment(vertical="top", wrap_text=True)
            if cell.row == 1:
                cell.fill = PatternFill("solid", fgColor="111111")
                cell.font = Font(color="FFFFFF", bold=True)
            elif cell.column in (1, 8):
                cell.fill = PatternFill("solid", fgColor="EDF3FF")
    for n, width in enumerate((20, 20, 24, 30, 52, 24, 35, 15, 38, 16, 38, 16), 1):
        sheet.column_dimensions[get_column_letter(n)].width = width
        if n > 8:
            sheet.column_dimensions[get_column_letter(n)].hidden = True
    primary = DataValidation(type="list", formula1='"Да,Нет"', allow_blank=False)
    primary.error = "Выберите Да или Нет"
    primary.errorTitle = "Основная карточка"
    primary.showErrorMessage = True
    sheet.add_data_validation(primary)
    if rows:
        primary.add(f"H2:H{len(rows) + 1}")
    help_sheet = book.create_sheet("Инструкция")
    for text in (
        FORMAT,
        "Редактируйте только Код группы и Основная. Остальные данные заполняет панель.",
        "Одинаковый код группы объединяет карточки. Код — метка внутри файла, а не ID товара в базе.",
        "В каждой группе должна быть ровно одна основная карточка (Да). Остальные — Нет.",
        "Выгрузка включает полные группы, даже если часть карточек находится на другой площадке.",
        "Пустая группа или удалённая строка не отвязывает карточку и не удаляет товар.",
        "Разделение существующих групп выполняется вручную через Отвязать в панели.",
        "При конфликте нескольких составов сопоставляйте вручную с выбором сохраняемого состава.",
        "Перед записью панель покажет изменения. Если данные изменились, выгрузите свежую таблицу.",
        f"Только XLSX: до {MAX_ROWS} строк, до {MAX_GROUPS} изменяемых групп, до 4 МБ.",
        "Формулы заменяйте значениями. Не изменяйте заголовки и скрытые служебные столбцы.",
    ):
        help_sheet.append([text])
    help_sheet.column_dimensions["A"].width = 115
    for row in help_sheet:
        row[0].alignment = Alignment(wrap_text=True, vertical="top")
        help_sheet.row_dimensions[row[0].row].height = 32
    output = io.BytesIO()
    book.save(output)
    book.close()
    data = output.getvalue()
    if len(data) > MAX_BYTES:
        raise DomainError("Таблица больше 4 МБ. Сузьте фильтр площадки или кабинетов")
    with ZipFile(io.BytesIO(data)) as archive:
        if sum(part.file_size for part in archive.infolist()) > 20 * 1024 * 1024:
            raise DomainError("Таблица слишком объёмная. Сузьте фильтр площадки или кабинетов")
    return data


def _version(value):
    if not value.isascii() or not value.isdigit() or len(value) > 10 or int(value) > 2147483647:
        raise ValueError()
    return int(value)


def read(data):
    if not data or len(data) > MAX_BYTES:
        raise DomainError("Выберите XLSX размером не больше 4 МБ")
    book = None
    try:
        with ZipFile(io.BytesIO(data)) as archive:
            parts = archive.infolist()
            if len(parts) > 1000 or sum(p.file_size for p in parts) > 20 * 1024 * 1024:
                raise DomainError("Таблица слишком сложная. Используйте выгрузку панели")
            if any("vbaproject" in p.filename.lower() for p in parts):
                raise DomainError("Используйте обычный XLSX без макросов")
        book = load_workbook(io.BytesIO(data), read_only=True, data_only=False, keep_links=False)
        if (
            SHEET not in book.sheetnames
            or "Инструкция" not in book.sheetnames
            or book["Инструкция"]["A1"].value != FORMAT
        ):
            raise DomainError("Это не таблица сопоставлений панели. Сначала выгрузите шаблон")
        sheet = book[SHEET]
        if sheet.max_row and sheet.max_row > MAX_ROWS + 1:
            raise DomainError(f"В таблице больше {MAX_ROWS} строк. Разделите её на несколько загрузок")
        cells = sheet.iter_rows(max_col=64, max_row=min(sheet.max_row or MAX_ROWS + 2, MAX_ROWS + 2))
        headings = next(cells)
        headers = [str(c.value).strip() if c.value is not None else "" for c in headings]
        present = [h for h in headers if h]
        if len(present) != len(HEADERS) or set(present) != set(HEADERS):
            raise DomainError("Заголовки таблицы изменены. Используйте свежую выгрузку панели")
        positions = [headers.index(h) for h in HEADERS]
        rows, errors = [], []
        for line, cells_row in enumerate(cells, 2):
            selected = [cells_row[i] for i in positions]
            if not any(c.value is not None for c in selected):
                continue
            if line > MAX_ROWS + 1:
                raise DomainError(f"В таблице больше {MAX_ROWS} строк")
            if any(c.data_type == "f" for c in selected):
                errors.append({"row": line, "message": "Формулы замените значениями"})
                continue
            values = [str(c.value).strip() if c.value is not None else "" for c in selected]
            if not values[0]:
                continue
            if len(values[0]) > 80 or not values[0].isprintable():
                errors.append({"row": line, "message": "Код группы: от 1 до 80 печатных символов"})
                continue
            primary = values[7].casefold()
            if primary not in ("да", "нет", "true", "false", "1", "0"):
                errors.append({"row": line, "message": "В поле Основная укажите Да или Нет"})
                continue
            try:
                offer = str(UUID(values[8]))
                revision = _version(values[9])
                product = str(UUID(values[10])) if values[10] else None
                product_revision = _version(values[11]) if product else None
                if not product and values[11]:
                    raise ValueError()
            except (ValueError, AttributeError):
                errors.append(
                    {"row": line, "message": "Служебные ID или версии повреждены. Выгрузите таблицу заново"}
                )
                continue
            rows.append(
                {
                    "row": line,
                    "group": values[0],
                    "primary": primary in ("да", "true", "1"),
                    "id": offer,
                    "revision": revision,
                    "product_id": product,
                    "product_revision": product_revision,
                    "display": values[1:7],
                }
            )
            if len(errors) >= 100:
                break
        if not rows and not errors:
            raise DomainError("Нет заполненных строк сопоставления")
        return rows, errors[:100]
    except DomainError:
        raise
    except (
        BadZipFile,
        InvalidFileException,
        ValueError,
        TypeError,
        KeyError,
        OverflowError,
        ParseError,
        DefusedXmlException,
        OSError,
    ) as error:
        raise DomainError("Не удалось прочитать XLSX. Используйте свежую выгрузку панели") from error
    finally:
        if book:
            book.close()
