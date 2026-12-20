"""Round-trip editable stock targets for active catalogue positions."""

from io import BytesIO
from uuid import UUID
from zipfile import ZipFile

from openpyxl import Workbook, load_workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.styles import Font, PatternFill
from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert

from pack_v2.shared.errors import DomainError

from . import warehouse_queries
from .commerce import enrich
from .locking import lock
from .models import StockNorm

HEADERS = ("Артикул", "Штрихкод", "Название", "Норматив, шт.", "ID панели")
LIMIT = 16 * 1024 * 1024


def export(tx, user):
    lock(tx, shared=True)
    active, _, _ = warehouse_queries._selection(state="active")
    rows = tx.execute(
        select(active, StockNorm.quantity)
        .outerjoin(StockNorm, StockNorm.target == active.c.id)
        .order_by(active.c.id)
    ).all()
    book = Workbook(write_only=True)
    sheet = book.create_sheet("Нормативы запасов")
    sheet.freeze_panes = "A2"
    for col, width in zip("ABCD", (24, 32, 64, 20), strict=True):
        sheet.column_dimensions[col].width = width
    sheet.column_dimensions["E"].hidden = True
    sheet.auto_filter.ref = f"A1:E{len(rows) + 1}"
    headings = []
    for title in HEADERS:
        cell = WriteOnlyCell(sheet, value=title)
        cell.font = Font(bold=True)
        cell.fill = PatternFill("solid", fgColor="E6EBF2")
        headings.append(cell)
    sheet.append(headings)
    for start in range(0, len(rows), 500):
        chunk = rows[start : start + 500]
        items = warehouse_queries.page_items(tx, chunk)
        enrich(tx, items, user, ())
        for row, item in zip(chunk, items, strict=True):
            cells = []
            for value in (item["article"], ", ".join(item["codes"]), item["name"]):
                cell = WriteOnlyCell(sheet, value=value or "")
                cell.data_type = "s"
                cells.append(cell)
            sheet.append([*cells, row.quantity, str(row.id)])
    out = BytesIO()
    book.save(out)
    return out.getvalue()


def parse(data):
    if not data or len(data) > LIMIT:
        raise DomainError("Выберите файл XLSX до 16 МБ")
    book = None
    try:
        with ZipFile(BytesIO(data)) as archive:
            parts = archive.infolist()
            if (
                len(parts) > 1000
                or sum(p.file_size for p in parts) > 128 * 1024 * 1024
                or any("vbaproject" in p.filename.lower() for p in parts)
            ):
                raise DomainError("Используйте выгрузку панели без макросов")
        book = load_workbook(BytesIO(data), read_only=True, keep_links=False)
        sheet = book.worksheets[0]
        sheet.reset_dimensions()
        rows = sheet.iter_rows(max_col=5, values_only=True)
        if next(rows, None) != HEADERS:
            raise DomainError("Используйте таблицу «Нормативы запасов» из панели")
        changes = {}
        for number, row in enumerate(rows, 2):
            if not any(v is not None for v in row):
                continue
            try:
                target = UUID(str(row[4]))
            except ValueError:
                raise DomainError(f"Строка {number}. Не найден ID товара в таблице") from None
            if target in changes:
                raise DomainError(f"Строка {number}. Товар повторяется")
            value = row[3]
            if isinstance(value, float) and value.is_integer():
                value = int(value)
            text = str(value).strip() if value is not None else ""
            if text and (
                not text.isascii() or not text.isdigit() or len(text) > 10 or int(text) > 2147483647
            ):
                raise DomainError(f"Строка {number}. Укажите целое неотрицательное количество")
            changes[target] = int(text) if text else None
        if not changes:
            raise DomainError("В таблице нет товаров")
        return changes
    except DomainError:
        raise
    except Exception as exc:
        raise DomainError("Не удалось прочитать XLSX. Скачайте таблицу заново") from exc
    finally:
        if book:
            book.close()


def save(tx, changes):
    lock(tx)
    active, _, _ = warehouse_queries._selection(state="active")
    keys = list(changes)
    for start in range(0, len(keys), 1000):
        batch = keys[start : start + 1000]
        found = set(tx.scalars(select(active.c.id).where(active.c.id.in_(batch))))
        if found != set(batch):
            raise DomainError("Номенклатура изменилась. Скачайте актуальную таблицу")
        clear = [k for k in batch if changes[k] is None]
        if clear:
            tx.execute(delete(StockNorm).where(StockNorm.target.in_(clear)))
        values = [dict(target=k, quantity=changes[k]) for k in batch if changes[k] is not None]
        if values:
            stmt = insert(StockNorm).values(values)
            tx.execute(
                stmt.on_conflict_do_update(
                    index_elements=[StockNorm.target], set_={"quantity": stmt.excluded.quantity}
                )
            )
