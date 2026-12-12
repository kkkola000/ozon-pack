from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import APIRouter, File, Query, Request, UploadFile
from fastapi.responses import Response
from itsdangerous import BadData, SignatureExpired, URLSafeTimedSerializer
from pydantic import BaseModel, ConfigDict, Field

from pack_v2.shared.errors import DomainError, Forbidden
from pack_v2.web.deps import manager

from .matching_xlsx import MAX_BYTES


class ApplyTable(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    command_id: UUID
    token: Annotated[str, Field(min_length=1, max_length=2_000_000)]


def build_router():
    router = APIRouter()

    def service(request):
        return request.app.state.catalog.workspace.matching_table

    def signer(request):
        return URLSafeTimedSerializer(
            request.app.state.settings.secret_key.get_secret_value(), salt="pack-v2-matching-table-v1"
        )

    @router.get("/api/v2/catalog/matching-table.xlsx")
    def export(
        request: Request,
        cab: Annotated[str, Query(max_length=4000)] = "",
        q: Annotated[str, Query(max_length=512)] = "",
        market: Literal["all", "ozon", "yandex", "avito", "wildberries"] = "all",
    ):
        from .workspace_api import cabinet_ids

        data = service(request).export(
            manager(request).user, account_ids=cabinet_ids(cab), market=market, query=q
        )
        stamp = datetime.now(ZoneInfo("Europe/Moscow")).strftime("%Y%m%d-%H%M")
        return Response(
            data,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={
                "Content-Disposition": f'attachment; filename="matching-{stamp}.xlsx"',
                "Cache-Control": "no-store",
            },
        )

    @router.post("/api/v2/catalog/matching-table/preview")
    async def preview(request: Request, file: Annotated[UploadFile, File()]):
        user = manager(request, request.headers.get("x-csrf-token", "")).user
        if not (file.filename or "").lower().endswith(".xlsx"):
            raise DomainError("Выберите файл XLSX, выгруженный из панели")
        data = await file.read(MAX_BYTES + 1)
        result, plan = service(request).preview(user, data)
        result["token"] = signer(request).dumps({"actor": str(user.id), "plan": plan}) if plan else None
        return result

    @router.post("/api/v2/catalog/matching-table/apply")
    def apply(request: Request, payload: ApplyTable):
        user = manager(request, request.headers.get("x-csrf-token", "")).user
        try:
            data = signer(request).loads(payload.token, max_age=1800)
        except SignatureExpired as error:
            raise DomainError("Время предпросмотра истекло. Загрузите файл заново") from error
        except BadData as error:
            raise DomainError("Предпросмотр повреждён. Загрузите файл заново") from error
        if data.get("actor") != str(user.id):
            raise Forbidden("Предпросмотр принадлежит другому сотруднику")
        return service(request).apply(user, payload.command_id, data["plan"])

    @router.get("/api/v2/catalog/matching-table/commands/{command_id}")
    def result(request: Request, command_id: UUID):
        return service(request).result(manager(request).user, command_id)

    return router
