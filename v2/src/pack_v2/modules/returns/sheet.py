"""A4 return pickup sheet. Each returned position keeps its own shipment and quantity."""

from pack_v2.integrations import product_images
from pack_v2.integrations.contracts import market_title
from pack_v2.shared.sheet_pdf import HEADER_HEIGHT, LINE, MARGIN, PADDING, PHOTO, SheetPDF


class ReturnPDF(SheetPDF):
    titles = ("НОМЕР ОТПРАВЛЕНИЯ /\nВОЗВРАТ", "ФОТО / ТОВАРЫ", "КАБИНЕТ /\nСКЛАД ОТГРУЗКИ")
    header_height = HEADER_HEIGHT + 4

    def __init__(self):
        super().__init__()
        self.widths = (52, self.w - 2 * MARGIN - 52 - 55, 55)

    def row(self, row, item, photo):
        widths = [w - 2 * PADDING for w in self.widths]
        widths[1] -= PHOTO[0] + 3

        def lines(index, text, style="", size=9):
            return [(line, style, size) for line in self.lines(text, widths[index], style, size)]

        posting = lines(0, row["posting_number"], "B") + lines(0, row["external_id"], size=8.25)
        product = lines(1, item["name"], "B") if item else lines(1, "—")
        if item:
            product += lines(1, "Артикул " + (item.get("article") or "—"))
            product += lines(1, f"{item['quantity']} шт.")
        cabinet = lines(2, market_title(row["marketplace"]) + " · " + row["account_title"])
        cabinet += lines(2, row.get("warehouse") or "—")
        columns = [posting, product, cabinet]
        capacity = int((self.h - 2 * MARGIN - self.header_height - 6.9) / LINE)
        while any(columns):
            parts = [col[:capacity] for col in columns]
            columns = [col[capacity:] for col in columns]
            height = max(PHOTO[1], max(map(len, parts)) * LINE) + 6.9
            if self.get_y() + height > self.h - MARGIN:
                self.next_page()
            y = self.get_y()
            self.set_text_color(0)
            self.photo(photo, MARGIN + self.widths[0] + PADDING, y, height)
            for i, part in enumerate(parts):
                x = MARGIN + sum(self.widths[:i]) + PADDING
                if i == 1:
                    x += PHOTO[0] + 3
                top = y + (height - len(part) * LINE) / 2
                for n, (text, style, size) in enumerate(part):
                    self.set_font("Pack", style=style, size=size)
                    self.set_xy(x, top + n * LINE)
                    self.cell(widths[i], LINE, text)
            self.rule(y + height)
            self.set_y(y + height)


def pdf(rows):
    images = product_images.load(i.get("image_url") for row in rows for i in row["items"])
    out = ReturnPDF()
    out.set_font("Pack", style="B", size=15)
    out.multi_cell(0, 7.94, "Лист получения возвратов", new_x="LMARGIN", new_y="NEXT")
    out.ln(2.12)
    out.set_font("Pack", size=9)
    out.set_text_color(112)
    out.multi_cell(0, LINE, f"К выдаче: {len(rows)}", new_x="LMARGIN", new_y="NEXT")
    out.ln(6.35)
    if rows:
        out.table_header()
    else:
        out.multi_cell(0, LINE, "Возвратов к получению нет.")
    for row in rows:
        for item in row["items"] or [None]:
            out.row(row, item, images.get(item.get("image_url")) if item else None)
    return bytes(out.output())
