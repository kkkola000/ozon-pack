import logging
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import uuid4

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from itsdangerous import URLSafeTimedSerializer
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from starlette.concurrency import run_in_threadpool
from starlette.middleware.trustedhost import TrustedHostMiddleware

from pack_v2 import __version__
from pack_v2.infrastructure.config import Settings, load_settings
from pack_v2.infrastructure.crypto import SecretBox
from pack_v2.infrastructure.database import Base, Database
from pack_v2.infrastructure.error_events import database_fields, record_error
from pack_v2.integrations.api import build_router as connections_router
from pack_v2.integrations.avito.access import AvitoAccessChecker
from pack_v2.integrations.avito.documents import AvitoLabelAdapter
from pack_v2.integrations.avito.instances import AvitoInstanceAdapter
from pack_v2.integrations.avito.reader import AvitoReadAdapter
from pack_v2.integrations.avito.shipping import AvitoShippingAdapter
from pack_v2.integrations.contracts import AccessChecker, market_title
from pack_v2.integrations.ozon.access import OzonAccessChecker
from pack_v2.integrations.ozon.documents import OzonLabelAdapter
from pack_v2.integrations.ozon.instances import OzonInstanceAdapter
from pack_v2.integrations.ozon.reader import OzonReadAdapter
from pack_v2.integrations.ozon.shipping import OzonShippingAdapter
from pack_v2.integrations.public import Connections
from pack_v2.integrations.reading import ReaderFactory
from pack_v2.integrations.wildberries.access import WildberriesAccessChecker
from pack_v2.integrations.wildberries.instances import WildberriesInstanceAdapter
from pack_v2.integrations.wildberries.reader import WildberriesReadAdapter
from pack_v2.integrations.yandex.access import YandexAccessChecker
from pack_v2.integrations.yandex.documents import YandexLabelAdapter
from pack_v2.integrations.yandex.instances import YandexInstanceAdapter
from pack_v2.integrations.yandex.reader import YandexReadAdapter
from pack_v2.integrations.yandex.shipping import YandexShippingAdapter
from pack_v2.modules.assembly.api import build_router as assembly_router
from pack_v2.modules.assembly.public import Assembly
from pack_v2.modules.assembly.readiness import Readiness
from pack_v2.modules.catalog.api import build_router as catalog_router
from pack_v2.modules.catalog.public import Catalog
from pack_v2.modules.documents.api import build_router as documents_router
from pack_v2.modules.documents.archive import StickerArchive
from pack_v2.modules.documents.archive_api import build_router as archive_router
from pack_v2.modules.documents.public import Documents
from pack_v2.modules.economics.api import build_router as economics_router
from pack_v2.modules.economics.public import Economics
from pack_v2.modules.identity.api import build_router as staff_router
from pack_v2.modules.identity.public import Identity
from pack_v2.modules.instance_data.public import InstanceData
from pack_v2.modules.legacy_import.api import build_router as legacy_router
from pack_v2.modules.legacy_import.public import LegacyMigration
from pack_v2.modules.marking.public import Marking
from pack_v2.modules.mobile.api import build_router as mobile_router
from pack_v2.modules.operations.api import build_router as operations_router
from pack_v2.modules.operations.public import Operations
from pack_v2.modules.orders.api import build_router as orders_router
from pack_v2.modules.orders.public import Orders
from pack_v2.modules.printing.api import build_router as printing_router
from pack_v2.modules.printing.public import Printing
from pack_v2.modules.reconciliation.api import build_router as reconciliation_router
from pack_v2.modules.reconciliation.public import Reconciliation
from pack_v2.modules.reports.api import build_router as reports_router
from pack_v2.modules.reports.public import Reports
from pack_v2.modules.returns.api import build_router as returns_router
from pack_v2.modules.returns.public import Returns
from pack_v2.modules.system_update.api import build_router as updates_router
from pack_v2.modules.system_update.public import Updates
from pack_v2.shared.errors import Conflict, DomainError, Forbidden, NotFound, RateLimited
from pack_v2.web.body_limit import AuthBodyLimit
from pack_v2.web.deps import account_scope
from pack_v2.web.maintenance import UpdateMaintenance
from pack_v2.web.navigation import Navigation
from pack_v2.web.routes import build_router
from pack_v2.web.views import render

from .models import load_models

SCHEMA_REVISION = "0046_commerce_sources"


def create_app(
    settings: Settings | None = None,
    checker: AccessChecker | None = None,
    reader_factory: ReaderFactory | None = None,
    instance_factory=None,
    shipping_factory=None,
    label_factory=None,
) -> FastAPI:
    settings = settings or load_settings()
    load_models()
    db = Database(settings)

    @asynccontextmanager
    async def lifespan(app):
        yield
        db.close()

    app = FastAPI(
        title="Pack — новая архитектура",
        version=__version__,
        dependencies=[Depends(account_scope)],
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.settings, app.state.db = settings, db
    app.state.identity = Identity(db, settings)
    app.include_router(mobile_router())
    app.state.updates = Updates(db, settings)
    app.include_router(updates_router())
    app.state.connections = Connections(
        db,
        SecretBox.for_purpose(settings, "credentials"),
        checker if checker is not None else OzonAccessChecker(),
        reader_factory if reader_factory is not None else OzonReadAdapter,
        instance_factory if instance_factory is not None else OzonInstanceAdapter,
        shipping_factory if shipping_factory is not None else OzonShippingAdapter,
        label_factory if label_factory is not None else OzonLabelAdapter,
        yandex_checker=YandexAccessChecker(),
        yandex_reader_factory=YandexReadAdapter,
        yandex_instance_factory=YandexInstanceAdapter,
        yandex_shipping_factory=YandexShippingAdapter,
        yandex_label_factory=YandexLabelAdapter,
        avito_checker=AvitoAccessChecker(),
        avito_reader_factory=AvitoReadAdapter,
        avito_instance_factory=AvitoInstanceAdapter,
        avito_shipping_factory=AvitoShippingAdapter,
        avito_label_factory=AvitoLabelAdapter,
        order_box=SecretBox.for_purpose(settings, "orders"),
        wildberries_checker=WildberriesAccessChecker(),
        wildberries_reader_factory=WildberriesReadAdapter,
        wildberries_instance_factory=WildberriesInstanceAdapter,
    )
    app.state.catalog = Catalog(db, app.state.connections)
    app.state.orders = Orders(
        db, app.state.connections, app.state.catalog, lookback_days=settings.orders_lookback_days
    )
    box = SecretBox.for_purpose(settings, "instances")
    app.state.marking = Marking(
        SecretBox.for_purpose(settings, "marking"), settings.secret_key.get_secret_value()
    )
    app.state.instance_data = InstanceData(
        db, app.state.connections, app.state.orders, app.state.marking, box
    )
    app.state.documents = Documents(
        db,
        app.state.connections,
        app.state.orders,
        SecretBox.for_purpose(settings, "documents"),
        label_size=settings.ozon_label_size,
    )
    app.state.instance_data.documents = app.state.documents
    app.state.documents.instances = app.state.instance_data
    app.state.readiness = Readiness(
        db,
        app.state.connections,
        app.state.orders,
        app.state.instance_data,
        auto_split=settings.split_orders_on_pack,
        documents=app.state.documents,
    )
    app.state.sticker_archive = StickerArchive(
        db,
        app.state.connections,
        app.state.orders,
        app.state.documents,
        app.state.marking,
        app.state.instance_data,
        app.state.readiness,
        settings.secret_key.get_secret_value(),
    )
    app.state.assembly = Assembly(
        db,
        app.state.connections,
        app.state.orders,
        SecretBox.for_purpose(settings, "assembly"),
        settings.secret_key.get_secret_value(),
        instance_data=app.state.instance_data,
        readiness=app.state.readiness,
        documents=app.state.documents,
    )
    app.state.operations = Operations(
        db,
        app.state.connections,
        app.state.orders,
        app.state.instance_data,
        app.state.assembly,
        app.state.documents,
    )
    app.state.instance_data.on_data_ready = app.state.assembly.instance_data_ready
    app.include_router(operations_router())
    app.state.legacy_migration = LegacyMigration(
        db,
        app.state.identity,
        app.state.connections,
        app.state.catalog,
        app.state.orders,
        app.state.marking,
        app.state.documents,
        SecretBox.for_purpose(settings, "legacy"),
    )
    app.include_router(legacy_router())
    app.state.login_signer = URLSafeTimedSerializer(
        settings.secret_key.get_secret_value(), salt="pack-v2-login"
    )
    app.state.printing = Printing(
        db,
        app.state.assembly,
        app.state.documents,
        app.state.sticker_archive,
        app.state.marking,
        app.state.orders,
        SecretBox.for_purpose(settings, "printing"),
    )
    app.state.reports = Reports(
        db, app.state.connections, app.state.assembly, app.state.orders, app.state.identity
    )
    app.state.reconciliation = Reconciliation(db, app.state.connections, app.state.catalog)
    app.state.economics = Economics(db)
    app.state.readiness.on_complete = app.state.reports.capture
    app.state.assembly.on_complete = app.state.reports.capture
    app.state.returns = Returns(
        db,
        app.state.connections,
        app.state.orders,
        app.state.catalog,
        app.state.marking,
        app.state.instance_data,
        app.state.readiness,
        app.state.assembly,
    )
    app.state.printing.returns = app.state.returns
    app.state.navigation = Navigation(app.state.assembly, app.state.orders, app.state.returns)
    web = Path(__file__).resolve().parents[1] / "web"
    app.state.templates = Jinja2Templates(directory=web / "templates")
    app.state.templates.env.globals["version"] = __version__
    app.state.templates.env.globals["market_title"] = market_title
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=settings.allowed_hosts)
    app.add_middleware(AuthBodyLimit)
    app.add_middleware(
        UpdateMaintenance, directory=settings.updates_state_dir if settings.updates_enabled else None
    )
    app.mount("/static-v2", StaticFiles(directory=web / "static"), name="static-v2")

    async def report_http_error(request, status, **fields):
        route = getattr(request.scope.get("route"), "path", None)
        if route and route != "/readyz":
            await run_in_threadpool(
                record_error,
                db,
                "http_error",
                {"method": request.method, "route": route, "status": status, **fields},
            )

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        if settings.environment == "production":
            # The updater probes the loopback listener, without the public TLS proxy.
            loopback = request.headers.get("host", "").partition(":")[0].lower() in {"127.0.0.1", "localhost"}
            probe = (
                loopback
                and request.client is not None
                and request.client.host == "127.0.0.1"
                and request.method == "GET"
                and request.scope["path"] in {"/healthz", "/readyz"}
            )
            if not probe and (request.scope["scheme"] != "https" or loopback):
                return JSONResponse({"detail": "Используйте публичный HTTPS-адрес панели"}, status_code=403)
        try:
            response = await call_next(request)
        except Exception as error:
            await report_http_error(request, 500, type=type(error).__name__)
            raise
        if response.status_code >= 400:
            await report_http_error(
                request, response.status_code, **getattr(request.state, "error_fields", {})
            )
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers.setdefault(
            "Content-Security-Policy",
            (
                "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data: https:; "
                "object-src 'self' blob:; frame-src 'self' blob:; "
                "connect-src 'self' ws://localhost:* wss://localhost:* "
                "wss://localhost.qz.io:8181 wss://localhost.qz.io:8282 "
                "wss://localhost.qz.io:8383 wss://localhost.qz.io:8484 "
                "ws://localhost.qz.io:8182 ws://localhost.qz.io:8283 "
                "ws://localhost.qz.io:8384 ws://localhost.qz.io:8485; "
                "base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
            ),
        )
        if not request.url.path.startswith("/static-v2/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    def error(request: Request, status: int, message: str, headers=None):
        if request.url.path.startswith("/api/"):
            return JSONResponse({"detail": message}, status_code=status, headers=headers)
        response = render(
            request,
            "error.html",
            saved=getattr(request.state, "current", None),
            title="Не удалось выполнить действие",
            message=message,
        )
        response.status_code = status
        if headers:
            response.headers.update(headers)
        return response

    @app.exception_handler(DomainError)
    async def domain_error(request: Request, exc: DomainError):
        request.state.error_fields = {"type": type(exc).__name__}
        status = (
            404
            if isinstance(exc, NotFound)
            else 403
            if isinstance(exc, Forbidden)
            else 409
            if isinstance(exc, Conflict)
            else 429
            if isinstance(exc, RateLimited)
            else 400
        )
        headers = {"Retry-After": str(settings.login_window_seconds)} if status == 429 else None
        return error(request, status, str(exc), headers)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError):
        # FastAPI's default errors may echo the whole body, including API keys.
        return error(request, 422, "Проверьте обязательные поля и формат данных")

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException):
        if exc.status_code == 303:
            return RedirectResponse(exc.headers["Location"], 303)
        return error(request, exc.status_code, str(exc.detail), exc.headers)

    @app.exception_handler(SQLAlchemyError)
    async def database_error(request: Request, exc: SQLAlchemyError):
        incident = uuid4().hex[:12]
        fields = database_fields(exc)
        state, constraint = fields.get("sqlstate"), fields.get("constraint")
        request.state.error_fields = {"incident": incident, "db_error": fields}
        known_constraints = {c.name for table in Base.metadata.tables.values() for c in table.constraints}
        logging.getLogger("pack_v2.database").error(
            "Database operation failed; id=%s method=%s route=%s sqlstate=%s constraint=%s",
            incident,
            request.method,
            getattr(request.scope.get("route"), "path", "unknown"),
            state or "unknown",
            constraint if constraint in known_constraints else "unknown",
        )
        if state in ("42P01", "42703", "3F000"):
            detail = "Структура базы v2 не соответствует версии панели. Выполните обновление панели"
        elif state and state.startswith("23"):
            return error(
                request, 409, f"Не удалось сохранить изменения: конфликт данных. Код ошибки: {incident}"
            )
        else:
            detail = "Не удалось выполнить операцию с базой v2. Повторите попытку"
        return error(request, 503, f"{detail}. Код ошибки: {incident}")

    @app.get("/healthz")
    def health():
        return {"status": "ok", "service": "pack-v2", "version": __version__}

    @app.get("/readyz")
    def readiness():
        try:
            with db.engine.connect() as connection:
                revision = connection.scalar(text("SELECT version_num FROM pack_v2.alembic_version"))
            ready = revision == SCHEMA_REVISION
        except SQLAlchemyError:
            ready = False
        return JSONResponse(
            {"status": "ready" if ready else "not_ready", "service": "pack-v2"},
            status_code=200 if ready else 503,
        )

    app.include_router(build_router())
    app.include_router(staff_router())
    app.include_router(returns_router())
    app.include_router(reconciliation_router())
    app.include_router(reports_router())
    app.include_router(economics_router())
    app.include_router(connections_router())
    app.include_router(catalog_router())
    app.include_router(orders_router())
    app.include_router(assembly_router())
    app.include_router(documents_router())
    app.include_router(archive_router())
    app.include_router(printing_router())
    return app
