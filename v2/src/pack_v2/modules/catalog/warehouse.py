"""Local product editing and explicit links; no marketplace writes."""

import hashlib
import json
from uuid import UUID, uuid4

from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError

from pack_v2.infrastructure.error_events import record_error
from pack_v2.infrastructure.models import AuditEvent
from pack_v2.modules.identity.public import Identity
from pack_v2.shared.errors import Conflict, DomainError, NotFound

from . import warehouse_queries as queries
from .auto_match import request_matching
from .locking import lock
from .models import (
    CatalogCommand,
    CommerceItem,
    LinkSkip,
    Offer,
    OfferCode,
    Product,
    ProductCode,
    ProductComponent,
    SupplierLine,
    SupplyArchive,
)


def clean(value, maximum, *, required=False):
    value = str(value or "").strip()
    if len(value) > maximum or any(ord(c) < 32 or 0xD800 <= ord(c) <= 0xDFFF for c in value):
        raise DomainError("Проверьте длину и символы в данных товара")
    if required and not value:
        raise DomainError("Укажите название товара")
    return value


def own_code(value):
    value = clean(value, 200, required=True)
    if value.upper().startswith(("OZN", "MRKT")):
        raise DomainError("Коды OZN/MRKT загружаются из карточек площадки. Укажите свой товарный ШК")
    if value.startswith(("01", "]d2", "(01)")) and len(value) > 20:
        raise DomainError("Честный знак не является товарным штрихкодом")
    return value


def move_manual_archive(tx, prior_ids, target):
    moved = tx.execute(
        delete(SupplyArchive).where(SupplyArchive.target.in_(prior_ids), ~SupplyArchive.automatic)
    )
    if moved.rowcount:
        tx.execute(
            insert(SupplyArchive)
            .values(target=target, automatic=False)
            .on_conflict_do_update(index_elements=[SupplyArchive.target], set_={"automatic": False})
        )


class Warehouse:
    def __init__(self, db, connections):
        self.db, self.connections = db, connections
        from .matching_table import MatchingTable

        self.matching_table = MatchingTable(self)

    def _write(self, actor, command_id, action, payload, operation):
        actor.require("settings")
        fingerprint = hashlib.sha256(
            json.dumps([action, payload], default=str, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        try:
            with self.db.transaction(actor) as tx:
                lock(tx)
                Identity.require_manager(tx, actor)
                previous = tx.get(CatalogCommand, command_id)
                if previous:
                    if previous.actor_id != actor.id or previous.fingerprint != fingerprint:
                        raise Conflict("Этот запрос уже использован для другого изменения")
                    return previous.outcome
                outcome = operation(tx)
                request_matching(tx)
                tx.add(
                    CatalogCommand(
                        command_id=command_id, actor_id=actor.id, fingerprint=fingerprint, outcome=outcome
                    )
                )
                tx.add(
                    AuditEvent(
                        actor_id=actor.id,
                        kind="catalog_" + action,
                        subject_id=UUID(outcome["id"]) if outcome.get("id") else None,
                        details={
                            "action": action,
                            "product_id": outcome.get("id"),
                            **(
                                {
                                    "groups": outcome["changed_groups"],
                                    "command_id": str(command_id),
                                    "file_sha256": payload["file_sha256"],
                                }
                                if action == "linked_table"
                                else {}
                            ),
                            "message": {
                                "saved": "Карточка товара сохранена",
                                "linked": "Карточки сопоставлены",
                                "linked_table": "Сопоставления загружены из таблицы",
                                "unlinked": "Карточки отвязаны",
                                "composition": "Состав товара изменён",
                                "skip": "Предложение сопоставления изменено",
                            }[action],
                        },
                    )
                )
                tx.flush()
                return outcome
        except (DomainError, IntegrityError) as error:
            message = (
                str(error)
                if isinstance(error, DomainError)
                else "Данные товара изменились или код уже используется. Обновите страницу"
            )
            record_error(
                self.db,
                "catalog_" + action,
                {"ok": False, "message": message},
                actor_id=actor.id,
                command_id=command_id,
            )
            if isinstance(error, DomainError):
                raise
            raise Conflict(message) from error

    @staticmethod
    def _product(tx, product_id, revision=None):
        p = tx.get(Product, product_id, with_for_update=True)
        if not p or p.merged_into_id:
            raise NotFound("Товар не найден или объединён с другим товаром")
        if revision is not None and p.revision != revision:
            raise Conflict("Товар изменён другим сотрудником. Обновите страницу")
        return p

    def detail(self, actor, product_id):
        actor.require("products")
        with self.db.transaction(actor) as tx:
            lock(tx, shared=True)
            return queries.detail(tx, product_id)

    def totals(self, actor, *, account_ids=(), commerce_source=None):
        actor.require("products")
        if len(account_ids) > 100:
            raise DomainError("Проверьте фильтры каталога")
        with self.db.transaction(actor) as tx:
            lock(tx, shared=True)
            return queries.totals(tx, account_ids=account_ids, commerce_source=commerce_source)

    def listing(
        self,
        actor,
        *,
        query="",
        account_ids=(),
        state="all",
        kind="all",
        page=1,
        size=30,
        link_state="all",
        commerce_source=None,
    ):
        actor.require("products")
        if (
            state not in ("all", "active", "archived", "missing")
            or kind not in ("all", "ordinary", "set", "kit", "composed")
            or not 1 <= page <= 10000
            or len(query) > 512
            or len(account_ids) > 100
            or link_state not in ("all", "linked", "unlinked")
        ):
            raise DomainError("Проверьте фильтры каталога")
        with self.db.transaction(actor) as tx:
            lock(tx, shared=True)
            from .commerce import enrich

            result = queries.listing(
                tx,
                query=query.strip(),
                account_ids=account_ids,
                state=state,
                kind=kind,
                page=page,
                size=size,
                link_state=link_state,
                commerce_source=commerce_source,
            )
            enrich(tx, result["items"], actor, account_ids, source_id=commerce_source or 0)
            return result

    def offer(self, actor, offer_id):
        actor.require("products")
        with self.db.transaction(actor) as tx:
            lock(tx, shared=True)
            o = tx.get(Offer, offer_id)
            if not o:
                raise NotFound("Карточка не найдена")
            products = [tx.get(Product, o.product_id)] if o.product_id else []
            return queries.rows(tx, products, [o])[1][o.id]

    def find_offers(self, actor, query="", account_ids=(), page=1):
        actor.require("products")
        if len(query) > 512 or len(account_ids) > 100 or not 1 <= page <= 10000:
            raise DomainError("Проверьте поиск карточек")
        with self.db.transaction(actor) as tx:
            lock(tx, shared=True)
            cond = queries.conditions(query.strip(), account_ids, "all")
            total = tx.scalar(select(func.count()).select_from(Offer).where(*cond))
            offers = list(
                tx.scalars(
                    select(Offer)
                    .where(*cond)
                    .order_by(Offer.name, Offer.id)
                    .offset((page - 1) * 30)
                    .limit(30)
                )
            )
            products = list(
                tx.scalars(
                    select(Product).where(Product.id.in_({o.product_id for o in offers if o.product_id}))
                )
            )
            cards = queries.rows(tx, products, offers)[1]
            return {
                "items": [cards[o.id] for o in offers],
                "total": total,
                "page": page,
                "pages": max(1, (total + 29) // 30),
            }

    def matches(self, actor, *, account_ids=(), query="", view="new", page=1, size=30):
        actor.require("products")
        if (
            view not in ("new", "linked", "skipped")
            or len(query) > 512
            or not 1 <= page <= 10000
            or len(account_ids) > 100
        ):
            raise DomainError("Проверьте фильтры сопоставления")
        with self.db.transaction(actor) as tx:
            lock(tx, shared=True)
            if view == "linked":
                # Same paginated grouped catalogue, restricted to linked warehouse rows.
                result = queries.listing(
                    tx, query=query, account_ids=account_ids, page=page, size=size, linked_only=True
                )
                return result
            return queries.suggestions(
                tx, account_ids=account_ids, query=query.strip(), view=view, page=page, size=size
            )

    @staticmethod
    def _codes(tx, product, values):
        values = list(dict.fromkeys(own_code(v) for v in values))
        if len(values) > 50:
            raise DomainError("Для товара можно добавить до 50 собственных ШК")
        other = tx.scalar(
            select(ProductCode.product_id)
            .where(ProductCode.value.in_(values), ProductCode.product_id != product.id)
            .limit(1)
        )
        foreign_offer = tx.scalar(
            select(Offer.id)
            .join(OfferCode, OfferCode.offer_id == Offer.id)
            .where(
                OfferCode.value.in_(values), (Offer.product_id.is_(None) | (Offer.product_id != product.id))
            )
            .limit(1)
        )
        if other or foreign_offer:
            raise Conflict("Свой штрихкод уже относится к другому товару. Сначала проверьте сопоставление")
        kinds = {
            c.value: c.kind
            for c in tx.scalars(select(ProductCode).where(ProductCode.product_id == product.id))
        }
        tx.execute(delete(ProductCode).where(ProductCode.product_id == product.id))
        tx.add_all(
            ProductCode(product_id=product.id, kind=kinds.get(v, "barcode"), value=v, origin="manual")
            for v in values
        )

    def save(
        self,
        actor,
        command_id,
        *,
        product_id=None,
        revision=None,
        name="",
        article="",
        use_source_name=False,
        use_source_article=False,
        archived=False,
        codes=(),
        main_offer_id=None,
        offer_id=None,
        offer_revision=None,
    ):
        name, article = clean(name, 500), clean(article, 200)
        if product_id and revision is None:
            raise DomainError("Не указана версия товара")
        payload = locals().copy()
        payload.pop("self")
        payload.pop("actor")

        def operation(tx):
            p = (
                self._product(tx, product_id, revision)
                if product_id
                else Product(id=uuid4(), name=name, article=article or None)
            )
            if not product_id and offer_id:
                source = tx.get(Offer, offer_id, with_for_update=True)
                if not source or source.revision != offer_revision or source.product_id:
                    raise Conflict("Карточка или её сопоставление изменились. Обновите страницу")
                p.name, p.article = source.name, (source.article or "")[:200] or None
                tx.add(p)
                tx.flush()
                move_manual_archive(tx, [source.id], p.id)
                source.product_id = p.id
                tx.execute(update(SupplierLine).where(SupplierLine.target == source.id).values(target=p.id))
                p.main_offer_id = source.id
            if main_offer_id:
                source = tx.get(Offer, main_offer_id)
                if not source or source.product_id != p.id:
                    raise DomainError("Основная карточка должна входить в этот товар")
                p.main_offer_id = main_offer_id
            if (
                use_source_name
                and not p.main_offer_id
                or not name
                and not (use_source_name and p.main_offer_id)
            ):
                raise DomainError("Укажите название или выберите основную карточку")
            if use_source_article and not p.main_offer_id:
                raise DomainError("Для артикула площадки нужна основная карточка")
            if not product_id:
                tx.add(p)
                tx.flush()
            p.name, p.article = name or p.name, article or None
            p.use_source_name, p.use_source_article, p.archived = (
                use_source_name,
                use_source_article,
                archived,
            )
            self._codes(tx, p, codes)
            p.revision += 1
            return {"id": str(p.id), "revision": p.revision}

        return self._write(actor, command_id, "saved", payload, operation)

    def link(
        self,
        actor,
        command_id,
        *,
        entries,
        main_offer_id,
        product_id=None,
        revision=None,
        composition_from=None,
    ):
        if not 1 <= len(entries) <= 100 or len({e["id"] for e in entries}) != len(entries):
            raise DomainError("Выберите от 1 до 100 разных карточек")
        if product_id and revision is None:
            raise DomainError("Не указана версия товара")
        payload = {
            "entries": entries,
            "main": main_offer_id,
            "product": product_id,
            "revision": revision,
            "composition_from": composition_from,
        }

        return self._write(
            actor,
            command_id,
            "linked",
            payload,
            lambda tx: self._link_in(
                tx,
                entries=entries,
                main_offer_id=main_offer_id,
                product_id=product_id,
                revision=revision,
                composition_from=composition_from,
            ),
        )

    def _link_in(self, tx, *, entries, main_offer_id, product_id=None, revision=None, composition_from=None):
        if not 1 <= len(entries) <= 100 or len({e["id"] for e in entries}) != len(entries):
            raise DomainError("Выберите от 1 до 100 разных карточек")
        if product_id and revision is None:
            raise DomainError("Не указана версия товара")
        selected = list(
            tx.scalars(
                select(Offer)
                .where(Offer.id.in_([e["id"] for e in entries]))
                .order_by(Offer.id)
                .with_for_update()
            )
        )
        if len(selected) != len(entries):
            raise NotFound("Карточка площадки не найдена")
        expected = {UUID(str(e["id"])): e for e in entries}
        for o in selected:
            e = expected[o.id]
            if o.revision != e["revision"] or (str(o.product_id) if o.product_id else None) != (
                str(e["product_id"]) if e.get("product_id") else None
            ):
                raise Conflict("Карточка или её сопоставление изменились. Обновите список")
        source_ids = {o.product_id for o in selected if o.product_id}
        if product_id:
            target = self._product(tx, product_id, revision)
            source_ids.add(target.id)
        else:
            target = None
        products = {
            p.id: p
            for p in tx.scalars(
                select(Product).where(Product.id.in_(source_ids)).order_by(Product.id).with_for_update()
            )
        }
        for o in selected:
            if o.product_id and expected[o.id].get("product_revision") != products[o.product_id].revision:
                raise Conflict("Сопоставленный товар изменился. Обновите список")
        members = list(tx.scalars(select(Offer).where(Offer.product_id.in_(source_ids)).with_for_update()))
        members = {o.id: o for o in members + selected}
        main = members.get(main_offer_id)
        if not main:
            raise DomainError("Основная карточка должна входить в сопоставление")
        recipes = [
            p
            for p in products.values()
            if tx.scalar(
                select(ProductComponent.part_key).where(ProductComponent.product_id == p.id).limit(1)
            )
        ]
        if len(recipes) > 1 and composition_from not in {p.id for p in recipes}:
            raise Conflict("У товаров разные составы. Явно выберите, чей состав сохранить")
        recipe = next((p for p in recipes if p.id == composition_from), recipes[0] if recipes else None)
        if target is None:
            target = products.get(main.product_id)
            if target is None:
                target = Product(
                    id=uuid4(),
                    name=main.name,
                    article=(main.article or "")[:200] or None,
                    use_source_name=True,
                    use_source_article=True,
                )
                tx.add(target)
                tx.flush()
        target.main_offer_id = None
        # Preserve exactly one chosen recipe; no implicit destructive choice.
        parts = (
            list(tx.scalars(select(ProductComponent).where(ProductComponent.product_id == recipe.id)))
            if recipe
            else []
        )
        if any(r.component_id in source_ids | {target.id} for r in parts):
            raise Conflict("Объединение создаёт состав из самого себя. Исправьте состав перед сопоставлением")
        own = list(tx.scalars(select(ProductCode).where(ProductCode.product_id.in_(source_ids))))
        all_codes = list(dict.fromkeys(r.value for r in own))
        code_kinds = {r.value: r.kind for r in own}
        if len(all_codes) > 50:
            raise Conflict("После объединения будет больше 50 собственных ШК")
        for p in products.values():
            p.main_offer_id = None
        tx.flush()
        tx.execute(delete(ProductCode).where(ProductCode.product_id.in_(source_ids)))
        snapshots = [(r.part_key, r.component_id, r.quantity, r.position) for r in parts]
        tx.execute(delete(ProductComponent).where(ProductComponent.product_id.in_(source_ids | {target.id})))
        if recipe:
            target.composition_kind, target.composition_active = (
                recipe.composition_kind,
                recipe.composition_active,
            )
            tx.add_all(
                ProductComponent(product_id=target.id, part_key=k, component_id=c, quantity=q, position=pos)
                for k, c, q, pos in snapshots
            )
        if target.composition_active and tx.scalar(
            select(ProductComponent.product_id)
            .where(ProductComponent.component_id.in_(source_ids | {target.id}))
            .limit(1)
        ):
            raise Conflict(
                "Объединение создаст вложенный состав. Сначала измените составы, где используется товар"
            )
        # Replace references in other recipes and combine duplicate component quantities.
        parent_ids = set(
            tx.scalars(
                select(ProductComponent.product_id).where(
                    ProductComponent.component_id.in_(source_ids - {target.id})
                )
            )
        )
        for parent_id in parent_ids:
            parent = self._product(tx, parent_id)
            if parent_id == target.id:
                raise Conflict("Сопоставление создаёт цикл в составе")
            affected = list(
                tx.scalars(
                    select(ProductComponent).where(
                        ProductComponent.product_id == parent_id,
                        ProductComponent.component_id.in_(source_ids | {target.id}),
                    )
                )
            )
            qty = sum(r.quantity for r in affected)
            if qty > 1000:
                raise Conflict("После объединения количество компонента превышает 1000")
            position = min(r.position for r in affected)
            for r in affected:
                tx.delete(r)
            tx.flush()
            tx.add(
                ProductComponent(
                    product_id=parent_id,
                    part_key=target.id.hex,
                    component_id=target.id,
                    quantity=qty,
                    position=position,
                )
            )
            parent.revision += 1
        prior_ids = (set(members) | set(products)) - {target.id}
        if prior_ids:
            move_manual_archive(tx, prior_ids, target.id)
            tx.execute(
                update(SupplierLine).where(SupplierLine.target.in_(prior_ids)).values(target=target.id)
            )
        for o in members.values():
            o.product_id = target.id
        for p in products.values():
            if p.id != target.id:
                tx.execute(
                    update(CommerceItem).where(CommerceItem.product_id == p.id).values(product_id=target.id)
                )
                p.merged_into_id = target.id
                p.archived = True
                p.revision += 1
        tx.flush()
        target.main_offer_id = main.id
        target.revision += 1
        tx.add_all(
            ProductCode(product_id=target.id, kind=code_kinds[v], value=v, origin="manual") for v in all_codes
        )
        return {"id": str(target.id), "revision": target.revision}

    def detach(self, actor, command_id, product_id, revision, *, offer_id=None):
        def operation(tx):
            p = self._product(tx, product_id, revision)
            members = list(tx.scalars(select(Offer).where(Offer.product_id == p.id).with_for_update()))
            chosen = [o for o in members if offer_id is None or o.id == offer_id]
            if not chosen:
                raise NotFound("Карточка не входит в сопоставление")
            # Group recipe remains with the warehouse product, never copied silently.
            current = queries.detail(tx, p.id)
            p.name, p.article = current["name"], current["article"]
            for o in chosen:
                o.product_id = None
                o.auto_match_disabled = True
            remaining = [o for o in members if o not in chosen]
            p.main_offer_id = next(
                (o.id for o in remaining if o.id == p.main_offer_id), remaining[0].id if remaining else None
            )
            if not remaining:
                p.use_source_name = p.use_source_article = False
            p.revision += 1
            return {"id": str(p.id), "revision": p.revision}

        return self._write(
            actor,
            command_id,
            "unlinked",
            {"product": product_id, "revision": revision, "offer": offer_id},
            operation,
        )

    def skip(self, actor, command_id, article, *, undo=False):
        article = clean(article, 256).lower()
        if not article:
            raise DomainError("Не указан артикул")

        def operation(tx):
            if undo:
                tx.execute(delete(LinkSkip).where(LinkSkip.article == article))
            elif not tx.get(LinkSkip, article):
                tx.add(LinkSkip(article=article, actor_id=actor.id))
            return {"article": article, "skipped": not undo}

        return self._write(actor, command_id, "skip", {"article": article, "undo": undo}, operation)

    def composition(self, actor, command_id, product_id, revision, *, kind, components, active=True):
        if kind not in ("ordinary", "set", "kit") or len(components) > 50:
            raise DomainError("Проверьте вид и состав товара: до 50 частей")

        def operation(tx):
            p = self._product(tx, product_id, revision)
            if (
                tx.scalar(
                    select(ProductComponent.product_id)
                    .join(Product, Product.id == ProductComponent.product_id)
                    .where(ProductComponent.component_id == p.id, Product.composition_active.is_(True))
                    .limit(1)
                )
                and active
                and kind != "ordinary"
            ):
                raise Conflict(
                    "Товар уже является частью другого состава. Вложенные составы не поддерживаются"
                )
            merged = {}
            for raw in components:
                quantity = raw["quantity"]
                if isinstance(quantity, bool) or not isinstance(quantity, int) or not 1 <= quantity <= 1000:
                    raise DomainError("Количество — целое число от 1 до 1000")
                component_id = raw.get("id")
                if component_id:
                    c = self._product(tx, component_id)
                    if raw.get("revision") is not None and c.revision != raw["revision"]:
                        raise Conflict("Компонент изменился. Обновите состав")
                else:
                    value = own_code(raw.get("code"))
                    existing = tx.scalar(select(ProductCode.product_id).where(ProductCode.value == value))
                    if existing:
                        c = self._product(tx, existing)
                    else:
                        if tx.scalar(select(OfferCode.offer_id).where(OfferCode.value == value).limit(1)):
                            raise Conflict(
                                "ШК найден в каталоге. Выберите этот товар вместо ручного компонента"
                            )
                        c = Product(id=uuid4(), name=clean(raw.get("name"), 500, required=True))
                        tx.add(c)
                        tx.flush()
                        self._codes(tx, c, [value])
                if c.id == p.id:
                    raise DomainError("Товар не может входить в собственный состав")
                if c.composition_active or tx.scalar(
                    select(ProductComponent.part_key).where(ProductComponent.product_id == c.id).limit(1)
                ):
                    raise DomainError("Вложенные наборы и комплекты не поддерживаются")
                if not queries.detail(tx, c.id)["codes"]:
                    raise DomainError("У компонента нет товарного штрихкода")
                merged[c.id] = merged.get(c.id, 0) + quantity
            if active and kind != "ordinary" and not merged:
                raise DomainError("Добавьте хотя бы одну часть или вложение")
            if sum(merged.values()) > 1000:
                raise DomainError("На единицу товара можно задать до 1000 частей")
            if kind == "ordinary" and merged:
                raise DomainError("Для обычного товара состав должен быть пустым")
            tx.execute(delete(ProductComponent).where(ProductComponent.product_id == p.id))
            tx.add_all(
                ProductComponent(product_id=p.id, part_key=c.hex, component_id=c, quantity=q, position=i)
                for i, (c, q) in enumerate(merged.items())
            )
            p.composition_kind, p.composition_active = kind, active and kind != "ordinary"
            p.revision += 1
            return {"id": str(p.id), "revision": p.revision}

        return self._write(
            actor,
            command_id,
            "composition",
            {
                "product": product_id,
                "revision": revision,
                "kind": kind,
                "components": components,
                "active": active,
            },
            operation,
        )
