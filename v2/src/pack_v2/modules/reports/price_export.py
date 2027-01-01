from decimal import Decimal
from io import BytesIO

from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter


def workbook(rows, *, net=False, include_cost=False):
    book = Workbook(write_only=True)
    sheet = book.create_sheet("Цены и комиссии")
    sheet.freeze_panes = "B2"
    headers = [
        "Товар",
        "Артикул",
        "ID Ozon",
        "Валюта",
        "Цена без акций",
        "Цена покупателя",
        "FBS мин.",
        "FBS макс.",
        "FBO мин.",
        "FBO макс.",
        "realFBS без доставки",
        "Неполные данные",
    ]
    for index, width in enumerate((55, 24, 21, 12, 21, 24, 17, 17, 17, 17, 26, 30), 1):
        sheet.column_dimensions[get_column_letter(index)].width = width

    if net:
        sheet.title = "Начисления"
        headers[6:11] = ["Начисление " + title for title in headers[6:11]]
        headers.extend(["Себестоимость", "Причина отсутствия себестоимости", "НДС (5%)"])
        sheet.column_dimensions["O"].width = 16
        for letter in "GHIJKMN":
            sheet.column_dimensions[letter].width = 38

    elif include_cost:
        headers.append("Себестоимость")
        sheet.column_dimensions["M"].width = 20

    def cell(value, header=False):
        if isinstance(value, str):
            value = ILLEGAL_CHARACTERS_RE.sub("", value)
        item = WriteOnlyCell(sheet, value=value)
        if isinstance(value, str):
            item.data_type = "s"
        elif isinstance(value, Decimal):
            item.number_format = "#,##0.00"
        if header:
            item.fill = PatternFill("solid", fgColor="111111")
            item.font = Font(color="FFFFFF", bold=True)
        return item

    sheet.append([cell(title, True) for title in headers])
    count = 1
    for row, fees, cost, reason, vat in rows:
        values = row.values_json
        price = values.get("price")
        customer = values.get("customer_price")
        data = [
            row.name,
            row.article,
            row.product_id,
            values.get("currency"),
            Decimal(price) if price is not None else None,
            Decimal(customer) if customer is not None else "—",
        ]
        partial = []
        for name, fee in fees.items():
            size = 1 if name == "realFBS" else 2
            data.extend(fee["totals"][:size] if fee else [None] * size)
            if fee and fee["partial"]:
                partial.append(name)
        data.append(", ".join(partial))
        if net:
            data.extend([cost if cost is not None else "—", reason, vat if vat is not None else "—"])
        elif include_cost:
            data.append(cost if cost is not None else "—")
        cells = [cell(value) for value in data]
        if customer is not None:
            currency = values.get("customer_currency", values.get("currency"))
            cells[5].number_format = f'#,##0.00 "{currency}"'
        sheet.append(cells)
        count += 1
    sheet.auto_filter.ref = f"A1:{get_column_letter(len(headers))}{count}"
    out = BytesIO()
    book.save(out)
    return out.getvalue()
