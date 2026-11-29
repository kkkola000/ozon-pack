"""Immutable assembly recipes obtained through the catalog's public port."""

from uuid import UUID

from sqlalchemy import select

from . import warehouse_queries as queries
from .models import Product, ProductComponent


def snapshots(tx, ids):
    parts = list(
        tx.scalars(
            select(ProductComponent)
            .where(ProductComponent.product_id.in_(ids))
            .order_by(ProductComponent.position, ProductComponent.part_key)
        )
    )
    products = list(
        tx.scalars(select(Product).where(Product.id.in_(set(ids) | {p.component_id for p in parts})))
    )
    views = {UUID(v["id"]): v for v in queries.rows(tx, products)[0]}
    result = {}
    for p in products:
        if p.id not in ids:
            continue
        view = views[p.id]
        active = p.composition_active and p.composition_kind in ("set", "kit")
        result[p.id] = {
            "product_id": str(p.id),
            "revision": p.revision,
            "kind": p.composition_kind if active else "ordinary",
            "has_components": any(r.product_id == p.id for r in parts)
            and (active or p.composition_kind == "ordinary"),
            "name": view["name"],
            "article": view["article"],
            "image_url": view["image_url"],
            "codes": view["codes"],
            "components": [
                {
                    "key": r.part_key,
                    "product_id": str(r.component_id),
                    "name": views[r.component_id]["name"],
                    "article": views[r.component_id]["article"],
                    "image_url": views[r.component_id]["image_url"],
                    "codes": views[r.component_id]["codes"],
                    "quantity": r.quantity,
                }
                for r in parts
                if r.product_id == p.id
            ]
            if active
            else [],
        }
    return result
