import hmac
from urllib.parse import quote

from fastapi import HTTPException, Request
from starlette.concurrency import run_in_threadpool

from pack_v2.infrastructure.database import employee_scope, warehouse_scope
from pack_v2.modules.identity.public import Authenticated

COOKIE = "pack_v2_session"
LOGIN_CSRF = "pack_v2_login_csrf"


async def account_scope(request: Request):
    cookie = request.cookies.get(COOKIE)
    saved = None
    if cookie and request.url.path not in ("/healthz", "/readyz", "/login", "/api/v2/mobile/login"):
        saved = await run_in_threadpool(request.app.state.identity.current, cookie)
        request.state.authenticated = saved
    warehouses = warehouse_scope.set(
        saved.user.id if saved and saved.user.warehouse_ids is not None else None
    )
    token = employee_scope.set(saved.user.id if saved and saved.user.account_ids is not None else None)
    try:
        yield
    finally:
        employee_scope.reset(token)
        warehouse_scope.reset(warehouses)


def current(request: Request) -> Authenticated:
    if hasattr(request.state, "authenticated"):
        saved = request.state.authenticated
    else:
        saved = request.app.state.identity.current(request.cookies.get(COOKIE))
    if not saved:
        if request.url.path.startswith("/api/"):
            raise HTTPException(401, "Войдите в панель")
        raise HTTPException(303, headers={"Location": "/login?next=" + quote(request.url.path, safe="/")})
    request.state.current = saved
    return saved


def check_csrf(saved: Authenticated, token: str) -> None:
    if (
        not token
        or len(token) > 128
        or not token.isascii()
        or not hmac.compare_digest(saved.csrf_token, token)
    ):
        raise HTTPException(403, "Обновите страницу и повторите действие")


def manager(request: Request, token: str | None = None) -> Authenticated:
    saved = current(request)
    saved.user.require("settings")
    if token is not None:
        check_csrf(saved, token)
    return saved
