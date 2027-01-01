from uuid import UUID

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from pack_v2.web.deps import check_csrf, current

from . import control
from .public import SectionList


class EditUser(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    revision: int = Field(ge=0, strict=True)
    login: str = Field(min_length=1, max_length=64)
    role: str
    sections: SectionList
    warehouse_ids: list[str] | None = Field(default=None, max_length=3000)
    account_ids: list[UUID] | None = Field(default=None, max_length=300)
    active: bool = Field(strict=True)
    password: SecretStr | None = None


class TemplateInput(BaseModel, extra="forbid"):
    id: UUID | None = None
    revision: int | None = Field(default=None, ge=0, strict=True)
    title: str = Field("", max_length=80)
    sections: SectionList = Field(default_factory=list)
    remove: bool = Field(False, strict=True)


class RevokeInput(BaseModel, extra="forbid"):
    session_id: UUID | None = None
    user_id: UUID | None = None
    all_others: bool = Field(False, strict=True)


def build_router():
    router = APIRouter()

    @router.get("/api/v2/users")
    def users(request: Request):
        return request.app.state.identity.list_users(current(request).user)

    @router.patch("/api/v2/users/{user_id}")
    def edit(request: Request, user_id: UUID, payload: EditUser):
        saved = current(request)
        check_csrf(saved, request.headers.get("x-csrf-token", ""))
        return request.app.state.identity.update_user(
            saved.user,
            user_id,
            payload.revision,
            login=payload.login,
            role=payload.role,
            sections=frozenset(payload.sections),
            active=payload.active,
            warehouse_ids=payload.warehouse_ids if "warehouse_ids" in payload.model_fields_set else ...,
            account_ids=payload.account_ids if "account_ids" in payload.model_fields_set else ...,
            password=payload.password.get_secret_value() if payload.password else None,
        )

    @router.post("/api/v2/staff-templates")
    def templates(request: Request, payload: TemplateInput):
        saved = current(request)
        check_csrf(saved, request.headers.get("x-csrf-token", ""))
        return control.change_template(request.app.state.db, saved.user, payload)

    @router.post("/api/v2/security/revoke")
    def revoke(request: Request, payload: RevokeInput):
        saved = current(request)
        check_csrf(saved, request.headers.get("x-csrf-token", ""))
        return control.revoke(request.app.state.db, saved, payload)

    return router
