from starlette.responses import JSONResponse

from pack_v2.modules.system_update.protocol import runtime_guard


class UpdateMaintenance:
    def __init__(self, app, directory=None):
        self.app, self.directory = app, directory

    async def __call__(self, scope, receive, send):
        if (
            scope["type"] != "http"
            or scope.get("method") in {"GET", "HEAD", "OPTIONS"}
            or scope.get("path") == "/api/v2/system-update"
        ):
            return await self.app(scope, receive, send)
        with runtime_guard(self.directory) as allowed:
            if allowed:
                return await self.app(scope, receive, send)
            response = JSONResponse(
                {"detail": "Панель обновляется. Дождитесь завершения обновления."},
                status_code=503,
                headers={"Retry-After": "3"},
            )
            return await response(scope, receive, send)
