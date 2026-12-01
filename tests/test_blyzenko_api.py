"""Offline unit tests and live public catalog smoke tests for blyzenko-api."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path

import psutil
import pytest

from blyzenko_api import (
    AsyncBlyzenkoClient,
    AuthRequiredError,
    BlyzenkoClient,
    CartCalcItem,
    SessionStore,
    normalize_phone,
)
from blyzenko_api.render import categories_to_html, products_to_html, products_to_markdown


SAMPLE_RAW = {
    "catalogSyncId": "sync-1",
    "catalog": [
        {
            "productId": "101",
            "cashDeskId": 1001,
            "name": "Молоко Галичина 2.5% 900г",
            "brandName": "Галичина",
            "categoryId": "87",
            "groupId": "15",
            "familyId": "379",
            "barCode": "4820000000101",
            "measurementUnit": "шт",
        },
        {
            "productId": "102",
            "cashDeskId": 1002,
            "name": "Сир кисломолочний 5%",
            "brandName": "Ферма",
            "categoryId": "89",
            "groupId": "15",
            "familyId": "380",
            "barCode": "4820000000102",
            "measurementUnit": "шт",
        },
    ],
    "storeCatalog": {
        "storeId": "206",
        "shopNumber": 123,
        "address": "Test Street 1",
        "groups": [
            {
                "groupId": "15",
                "name": "МОЛОЧНЕ",
                "categories": [
                    {
                        "categoryId": "87",
                        "name": "Молоко",
                        "families": [{"familyId": "379", "name": "Пастеризоване", "productIds": ["101"]}],
                    }
                ],
            }
        ],
        "products": [
            {
                "productId": "101",
                "storeId": "206",
                "price": 39.9,
                "regularPrice": 49.9,
                "availableQuantity": 12,
                "discount": {"amount": 39.9, "percent": 20.0},
                "groupId": "mongo-g",
                "categoryId": "mongo-c",
                "isAvailable": True,
            },
            {
                "productId": "102",
                "storeId": "206",
                "price": 62.0,
                "regularPrice": 62.0,
                "availableQuantity": 0,
                "isAvailable": False,
            },
        ],
    },
}


def test_normalize_phone_variants() -> None:
    assert normalize_phone("0731234567") == "+380731234567"
    assert normalize_phone("+38 (073) 123-45-67") == "+380731234567"
    assert normalize_phone("380731234567") == "+380731234567"
    with pytest.raises(ValueError):
        normalize_phone("12345")


def test_weighted_product_pricing() -> None:
    from blyzenko_api import Discount, Product

    fillet = Product(
        productId="w1",
        name="Філе Куряче ваг ~500г",
        measurementUnit="кг",
        multiplicityDelivery=0.5,
        weightNetto=0.5,
        price=137.495,
        regularPrice=34.499,
        discount=Discount(amount=27.499, amountPerKg=274.99, percent=20.29),
    )
    assert fillet.effective_price == 137.5
    assert fillet.price_per_kg == 274.99
    assert fillet.regular_step_price == 172.5
    assert fillet.discount_percent == 20.29


def test_catalog_merge_search_barcode_and_render(tmp_path: Path) -> None:
    store = SessionStore(tmp_path / "sess.json")
    client = BlyzenkoClient(session_store=store)
    parsed = client._parse_catalog_payload(SAMPLE_RAW, "guest")

    assert len(parsed.products) == 2
    milk = parsed.products[0]
    assert milk.effective_price == 39.9
    assert milk.discount_percent == 20.0

    # Category search matches both catalog categoryId ("87") and store categoryId
    hits = client._filter_and_score_products(parsed.products, query="молоко", category_id="87")
    assert len(hits) == 1
    assert hits[0].productId == "101"

    # In-stock filter excludes product 102
    all_in_stock = client._filter_and_score_products(parsed.products, query="", in_stock_only=True)
    assert [p.productId for p in all_in_stock] == ["101"]

    # Barcode index resolves cached item
    assert client._barcode_index["guest"]["4820000000101"].productId == "101"

    # Markdown & HTML formatters produce valid concise output
    md = products_to_markdown(hits, header="Milk")
    assert "Молоко Галичина" in md and "39.90 UAH" in md
    html_out = products_to_html(hits, title="Milk", store=parsed.store)
    assert "<!DOCTYPE html>" in html_out and "/product/101" in html_out
    cat_html = categories_to_html(parsed.groups, store=parsed.store)
    assert "/category/87" in cat_html


def test_auth_required_and_order_safety_guard(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("BLYZENKO_TOKEN", raising=False)
    store = SessionStore(tmp_path / "empty_sess.json")
    client = BlyzenkoClient(session_store=store)
    with pytest.raises(AuthRequiredError):
        client.get_stores()

    payload = client._build_calculate_payload(
        [CartCalcItem(productId="101", quantity=2, cashDeskId=1001, price=39.9)],
        store_id="206",
        delivery_action="self",
        bonuses_to_write_off=0,
    )
    assert payload["storeId"] == "206"
    assert payload["products"][0]["quantity"] == 2

    # Save & reload session roundtrip
    client.session.token = "tok-test"
    client.session.store_id = "206"
    store.save(client.session)
    reloaded = store.load()
    assert reloaded.token == "tok-test"
    assert json.loads((tmp_path / "empty_sess.json").read_text(encoding="utf-8"))["store_id"] == "206"


def test_create_order_requires_confirm_purchase(tmp_path: Path) -> None:
    async def _run() -> None:
        store = SessionStore(tmp_path / "s.json")
        async with AsyncBlyzenkoClient(session_store=store, token="fake") as client:
            with pytest.raises(ValueError, match="confirm_purchase=True"):
                await client.create_order({"storeId": "206"})

    asyncio.run(_run())


def test_verify_otp_sends_integer_confirm_and_saves_token(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = SessionStore(tmp_path / "otp_sess.json")
    client = BlyzenkoClient(session_store=store)
    captured: list[tuple[str, str, dict]] = []

    def fake_request(method: str, path: str, *, json_body=None, **kwargs):  # type: ignore[no-untyped-def]
        captured.append((method, path, json_body))
        if path == "/auth/check-phone":
            return {"exists": True}
        if path == "/auth/confirm":
            return {"deviceId": client.session.device_id}
        if path == "/auth/login-transition":
            assert isinstance(json_body["confirm"], int)
            return {"token": "jwt-xyz", "user": {"phone": "+380731234567"}}
        raise AssertionError(f"Unexpected path {path}")

    monkeypatch.setattr(client, "_request", fake_request)
    client.request_otp("0731234567")
    sess = client.verify_otp("6212")
    assert sess.token == "jwt-xyz"
    assert captured[-1][2]["confirm"] == 6212


def test_live_guest_catalog_and_low_memory(tmp_path: Path) -> None:
    store = SessionStore(tmp_path / "live_sess.json")
    with BlyzenkoClient(session_store=store) as client:
        cat = client.get_guest_catalog()
        assert len(cat.products) > 500
        milk = client.search_products("молоко", limit=5)
        assert len(milk) > 0
        promos = client.get_promo_products(limit=5)
        assert len(promos) > 0
        rss_mb = psutil.Process(os.getpid()).memory_info().rss / (1024 * 1024)
        assert rss_mb < 160, f"Unexpectedly high RSS memory: {rss_mb:.1f} MB"


def test_build_order_payload_and_sync_guards(tmp_path: Path) -> None:
    from blyzenko_api import Discount, Product

    store = SessionStore(tmp_path / "sync_order.json")
    client = BlyzenkoClient(session_store=store, token="tok")
    prod = Product(
        productId="101",
        cashDeskId=1001,
        name="Молоко Галичина 2.5% 900г",
        measurementUnit="шт",
        weight=0.9,
        price=39.9,
        _id="mongo-item-id-1",
        discount=Discount(amount=39.9, percent=20.0),
    )
    assert prod.store_mongo_id == "mongo-item-id-1"
    calc_resp = {"DiscountAmount": 500, "BonusesPaidAmount": 200, "BonusesAccrued": 150}
    payload = client.build_order_payload(
        [(prod, 2)],
        store_id="store-mongo-37",
        calc_response=calc_resp,
        global_settings={"packingPrice": 0, "deliveryPrice": 55},
        delivery="self",
        payment="cash",
        no_products="offer",
        no_feedback="cancel",
        comment="Зателефонувати тільки при відміні",
        is_include_package=True,
    )
    assert payload["store"] == "store-mongo-37"
    assert payload["actions"] == {
        "payment": "cash",
        "noFeedback": "cancel",
        "noProducts": "offer",
        "delivery": "self",
    }
    assert payload["price"] == {
        "products": 79.8,
        "discount": 5.0,
        "bonusesDiscount": 2.0,
        "total": 72.8,
        "delivery": 0.0,
        "packaging": 0.0,
        "odd": 0,
        "bonuses": 1.5,
    }
    assert payload["products"][0]["product"] == "mongo-item-id-1"
    assert payload["products"][0]["sum"] == 79.8
    assert payload["weight"] == 1.8

    with pytest.raises(ValueError, match="Cash payment"):
        client.build_order_payload([(prod, 1)], store_id="s", delivery="courier", payment="cash")

    with pytest.raises(ValueError, match="confirm_purchase=True"):
        client.create_order(payload)

    with pytest.raises(ValueError, match="confirm_cancel=True"):
        client.cancel_order("order-123")
