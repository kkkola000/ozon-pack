from pack_v2.integrations.contracts import CapabilityCheck
from pack_v2.integrations.reading import ReadError

from .transport import ITEMS, ORDERS, AvitoTransport, error


class AvitoAccessChecker:
    def __init__(self, *, transport=None):
        self.transport = transport

    def check(self, credentials):
        client = AvitoTransport(credentials, transport=self.transport, attempts=1)
        results = []
        try:
            for code, title, path, params, key in (
                ("orders", "Заказы", ORDERS, [("statuses", "on_confirmation"), ("limit", "1")], "orders"),
                (
                    "products",
                    "Объявления",
                    ITEMS,
                    {"page": 1, "per_page": 1, "status": "active"},
                    "resources",
                ),
                ("returns", "Возвраты", ORDERS, [("statuses", "on_return"), ("limit", "1")], "orders"),
            ):
                try:
                    data = client.read(path, params)
                    if not isinstance(data.get(key), list):
                        raise error("invalid_response")
                    status, message = "passed", "Чтение доступно"
                except ReadError as failure:
                    status = (
                        failure.kind
                        if failure.kind
                        in ("unauthorized", "denied", "rate_limited", "unavailable", "invalid_response")
                        else "invalid_response"
                    )
                    message = str(failure)
                results.append(CapabilityCheck(code, title, status, message))
        finally:
            client.close()
        return results
