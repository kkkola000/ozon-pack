"""1C standard website exchange, catalog uploads only."""

import hashlib
import hmac
import re
import secrets
import time
from decimal import InvalidOperation
from xml.etree.ElementTree import ParseError

from argon2 import PasswordHasher
from argon2.exceptions import VerificationError
from fastapi import APIRouter, Form, Request
from fastapi.responses import PlainTextResponse, RedirectResponse
from fastapi.security import HTTPBasic
from sqlalchemy import delete, func, select
from starlette.concurrency import run_in_threadpool

from pack_v2.infrastructure.models import AuditEvent
from pack_v2.shared.errors import DomainError
from pack_v2.web.deps import manager

from .commerce import finish_catalog, import_xml
from .models import CommerceBlock, CommerceSettings

router = APIRouter()
COOKIE = "pack_cml"
ENDPOINT = "/exchange/1c"
hasher = PasswordHasher()
auth = HTTPBasic(auto_error=False)


def settings(db):
    with db.transaction() as tx:
        allowed = {"enabled", "login", "types", "price", "last", "filename", "count", "title", "total"}
        return {
            row.id: {k: v for k, v in row.config.items() if k in allowed}
            for row in tx.scalars(select(CommerceSettings).order_by(CommerceSettings.id))
        } or {1: {}}


@router.post("/api/v2/catalog/commerce")
def configure(
    request: Request,
    csrf: str = Form(""),
    login: str = Form(),
    source_id: int = Form(1, ge=0, le=2147483647),
    title: str = Form("", max_length=80),
    password: str = Form(""),
    enabled: bool = Form(False),
    price: str = Form(""),
):
    saved = manager(request, csrf)
    saved.user.require("integrations")
    if not re.fullmatch("[A-Za-z0-9_.-]{1,64}", login) or (
        password and (not password.isascii() or not 16 <= len(password) <= 128)
    ):
        raise DomainError("Проверьте логин и пароль обмена")
    with request.app.state.db.transaction() as tx:
        # Serialize creation and keep the original installation on id 1.
        tx.execute(select(func.pg_advisory_xact_lock(721047299)))
        if not source_id:
            source_id = (tx.scalar(select(func.max(CommerceSettings.id))) or 0) + 1
        elif source_id != 1 and not tx.get(CommerceSettings, source_id):
            raise DomainError("Обмен не найден")
        row = tx.get(CommerceSettings, source_id, with_for_update=True)
        if not row:
            row = CommerceSettings(id=source_id, config={})
            tx.add(row)
        cfg = row.config
        title = title.strip() or cfg.get("title") or ("1С" if source_id == 1 else f"1С №{source_id}")
        for other in tx.scalars(select(CommerceSettings).where(CommerceSettings.id != source_id)):
            if other.config.get("title", "1С").casefold() == title.casefold():
                raise DomainError("Укажите другое название базы 1С")
        if enabled and not password and not cfg.get("hash"):
            raise DomainError("Задайте пароль обмена длиной от 16 символов")
        if price and price not in cfg.get("types", {}):
            raise DomainError("Неизвестный вид цены")
        row.config = {
            **cfg,
            "enabled": enabled,
            "title": title,
            "login": login,
            "hash": hasher.hash(password) if password else cfg.get("hash"),
            "token": "",
            "pair_until": 0,
            "pending_catalog": None,
            "price": price,
        }
        tx.add(AuditEvent(actor_id=saved.user.id, kind="commerce_changed", details={"enabled": enabled}))
        tx.execute(delete(CommerceBlock).where(CommerceBlock.source_id == source_id))
    return RedirectResponse(f"/settings?tab=commerce&source={source_id}", 303)


def fail(reason):
    return PlainTextResponse("failure\n" + reason)


@router.get(ENDPOINT + "/{source_id:int}", name="exchange_source")
@router.post(ENDPOINT + "/{source_id:int}", include_in_schema=False, name="exchange_source_post")
@router.get(ENDPOINT)
@router.post(ENDPOINT, include_in_schema=False)
async def exchange(request: Request, mode: str = "", type: str = "", filename: str = ""):
    source_id = request.path_params.get("source_id", 1)
    if not 1 <= source_id <= 2147483647 or (source_id == 1 and request.path_params):
        return fail("Обмен не найден")
    if type != "catalog":
        return fail("Поддерживается только каталог")
    credentials = await auth(request) if mode == "checkauth" else None
    if mode == "file" and request.method != "POST":
        return fail("Для загрузки файла требуется POST")
    data = bytearray()
    if mode == "file":
        async for chunk in request.stream():
            if len(data) + len(chunk) > 512000:
                data.clear()
                break
            data.extend(chunk)
    return await run_in_threadpool(
        process,
        request.app.state.db,
        credentials,
        request.cookies.get(cookie_name(source_id), ""),
        mode,
        filename,
        bytes(data),
        source_id,
    )


def cookie_name(source_id):
    return COOKIE if source_id == 1 else f"{COOKIE}_{source_id}"


def process(db, credentials, cookie, mode, filename, data, source_id=1):
    scope = CommerceBlock.source_id == source_id
    endpoint = ENDPOINT if source_id == 1 else f"{ENDPOINT}/{source_id}"
    name = cookie_name(source_id)
    with db.transaction() as tx:
        row = tx.get(CommerceSettings, source_id, with_for_update=True)
        if not row or not row.config.get("enabled"):
            return fail("Обмен отключён")
        cfg = dict(row.config)
        if mode == "checkauth":
            try:
                if (
                    not credentials
                    or credentials.username != cfg["login"]
                    or not hasher.verify(cfg["hash"], credentials.password)
                ):
                    raise ValueError
            except (ValueError, VerificationError):
                return PlainTextResponse(
                    "failure", 401, headers={"WWW-Authenticate": 'Basic realm="CommerceML"'}
                )
            # UT 11 may authenticate separately for the catalogue and its offers.
            # Transfer only the snapshot marker, never credentials or unfinished file blocks.
            cfg.pop("pending_catalog", None)
            deadline = cfg.pop("pair_until", 0)
            if (
                deadline > time.time()
                and not cfg.get("catalog_failed")
                and tx.scalar(select(CommerceBlock.id).where(scope).limit(1)) is None
            ):
                cfg["pending_catalog"] = {key: cfg[key] for key in ("catalog_batch", "catalog_scopes")}
                cfg["pending_catalog"]["until"] = deadline
            for key in ("catalog_batch", "catalog_scopes", "catalog_failed"):
                cfg.pop(key, None)
            token = secrets.token_urlsafe(32)
            row.config = {
                **cfg,
                "token": hashlib.sha256(token.encode()).hexdigest(),
                "expires": time.time() + 3600,
            }
            tx.execute(delete(CommerceBlock).where(CommerceBlock.source_id == source_id))
            response = PlainTextResponse(f"success\n{name}\n{token}\n", headers={"Cache-Control": "no-store"})
            response.set_cookie(name, token, secure=True, httponly=True, path=endpoint, max_age=3600)
            return response
        if (
            not cookie
            or cfg.get("expires", 0) < time.time()
            or not hmac.compare_digest(cfg["token"], hashlib.sha256(cookie.encode()).hexdigest())
        ):
            return fail("Войдите заново")
        if mode == "init":
            return PlainTextResponse("zip=no\nfile_limit=512000\n")
        if mode in ("complete", "deactivate"):
            if tx.scalar(select(CommerceBlock.id).where(scope).limit(1)) is not None:
                return fail("Не все файлы импортированы")
            cfg.pop("pending_catalog", None)
            cfg.pop("pair_until", None)
            finish_catalog(tx, cfg, source_id=source_id)
            row.config = cfg
            return PlainTextResponse("success")
        if not re.fullmatch(r"[\w.-]{1,180}\.xml", filename, re.I):
            row.config = {**row.config, "catalog_failed": True}
            return fail("Принимаются только файлы XML")
        match = CommerceBlock.filename == filename
        if mode == "file":
            size = func.sum(func.octet_length(CommerceBlock.data))
            total, current, count = tx.execute(
                select(size, size.filter(match), func.count(CommerceBlock.id)).where(scope)
            ).one()
            if (
                not data
                or count >= 2048
                or (total or 0) + len(data) > 64 * 1024 * 1024
                or (current or 0) + len(data) > 32 * 1024 * 1024
            ):
                row.config = {**row.config, "catalog_failed": True}
                return fail("Проверьте размер файла или разделите выгрузку")
            tx.add(CommerceBlock(source_id=source_id, filename=filename, data=data))
        elif mode == "import":
            content = b"".join(
                tx.scalars(select(CommerceBlock.data).where(scope, match).order_by(CommerceBlock.id))
            )
            if not content:
                row.config = {**row.config, "catalog_failed": True}
                return fail("Файл не загружен")
            tx.execute(delete(CommerceBlock).where(scope, match))
            try:
                with tx.begin_nested():
                    exchange = {}
                    first = not cfg.get("catalog_batch")
                    import_xml(tx, content, cfg, exchange=exchange, source_id=source_id)
                    pending = cfg.pop("pending_catalog", None)
                    cfg.pop("pair_until", None)
                    if (
                        not cfg.get("catalog_failed")
                        and tx.scalar(select(CommerceBlock.id).where(scope).limit(1)) is None
                    ):
                        scopes = cfg.get("catalog_scopes", {})
                        if (
                            filename.lower() == "import0_1.xml"
                            and first
                            and exchange["has_products"]
                            and len(scopes) == 1
                            and all(scopes.values())
                        ):
                            cfg["pair_until"] = time.time() + 600
                        elif (
                            filename.lower() == "offers0_1.xml"
                            and pending
                            and pending["until"] > time.time()
                            and "offers_scope" in exchange
                            and (
                                not exchange["offers_scope"]
                                or exchange["offers_scope"] in pending["catalog_scopes"]
                            )
                        ):
                            finish_catalog(tx, dict(pending), source_id=source_id)
            except (ValueError, ParseError, InvalidOperation, LookupError):
                row.config = {**row.config, "catalog_failed": True}
                return fail("Проверьте формат CommerceML и значения полей")
            row.config = {**cfg, "filename": filename}
        else:
            return fail("Неизвестный режим")
        return PlainTextResponse("success")
