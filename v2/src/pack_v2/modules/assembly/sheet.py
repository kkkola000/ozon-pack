"""Picking-list PDF matching the four-column preview, including 3:4 photographs."""

from pack_v2.integrations import product_images
from pack_v2.integrations.contracts import market_title
from pack_v2.shared.errors import DomainError
from pack_v2.shared.sheet_pdf import HEADER_HEIGHT, LINE, MARGIN, PADDING, PHOTO, SheetPDF


class PickingPDF(SheetPDF):
    titles = ("ФОТО", "ТОВАР / ОТПРАВЛЕНИЯ", "КАБИНЕТ / СКЛАД", "КОЛ-ВО")

    def __init__(self, paper=(210, 297)):
        super().__init__(paper)
        self.widths = (22, self.w - 2 * MARGIN - 22 - 45 - 18, 45, 18)

    def product_lines(self, item):
        width = self.widths[1] - 2 * PADDING
        lines = [(v, "B", 9, LINE) for v in self.lines(item["name"], width, "B")]
        lines += [(v, "", 9, LINE) for v in self.lines("Артикул " + (item["article"] or "—"), width)]
        lines.append(("", "", 9, 1.3))
        lines += [
            (v, "", 8.25, LINE) for v in self.lines(", ".join(item["postings"]) or "—", width, size=8.25)
        ]
        return lines

    def row(self, item, photo):
        product = self.product_lines(item)
        cabinet = self.lines(
            market_title(item["marketplace"])
            + " · "
            + item["account_title"]
            + "\n"
            + (", ".join(item["warehouses"]) or "—"),
            self.widths[2] - 2 * PADDING,
        )
        continuation, bottom = False, self.h - MARGIN
        while product or cabinet:
            height = max(PHOTO[1], len(cabinet) * LINE, sum(v[3] for v in product)) + 6.9
            available = bottom - self.get_y()
            fresh_capacity = bottom - MARGIN - HEADER_HEIGHT
            if available < PHOTO[1] + 6.9 or height > available and height <= fresh_capacity:
                self.next_page()
                available = bottom - self.get_y()
            prefix = [("Продолжение", "B", 9, LINE)] if continuation else []
            used, take = sum(v[3] for v in prefix), 0
            for value in product:
                if used + value[3] > available - 6.9:
                    break
                used += value[3]
                take += 1
            cabinet_take = min(len(cabinet), int((available - 6.9) / LINE))
            if not take and not cabinet_take:
                raise DomainError("Не удалось разместить строку листа заказов на А4")
            part, product = prefix + product[:take], product[take:]
            cabinet_part, cabinet = cabinet[:cabinet_take], cabinet[cabinet_take:]
            height = max(PHOTO[1], len(cabinet_part) * LINE, used) + 6.9
            self.draw_row(item, photo, part, cabinet_part, height, continuation)
            continuation = True
            if product or cabinet:
                self.next_page()

    def draw_row(self, item, photo, product, cabinet, height, continuation):
        y = self.get_y()
        self.set_text_color(0, 0, 0)
        self.photo(photo, MARGIN + PADDING, y, height)
        product_x = MARGIN + self.widths[0] + PADDING
        line_y = y + (height - sum(v[3] for v in product)) / 2
        for text, style, size, h in product:
            if text:
                self.set_font("Pack", style=style, size=size)
                self.set_xy(product_x, line_y)
                self.cell(self.widths[1] - 2 * PADDING, h, text)
            line_y += h
        x = MARGIN + sum(self.widths[:2]) + PADDING
        line_y = y + (height - len(cabinet) * LINE) / 2
        self.set_font("Pack", size=9)
        for text in cabinet:
            self.set_xy(x, line_y)
            self.cell(self.widths[2] - 2 * PADDING, LINE, text)
            line_y += LINE
        self.set_font("Pack", style="B", size=12)
        self.set_xy(MARGIN + sum(self.widths[:3]), y + (height - 6) / 2)
        self.cell(self.widths[3], 6, "прод." if continuation else str(item["quantity"]), align="C")
        self.rule(y + height)
        self.set_y(y + height)


def pdf(snapshot, actor, generated_at, *, paper=(210, 297)):
    if len(snapshot["rows"]) > 2000:
        raise DomainError("В документе более 2000 строк. Уточните кабинет")
    images = product_images.load(item.get("image_url") for item in snapshot["rows"])
    out = PickingPDF(paper)
    out.set_font("Pack", style="B", size=15)
    out.multi_cell(0, 7.94, f"Лист заказов · {snapshot['scope']}", new_x="LMARGIN", new_y="NEXT")
    out.ln(2.12)
    out.set_font("Pack", size=9)
    out.set_text_color(112, 112, 112)
    out.multi_cell(
        0,
        LINE,
        f"К сборке: {snapshot['count']} отправлений · {generated_at} МСК · {actor.login}",
        new_x="LMARGIN",
        new_y="NEXT",
    )
    out.ln(6.35)
    out.table_header()
    for item in snapshot["rows"]:
        out.row(item, images.get(item.get("image_url")))
    if not snapshot["rows"]:
        out.set_font("Pack", size=9)
        out.multi_cell(0, LINE, "Заказов к сборке нет. Обновите заказы в панели.")
    return bytes(out.output())
