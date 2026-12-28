from uuid import UUID

from sqlalchemy import select

from pack_v2.infrastructure.database import Database
from pack_v2.infrastructure.jobs import ClaimedJob
from pack_v2.integrations.public import AccountSync, Connections, ReadError, SyncView
from pack_v2.modules.identity.public import Principal
from pack_v2.shared.errors import DomainError
from pack_v2.shared.product_codes import variants

from . import repository as store
from .contracts import CatalogPage
from .locking import lock
from .models import CatalogSync, Offer, OfferCode, Product, ProductCode, ProductComponent
from .recipes import snapshots
from .warehouse import Warehouse


class Catalog:
    @staticmethod
    def import_guard(tx):
        if tx.scalar(select(Offer.id).limit(1)):
            raise DomainError("Для переноса нужен пустой каталог v2")

    @staticmethod
    def import_legacy(tx, actor, accounts, products, links=(), sets=(), parts=(), skips=()):
        from .legacy import import_catalog

        return import_catalog(tx, actor, accounts, products, links, sets, parts, skips)

    def __init__(self, db: Database, connections: Connections):
        self.db, self.connections = db, connections
        from .suppliers import SupplierSync

        self.suppliers = SupplierSync(db, getattr(connections, "box", None))
        self.workspace = Warehouse(db, connections)
        self.sync = AccountSync(
            db,
            connections,
            CatalogSync,
            kind="catalog.sync",
            dataset="catalog",
            section="products",
            complete=lambda tx, run: store.complete(tx, run.account_id, run.id),
        )

    def list_offers(
        self,
        actor: Principal,
        *,
        account_id: UUID | None = None,
        query: str = "",
        state: str = "all",
        page: int = 1,
    ) -> CatalogPage:
        actor.require("products")
        if (
            state not in {"all", "active", "archived", "missing"}
            or not 1 <= page <= 10000
            or len(query) > 512
        ):
            raise DomainError("Проверьте фильтры каталога")
        with self.db.transaction(actor) as tx:
            return store.listing(tx, account_id=account_id, query=query.strip(), state=state, page=page)

    @staticmethod
    def purchase_lookup(tx, account_id):
        from .suppliers import purchase_lookup

        return purchase_lookup(tx, account_id)

    @staticmethod
    def commerce_price_lookup(tx, account_id):
        from .suppliers import commerce_price_lookup

        return commerce_price_lookup(tx, account_id)

    @staticmethod
    def product_skus(tx, account_id):
        from sqlalchemy import func
        from sqlalchemy.orm import aliased

        from .models import OfferRef

        sku = aliased(OfferRef)
        return dict(
            tx.execute(
                select(OfferRef.value, func.min(sku.value))
                .join_from(OfferRef, sku, sku.offer_id == OfferRef.offer_id)
                .where(
                    OfferRef.account_id == account_id,
                    sku.account_id == account_id,
                    OfferRef.kind == "product_id",
                    sku.kind == "sku",
                    sku.value.op("~")("^[1-9][0-9]{0,19}$"),
                )
                .group_by(OfferRef.value)
                .having(func.count() == 1)
            ).all()
        )

    @staticmethod
    def product_names(tx, account_id):
        from .models import OfferRef

        return dict(
            tx.execute(
                select(OfferRef.value, Offer.name)
                .join(Offer, Offer.id == OfferRef.offer_id)
                .where(OfferRef.account_id == account_id, OfferRef.kind == "product_id")
            ).all()
        )

    @staticmethod
    def match_offers(tx, account_id, groups):
        """Backend port for other modules; immutable marketplace identities take precedence."""
        return store.matching(tx, account_id, groups)

    @staticmethod
    def cards(tx, account_id, ids):
        query = select(Offer).where(Offer.id.in_(ids))
        if account_id:
            query = query.where(Offer.account_id == account_id)
        rows = tx.scalars(query).all()
        return {r.id: r for r in store.views(tx, rows)}

    @staticmethod
    def code_offers(tx, code, account_id=None):
        query = (
            select(OfferCode.offer_id)
            .join(Offer, Offer.id == OfferCode.offer_id)
            .where(OfferCode.value.in_(variants(code)))
        )
        if account_id:
            query = query.where(Offer.account_id == account_id)
        return set(tx.scalars(query))

    @staticmethod
    def packing_cards(tx, ids):
        """Current scan codes from the offer and explicitly linked warehouse product."""
        lock(tx, shared=True)
        rows = list(tx.scalars(select(Offer).where(Offer.id.in_(ids))))
        cards = {r.id: r for r in store.views(tx, rows)}
        product_ids = {r.product_id for r in rows if r.product_id}
        codes = {}
        gtins = {}
        own_gtins = {}
        for code in tx.scalars(
            select(OfferCode).where(OfferCode.offer_id.in_(ids), OfferCode.kind == "gtin")
        ):
            own_gtins.setdefault(code.offer_id, set()).add(code.value)
        for code in tx.scalars(select(ProductCode).where(ProductCode.product_id.in_(product_ids))):
            codes.setdefault(code.product_id, set()).add(code.value)
            if code.kind == "gtin":
                gtins.setdefault(code.product_id, set()).add(code.value)
        siblings = {
            r.id: r.product_id for r in tx.scalars(select(Offer).where(Offer.product_id.in_(product_ids)))
        }
        for code in tx.scalars(select(OfferCode).where(OfferCode.offer_id.in_(siblings))):
            codes.setdefault(siblings[code.offer_id], set()).add(code.value)
            if code.kind == "gtin":
                gtins.setdefault(siblings[code.offer_id], set()).add(code.value)
        recipes = snapshots(tx, product_ids)
        return {
            r.id: {
                "card": cards[r.id],
                "codes": tuple(sorted(set(cards[r.id].codes) | codes.get(r.product_id, set()))),
                "has_components": recipes.get(r.product_id, {}).get("has_components", False),
                "recipe": recipes.get(r.product_id, {}),
                "marking_declared": r.marking_declared is True,
                "gtins": tuple(sorted(own_gtins.get(r.id, set()) | gtins.get(r.product_id, set()))),
            }
            for r in rows
        }

    @staticmethod
    def packing_code_offers(tx, code, account_id=None):
        lock(tx, shared=True)
        direct = Catalog.code_offers(tx, code, account_id)
        product_ids = (
            select(ProductCode.product_id)
            .where(ProductCode.value.in_(variants(code)))
            .union(
                select(Offer.product_id)
                .join(OfferCode, OfferCode.offer_id == Offer.id)
                .where(OfferCode.value.in_(variants(code)), Offer.product_id.is_not(None))
            )
        )
        query = select(Offer.id).where(Offer.product_id.in_(product_ids))
        if account_id:
            query = query.where(Offer.account_id == account_id)
        matched = direct | set(tx.scalars(query))
        parent_ids = (
            select(ProductComponent.product_id)
            .join(Product, Product.id == ProductComponent.product_id)
            .where(
                ProductComponent.component_id.in_(product_ids),
                Product.composition_kind == "set",
                Product.composition_active.is_(True),
            )
        )
        parents = select(Offer.id).where(Offer.product_id.in_(parent_ids))
        if account_id:
            parents = parents.where(Offer.account_id == account_id)
        return matched | set(tx.scalars(parents))

    @staticmethod
    def print_codes(tx, offer_ids, prefix):
        """Prefer this offer's marketplace code; warehouse fallback excludes OZN/MRKT."""
        lock(tx, shared=True)
        offers = list(tx.scalars(select(Offer).where(Offer.id.in_(offer_ids))))
        own, fallback = {}, {}
        products = {o.product_id for o in offers if o.product_id}

        def printable(value):
            return bool(value) and len(value) <= 200 and all(32 <= ord(c) <= 126 for c in value)

        for code in tx.scalars(
            select(OfferCode).where(OfferCode.offer_id.in_(offer_ids)).order_by(OfferCode.value)
        ):
            if printable(code.value):
                own.setdefault(code.offer_id, []).append(code.value)
        for code in tx.scalars(
            select(ProductCode).where(ProductCode.product_id.in_(products)).order_by(ProductCode.value)
        ):
            if printable(code.value) and not code.value.upper().startswith(("OZN", "MRKT")):
                fallback.setdefault(code.product_id, []).append(code.value)
        from .models import Product

        main_offers = dict(
            tx.execute(select(Product.id, Product.main_offer_id).where(Product.id.in_(products))).all()
        )
        linked_codes = list(
            tx.execute(
                select(OfferCode, Offer.product_id, Offer.id)
                .join(Offer, Offer.id == OfferCode.offer_id)
                .where(Offer.product_id.in_(products))
            )
        )
        linked_codes.sort(key=lambda entry: (entry[2] != main_offers.get(entry[1]), entry[0].value))
        for code, product_id, _ in linked_codes:
            if printable(code.value) and not code.value.upper().startswith(("OZN", "MRKT")):
                fallback.setdefault(product_id, []).append(code.value)
        result = {}
        for offer in offers:
            codes = own.get(offer.id, [])
            if not prefix:
                codes = [c for c in codes if not c.upper().startswith(("OZN", "MRKT"))]
            selected = next((c for c in codes if c.upper().startswith(prefix)), None)
            result[offer.id] = selected or next(iter(codes or fallback.get(offer.product_id, [])), None)
        return result

    def sync_status(self, actor: Principal) -> list[SyncView]:
        return self.sync.sync_status(actor)

    def request_sync(self, actor: Principal, account_id: UUID | None = None) -> list[UUID]:
        return self.sync.request_sync(actor, account_id)

    def schedule(self, minutes: int) -> None:
        self.sync.schedule(minutes)

    def perform(self, job: ClaimedJob) -> None:
        self.sync.perform(job, self._read)

    def _read(self, context, reader):
        from pack_v2.integrations.balances import CatalogBalances

        from .models import CommerceSettings

        with self.db.transaction() as tx:
            cfg = tx.scalar(
                select(CommerceSettings.id)
                .where(CommerceSettings.config["enabled"].astext == "true")
                .limit(1)
            )
            balances = CatalogBalances() if cfg else None
        final = False
        for page in reader.iter_catalog():
            if final:
                raise ReadError("invalid_response")
            if balances:
                page = balances.read(reader, page)
            context.page(page, lambda tx, run, items: store.apply_page(tx, run.account_id, run.id, items))
            final = page.is_last
        if not final:
            raise ReadError("incomplete")


__all__ = ["Catalog", "CatalogPage", "SyncView"]
