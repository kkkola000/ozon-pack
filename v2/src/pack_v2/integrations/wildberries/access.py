import base64
import binascii
import json
from uuid import UUID

from pack_v2.integrations.contracts import CapabilityCheck
from pack_v2.integrations.reading import ReadError
from pack_v2.shared.errors import DomainError

from .transport import NEW, WildberriesTransport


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
            client.rows(NEW)
        except ReadError as failure:
            status = (
                failure.kind
                if failure.kind in {"denied", "unauthorized", "rate_limited", "invalid_response"}
                else "unavailable"
            )
            return [CapabilityCheck("orders", "Заказы eDBS", status, str(failure))]
        finally:
            client.close()
        return [CapabilityCheck("orders", "Заказы eDBS", "passed", "Wildberries подтвердил доступ к заказам")]
