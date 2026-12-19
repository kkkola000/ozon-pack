from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Request
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from pack_v2.web.deps import check_csrf, current


class Batch(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    command_id: UUID
    action: Literal["ready", "dispatch", "labels", "reset", "receive", "reject"]
    shipment_ids: list[UUID] = Field(min_length=1, max_length=100)
    confirmation_code: SecretStr | None = Field(default=None, max_length=16)


class Selected(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ids: list[UUID] = Field(min_length=1, max_length=100)


def build_router():
    router = APIRouter()

    def actor(request):
        saved = current(request)
        check_csrf(saved, request.headers.get("x-csrf-token", ""))
        saved.user.require("orders")
        return saved.user

    @router.post("/api/v2/order-operations", status_code=202)
    def batch(request: Request, payload: Batch):
        return request.app.state.operations.request(
            actor(request),
            payload.command_id,
            payload.action,
            payload.shipment_ids,
            confirmation_code=payload.confirmation_code.get_secret_value()
            if payload.confirmation_code
            else None,
        )

    @router.post("/api/v2/order-operations/status")
    def status(request: Request, payload: Selected):
        return request.app.state.operations.status(actor(request), payload.ids)

    @router.post("/api/v2/order-operations/recheck")
    def recheck(request: Request, payload: Selected):
        return request.app.state.operations.recheck(actor(request), payload.ids)

    @router.post("/api/v2/order-operations/labels/prepare")
    def prepare_labels(request: Request, payload: Selected):
        return request.app.state.operations.label_progress(actor(request), payload.ids, prepare=True)

    @router.post("/api/v2/order-operations/labels/status")
    def label_status(request: Request, payload: Selected):
        return request.app.state.operations.label_progress(actor(request), payload.ids)

    @router.post("/api/v2/order-operations/labels.pdf")
    def labels(request: Request, payload: Selected):
        data = request.app.state.documents.order_pdf(actor(request), payload.ids)
        return Response(
            data,
            media_type="application/pdf",
            headers={
                "Content-Disposition": 'attachment; filename="order-labels.pdf"',
                "Cache-Control": "no-store",
            },
        )

    return router
