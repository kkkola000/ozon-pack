from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Query, Request
from fastapi.responses import Response

from pack_v2.web.deps import current
from pack_v2.web.pagination import page_size
from pack_v2.web.views import render


def build_router():
    router = APIRouter()

    @router.get("/reports/legacy")
    def page(
        request: Request,
        category: Literal[
            "shipped_items", "return_acts", "returns", "yandex_returns", "events", "stickers", "orders"
        ] = "shipped_items",
        page: int = Query(default=1, ge=1, le=10000),
    ):
        saved = current(request)
        result = request.app.state.legacy_migration.listing(
            saved.user, category, page, size=page_size(request)
        )
        return render(
            request,
            "legacy_history.html",
            saved=saved,
            title="Архив основной панели",
            active_tab="reports",
            result=result,
        )

    @router.get("/reports/legacy/stickers/{record_id}.pdf")
    def pdf(request: Request, record_id: UUID):
        content = request.app.state.legacy_migration.file(current(request).user, record_id)
        return Response(
            content,
            media_type="application/pdf",
            headers={
                "Content-Disposition": 'inline; filename="legacy-sticker.pdf"',
                "Cache-Control": "no-store",
            },
        )

    return router
