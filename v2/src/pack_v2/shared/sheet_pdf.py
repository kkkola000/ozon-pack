"""Shared A4 order and return sheet typography, headers and photos."""

import io
from pathlib import Path

from fpdf import FPDF

MARGIN, PADDING, LINE = 12, 2.65, 4.76
PHOTO = (15.08, 20.11)
HEADER_HEIGHT = 10.85


class SheetPDF(FPDF):
    titles: tuple[str, ...]
    header_height = HEADER_HEIGHT

    def __init__(self, paper=(210, 297)):
        super().__init__(format=paper)

        self.set_margins(MARGIN, MARGIN, MARGIN)
        self.c_margin = 0  # Explicit cell padding matches the HTML preview.
        self.set_auto_page_break(False)
        fonts = Path(__file__).resolve().parents[1] / "web" / "static" / "vendor"
        self.add_font("Pack", fname=str(fonts / "DejaVuSans.ttf"))
        self.add_font("Pack", style="B", fname=str(fonts / "DejaVuSans-Bold.ttf"))
        self.add_page()

    def lines(self, text, width, style="", size=9):
        self.set_font("Pack", style=style, size=size)
        return self.multi_cell(width, LINE, str(text), dry_run=True, output="LINES")

    def table_header(self):
        y = self.get_y()
        self.set_fill_color(247, 245, 244)
        self.rect(MARGIN, y, sum(self.widths), self.header_height, style="F")
        self.set_font("Pack", style="B", size=7.5)
        self.set_text_color(106, 106, 106)
        x = MARGIN
        for title, width in zip(self.titles, self.widths, strict=True):
            lines = title.splitlines()
            for n, line in enumerate(lines):
                self.set_xy(
                    x + PADDING,
                    y + 3.45 + 4 * n + (self.header_height - HEADER_HEIGHT - 4 * (len(lines) - 1)) / 2,
                )
                self.cell(width - 2 * PADDING, 4, line, align="C" if title == "КОЛ-ВО" else "L")
            x += width
        self.rule(y + self.header_height)
        self.set_y(y + self.header_height)

    def rule(self, y):
        self.set_draw_color(211, 211, 211)
        self.set_line_width(0.18)
        self.line(MARGIN, y, self.w - MARGIN, y)

    def next_page(self):
        self.add_page()
        self.table_header()

    def photo(self, photo, x, y, height):
        if photo:
            self.image(
                io.BytesIO(photo),
                x=x,
                y=y + (height - PHOTO[1]) / 2,
                w=PHOTO[0],
                h=PHOTO[1],
                keep_aspect_ratio=True,
            )
        else:
            self.set_font("Pack", size=9)
            self.set_xy(x, y + (height - LINE) / 2)
            self.cell(PHOTO[0], LINE, "—", align="C")
