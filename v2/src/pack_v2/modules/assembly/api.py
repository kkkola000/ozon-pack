from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Query, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field, model_validator

from pack_v2.web.deps import check_csrf, current
from pack_v2.web.pagination import SIZES, links, page_size
from pack_v2.web.query import AccountFilter, SyncRequest, msk
from pack_v2.web.views import render


class Command(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    command_id: UUID


class Open(Command):
    account_id: UUID | None = None
    shipment_id: UUID | None = None
    code: str | None = Field(default=None, max_length=4096)


class SessionCommand(Command):
    lease_token: UUID
    revision: int = Field(ge=0, strict=True)


class Scan(SessionCommand):
    code: str = Field(min_length=1, max_length=4096)


class Heartbeat(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    lease_token: UUID


class Gtd(SessionCommand):
    unit_id: UUID
    value: str = Field(default="", max_length=100)
    absent: bool = Field(default=False, strict=True)

    @model_validator(mode="after")
    def gtd_choice(self):
        if bool(self.value.strip()) == self.absent:
            raise ValueError("Выберите «Не указывать» либо укажите номер ГТД")
        return self


class Extra(SessionCommand):
    unit_id: UUID
    field: Literal["rnpt", "weight", "imei", "origin_country"]
    value: str = Field(max_length=100)


class Layout(SessionCommand):
    groups: list[list[UUID]] = Field(min_length=1, max_length=100)


def _actor(request, *, write=False):
    saved = current(request)
    saved.user.require("pack")
    if write:
        check_csrf(saved, request.headers.get("x-csrf-token", ""))
    return saved


def _response(result):
    return JSONResponse(
        jsonable_encoder(result),
        status_code=202 if result.get("pending") else 200 if result.get("ok") else 409,
    )


def build_router():
    router = APIRouter()

    @router.post("/api/v2/assembly/{session_id}/layout")
    def layout(request: Request, session_id: UUID, payload: Layout):
        saved = _actor(request, write=True)
        return _response(
            request.app.state.assembly.layout(
                saved.user,
                payload.command_id,
                session_id,
                payload.lease_token,
                payload.revision,
                [[str(uid) for uid in group] for group in payload.groups],
            )
        )

    def paged_board(request, actor, account_id, page, run_ids=None):
        data = request.app.state.assembly.board(actor, account_id, run_ids=run_ids)
        size = page_size(request)
        pages = max(1, (len(data["queue"]) + size - 1) // size)
        page = min(page, pages)
        return dict(data, queue=data["queue"][(page - 1) * size : page * size], page=page, pages=pages)

    @router.get("/pack")
    def page(
        request: Request,
        account_id: AccountFilter = None,
        shipment_id: UUID | None = None,
        page: int = Query(1, ge=1, le=10000),
    ):
        saved = _actor(request)
        service = request.app.state.assembly
        return render(
            request,
            "assembly.html",
            saved=saved,
            title="Сборка",
            active_tab="pack",
            board=paged_board(request, saved.user, account_id, page),
            session=service.current(saved.user),
            accounts=request.app.state.connections.account_labels(saved.user, section="pack"),
            selected_account=account_id,
            open_shipment=str(shipment_id) if shipment_id else None,
            msk=msk,
        )

    @router.get("/api/v2/assembly/board")
    def board(
        request: Request,
        account_id: AccountFilter = None,
        page: int | None = Query(None, ge=1, le=10000),
        run_id: Annotated[list[UUID] | None, Query(max_length=100)] = None,
    ):
        actor = _actor(request).user
        if page is None:
            return request.app.state.assembly.board(actor, account_id, run_ids=run_id)
        data = paged_board(request, actor, account_id, page, run_id)
        template = request.app.state.templates.env.get_template("_pagination.html")
        module = template.make_module(
            dict(
                request=request,
                page_sizes=SIZES,
                current_size=page_size(request),
                page_links=lambda *args: links(*args, path="/pack"),
            )
        )
        data["pager"] = module.pager(data["page"], data["pages"])
        return data

    @router.post("/api/v2/assembly/refresh", status_code=202)
    def refresh(request: Request, payload: SyncRequest):
        return request.app.state.assembly.refresh(_actor(request, write=True).user, payload.account_id)

    @router.get("/pack/completed-today")
    def completed_today(request: Request, account_id: AccountFilter = None):
        saved = _actor(request)
        snapshot = request.app.state.assembly.completed_today(saved.user, account_id)
        response = render(request, "_assembly_completed.html", saved=saved, msk=msk, **snapshot)
        response.headers["Cache-Control"] = "no-store"
        return response

    @router.post("/api/v2/assembly/completed/{session_id}/reset", status_code=204)
    def reset_completed(request: Request, session_id: UUID, payload: SyncRequest):
        saved = _actor(request, write=True)
        request.app.state.assembly.remove_today_completion(saved.user, session_id, payload.account_id)
        return Response(status_code=204)

    @router.get("/pack/orders-sheet")
    def sheet(request: Request, account_id: AccountFilter = None, preview: bool = False):
        from datetime import UTC, datetime

        saved = _actor(request)
        snapshot = request.app.state.assembly.sheet(saved.user, account_id)
        response = render(
            request,
            "_assembly_sheet_preview.html" if preview else "assembly_sheet.html",
            saved=saved,
            **snapshot,
            print_spec={
                "kind": "pack:sheet",
                "basis": snapshot["basis"],
                "account_id": str(account_id) if account_id else None,
            },
            generated_at=msk(datetime.now(UTC)),
        )
        response.headers["Cache-Control"] = "no-store"
        return response

    @router.get("/pack/orders-sheet.pdf")
    def sheet_pdf(
        request: Request,
        basis: Annotated[str, Query(pattern=r"^[a-f0-9]{64}$")],
        account_id: AccountFilter = None,
    ):
        from datetime import UTC, datetime

        from pack_v2.shared.errors import Conflict

        saved = _actor(request)
        snapshot = request.app.state.assembly.sheet(saved.user, account_id)
        if snapshot["basis"] != basis:
            raise Conflict("Лист заказов изменился. Обновите страницу перед сохранением")
        return Response(
            request.app.state.assembly.sheet_pdf(saved.user, snapshot, msk(datetime.now(UTC))),
            media_type="application/pdf",
            headers={
                "Content-Disposition": 'attachment; filename="orders-sheet.pdf"',
                "Cache-Control": "no-store",
            },
        )

    @router.get("/api/v2/assembly/current")
    def active(request: Request):
        return {"session": request.app.state.assembly.current(_actor(request).user)}

    @router.get("/api/v2/assembly/commands/{command_id}")
    def result(request: Request, command_id: UUID):
        return request.app.state.assembly.command(_actor(request).user, command_id)

    @router.post("/api/v2/assembly/open")
    def open_session(request: Request, payload: Open):
        saved = _actor(request, write=True)
        return _response(
            request.app.state.assembly.open(
                saved.user,
                payload.command_id,
                shipment_id=payload.shipment_id,
                code=payload.code,
                account_id=payload.account_id,
            )
        )

    @router.get("/api/v2/assembly/{session_id}")
    def session(request: Request, session_id: UUID):
        return {"session": request.app.state.assembly.session(_actor(request).user, session_id)}

    @router.get("/api/v2/assembly/{session_id}/labels.zip")
    def labels_zip(request: Request, session_id: UUID):
        content = request.app.state.assembly.labels_zip(_actor(request).user, session_id)
        return Response(
            content,
            media_type="application/zip",
            headers={
                "Content-Disposition": 'attachment; filename="assembly-labels.zip"',
                "Cache-Control": "no-store",
            },
        )

    @router.post("/api/v2/assembly/{session_id}/scan")
    def scan(request: Request, session_id: UUID, payload: Scan):
        saved = _actor(request, write=True)
        return _response(
            request.app.state.assembly.scan(
                saved.user,
                payload.command_id,
                session_id,
                payload.lease_token,
                payload.revision,
                payload.code,
            )
        )

    @router.post("/api/v2/assembly/{session_id}/activate")
    def activate(request: Request, session_id: UUID, payload: SessionCommand):
        saved = _actor(request, write=True)
        return _response(
            request.app.state.assembly.activate(
                saved.user, payload.command_id, session_id, payload.lease_token, payload.revision
            )
        )

    @router.post("/api/v2/assembly/{session_id}/verify")
    def verify(request: Request, session_id: UUID, payload: SessionCommand):
        saved = _actor(request, write=True)
        return _response(
            request.app.state.assembly.verify(
                saved.user, payload.command_id, session_id, payload.lease_token, payload.revision
            )
        )

    @router.post("/api/v2/assembly/{session_id}/complete")
    def complete(request: Request, session_id: UUID, payload: SessionCommand):
        saved = _actor(request, write=True)
        return _response(
            request.app.state.assembly.complete(
                saved.user,
                payload.command_id,
                session_id,
                payload.lease_token,
                payload.revision,
                require_sticker=True,
            )
        )

    @router.post("/api/v2/assembly/{session_id}/prepare")
    def prepare(request: Request, session_id: UUID, payload: SessionCommand):
        saved = _actor(request, write=True)
        return _response(
            request.app.state.assembly.prepare(
                saved.user, payload.command_id, session_id, payload.lease_token, payload.revision
            )
        )

    @router.post("/api/v2/assembly/{session_id}/check_ready")
    def check_ready(request: Request, session_id: UUID, payload: SessionCommand):
        saved = _actor(request, write=True)
        return _response(
            request.app.state.assembly.check_ready(
                saved.user, payload.command_id, session_id, payload.lease_token, payload.revision
            )
        )

    @router.post("/api/v2/assembly/{session_id}/cancel")
    def cancel(request: Request, session_id: UUID, payload: SessionCommand):
        saved = _actor(request, write=True)
        return _response(
            request.app.state.assembly.cancel(
                saved.user, payload.command_id, session_id, payload.lease_token, payload.revision
            )
        )

    @router.post("/api/v2/assembly/{session_id}/retry")
    def retry(request: Request, session_id: UUID, payload: SessionCommand):
        saved = _actor(request, write=True)
        return _response(
            request.app.state.assembly.retry(
                saved.user, payload.command_id, session_id, payload.lease_token, payload.revision
            )
        )

    @router.post("/api/v2/assembly/{session_id}/heartbeat")
    def heartbeat(request: Request, session_id: UUID, payload: Heartbeat):
        saved = _actor(request, write=True)
        return _response(request.app.state.assembly.heartbeat(saved.user, session_id, payload.lease_token))

    @router.post("/api/v2/assembly/{session_id}/gtd")
    def gtd(request: Request, session_id: UUID, payload: Gtd):
        saved = _actor(request, write=True)
        return _response(
            request.app.state.assembly.gtd(
                saved.user,
                payload.command_id,
                session_id,
                payload.lease_token,
                payload.revision,
                payload.unit_id,
                payload.value,
                absent=payload.absent,
            )
        )

    @router.post("/api/v2/assembly/{session_id}/extra")
    def extra(request: Request, session_id: UUID, payload: Extra):
        saved = _actor(request, write=True)
        return _response(
            request.app.state.assembly.extra(
                saved.user,
                payload.command_id,
                session_id,
                payload.lease_token,
                payload.revision,
                payload.unit_id,
                payload.field,
                payload.value,
            )
        )

    @router.post("/api/v2/assembly/{session_id}/retry_label")
    def retry_label(request: Request, session_id: UUID, payload: SessionCommand):
        saved = _actor(request, write=True)
        return _response(
            request.app.state.assembly.retry_label(
                saved.user, payload.command_id, session_id, payload.lease_token, payload.revision
            )
        )

    @router.post("/api/v2/assembly/{session_id}/check_data")
    def check_data(request: Request, session_id: UUID, payload: SessionCommand):
        saved = _actor(request, write=True)
        return _response(
            request.app.state.assembly.check_data(
                saved.user, payload.command_id, session_id, payload.lease_token, payload.revision
            )
        )

    return router
