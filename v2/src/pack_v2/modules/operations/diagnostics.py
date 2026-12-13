"""Read-only, redacted provider diagnostics. No API keys or CIS values in output."""

from pack_v2 import __version__
from pack_v2.integrations.public import ReadError
from pack_v2.shared.errors import Conflict


def diagnose(operations, actor, market, order, account_id=None):
    actor.require("settings")
    accounts = {
        a.id: a
        for a in operations.connections.account_labels(actor, section="orders")
        if a.marketplace == market and (account_id is None or a.id == account_id)
    }
    with operations.db.transaction(actor) as tx:
        shipment_id = operations.orders.diagnostic_target(tx, order, accounts)
        manifest = operations.orders.packing_manifest(tx, shipment_id)
        account = accounts[manifest.account_id]
        source = operations.connections.source_at_revision(tx, account.id, account.credential_revision)
        local = operations.instances.diagnostics(tx, shipment_id)
    try:
        return _remote(operations, source, manifest, account, market, local)
    except ReadError as error:
        error = error.at("instances.discover")
        return {
            "version": __version__,
            "market": market,
            "account_id": str(account.id),
            "order_id": manifest.posting_number,
            "local": local,
            "remote_error": {"message": str(error), **error.diagnostics()},
        }


def _remote(operations, source, manifest, account, market, local):
    with operations.connections.instance_client(source) as client:
        fresh = client.discover(manifest.posting_number)
        if fresh.source != source:
            raise Conflict("Кабинет изменился во время проверки")
        products = []
        has_cis = False
        for product in fresh.products:
            flags = {
                k: product[k]
                for k in (
                    "is_mandatory_mark_needed",
                    "is_mandatory_mark_possible",
                    "is_gtd_needed",
                    "is_rnpt_needed",
                    "is_weight_needed",
                    "has_imei",
                    "required_fields",
                    "optional_fields",
                )
                if k in product
            }
            marks = [
                m
                for unit in product["exemplars"]
                for m in unit.get("marks", [])
                if m["mark_type"] == "mandatory_mark"
            ]
            has_cis |= bool(marks) or bool(
                product.get("is_mandatory_mark_needed") or product.get("is_mandatory_mark_possible")
            )
            products.append(
                {
                    "product_id": product["product_id"],
                    "quantity": product["quantity"],
                    **flags,
                    "full_code_count": len(marks),
                    "short_code_count": sum(bool(u.get("native_short_cis")) for u in product["exemplars"]),
                    "gtd_filled_count": sum(bool(u.get("gtd")) for u in product["exemplars"]),
                    "gtd_absent_count": sum(u.get("is_gtd_absent") is True for u in product["exemplars"]),
                }
            )
        checks = []
        if has_cis:
            status = client.status(manifest.posting_number)
            if market == "yandex":
                checks = [
                    {
                        "item_id": str(p.get("id")),
                        "cis": [
                            {"status": m.get("status"), "substatus": m.get("substatus")}
                            for m in p.get("cis", [])
                        ],
                    }
                    for p in status.get("items", [])
                ]
            elif market == "ozon":
                checks = [
                    {
                        "product_id": str(p.get("product_id")),
                        "exemplars": [
                            {
                                "marks": [
                                    {
                                        "check_status": m.get("check_status"),
                                        "error_codes": m.get("error_codes", []),
                                    }
                                    for m in u.get("marks", [])
                                ],
                                "gtd_check_status": u.get("gtd_check_status"),
                                "gtd_error_codes": u.get("gtd_error_codes", []),
                            }
                            for u in p.get("exemplars", [])
                        ],
                    }
                    for p in status.get("products", [])
                ]
        native = fresh.posting.get(market, fresh.posting)
        return {
            "version": __version__,
            "market": market,
            "account_id": str(account.id),
            "order_id": manifest.posting_number,
            "local": local,
            "remote_status": native.get("status"),
            "remote_substatus": native.get("substatus"),
            "products": products,
            "checks": checks,
        }
