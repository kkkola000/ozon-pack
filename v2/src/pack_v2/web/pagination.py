"""Pagination for browser lists. API, document and mobile batch sizes stay independent."""

from urllib.parse import urlencode

SIZES = (10, 20, 50, 100)


def page_size(request):
    value = request.query_params.get("page_size", request.cookies.get("pack_page_size"))
    return next((n for n in SIZES if str(n) == value), 20)


def numbers(page, pages):
    if pages <= 5:
        return list(range(1, pages + 1))
    return sorted({1, pages, *range(page, min(page + 3, pages + 1))})


def links(request, page, pages, param="page", path=None):
    page = min(page, pages)
    params = dict(request.query_params)
    for key in ("cursor", "shipment_id", "run_id", "queued"):
        params.pop(key, None)
    if path == "/pack":
        params = {k: v for k, v in params.items() if k == "account_id"}
    if request.url.path == "/reports/stickers":
        params = {k: v for k, v in params.items() if k == "search"}
    params["page_size"] = page_size(request)

    def href(n):
        return (path or request.url.path) + "?" + urlencode({**params, param: n})

    return dict(page=page, pages=pages, numbers=numbers(page, pages), href=href)
