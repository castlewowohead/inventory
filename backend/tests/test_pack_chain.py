"""多级包装规格：1 箱 = 24 瓶、1 瓶 = 355 毫升（2026-12-17，第 7 次网页端 UX）。

守三件事：

1. **乘法只在服务端做一次**。界面提交每一级的原始数字，`collapse_pack_chain()`
   折出乘积，预览接口和入库走的是同一个函数——界面上写着「= 8520 毫升」而库里冻结
   的是别的数，这种错不会报错，也没有人会去对。
2. **冻结的是乘积**。以后谁改「1 瓶 = 355 毫升」都不会改动已入库的旧账。
3. **循环定义一律拒绝**，包括隔一级绕回来的那种。
"""

from __future__ import annotations

import io
from decimal import Decimal

import pytest
from flask.testing import FlaskClient

from src.errors import ValidationError
from src.services.catalog.units import (
    MAX_PACK_CHAIN_LEVELS,
    UnitError,
    collapse_pack_chain,
)


def item(client: FlaskClient, name: str, base: str = "ml") -> int:
    response = client.post("/api/food-items", json={
        "name": name, "category_id": 1, "base_unit": base,
    })
    assert response.status_code == 201, response.get_json()
    return response.get_json()["id"]


def purchase(client: FlaskClient, item_id: int, *, unit: str, price: str,
             quantity: str = "1", source: str = "Supplier A", **extra) -> dict:
    response = client.post("/api/purchases", json={
        "food_item_id": item_id, "quantity": quantity,
        "purchase_unit": unit, "unit_price": price,
        "line_amount": str(Decimal(price) * Decimal(quantity)),
        "source_name": source, **extra,
    })
    assert response.status_code == 201, response.get_json()
    return response.get_json()


def history_row(client: FlaskClient, item_id: int, purchase_id: int) -> dict:
    response = client.get(f"/api/prices/food-items/{item_id}/history")
    assert response.status_code == 200, response.get_json()
    rows = {row["purchase"]["id"]: row for row in response.get_json()["items"]}
    return rows[purchase_id]


# --- 纯计算 ---------------------------------------------------------------


def test_two_levels_collapse_to_one_exact_product() -> None:
    chain = collapse_pack_chain(
        "箱", [(Decimal("24"), "瓶"), (Decimal("355"), "ml")], target_unit="ml")
    assert chain.pack_size == Decimal("8520")
    assert chain.pack_unit == "ml"
    assert chain.text == "1 箱 = 24 瓶 × 355 毫升/瓶 = 8520 毫升"
    assert [(level.outer_unit, level.pack_unit) for level in chain.levels] == [
        ("case", "bottle"), ("bottle", "ml"),
    ]


def test_one_level_does_not_repeat_the_product_in_the_sentence() -> None:
    chain = collapse_pack_chain("case", [(Decimal("30"), "lb")], target_unit="lb")
    assert chain.text == "1 箱 = 30 磅"


def test_fractional_levels_stay_exact() -> None:
    chain = collapse_pack_chain(
        "case", [(Decimal("6"), "bottle"), (Decimal("1.5"), "l")], target_unit="ml")
    assert chain.pack_size == Decimal("9.0")
    assert chain.pack_unit == "l"


@pytest.mark.parametrize("levels", [
    [(Decimal("6"), "箱")],
    [(Decimal("4"), "box"), (Decimal("2"), "case")],
    [(Decimal("4"), "box"), (Decimal("2"), "bottle"), (Decimal("3"), "box")],
])
def test_a_unit_may_not_come_back_round_the_chain(levels) -> None:
    with pytest.raises(UnitError, match="循环定义"):
        collapse_pack_chain("case", levels, target_unit="ml")


def test_a_level_below_a_measurement_unit_is_redundant() -> None:
    with pytest.raises(UnitError, match="这一级多余"):
        collapse_pack_chain(
            "case", [(Decimal("30"), "lb"), (Decimal("16"), "oz")], target_unit="g")


def test_a_chain_that_stops_on_a_package_unit_asks_for_another_level() -> None:
    with pytest.raises(UnitError) as caught:
        collapse_pack_chain("case", [(Decimal("24"), "bottle")], target_unit="ml")
    assert caught.value.details["needs_more_levels"] is True
    assert "再加一级" in str(caught.value)


def test_volume_still_does_not_become_mass() -> None:
    with pytest.raises(UnitError, match="没有密度"):
        collapse_pack_chain(
            "case", [(Decimal("24"), "bottle"), (Decimal("355"), "ml")],
            target_unit="lb")


def test_levels_are_capped() -> None:
    too_many = [(Decimal("2"), unit) for unit in
                ("case", "box", "pack", "bottle", "ml")][1:]
    with pytest.raises(UnitError, match="最多"):
        collapse_pack_chain(
            "carton", too_many * MAX_PACK_CHAIN_LEVELS, target_unit="ml")


def test_floats_are_refused_so_precision_cannot_leak_in() -> None:
    with pytest.raises(UnitError, match="Decimal"):
        collapse_pack_chain("case", [(24.0, "bottle")], target_unit="bottle")


# --- 预览接口 -------------------------------------------------------------


def test_preview_returns_the_same_sentence_the_booking_will_freeze(
    migrated_client: FlaskClient,
) -> None:
    response = migrated_client.post("/api/prices/pack-chain/preview", json={
        "purchase_unit": "箱", "base_unit": "ml",
        "levels": [{"pack_size": "24", "pack_unit": "bottle"},
                   {"pack_size": "355", "pack_unit": "ml"}],
    })
    assert response.status_code == 200, response.get_json()
    body = response.get_json()
    assert body["ok"] is True
    assert body["text"] == "1 箱 = 24 瓶 × 355 毫升/瓶 = 8520 毫升"
    assert body["pack_size"] == "8520"
    assert body["pack_unit"] == "ml"


def test_preview_is_200_while_the_chain_is_still_half_filled(
    migrated_client: FlaskClient,
) -> None:
    """填到一半不是「请求错了」，所以不是 400。"""
    response = migrated_client.post("/api/prices/pack-chain/preview", json={
        "purchase_unit": "case", "base_unit": "ml",
        "levels": [{"pack_size": "24", "pack_unit": "bottle"}],
    })
    assert response.status_code == 200, response.get_json()
    body = response.get_json()
    assert body["ok"] is False
    assert body["needs_more_levels"] is True
    assert body["max_levels"] == MAX_PACK_CHAIN_LEVELS
    assert "再加一级" in body["reason"]


# --- 入库与冻结 -----------------------------------------------------------


COLA_CHAIN = [{"pack_size": "24", "pack_unit": "bottle"},
              {"pack_size": "355", "pack_unit": "ml"}]


def remember_chain(client: FlaskClient, food_id: int, *,
                   source: str | None = "Supplier A") -> dict:
    response = client.post("/api/prices/pack-specs", json={
        "food_item_id": food_id, "source_name": source,
        "purchase_unit": "case", "levels": COLA_CHAIN,
    })
    assert response.status_code == 201, response.get_json()
    return response.get_json()


def test_booking_a_chain_freezes_the_product(migrated_client: FlaskClient) -> None:
    client = migrated_client
    food_id = item(client, "Cola Case", "ml")
    booked = purchase(client, food_id, unit="case", price="12.00", quantity="20",
                      pack_spec={"mode": "confirmed", "purchase_unit": "case",
                                 "levels": COLA_CHAIN})
    assert booked["pack_size"] == "8520"
    assert booked["pack_unit"] == "ml"
    row = history_row(client, food_id, booked["id"])
    assert row["conversion"]["status"] == "available"
    # 20 箱 × 8520 毫升 = 170400 毫升。
    assert row["conversion"]["base_quantity"] == "170400"


def test_remembering_a_chain_stores_one_reusable_spec_per_level(
    migrated_client: FlaskClient,
) -> None:
    client = migrated_client
    food_id = item(client, "Cola Levels", "ml")
    body = remember_chain(client, food_id)
    assert [view["purchase_unit"] for view in body["levels"]] == ["case", "bottle"]

    specs = client.get("/api/prices/pack-specs",
                       query_string={"food_item_id": food_id}).get_json()["items"]
    by_unit = {spec["purchase_unit"]: spec for spec in specs}
    assert by_unit["case"]["pack_size"] == "24"
    assert by_unit["case"]["pack_unit"] == "bottle"
    assert by_unit["case"]["source_name"] == "Supplier A"
    # 「一瓶 355 毫升」是商品本身的属性，不是这家供应商的包装方式。
    assert by_unit["bottle"]["pack_size"] == "355"
    assert by_unit["bottle"]["pack_unit"] == "ml"
    assert by_unit["bottle"]["source_name"] is None


def test_editing_an_inner_level_later_never_touches_a_booked_purchase(
    migrated_client: FlaskClient,
) -> None:
    client = migrated_client
    food_id = item(client, "Cola Freeze", "ml")
    remember_chain(client, food_id)
    booked = purchase(client, food_id, unit="case", price="12.00", quantity="20",
                      pack_spec={"mode": "confirmed", "purchase_unit": "case",
                                 "levels": COLA_CHAIN})
    before = history_row(client, food_id, booked["id"])["conversion"]
    assert before["base_quantity"] == "170400"

    # 供应商把瓶装从 355 毫升换成 330 毫升：改的是以后，不是旧账。
    changed = client.post("/api/prices/pack-specs", json={
        "food_item_id": food_id, "purchase_unit": "bottle",
        "pack_size": "330", "pack_unit": "ml",
        "change_kind": "product_change", "reason": "换成 330ml 瓶装",
    })
    assert changed.status_code == 200, changed.get_json()
    after = history_row(client, food_id, booked["id"])["conversion"]
    assert after["base_quantity"] == before["base_quantity"]
    assert after["normalized_unit_price"] == before["normalized_unit_price"]


def test_context_prefills_the_chain_that_was_already_recorded(
    migrated_client: FlaskClient,
) -> None:
    client = migrated_client
    food_id = item(client, "Cola Prefill", "ml")
    remember_chain(client, food_id)
    context = client.get("/api/prices/pack-specs/context", query_string={
        "food_item_id": food_id, "purchase_unit": "箱", "source_name": "Supplier A",
    }).get_json()
    assert context["existing_levels"] == [
        {"pack_size": "24", "pack_unit": "bottle"},
        {"pack_size": "355", "pack_unit": "ml"},
    ]
    assert context["max_levels"] == MAX_PACK_CHAIN_LEVELS


def test_one_level_and_many_levels_cannot_be_sent_together(
    migrated_client: FlaskClient,
) -> None:
    food_id = item(migrated_client, "Cola Both", "ml")
    response = migrated_client.post("/api/purchases", json={
        "food_item_id": food_id, "quantity": "1", "purchase_unit": "case",
        "unit_price": "1.00", "line_amount": "1.00", "source_name": "Supplier A",
        "pack_spec": {"mode": "confirmed", "purchase_unit": "case",
                      "pack_size": "8520", "pack_unit": "ml",
                      "levels": [{"pack_size": "24", "pack_unit": "bottle"}]},
    })
    assert response.status_code == 400
    assert "不能两种一起送" in response.get_json()["error"]["message"]


def test_a_single_chain_link_alone_is_still_refused(
    migrated_client: FlaskClient,
) -> None:
    """只存一条「1 箱 = 24 瓶」而不接下一级，仍然算不出价格，照旧要拦。"""
    food_id = item(migrated_client, "Cola Link", "ml")
    response = migrated_client.post("/api/prices/pack-specs", json={
        "food_item_id": food_id, "purchase_unit": "case",
        "pack_size": "24", "pack_unit": "bottle",
    })
    assert response.status_code == 400
    assert "算不出价格" in response.get_json()["error"]["message"]


# --- 认不出的采购单位挡在入库之前 ------------------------------------------


def test_an_unrecognised_purchase_unit_blocks_the_line_until_someone_picks_one(
    migrated_client: FlaskClient,
) -> None:
    """`pacs` 这种写法以前照样入库，错要到价格那一页才说。现在错在填表那一刻。"""
    client = migrated_client
    invoice = client.post("/api/invoices", data={
        "files": (io.BytesIO(b"\x89PNG\r\n\x1a\n" + b"0" * 64), "x.png", "image/png"),
        "recognize": "false",
    }, content_type="multipart/form-data")
    assert invoice.status_code == 201, invoice.get_json()
    invoice_id = invoice.get_json()["id"]
    food_id = item(client, "Pacs Item", "lb")

    created = client.post(f"/api/invoices/{invoice_id}/lines", json={
        "description": "Chicken", "quantity": "3", "purchase_unit": "pacs",
        "unit_price": "4.00", "line_amount": "12.00", "food_item_id": food_id,
    })
    assert created.status_code == 201, created.get_json()
    line = created.get_json()
    # 原文照样留着当证据，但这一行不算填完。
    assert line["purchase_unit"] == "pacs"
    assert line["purchase_unit_token"] is None
    assert "purchase_unit" in line["missing_fields"]

    # 批量确认接口逐行回结果，所以整体仍是 200；这一行自己是 failed。
    refused = client.post(f"/api/invoices/{invoice_id}/confirm", json={
        "lines": [{"line_id": line["id"], "version": line["version"]}],
    })
    assert refused.status_code == 200, refused.get_json()
    body = refused.get_json()
    assert (body["confirmed"], body["failed"]) == (0, 1)
    assert body["results"][0]["error"]["details"]["missing_fields"] == ["purchase_unit"]

    picked = client.patch(f"/api/invoices/{invoice_id}/lines/{line['id']}", json={
        "version": line["version"], "purchase_unit": "bag",
    })
    assert picked.status_code == 200, picked.get_json()
    assert picked.get_json()["purchase_unit_token"] == "bag"
    assert picked.get_json()["missing_fields"] == []


def test_correcting_one_purchase_with_a_chain_touches_only_that_purchase(
    migrated_client: FlaskClient,
) -> None:
    """价格页的「更正本笔包装规格」也收多级写法，并且只改这一笔。"""
    client = migrated_client
    food_id = item(client, "Cola Correct", "ml")
    first = purchase(client, food_id, unit="case", price="12.00", quantity="2",
                     pack_spec={"mode": "confirmed", "purchase_unit": "case",
                                "levels": COLA_CHAIN})
    second = purchase(client, food_id, unit="case", price="12.00", quantity="2",
                      pack_spec={"mode": "confirmed", "purchase_unit": "case",
                                 "levels": COLA_CHAIN})
    corrected = client.patch(f"/api/purchases/{first['id']}/pack-spec", json={
        "pack_spec": {"mode": "confirmed", "purchase_unit": "case",
                      "levels": [{"pack_size": "24", "pack_unit": "bottle"},
                                 {"pack_size": "330", "pack_unit": "ml"}]},
        "reason": "核对原包装标签，是 330ml 不是 355ml",
    })
    assert corrected.status_code == 200, corrected.get_json()
    assert corrected.get_json()["pack_size"] == "7920"
    assert history_row(client, food_id, second["id"])["conversion"]["base_quantity"] == "17040"
