"""Portable Cyrillic A4 documents. Fonts are bundled, no system font dependency."""

from pathlib import Path

from fpdf import FPDF

from pack_v2.shared.errors import DomainError


def document(title, columns, rows, widths=None):
    if len(rows) > 2000:
        raise DomainError("В документе более 2000 строк. Уточните кабинет или дату")
    fonts = Path(__file__).resolve().parents[1] / "web" / "static" / "vendor"
    pdf = FPDF(format="A4")
    pdf.add_font("Pack", fname=str(fonts / "DejaVuSans.ttf"))
    pdf.add_font("Pack", style="B", fname=str(fonts / "DejaVuSans-Bold.ttf"))
    pdf.add_page()
    pdf.set_font("Pack", style="B", size=14)
    pdf.multi_cell(0, 8, title, new_x="LMARGIN", new_y="NEXT")
    pdf.ln(3)
    pdf.set_font("Pack", size=9)
    with pdf.table(col_widths=widths, line_height=5, padding=1.5, first_row_as_headings=True) as table:
        for values in [columns, *rows]:
            row = table.row()
            for value in values:
                row.cell(str(value if value is not None else "—")[:2000])
    return bytes(pdf.output())
