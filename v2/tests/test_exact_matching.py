"""Exact article/barcode suggestions must not create false or transitive matches."""

from uuid import uuid4

import pytest
from pydantic import SecretStr
from test_catalog import setup_catalog as setup_catalog  # noqa: F401
from test_warehouse import warehouse as warehouse  # noqa: F401

from pack_v2.modules.catalog.models import Offer, OfferCode


@pytest.fixture
def cabinets(setup_catalog, owner):
    _, connections, first, _ = setup_catalog
    return [first] + [
        connections.create(owner, f"Кабинет {n}", str(700 + n), SecretStr("test-key")) for n in (1, 2)
    ]


def card(tx, cabinet, article, codes=(), *, archived=False, present=True, kind="other"):
    offer = Offer(
        id=uuid4(),
        account_id=cabinet,
        name=f"Товар {article}",
        article=article,
        archived=archived,
        source_present=present,
    )
    tx.add(offer)
    tx.flush()
    tx.add_all(OfferCode(offer_id=offer.id, value=code, kind=kind, origin="marketplace") for code in codes)
    return str(offer.id)


@pytest.mark.parametrize(
    "articles,codes,expected",
    [
        (("STRICT", "STRICT"), (["01234567890524"], ["01234567890524"]), ("STRICT", "01234567890524")),
        (("STRICT", "STRICT"), (["one"], ["two"]), ("STRICT", None)),
        (("STRICT", "STRICT-2"), (["one"], ["one"]), (None, "one")),
        (("STRICT", "strict"), (["one"], ["two"]), None),
        (("STRICT", " STRICT "), (["one"], ["two"]), None),
        ((None, None), (["one"], ["one"]), (None, "one")),
        ((" ", " "), (["one"], ["two"]), None),
        (("STRICT", "STRICT"), ([], []), ("STRICT", None)),
        (("STRICT", "STRICT-2"), ([""], [""]), None),
        (("STRICT", "STRICT-2"), (["code"], ["CODE"]), None),
        (("STRICT", "STRICT-2"), (["04660291070982"], ["4660291070982"]), None),
        (("STRICT", "STRICT-2"), (["OZN123"], ["OZN123"]), None),
        (("STRICT", "STRICT-2"), (["MRKT123"], ["MRKT123"]), None),
        (("STRICT", "STRICT"), (["OZN123"], ["OZN123"]), ("STRICT", None)),
        (("STRICT", "STRICT"), (["shared", "OZN1"], ["shared", "MRKT2"]), ("STRICT", "shared")),
    ],
)
def test_either_exact_nonempty_identifier_is_enough(
    warehouse, cabinets, owner, db, articles, codes, expected
):
    with db.transaction() as tx:
        for account, article, values in zip(cabinets, articles, codes, strict=False):
            card(tx, account, article, values)
    result = warehouse.matches(owner)
    assert result["total"] == int(expected is not None)
    if expected:
        group = result["items"][0]
        assert (group["article"], group["barcode"]) == expected
        assert len(group["cards"]) == 2
    assert warehouse.listing(owner, link_state="linked")["total"] == 0


@pytest.mark.parametrize("options", [{"archived": True}, {"present": False}, {"kind": "marketplace"}])
def test_inactive_missing_or_service_only_card_cannot_match_on_barcode(
    warehouse, cabinets, owner, db, options
):
    with db.transaction() as tx:
        card(tx, cabinets[0], "STRICT", ["shared"])
        card(tx, cabinets[1], "DIFFERENT", ["shared"], **options)
    assert warehouse.matches(owner)["total"] == 0


def test_deduplicates_identical_groups_without_pulling_in_an_unmatched_card(warehouse, cabinets, owner, db):
    with db.transaction() as tx:
        first = card(tx, cabinets[0], "STRICT", ["shared", "other-shared", "OZN1"])
        second = card(tx, cabinets[1], "STRICT", ["shared", "other-shared", "MRKT2"])
        card(tx, cabinets[2], "NOT-MATCHED", ["unrelated"])
    result = warehouse.matches(owner)
    assert result["total"] == 1
    assert {c["id"] for c in result["items"][0]["cards"]} == {first, second}
    assert warehouse.matches(owner, account_ids=(cabinets[2],))["total"] == 0
    assert warehouse.matches(owner, query="unrelated")["total"] == 0
    assert warehouse.matches(owner, query="shared")["total"] == 1


def test_shared_intermediate_card_never_combines_two_different_barcodes(warehouse, cabinets, owner, db):
    with db.transaction() as tx:
        a = card(tx, cabinets[0], "STRICT", ["one"])
        b = card(tx, cabinets[1], "BRIDGE", ["one", "two"])
        c = card(tx, cabinets[2], "OTHER", ["two"])
    result = warehouse.matches(owner)
    assert result["total"] == 2
    assert {frozenset(c["id"] for c in g["cards"]) for g in result["items"]} == {
        frozenset((a, b)),
        frozenset((b, c)),
    }
    assert len({g["key"] for g in result["items"]}) == 2


def test_article_exclusion_also_hides_its_cards_from_barcode_proposals(warehouse, cabinets, owner, db):
    with db.transaction() as tx:
        card(tx, cabinets[0], "STRICT", ["shared"])
        card(tx, cabinets[1], "DIFFERENT", ["shared"])
    assert warehouse.matches(owner)["total"] == 1
    warehouse.skip(owner, uuid4(), "STRICT")
    assert warehouse.matches(owner)["total"] == 0
    warehouse.skip(owner, uuid4(), "STRICT", undo=True)
    assert warehouse.matches(owner)["total"] == 1


def test_exact_groups_are_counted_and_paginated_before_loading_cards(warehouse, cabinets, owner, db):
    with db.transaction() as tx:
        for n in range(32):
            for cabinet in cabinets[:2]:
                card(tx, cabinet, f"STRICT-{n:02}", [f"barcode-{n}", f"alternate-{n}"])
    first, second = warehouse.matches(owner), warehouse.matches(owner, page=2)
    assert first["total"] == second["total"] == 32
    assert first["pages"] == 2 and len(first["items"]) == 30 and len(second["items"]) == 2
    assert {g["key"] for g in first["items"]}.isdisjoint(g["key"] for g in second["items"])


def test_background_exact_matching_without_transitive_links(setup_catalog, cabinets, db):
    from sqlalchemy import select

    from pack_v2.modules.catalog.auto_match import request_matching

    catalog = setup_catalog[0]
    a, b, c = cabinets
    with db.transaction() as tx:
        for cabinet, article, code in [
            (a, "A", "001"),
            (b, "A", "002"),
            (a, "B", "003"),
            (c, "C", "003"),
            (a, "D", "004"),
            (b, "D", "005"),
            (c, "E", "005"),
            (a, "F", "006"),
            (a, "F", "007"),
        ]:
            card(tx, cabinet, article, [code])
        request_matching(tx)
    for _ in range(2):
        catalog.suppliers.schedule()
        with db.transaction() as tx:
            ids = dict(
                tx.execute(
                    select(OfferCode.value, Offer.product_id).join(Offer, Offer.id == OfferCode.offer_id)
                ).all()
            )
            assert ids["001"] and ids["001"] == ids["002"]
            assert ids["003"] and ids["003"] != ids["001"]
            assert not any(ids[k] for k in ("004", "005", "006", "007"))
            request_matching(tx)
