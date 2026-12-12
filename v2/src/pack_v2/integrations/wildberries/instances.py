from pack_v2.integrations.instances import InstanceSnapshot
from pack_v2.shared.errors import Conflict, DomainError

from .reader import WildberriesReadAdapter
from .transport import META, error, order_id

CIS_ACCEPTED = {"filled", "deadlineExceeded", "sgtinIntroduced", "sgtinSoldB2B"}
CIS_ERRORS = {
    "required": "Обязательная маркировка не заполнена",
    "sgtinInvalidFormat": "Неверный формат кода маркировки",
    "sgtinNotFound": "Код маркировки не найден в Честном знаке",
    "sgtinEmitted": "Код маркировки эмитирован",
    "sgtinApplied": "Товар не введён в оборот",
    "sgtinWrittenOff": "Код маркировки списан",
    "sgtinRetired": "Код маркировки выбыл",
    "sgtinWithdrawn": "Код маркировки выбыл",
    "sgtinDisaggregation": "Агрегат расформирован",
    "sgtinDisaggregated": "Агрегат расформирован",
    "sgtinAppliedNotPaid": "Код маркировки не оплачен",
}


class WildberriesInstanceAdapter(WildberriesReadAdapter):
    def details(self, number):
        key = order_id(number)
        row = self.http.batch(META, [key])[key]
        values = row.get("metaDetails")
        if row.get("isError") is True:
            raise error("invalid_request")
        if row.get("isError") is not False or not isinstance(values, list):
            raise error("incomplete")
        details = {}
        for value in values:
            if not isinstance(value, dict) or not isinstance(value.get("key"), str):
                raise error()
            name = value["key"]
            if (
                name in details
                or not isinstance(value.get("decision"), str)
                or (value.get("value") is not None and not isinstance(value["value"], str))
            ):
                raise error()
            details[name] = value
        return details

    def inspect(self, number, *, posting_snapshot=None):
        observed = posting_snapshot or self.get_shipment(number)
        if observed and (observed.source != self.source or observed.source_id != number):
            raise error(reason="posting_mismatch")
        if observed is None:
            raise error("not_found", status=404)
        if observed.state not in ("awaiting_assembly", "awaiting_dispatch"):
            raise Conflict("Задание Wildberries больше недоступно для сборки")
        if not observed.requirements_complete:
            raise Conflict("Требования Wildberries не сохранены. Сверьте задание в кабинете площадки")
        flags = {ref.value for ref in observed.references if ref.kind == "wb_meta"}
        b2b = any(ref.kind == "wb_b2b" for ref in observed.references)
        details = self.details(number) if flags else {}
        if flags - details.keys():
            raise error("incomplete", operation="instances.discover")

        def required(name):
            return name in details and details[name]["decision"] != "optional"

        unsupported = [
            name
            for name in flags - {"sgtin", "customsDeclaration", "originCountryCode"}
            if required(name)
            and details[name]["decision"] not in {"filled", "imeiMaySell", "imeiSoldB2B", "deadlineExceeded"}
        ]
        if unsupported or required("customsDeclaration") and not b2b:
            raise DomainError("Wildberries требует данные, которые нужно заполнить в кабинете продавца")
        cis = required("sgtin")
        gtd = b2b and required("customsDeclaration")
        fields = (["cis"] if cis else []) + (["gtd", "origin_country"] if gtd else [])
        product_id = next(r.value for r in observed.items[0].product_references if r.kind == "item_id")
        value = {name: entry.get("value") for name, entry in details.items()}
        unit = {"exemplar_id": number, "marks": []}
        if value.get("sgtin"):
            unit["marks"] = [{"mark_type": "mandatory_mark", "mark": value["sgtin"]}]
        if value.get("customsDeclaration"):
            unit["gtd"] = value["customsDeclaration"]
        if value.get("originCountryCode"):
            unit["origin_country"] = value["originCountryCode"]
        product = {
            "product_id": product_id,
            "quantity": 1,
            "is_mandatory_mark_needed": cis,
            "is_mandatory_mark_possible": cis,
            "is_gtd_needed": gtd,
            "exemplars": [unit],
            "required_fields": fields,
            "optional_fields": [],
        }
        return InstanceSnapshot(self.source, number, (product,), 1), observed, details

    def discover(self, posting_number, *, posting_snapshot=None):
        return self.inspect(posting_number, posting_snapshot=posting_snapshot)[0]

    def transition(self, action, posting_number, *, code=None):
        self.http.transition(action, posting_number, code=code)

    def set_mark(self, posting_number, mark):
        key = order_id(posting_number)
        result = self.http.mutate("/meta/sgtin", key, {"orders": [{"orderId": key, "sgtins": [mark]}]})
        return not result["isError"]

    def set_customs(self, posting_number, declaration, country):
        key = order_id(posting_number)
        result = self.http.mutate(
            "/meta/customs-declaration",
            key,
            {
                "orders": [{"orderId": key, "customsDeclaration": declaration, "originCountryCode": country}],
            },
        )
        return not result["isError"]
