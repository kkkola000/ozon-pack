from datetime import date, datetime
from typing import Annotated, Literal
from urllib.parse import urlencode
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from pack_v2.web.deps import check_csrf, current
from pack_v2.web.query import AccountFilter, SyncRequest, msk
from pack_v2.web.views import render


class CreateAct(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    command_id: UUID
    account_id: UUID
    day: date
    return_ids: list[UUID] = Field(min_length=1, max_length=500)


class ActCommand(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    command_id: UUID
    revision: int = Field(ge=0, strict=True)
    action: Literal["scan", "mark", "confirm"]
    line_id: UUID | None = None
    decision: Literal["", "accepted", "rejected"] = ""
    note: str = Field(default="", max_length=2000)
    code: str = Field(default="", max_length=4096)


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
    ):
        saved = actor(request)
        service = request.app.state.returns
        return render(
            request,
            "returns.html",
            saved=saved,
            title="Возвраты",
            active_tab="returns",
            result=service.listing(saved.user, account_id=account_id, state=state, query=q, page=page),
            acts=service.acts(saved.user, account_id=account_id),
            accounts=list(service.accounts(saved.user).values()),
            selected_account=account_id,
            state=state,
            q=q,
            msk=msk,
            syncs=service.sync.sync_status(saved.user),
            page_url=lambda number: "/returns?" + urlencode(dict(request.query_params, page=number)),
            today=datetime.now(ZoneInfo("Europe/Moscow")).date().isoformat(),
        )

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

    @router.post("/api/v2/returns/sync", status_code=202)
    def sync(request: Request, payload: SyncRequest):
        return request.app.state.returns.request_sync(actor(request, True).user, payload.account_id)

    @router.get("/api/v2/returns/sync")
    def status(request: Request):
        from dataclasses import asdict

        return [asdict(row) for row in request.app.state.returns.sync.sync_status(actor(request).user)]

    @router.get("/api/v2/returns/commands/{command_id}")
    def receipt(request: Request, command_id: UUID):
        return request.app.state.returns.command_result(actor(request).user, command_id)

    @router.post("/api/v2/returns/acts", status_code=201)
    def create(request: Request, payload: CreateAct):
        return request.app.state.returns.create_act(
            actor(request, True).user, payload.command_id, payload.account_id, payload.day, payload.return_ids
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

    @router.post("/api/v2/returns/acts/{act_id}")
    def command(request: Request, act_id: UUID, payload: ActCommand):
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
        )

    @router.post("/api/v2/returns/acts/{act_id}/retry-release")
    def retry(request: Request, act_id: UUID):
        return request.app.state.returns.retry_release(actor(request, True).user, act_id)

    @router.get("/api/v2/returns/acts/{act_id}")
    def detail(request: Request, act_id: UUID):
        return request.app.state.returns.detail(actor(request).user, act_id)

    return router
