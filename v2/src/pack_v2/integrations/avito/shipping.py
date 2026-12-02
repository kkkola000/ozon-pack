"""Separate confirm (readiness) and explicitly requested perform (dispatch) with one-use permits."""

from pack_v2.shared.errors import Conflict

from .instances import AvitoInstanceAdapter


class AvitoShippingAdapter(AvitoInstanceAdapter):
    def prepare_dispatch(self, payload):
        fresh = self.discover(payload["posting_number"])
        native = fresh.posting["avito"]
        if (
            native["internal_id"] != payload["internal_id"]
            or fresh.posting["products"] != payload["products"]
        ):
            raise Conflict("Авито изменил состав заказа. Повторите сверку")
        if native["status"] != "ready_to_ship" or "perform" not in [a[0] for a in native["actions"]]:
            raise Conflict("Авито не разрешает передачу этого заказа в доставку")
        self.dispatch_permit = payload

    def dispatch(self, payload):
        if payload != getattr(self, "dispatch_permit", None):
            raise Conflict("Перед отгрузкой Авито нужна сверка заказа")
        self.dispatch_permit = None
        self.http.perform(payload["internal_id"])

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
