"""Native Android adapter: existing sessions and public assembly/returns contracts."""

from datetime import datetime
from typing import Annotated
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from pack_v2 import __version__
from pack_v2.shared.errors import DomainError, Forbidden
from pack_v2.web.deps import COOKIE, check_csrf, current
from pack_v2.web.query import AccountFilter, DayFilter


class Login(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    login: str = Field(min_length=1, max_length=64)
    password: SecretStr = Field(min_length=1, max_length=128)


def user_view(user):
    return {
        "id": str(user.id),
        "login": user.login,
        "sections": [key for key in ("pack", "returns") if user.can(key)],
    }


def build_router():
    router = APIRouter()

    @router.post("/api/v2/mobile/login")
    def login(request: Request, payload: Login):
        # No Set-Cookie: cross-site requests cannot replace a browser's ambient login.
        identity = request.app.state.identity
        token = identity.authenticate(
            payload.login,
            payload.password.get_secret_value(),
            request.client.host if request.client else "unknown",
            None,
            mobile=True,
        )
        if token is None:
            from fastapi import HTTPException

            raise HTTPException(401, "Неверный логин или пароль")
        saved = identity.current(token)
        if not user_view(saved.user)["sections"]:
            identity.logout(token, saved)
            raise Forbidden("Нет доступа к сборке или возвратам")
        return {
            "session_token": token,
            "csrf": saved.csrf_token,
            "user": user_view(saved.user),
            "protocol": 1,
        }

    @router.post("/api/v2/mobile/logout")
    def logout(request: Request):
        saved = current(request)
        check_csrf(saved, request.headers.get("x-csrf-token", ""))
        request.app.state.identity.logout(request.cookies.get(COOKIE), saved)
        return {"ok": True}

    @router.get("/api/v2/mobile/bootstrap")
    def bootstrap(request: Request):
        saved = current(request)
        user = user_view(saved.user)
        if not user["sections"]:
            raise Forbidden("Нет доступа к мобильным разделам")
        connections = request.app.state.connections
        return {
            "protocol": 1,
            "version": __version__,
            "csrf": saved.csrf_token,
            "user": user,
            "day": datetime.now(ZoneInfo("Europe/Moscow")).date().isoformat(),
            "accounts": {
                section: [
                    {"id": str(a.id), "title": a.title, "marketplace": a.marketplace}
                    for a in connections.account_labels(saved.user, section=section)
                ]
                for section in user["sections"]
            },
        }

    @router.get("/api/v2/mobile/returns")
    def returns(
        request: Request,
        account_id: AccountFilter = None,
        day: DayFilter = None,
        page: Annotated[int, Query(ge=1, le=10000)] = 1,
        q: Annotated[str, Query(max_length=256)] = "",
    ):
        saved = current(request)
        saved.user.require("returns")
        service = request.app.state.returns
        selected = day or datetime.now(ZoneInfo("Europe/Moscow")).date()
        if selected > datetime.now(ZoneInfo("Europe/Moscow")).date():
            raise DomainError("Дата получения не может быть в будущем")
        return {
            "day": selected.isoformat(),
            "pickup": service.listing(saved.user, account_id=account_id, state="pickup", query=q, page=page),
            "preview": service.daily_preview(saved.user, selected, account_id),
            "acts": service.acts(saved.user, account_id=account_id),
            "review": service.listing(saved.user, account_id=account_id, state="unknown"),
        }

    return router
