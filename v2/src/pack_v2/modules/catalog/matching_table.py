"""Spreadsheet matching uses the same domain operation as manual matching."""

import hashlib
from collections import defaultdict
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from pack_v2.integrations.contracts import market_title
from pack_v2.modules.identity.public import Identity
from pack_v2.shared.errors import Conflict, DomainError, NotFound

from . import matching_xlsx as xlsx
from . import warehouse_queries as queries
from .locking import lock
from .models import CatalogCommand, Offer, Product, ProductComponent


class MatchingTable:
    def __init__(self, warehouse):
        self.warehouse = warehouse
        self.db = warehouse.db

    @staticmethod
    def _authorize(actor):
        actor.require("products")
        actor.require("settings")

    @staticmethod
    def _cards(tx, ids):
        chosen = list(tx.scalars(select(Offer).where(Offer.id.in_(ids)).order_by(Offer.id)))
        products = list(
            tx.scalars(select(Product).where(Product.id.in_({o.product_id for o in chosen if o.product_id})))
        )
        closure = list(
            tx.scalars(
                select(Offer.id)
                .where(Offer.product_id.in_([p.id for p in products]))
                .limit(xlsx.MAX_ROWS + 1)
            )
        )
        if len(set(closure) | {o.id for o in chosen}) > xlsx.MAX_ROWS:
            raise DomainError("Полные группы превышают 5000 карточек. Сузьте выборку")
        _, cards = queries.rows(tx, products, chosen, include_products=False)
        return {str(key): card for key, card in cards.items()}, {str(p.id): p for p in products}

    @staticmethod
    def _display(card):
        refs = dict(card["references"])
        native = next(
            (f"{key}: {refs[key]}" for key in ("sku", "offer_id", "item_id", "product_id") if refs.get(key)),
            "",
        )
        return [
            market_title(card["marketplace"]),
            card["account_title"],
            native,
            card["name"],
            card["article"] or "",
            "\n".join(card["codes"])[:30000],
        ]

    @staticmethod
    def _snapshot(card):
        return {k: card[k] for k in ("id", "revision", "product_id", "product_revision")}

    def export(self, actor, *, account_ids=(), market="all", query=""):
        actor.require("export")
        self._authorize(actor)
        if (
            market not in ("all", "ozon", "yandex", "avito", "wildberries")
            or len(account_ids) > 100
            or len(query) > 512
        ):
            raise DomainError("Проверьте фильтры выгрузки")
        accounts = self.warehouse.connections.account_labels(actor)
        scope = tuple(
            a.id
            for a in accounts
            if (not account_ids or a.id in account_ids) and (market == "all" or a.marketplace == market)
        )
        with self.db.transaction(actor) as tx:
            lock(tx, shared=True)
            ids = (
                list(
                    tx.scalars(
                        select(Offer.id)
                        .where(*queries.conditions(query.strip(), scope, "all"))
                        .order_by(Offer.id)
                        .limit(xlsx.MAX_ROWS + 1)
                    )
                )
                if scope
                else []
            )
            if len(ids) > xlsx.MAX_ROWS:
                raise DomainError("Больше 5000 карточек. Сузьте фильтр площадки, кабинетов или поиск")
            if not ids:
                raise DomainError(
                    "Нет товаров для выгрузки. Сбросьте фильтры или загрузите товары кнопкой «Обновить каталог»"
                )
            cards, products = self._cards(tx, ids)
            groups = {}
            fallback_main = {}
            rows = []
            for card in sorted(cards.values(), key=lambda c: (c["product_id"] or c["id"], c["id"])):
                key = card["product_id"] or card["id"]
                group = groups.setdefault(key, f"T{len(groups) + 1:05d}")
                product = products.get(card["product_id"])
                main = (
                    str(product.main_offer_id)
                    if product and product.main_offer_id
                    else fallback_main.setdefault(key, card["id"])
                )
                rows.append(
                    [
                        group,
                        *self._display(card),
                        "Да" if card["id"] == main else "Нет",
                        card["id"],
                        card["revision"],
                        card["product_id"],
                        card["product_revision"],
                    ]
                )
        return xlsx.write(rows)

    def _plan(self, tx, rows, errors):
        cards, products = self._cards(tx, [UUID(r["id"]) for r in rows])
        groups, owners, seen = defaultdict(list), defaultdict(set), set()
        for row in rows:
            groups[row["group"]].append(row)
            if row["id"] in seen:
                errors.append({"row": row["row"], "message": "Карточка повторяется в нескольких строках"})
            seen.add(row["id"])
            card = cards.get(row["id"])
            if not card:
                errors.append({"row": row["row"], "message": "Карточка не найдена. Выгрузите свежую таблицу"})
            elif card["product_id"]:
                owners[card["product_id"]].add(row["group"])
        for product, labels in owners.items():
            if len(labels) > 1:
                first = next(r for r in rows if cards.get(r["id"], {}).get("product_id") == product)
                errors.append(
                    {
                        "row": first["row"],
                        "message": "Существующая группа разделена между разными кодами. Для разделения используйте Отвязать в панели",
                    }
                )
        operations, changes, snapshot_cards, touched = [], [], {}, set()
        by_product = defaultdict(dict)
        for card in cards.values():
            if card["product_id"]:
                by_product[card["product_id"]][card["id"]] = card
        unchanged = 0
        recipes = set(
            str(v)
            for v in tx.scalars(
                select(ProductComponent.product_id)
                .where(ProductComponent.product_id.in_([UUID(v) for v in products]))
                .distinct()
            )
        )
        for label, values in groups.items():
            if any(r["id"] not in cards for r in values):
                continue
            primaries = [r for r in values if r["primary"]]
            if len(primaries) != 1:
                errors.append(
                    {
                        "row": values[0]["row"],
                        "message": f"Группа {label}: укажите ровно одну основную карточку",
                    }
                )
                continue
            main = primaries[0]["id"]
            product_ids = {cards[r["id"]]["product_id"] for r in values} - {None}
            members = {r["id"]: cards[r["id"]] for r in values}
            for product_id in product_ids:
                members.update(by_product[product_id])
            if (len(members) == 1 and not product_ids) or (
                len(product_ids) == 1
                and all(c["product_id"] in product_ids for c in members.values())
                and str(products[next(iter(product_ids))].main_offer_id) == main
            ):
                unchanged += 1
                continue
            before = len(errors)
            for row in values:
                card = cards[row["id"]]
                if (
                    any(card[k] != row[k] for k in ("revision", "product_id", "product_revision"))
                    or [v.strip() for v in self._display(card)] != row["display"]
                ):
                    errors.append(
                        {
                            "row": row["row"],
                            "message": "Данные карточки изменились или служебные поля отредактированы. Выгрузите свежую таблицу",
                        }
                    )
            if len(members) > 100:
                errors.append(
                    {
                        "row": values[0]["row"],
                        "message": f"Группа {label}: не больше 100 карточек в изменяемой группе",
                    }
                )
            if len(product_ids & recipes) > 1:
                errors.append(
                    {
                        "row": values[0]["row"],
                        "message": f"Группа {label}: у товаров несколько составов. Сопоставьте вручную с выбором состава",
                    }
                )
            if before != len(errors):
                continue
            action = (
                "Объединить карточки"
                if len(product_ids) != 1 or any(not c["product_id"] for c in members.values())
                else "Сменить основную карточку"
            )
            operations.append({"group": label, "ids": sorted(members), "main": main})
            main_card = cards[main]
            changes.append(
                {
                    "group": label,
                    "cards": len(members),
                    "main": main_card["name"],
                    "article": main_card["article"],
                    "account": main_card["account_title"],
                    "market": market_title(main_card["marketplace"]),
                    "action": action,
                }
            )
            snapshot_cards.update({key: self._snapshot(card) for key, card in members.items()})
            touched.update(product_ids)
        if len(operations) > xlsx.MAX_GROUPS:
            errors.append(
                {
                    "row": None,
                    "message": "За одну загрузку можно изменить не больше 100 групп. Разделите файл",
                }
            )
        parents = set(
            tx.scalars(
                select(ProductComponent.product_id).where(
                    ProductComponent.component_id.in_([UUID(v) for v in touched])
                )
            )
        )
        all_products = list(
            tx.scalars(select(Product).where(Product.id.in_(parents | {UUID(v) for v in touched})))
        )
        plan = {
            "operations": operations,
            "offers": list(snapshot_cards.values()),
            "products": {str(p.id): p.revision for p in all_products},
        }
        return plan, {
            "rows": len(rows),
            "groups": len(groups),
            "changed": len(operations),
            "unchanged": unchanged,
            "changes": changes,
            "errors": errors[:100],
        }

    @staticmethod
    def _validate(tx, plan):
        expected = {r["id"]: r for r in plan["offers"]}
        found = list(
            tx.scalars(
                select(Offer)
                .where(Offer.id.in_([UUID(v) for v in expected]))
                .order_by(Offer.id)
                .with_for_update()
            )
        )
        if len(found) != len(expected):
            raise Conflict("Карточки изменились после проверки. Загрузите файл заново")
        for offer in found:
            row = expected[str(offer.id)]
            if (
                offer.revision != row["revision"]
                or (str(offer.product_id) if offer.product_id else None) != row["product_id"]
            ):
                raise Conflict("Карточки изменились после проверки. Загрузите файл заново")
        products = list(
            tx.scalars(
                select(Product)
                .where(Product.id.in_([UUID(v) for v in plan["products"]]))
                .order_by(Product.id)
                .with_for_update()
            )
        )
        if len(products) != len(plan["products"]) or any(
            p.revision != plan["products"][str(p.id)] or p.merged_into_id for p in products
        ):
            raise Conflict("Товары или составы изменились после проверки. Загрузите файл заново")

    def _perform(self, tx, plan):
        self._validate(tx, plan)
        results = []
        for op in plan["operations"]:
            cards, _ = self._cards(tx, [UUID(v) for v in op["ids"]])
            entries = [self._snapshot(cards[key]) for key in op["ids"]]
            for row in entries:
                row["id"] = UUID(row["id"])
                if row["product_id"]:
                    row["product_id"] = UUID(row["product_id"])
            try:
                result = self.warehouse._link_in(tx, entries=entries, main_offer_id=UUID(op["main"]))
                tx.flush()
            except DomainError as error:
                raise DomainError(f"Группа {op['group']}: {error}") from error
            results.append(result["id"])
        return {"type": "matching_table", "ok": True, "changed_groups": len(results), "products": results}

    def preview(self, actor, data):
        self._authorize(actor)
        rows, errors = xlsx.read(data)
        with self.db.transaction(actor) as tx:
            lock(tx)
            Identity.require_manager(tx, actor)
            plan, result = self._plan(tx, rows, errors)
            if not result["errors"] and plan["operations"]:
                with tx.begin_nested() as savepoint:
                    try:
                        self._perform(tx, plan)
                    except DomainError as error:
                        result["errors"].append({"row": None, "message": str(error)})
                    except IntegrityError:
                        result["errors"].append(
                            {
                                "row": None,
                                "message": "Конфликт данных при сопоставлении. Проверьте группы вручную",
                            }
                        )
                    finally:
                        savepoint.rollback()
        plan["file_sha256"] = hashlib.sha256(data).hexdigest()
        return result, plan if not result["errors"] and result["changed"] else None

    def apply(self, actor, command_id, plan):
        self._authorize(actor)
        if not plan or not plan.get("operations") or len(plan["operations"]) > xlsx.MAX_GROUPS:
            raise DomainError("Сначала проверьте таблицу")
        return self.warehouse._write(
            actor, command_id, "linked_table", plan, lambda tx: self._perform(tx, plan)
        )

    def result(self, actor, command_id):
        self._authorize(actor)
        with self.db.transaction(actor) as tx:
            lock(tx, shared=True)
            Identity.require_manager(tx, actor)
            row = tx.get(CatalogCommand, command_id)
            if not row or row.actor_id != actor.id or row.outcome.get("type") != "matching_table":
                raise NotFound("Результат загрузки не найден")
            return row.outcome
