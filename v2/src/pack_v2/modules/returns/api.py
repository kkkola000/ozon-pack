from datetime import date, datetime
from typing import Annotated, Literal
from urllib.parse import urlencode
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field

from pack_v2.integrations.contracts import MARKET_TITLES
from pack_v2.shared.errors import DomainError
from pack_v2.web.deps import check_csrf, current
from pack_v2.web.pagination import page_size
from pack_v2.web.query import AccountFilter, DayFilter, SyncRequest, msk
from pack_v2.web.views import render

from .public import ReturnBarcodeMismatch


class CreateAct(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    command_id: UUID
    account_id: UUID
    day: date
    return_ids: list[UUID] = Field(min_length=1, max_length=500)


class CreateDaily(BaseModel):
    model_config = ConfigDict(extra="forbid")
    command_id: UUID
    day: date
    account_id: UUID | None = None


class ActCommand(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    command_id: UUID
    revision: int = Field(ge=0, strict=True)
    action: Literal["scan", "mark", "confirm", "reopen", "void"]
    line_id: UUID | None = None
    return_id: UUID | None = None
    decision: Literal["", "accepted", "rejected"] = ""
    note: str = Field(default="", max_length=2000)
    code: str = Field(default="", max_length=4096)


class Receive(BaseModel):
    model_config = ConfigDict(extra="forbid")
    observed_at: datetime


class ReturnPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=0, strict=True)
    received_days: int = Field(ge=1, le=365, strict=True)
    pickup_statuses: list[str] = Field(min_length=1, max_length=10)
    received_statuses: list[str] = Field(min_length=1, max_length=10)


class ScanReturn(BaseModel):
    act_id: UUID | None = None
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    code: str = Field(min_length=1, max_length=4096)
    account_id: UUID | None = None


class ReturnSyncRequest(SyncRequest):
    stream: Literal["pickup", "received", "all"] = "all"
    day: date | None = None


def actor(request, write=False):
    saved = current(request)
    saved.user.require("returns")
    if write:
        check_csrf(saved, request.headers.get("x-csrf-token", ""))
    return saved


def build_router():
    router = APIRouter()

    @router.get("/returns")
    def page(
        request: Request,
        account_id: AccountFilter = None,
        state: str = "pickup",
        q: Annotated[str, Query(max_length=256)] = "",
        page: Annotated[int, Query(ge=1, le=10000)] = 1,
        review_page: Annotated[int, Query(ge=1, le=10000)] = 1,
        tab: str | None = None,
        day: DayFilter = None,
    ):
        saved = actor(request)
        service = request.app.state.returns
        selected_day = day or datetime.now(ZoneInfo("Europe/Moscow")).date()
        selected_tab = tab or ("acceptance" if state in ("received", "all") else "pickup")
        if selected_tab not in ("pickup", "acceptance") or state not in (
            "pickup",
            "received",
            "all",
            "transit",
            "unknown",
            "closed",
        ):
            raise DomainError("Проверьте вкладку возвратов")
        accounts = list(service.accounts(saved.user).values())
        counts = service.workspace_counts(saved.user, selected_day)
        result = service.listing(
            saved.user, account_id=account_id, state="pickup", query=q, page=page, size=page_size(request)
        )
        groups = [
            {
                "account": account,
                "rows": [row for row in result["items"] if row["account_id"] == str(account.id)],
            }
            for account in accounts
            if any(row["account_id"] == str(account.id) for row in result["items"])
        ]
        return render(
            request,
            "returns.html",
            saved=saved,
            title="Возвраты",
            active_tab="returns",
            result=result,
            groups=groups,
            counts=counts,
            selected_day=selected_day.isoformat(),
            selected_tab=selected_tab,
            acts=service.acts(saved.user, account_id=account_id, page=page, size=page_size(request))
            if selected_tab == "acceptance"
            else None,
            review=service.listing(
                saved.user, account_id=account_id, state="unknown", page=review_page, size=page_size(request)
            )
            if selected_tab == "acceptance"
            else None,
            accounts=accounts,
            selected_account=account_id,
            state=state,
            q=q,
            msk=msk,
            syncs=service.sync.sync_status(saved.user),
            page_url=lambda number: "/returns?" + urlencode(dict(request.query_params, page=number)),
            today=datetime.now(ZoneInfo("Europe/Moscow")).date().isoformat(),
            markets=MARKET_TITLES,
        )

    @router.get("/api/v2/returns/daily-preview")
    def daily_preview(request: Request, day: date, account_id: AccountFilter = None):
        return request.app.state.returns.daily_preview(actor(request).user, day, account_id)

    @router.get("/returns/acts/{act_id}/receive/{return_id}")
    def receipt_page(request: Request, act_id: UUID, return_id: UUID):
        saved = actor(request)
        data = request.app.state.returns.receipt(saved.user, act_id, return_id)
        return render(request, "return_receipt.html", saved=saved, msk=msk, **data)

    @router.get("/api/v2/returns")
    def records(
        request: Request,
        account_id: AccountFilter = None,
        state: str = "pickup",
        q: Annotated[str, Query(max_length=256)] = "",
        page: Annotated[int, Query(ge=1, le=10000)] = 1,
    ):
        return request.app.state.returns.listing(
            actor(request).user, account_id=account_id, state=state, query=q, page=page
        )

    @router.get("/returns/ozon/{account_id}/giveout.pdf")
    def giveout(request: Request, account_id: UUID):
        data = request.app.state.documents.giveout_pdf(actor(request).user, account_id)
        return Response(
            data,
            media_type="application/pdf",
            headers={
                "Content-Disposition": 'inline; filename="ozon-return-giveout.pdf"',
                "Cache-Control": "no-store",
            },
        )

    @router.post("/api/v2/returns/sync", status_code=202)
    def sync(request: Request, payload: ReturnSyncRequest):
        day = payload.day or datetime.now(ZoneInfo("Europe/Moscow")).date()
        return request.app.state.returns.request_sync(
            actor(request, True).user, payload.account_id, day=day, stream=payload.stream
        )

    @router.post("/api/v2/returns/settings")
    def settings(request: Request, payload: ReturnPolicy):
        saved = current(request)
        saved.user.require("settings")
        check_csrf(saved, request.headers.get("x-csrf-token", ""))
        return request.app.state.returns.save_settings(
            saved.user,
            payload.revision,
            payload.received_days,
            payload.pickup_statuses,
            payload.received_statuses,
        )

    @router.post("/api/v2/returns/scan")
    def scan_return(request: Request, payload: ScanReturn):
        return request.app.state.returns.scan_return(
            actor(request, True).user, payload.code, payload.account_id, act_id=payload.act_id
        )

    @router.post("/api/v2/returns/{record_id}/receive")
    def receive(request: Request, record_id: UUID, payload: Receive):
        return request.app.state.returns.receive(actor(request, True).user, record_id, payload.observed_at)

    @router.get("/api/v2/returns/sync")
    def status(request: Request, ids: Annotated[list[UUID] | None, Query(max_length=100)] = None):
        from dataclasses import asdict

        return [
            asdict(row)
            for row in request.app.state.returns.sync.sync_status(actor(request).user, run_ids=ids)
        ]

    @router.get("/api/v2/returns/commands/{command_id}")
    def receipt(request: Request, command_id: UUID):
        return request.app.state.returns.command_result(actor(request).user, command_id)

    @router.post("/api/v2/returns/acts", status_code=201)
    def create(request: Request, payload: CreateAct):
        return request.app.state.returns.create_act(
            actor(request, True).user, payload.command_id, payload.account_id, payload.day, payload.return_ids
        )

    @router.post("/api/v2/returns/daily-acts", status_code=201)
    def daily(request: Request, payload: CreateDaily):
        return request.app.state.returns.create_daily(
            actor(request, True).user, payload.command_id, payload.day, payload.account_id
        )

    @router.get("/returns/acts/{act_id}")
    def act_page(request: Request, act_id: UUID):
        saved = actor(request)
        return render(
            request,
            "return_act.html",
            saved=saved,
            title="Акт возврата",
            active_tab="returns",
            act=request.app.state.returns.detail(saved.user, act_id),
            msk=msk,
            readonly=False,
            printing=False,
        )

    @router.get("/returns/acts/{act_id}/print")
    def print_act(request: Request, act_id: UUID):
        saved = actor(request)
        return render(
            request,
            "return_act.html",
            saved=saved,
            title="Акт возврата",
            active_tab="returns",
            act=request.app.state.returns.detail(saved.user, act_id),
            msk=msk,
            readonly=True,
            printing=True,
        )

    @router.get("/returns/acts/{act_id}/document.pdf")
    def act_pdf(request: Request, act_id: UUID):
        content = request.app.state.returns.act_pdf(actor(request).user, act_id)
        return Response(
            content,
            media_type="application/pdf",
            headers={
                "Content-Disposition": 'attachment; filename="return-act.pdf"',
                "Cache-Control": "no-store",
            },
        )

    @router.get("/returns/trip.pdf")
    def trip_pdf(request: Request, account_id: AccountFilter = None):
        content = request.app.state.returns.trip_pdf(actor(request).user, account_id)
        return Response(
            content,
            media_type="application/pdf",
            headers={
                "Content-Disposition": 'attachment; filename="return-pickup.pdf"',
                "Cache-Control": "no-store",
            },
        )

    @router.get("/returns/trip/print")
    def trip_print(request: Request, account_id: AccountFilter = None, preview: bool = False):
        saved = actor(request)
        snapshot = request.app.state.returns.trip_snapshot(saved.user, account_id)
        return render(
            request,
            "_return_trip_preview.html" if preview else "return_trip.html",
            preview=preview,
            saved=saved,
            title="Лист получения возвратов",
            active_tab="returns",
            rows=snapshot["rows"],
            markets=MARKET_TITLES,
            print_spec={
                "kind": "returns:sheet",
                "basis": snapshot["basis"],
                "account_id": str(account_id) if account_id else None,
            },
            msk=msk,
        )

    @router.post("/api/v2/returns/acts/{act_id}")
    def command(request: Request, act_id: UUID, payload: ActCommand):
        try:
            return request.app.state.returns.change(
                actor(request, True).user,
                payload.command_id,
                act_id,
                payload.revision,
                action=payload.action,
                line_id=payload.line_id,
                decision=payload.decision,
                note=payload.note,
                code=payload.code,
                return_id=payload.return_id,
            )
        except ReturnBarcodeMismatch as error:
            return JSONResponse({"detail": str(error), "code": "return_barcode_mismatch"}, status_code=409)

    @router.post("/api/v2/returns/acts/{act_id}/retry-release")
    def retry(request: Request, act_id: UUID):
        return request.app.state.returns.retry_release(actor(request, True).user, act_id)

    @router.get("/api/v2/returns/acts/{act_id}")
    def detail(request: Request, act_id: UUID):
        return request.app.state.returns.detail(actor(request).user, act_id)

    return router
