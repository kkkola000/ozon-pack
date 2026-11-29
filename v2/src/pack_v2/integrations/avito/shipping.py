"""confirm means ready to ship; perform (actual dispatch) is deliberately unavailable."""

from pack_v2.shared.errors import Conflict

from .instances import AvitoInstanceAdapter


class AvitoShippingAdapter(AvitoInstanceAdapter):
    def prepare(self, payload):
        """Read-only preflight happens before the durable mutation intent."""
        fresh = self.discover(payload["posting_number"])
        native = fresh.posting["avito"]
        if (
            native["internal_id"] != payload["internal_id"]
            or fresh.posting["products"] != payload["products"]
        ):
            raise Conflict("Авито изменил состав заказа. Повторите сверку")
        if native["status"] == "ready_to_ship":
            return False
        if native["status"] != "on_confirmation" or "confirm" not in [a[0] for a in native["actions"]]:
            raise Conflict("Авито не разрешает подтверждение этого заказа")
        self.prepared = payload
        return True

    def ship(self, payload):
        if payload != getattr(self, "prepared", None):
            raise Conflict("Перед подтверждением Авито нужна сверка заказа")
        # Clear the in-memory permit as well as retaining the durable database intent.
        self.prepared = None
        self.http.confirm(payload["internal_id"])
