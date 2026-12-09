from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field

from pack_v2.web.deps import check_csrf, current


class UpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    command_id: UUID
    action: Literal["check", "update"]
    target: Annotated[str | None, Field(pattern=r"^[0-9a-f]{40}$")] = None


def build_router():
    router = APIRouter()

    @router.get("/api/v2/system-update")
    def status(request: Request):
        return request.app.state.updates.status(current(request).user)

    @router.post("/api/v2/system-update", status_code=202)
    def start(request: Request, payload: UpdateRequest):
        saved = current(request)
        check_csrf(saved, request.headers.get("x-csrf-token", ""))
        return request.app.state.updates.request(
            saved.user, payload.command_id, payload.action, payload.target
        )

    return router
