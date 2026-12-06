"""Portable picking-list PDF from the same cabinet-scoped snapshot as the HTML view."""

from pack_v2.integrations.contracts import market_title
from pack_v2.shared.pdf_table import document


def posting_chunks(postings):
    # Large groups must not make an unbreakable table row or truncate order numbers.
    chunk = []
    length = 0
    for number in postings:
        if chunk and length + len(number) > 500:
            yield ", ".join(chunk)
            chunk, length = [], 0
        chunk.append(number)
        length += len(number) + 2
    yield ", ".join(chunk) or "—"


def pdf(snapshot, actor, generated_at):
    rows = []
    for item in snapshot["rows"]:
        for index, postings in enumerate(posting_chunks(item["postings"])):
            rows.append(
                [
                    item["name"] + "\nАртикул " + (item["article"] or "—"),
                    postings,
                    market_title(item["marketplace"])
                    + " · "
                    + item["account_title"]
                    + "\n"
                    + (", ".join(item["warehouses"]) or "—"),
                    str(item["quantity"]) if index == 0 else "прод.",
                ]
            )
    title = (
        f"Лист заказов · {snapshot['scope']}\n"
        f"К сборке: {snapshot['count']} отправлений · {generated_at} МСК · {actor.login}"
    )
    return document(
        title, ["Товар / Артикул", "Отправления", "Кабинет / Склад", "Кол-во"], rows, (65, 55, 45, 20)
    )
