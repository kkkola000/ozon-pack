from starlette.responses import PlainTextResponse


class AuthBodyLimit:
    """Bound auth bodies before form/JSON parsing, including chunked requests."""

    def __init__(self, app, limit: int = 16_384):
        self.app, self.limit = app, limit

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "")
        economics = path.startswith("/api/v2/economics/")
        protected = path in {"/login", "/logout", "/api/v2/users"} or economics
        protected |= path.startswith(
            (
                "/api/v2/users/",
                "/api/v2/stickers",
                "/api/v2/printing",
                "/reports/stickers/search",
                "/api/v2/assembly",
                "/api/v2/accounts",
                "/settings/accounts",
                "/api/v2/catalog",
                "/api/v2/orders/sync",
                "/api/v2/reconciliation/",
                "/orders/sync",
                "/products/sync",
                "/api/v2/system-update",
                "/api/v2/mobile",
            )
        )
        methods = {"POST", "PATCH", "PUT"} if economics else {"POST", "PATCH"}
        if scope["type"] != "http" or scope.get("method") not in methods or not protected:
            return await self.app(scope, receive, send)
        # A valid 1000-unit layout contains about 40 KiB of UUIDs; other commands stay at 16 KiB.
        layout = path.startswith("/api/v2/assembly/") and path.endswith("/layout")
        limit = 65_536 if layout else self.limit
        if path in {
            "/api/v2/catalog/matching-table/preview",
            "/api/v2/catalog/matching-table/apply",
        }:
            # The workbook has its own compressed/expanded bounds; other catalogue commands stay small.
            limit = 4 * 1024 * 1024 + 65_536
        if economics or path == "/api/v2/reconciliation/import":
            limit = 5 * 1024 * 1024 + 65_536
        chunks, size = [], 0
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            size += len(message.get("body", b""))
            if size > limit:
                response = PlainTextResponse("Слишком большой запрос", status_code=413)
                return await response(scope, receive, send)
            chunks.append(message)
            if not message.get("more_body", False):
                break
        iterator = iter(chunks)

        async def replay():
            try:
                return next(iterator)
            except StopIteration:
                return await receive()

        return await self.app(scope, replay, send)
