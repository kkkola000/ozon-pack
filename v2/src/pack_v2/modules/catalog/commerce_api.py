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
        row = tx.get(CommerceSettings, 1)
        return (
            {
                k: v
                for k, v in row.config.items()
                if k in ("enabled", "login", "types", "price", "last", "filename", "count")
            }
            if row
            else {}
        )


@router.post("/api/v2/catalog/commerce")
def configure(
    request: Request,
    csrf: str = Form(""),
    login: str = Form(),
    password: str = Form(""),
    enabled: bool = Form(False),
    price: str = Form(""),
):
    manager(request, csrf)
    if not re.fullmatch("[A-Za-z0-9_.-]{1,64}", login) or (
        password and (not password.isascii() or not 16 <= len(password) <= 128)
    ):
        raise DomainError("Проверьте логин и пароль обмена")
    with request.app.state.db.transaction() as tx:
        row = tx.get(CommerceSettings, 1, with_for_update=True)
        if not row:
            row = CommerceSettings(id=1, config={})
            tx.add(row)
        cfg = row.config
        if enabled and not password and not cfg.get("hash"):
            raise DomainError("Задайте пароль обмена длиной от 16 символов")
        if price and price not in cfg.get("types", {}):
            raise DomainError("Неизвестный вид цены")
        row.config = {
            **cfg,
            "enabled": enabled,
            "login": login,
            "hash": hasher.hash(password) if password else cfg.get("hash"),
            "token": "",
            "pair_until": 0,
            "pending_catalog": None,
            "price": price,
        }
        tx.execute(delete(CommerceBlock))
    return RedirectResponse("/settings?tab=commerce", 303)


def fail(reason):
    return PlainTextResponse("failure\n" + reason)


@router.get(ENDPOINT)
@router.post(ENDPOINT, include_in_schema=False)
async def exchange(request: Request, mode: str = "", type: str = "", filename: str = ""):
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
        request.cookies.get(COOKIE, ""),
        mode,
        filename,
        bytes(data),
    )


def process(db, credentials, cookie, mode, filename, data):
    with db.transaction() as tx:
        row = tx.get(CommerceSettings, 1, with_for_update=True)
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
                and tx.scalar(select(CommerceBlock.id).limit(1)) is None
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
            tx.execute(delete(CommerceBlock))
            response = PlainTextResponse(
                f"success\n{COOKIE}\n{token}\n", headers={"Cache-Control": "no-store"}
            )
            response.set_cookie(COOKIE, token, secure=True, httponly=True, path=ENDPOINT, max_age=3600)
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
            if tx.scalar(select(CommerceBlock.id).limit(1)) is not None:
                return fail("Не все файлы импортированы")
            cfg.pop("pending_catalog", None)
            cfg.pop("pair_until", None)
            finish_catalog(tx, cfg)
            row.config = cfg
            return PlainTextResponse("success")
        if not re.fullmatch(r"[\w.-]{1,180}\.xml", filename, re.I):
            row.config = {**row.config, "catalog_failed": True}
            return fail("Принимаются только файлы XML")
        match = CommerceBlock.filename == filename
        if mode == "file":
            size = func.sum(func.octet_length(CommerceBlock.data))
            total, current, count = tx.execute(
                select(size, size.filter(match), func.count(CommerceBlock.id))
            ).one()
            if (
                not data
                or count >= 2048
                or (total or 0) + len(data) > 64 * 1024 * 1024
                or (current or 0) + len(data) > 32 * 1024 * 1024
            ):
                row.config = {**row.config, "catalog_failed": True}
                return fail("Проверьте размер файла или разделите выгрузку")
            tx.add(CommerceBlock(filename=filename, data=data))
        elif mode == "import":
            content = b"".join(tx.scalars(select(CommerceBlock.data).where(match).order_by(CommerceBlock.id)))
            if not content:
                row.config = {**row.config, "catalog_failed": True}
                return fail("Файл не загружен")
            tx.execute(delete(CommerceBlock).where(match))
            try:
                with tx.begin_nested():
                    exchange = {}
                    first = not cfg.get("catalog_batch")
                    import_xml(tx, content, cfg, exchange=exchange)
                    pending = cfg.pop("pending_catalog", None)
                    cfg.pop("pair_until", None)
                    if not cfg.get("catalog_failed") and tx.scalar(select(CommerceBlock.id).limit(1)) is None:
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
                            finish_catalog(tx, dict(pending))
            except (ValueError, ParseError, InvalidOperation, LookupError):
                row.config = {**row.config, "catalog_failed": True}
                return fail("Проверьте формат CommerceML и значения полей")
            row.config = {**cfg, "filename": filename}
        else:
            return fail("Неизвестный режим")
        return PlainTextResponse("success")
