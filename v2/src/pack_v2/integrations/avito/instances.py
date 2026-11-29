"""Local physical slots only. Avito exposes no CIS/GTD transmission in this adapter."""

from pack_v2.integrations.instances import InstanceSnapshot
from pack_v2.shared.errors import DomainError

from .reader import AvitoReadAdapter, actions
from .transport import error


class AvitoInstanceAdapter(AvitoReadAdapter):
    def discover(self, posting_number):
        raw = self.raw_order(posting_number)
        if raw is None:
            raise error("not_found", status=404)
        observed = self.shipment(raw)
        if observed.source_id != posting_number:
            raise error("invalid_response")
        if observed.state not in ("awaiting_assembly", "awaiting_dispatch"):
            raise DomainError("Заказ Авито больше недоступен для сборки")
        if any(required and name not in ("confirm", "perform") for name, required in actions(raw)):
            raise DomainError("Авито требует дополнительное действие. Выполните его в кабинете площадки")
        products = tuple(
            {
                "product_id": line.source_line_id,
                "quantity": line.quantity,
                "is_mandatory_mark_needed": False,
                "is_mandatory_mark_possible": False,
                "is_gtd_needed": False,
                "is_rnpt_needed": False,
                "is_weight_needed": False,
                "has_imei": False,
                "required_fields": [],
                "optional_fields": [],
                "exemplars": [
                    {"exemplar_id": str(int(line.source_line_id) * 1001 + unit), "marks": []}
                    for unit in range(1, line.quantity + 1)
                ],
            }
            for line in observed.items
        )
        native = {
            "internal_id": str(raw["id"]),
            "marketplace_id": posting_number,
            "status": raw["status"],
            "actions": [list(a) for a in actions(raw)],
        }
        posting = {
            "posting_number": posting_number,
            "status": "awaiting_packaging" if observed.state == "awaiting_assembly" else "awaiting_deliver",
            "substatus": None,
            "products": [{"sku": p["product_id"], "quantity": p["quantity"]} for p in products],
            "avito": native,
        }
        return InstanceSnapshot(self.source, posting_number, products, 1, posting)
