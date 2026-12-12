import base64
import binascii
import json
from uuid import UUID

from pack_v2.integrations.contracts import CapabilityCheck
from pack_v2.integrations.reading import ReadError
from pack_v2.shared.errors import DomainError

from .catalog import cards_page
from .transport import ANALYTICS_PING, NEW, WildberriesTransport, error


def check_analytics(client):
    # A ping checks the token category without spending the return report's quota.
    if client.request(ANALYTICS_PING).get("Status") != "OK":
        raise error(operation=ANALYTICS_PING)


def seller_id(token):
    """Use the stable WB seller identifier for account identity across token rotations."""
    try:
        _, payload, _ = token.split(b".")
        claims = json.loads(base64.urlsafe_b64decode(payload + b"=" * (-len(payload) % 4)))
        sid = UUID(claims["sid"])
        if not sid.int:
            raise ValueError
    except (ValueError, KeyError, TypeError, AttributeError, binascii.Error):
        raise DomainError("Укажите токен Wildberries из кабинета продавца") from None
    return str(sid)


class WildberriesAccessChecker:
    def check(self, credentials):
        client = WildberriesTransport(credentials)
        try:
            return [
                self._check(
                    "orders",
                    "Заказы eDBS",
                    lambda: client.rows(NEW),
                    "Wildberries подтвердил доступ к заказам",
                ),
                self._check(
                    "products",
                    "Каталог товаров",
                    lambda: cards_page(client, {}, limit=1),
                    "Wildberries подтвердил доступ к категории «Контент»",
                ),
                self._check(
                    "returns",
                    "Возвраты продавцу",
                    lambda: check_analytics(client),
                    "Wildberries подтвердил доступ к категории «Аналитика»",
                ),
            ]
        finally:
            client.close()

    @staticmethod
    def _check(code, title, read, success):
        try:
            read()
        except ReadError as failure:
            status = (
                failure.kind
                if failure.kind in {"denied", "unauthorized", "rate_limited", "invalid_response"}
                else "unavailable"
            )
            return CapabilityCheck(code, title, status, str(failure))
        return CapabilityCheck(code, title, "passed", success)
