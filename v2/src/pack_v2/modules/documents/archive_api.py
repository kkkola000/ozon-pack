from typing import Annotated
from urllib.parse import urlencode
from uuid import UUID

from fastapi import APIRouter, Form, Query, Request
from fastapi.responses import RedirectResponse, Response
from pydantic import BaseModel, ConfigDict, Field

from pack_v2.integrations.contracts import market_title
from pack_v2.web.deps import check_csrf, current
from pack_v2.web.pagination import page_size
from pack_v2.web.query import SHIPMENT_STATES, msk
from pack_v2.web.views import render


class Release(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    revision: int = Field(ge=0, strict=True)


class ZipLabel(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: UUID
    generation: int = Field(ge=1, strict=True)


class ZipRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    labels: list[ZipLabel] = Field(min_length=1, max_length=100)


class Retry(BaseModel):
    model_config = ConfigDict(extra="forbid")
    generation: int = Field(ge=1, strict=True)


def build_router():
    router = APIRouter()

    @router.get("/reports/stickers")
    def page(
        request: Request,
        search: UUID | None = None,
        page: int = Query(1, ge=1, le=10000),
        cursor: str | None = Query(default=None, max_length=4096),
    ):
        saved = current(request)
        saved.user.require("stickers")
        archive = request.app.state.sticker_archive
        result = archive.listing(saved, search_id=search, cursor=cursor, page=page, size=page_size(request))
        accounts = request.app.state.connections.account_labels(saved.user, section="stickers")
        next_url = None
        if result["next_cursor"]:
            params = dict(cursor=result["next_cursor"], page=result["page"] + 1, page_size=page_size(request))
            if search:
                params["search"] = str(search)
            next_url = "/reports/stickers?" + urlencode(params)
        return render(
            request,
            "stickers.html",
            saved=saved,
            title="Стикеры",
            active_tab="stickers",
            result=result,
            accounts=accounts,
            account_names={a.id: a.title for a in accounts},
            account_markets={a.id: market_title(a.marketplace) for a in accounts},
            next_url=next_url,
            msk=msk,
            states=SHIPMENT_STATES,
        )

    @router.post("/reports/stickers/search")
    def search(
        request: Request,
        csrf: Annotated[str, Form()],
        account_id: Annotated[str, Form(max_length=36)] = "",
        since: Annotated[str, Form(max_length=10)] = "",
        until: Annotated[str, Form(max_length=10)] = "",
        q: Annotated[str, Form(max_length=4096)] = "",
    ):
        saved = current(request)
        check_csrf(saved, csrf)
        search_id = request.app.state.sticker_archive.search(saved, account_id, since, until, q)
        return RedirectResponse("/reports/stickers?" + urlencode({"search": str(search_id)}), 303)

    @router.get("/api/v2/stickers/{label_id}/marking")
    def marking(request: Request, label_id: UUID):
        return request.app.state.sticker_archive.marking(current(request).user, label_id)

    @router.post("/api/v2/stickers/zip")
    def zip_files(request: Request, payload: ZipRequest):
        saved = current(request)
        check_csrf(saved, request.headers.get("x-csrf-token", ""))
        data = request.app.state.sticker_archive.zip(
            saved.user, [(v.id, v.generation) for v in payload.labels]
        )
        return Response(
            data,
            media_type="application/zip",
            headers={
                "Content-Disposition": 'attachment; filename="stickers.zip"',
                "Cache-Control": "no-store",
            },
        )

    @router.post("/api/v2/stickers/{label_id}/marking/{assignment_id}/unbind")
    def unbind(request: Request, label_id: UUID, assignment_id: UUID, payload: Release):
        saved = current(request)
        check_csrf(saved, request.headers.get("x-csrf-token", ""))
        return request.app.state.sticker_archive.release(
            saved.user, label_id, assignment_id, payload.revision
        )

    @router.post("/api/v2/stickers/{label_id}/retry", status_code=202)
    def retry(request: Request, label_id: UUID, payload: Retry):
        saved = current(request)
        check_csrf(saved, request.headers.get("x-csrf-token", ""))
        return request.app.state.sticker_archive.retry(saved.user, label_id, payload.generation)

    @router.get("/api/v2/stickers/{label_id}/pdf")
    def pdf(
        request: Request,
        label_id: UUID,
        download: bool = False,
        generation: int | None = Query(default=None, ge=1),
    ):
        content, filename = request.app.state.sticker_archive.file(
            current(request).user, label_id, generation
        )
        return Response(
            content,
            media_type="application/pdf",
            headers={
                "Content-Disposition": f'{"attachment" if download else "inline"}; filename="{filename}"',
                "Cache-Control": "no-store",
            },
        )

    return router
