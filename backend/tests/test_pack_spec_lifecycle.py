"""Invoice packaging is an immutable per-purchase fact, not mutable catalog data."""

from __future__ import annotations

from flask.testing import FlaskClient


def item(client: FlaskClient, name: str, base: str = "g") -> int:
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
        "line_amount": str(float(price) * float(quantity)),
        "source_name": source, **extra,
    })
    assert response.status_code == 201, response.get_json()
    return response.get_json()


def history(client: FlaskClient, item_id: int) -> dict[int, dict]:
    response = client.get(f"/api/prices/food-items/{item_id}/history")
    assert response.status_code == 200, response.get_json()
    return {row["purchase"]["id"]: row for row in response.get_json()["items"]}


def test_pack_confirmation_depends_on_current_unit_and_reusable_spec(
    migrated_client: FlaskClient,
) -> None:
    client = migrated_client
    food_id = item(client, "Chicken Gizzard", "lb")
    purchase(client, food_id, unit="lb", price="4.00")

    def context(unit: str) -> dict:
        response = client.get("/api/prices/pack-specs/context", query_string={
            "food_item_id": food_id, "purchase_unit": unit,
            "source_name": "Supplier A",
        })
        assert response.status_code == 200, response.get_json()
        return response.get_json()

    assert context("lb")["needs_confirmation"] is False
    assert context("bag")["needs_confirmation"] is True

    saved = client.post("/api/prices/pack-specs", json={
        "food_item_id": food_id, "source_name": "Supplier A",
        "purchase_unit": "bag", "pack_size": "10", "pack_unit": "lb",
    })
    assert saved.status_code == 201, saved.get_json()
    previous_bag = purchase(client, food_id, unit="bag", price="25.00")
    assert history(client, food_id)[previous_bag["id"]]["conversion"]["normalized_unit_price"] == "2.50"
    assert context("bag")["needs_confirmation"] is False


def test_600_to_500_g_and_unknown_are_frozen_per_purchase(migrated_client: FlaskClient) -> None:
    client = migrated_client
    food_id = item(client, "Bagged Rice", "kg")
    first = purchase(client, food_id, unit="bag", price="2.00", quantity="7",
                     original_description="Rice 600g / bag",
                     pack_spec={"mode": "confirmed", "pack_size": "600", "pack_unit": "g",
                                "spec_text": "600g"})
    assert first["purchase_unit"] == "bag"
    assert first["quantity"] == "7"
    assert first["unit_price"] == "2.00"
    assert first["pack_size"] == "600"
    before = history(client, food_id)[first["id"]]["conversion"]
    assert before["base_quantity"] == "4.2"
    assert before["normalized_unit_price"] == "3.3333"

    saved = client.post("/api/prices/pack-specs", json={
        "food_item_id": food_id, "source_name": "Supplier A",
        "purchase_unit": "bag", "pack_size": "500", "pack_unit": "g",
        "change_kind": "product_change", "reason": "Supplier changed its package",
    })
    assert saved.status_code == 201, saved.get_json()
    context = client.get("/api/prices/pack-specs/context", query_string={
        "food_item_id": food_id, "purchase_unit": "bag",
        "source_name": "Supplier A", "description": "Rice 600g / bag",
    }).get_json()
    assert context["candidate"]["pack_size"] == "600"
    assert context["existing"]["pack_size"] == "500"
    assert context["needs_confirmation"] and context["change_suspected"]
    changes = client.get(f"/api/prices/pack-specs/{saved.get_json()['id']}/changes").get_json()
    assert changes["items"][0]["change_kind"] == "product_change"
    second = purchase(client, food_id, unit="bag", price="2.00", quantity="1")
    unknown = purchase(client, food_id, unit="袋", price="2.00", quantity="1",
                       pack_spec={"mode": "unknown"})
    rows = history(client, food_id)
    assert rows[first["id"]]["conversion"] == before
    assert rows[second["id"]]["conversion"]["base_quantity"] == "0.5"
    assert rows[second["id"]]["conversion"]["normalized_unit_price"] == "4.00"
    assert rows[unknown["id"]]["conversion"]["status"] == "pending_pack_spec"
    assert rows[unknown["id"]]["conversion"]["normalized_unit_price"] is None

    corrected = client.patch(f"/api/purchases/{unknown['id']}/pack-spec", json={
        "reason": "Checked the original label", "pack_spec": {
            "mode": "confirmed", "pack_size": "500", "pack_unit": "g"},
    })
    assert corrected.status_code == 200, corrected.get_json()
    revisions = client.get(f"/api/purchases/{unknown['id']}/revisions").get_json()
    assert any(row["action"] == "spec_correction" for row in revisions["items"])
    assert history(client, food_id)[first["id"]]["conversion"] == before


def test_context_uses_server_aliases_and_asks_about_changed_contents(migrated_client: FlaskClient) -> None:
    """⚠️ 基础单位从 `bottle` 改成 `ml`（U24，2026-12-17）：计件单位不能当基础单位。

    验的东西一个没少——这一条管的是**采购单位那一格的别名归一**（箱 / CS / case
    都落到 `case`），和基础单位是什么无关。改成 `ml` 之后「1 箱 = 24 瓶」还得再接
    一级才换得到基础单位，所以下面那条规格改用 `save_pack_chain` 的接口形态送。
    """
    client = migrated_client
    food_id = item(client, "Bottle Juice", "ml")
    for spelling, expected in (("箱", "case"), ("CS", "case"), ("case", "case"),
                               ("瓶", "bottle"), ("bag", "bag"), ("包", "pack"),
                               ("袋", "bag")):
        response = client.get("/api/prices/pack-specs/context", query_string={
            "food_item_id": food_id, "purchase_unit": spelling,
        })
        assert response.status_code == 200, response.get_json()
        assert response.get_json()["purchase_unit"] == expected
    for spelling in ("pcs", "each"):
        response = client.get("/api/prices/pack-specs/context", query_string={
            "food_item_id": food_id, "purchase_unit": spelling,
        })
        assert response.status_code == 200
        assert not response.get_json()["is_packaging"]
    invalid = client.post("/api/prices/pack-specs", json={
        "food_item_id": food_id, "purchase_unit": "箱", "pack_size": "6", "pack_unit": "箱"})
    assert invalid.status_code == 400
    # 「1 箱 = 24 瓶」单独一条存不下去：瓶还换不到毫升，存了也算不出价格。
    half = client.post("/api/prices/pack-specs", json={
        "food_item_id": food_id, "purchase_unit": "箱", "pack_size": "24", "pack_unit": "瓶"})
    assert half.status_code == 400, half.get_json()
    # 整条链一起送就成：1 箱 = 24 瓶 × 355 毫升/瓶 = 8520 毫升。
    valid = client.post("/api/prices/pack-specs", json={
        "food_item_id": food_id, "purchase_unit": "箱",
        "levels": [{"pack_size": "24", "pack_unit": "瓶"},
                   {"pack_size": "355", "pack_unit": "ml"}]})
    assert valid.status_code == 201, valid.get_json()
    old = purchase(client, food_id, unit="CS", price="24.00")
    # $24.00 / 8520 ml = $0.0028/ml（量化到 4 位）。
    assert history(client, food_id)[old["id"]]["conversion"]["normalized_unit_price"] == "0.0028"


def test_supplier_preferred_specs_and_single_purchase_correction_are_distinct(
    migrated_client: FlaskClient,
) -> None:
    client = migrated_client
    food_id = item(client, "Supplier Bags")
    for source, size in (("Supplier A", "600"), ("Supplier B", "500")):
        response = client.post("/api/prices/pack-specs", json={
            "food_item_id": food_id, "source_name": source,
            "purchase_unit": "bag", "pack_size": size, "pack_unit": "g",
        })
        assert response.status_code == 201, response.get_json()
    first = purchase(client, food_id, unit="bag", price="6", source="Supplier A")
    other = purchase(client, food_id, unit="bag", price="6", source="Supplier B")
    changed = client.post("/api/prices/pack-specs", json={
        "food_item_id": food_id, "source_name": "Supplier A", "purchase_unit": "bag",
        "pack_size": "400", "pack_unit": "g", "change_kind": "product_change",
        "reason": "Supplier A changed the bag size",
    })
    assert changed.status_code == 200, changed.get_json()
    assert changed.get_json()["affected_purchase_count"] == 0
    newest = purchase(client, food_id, unit="bag", price="6", source="Supplier A")
    rows = history(client, food_id)
    assert [rows[row["id"]]["purchase"]["pack_size"] for row in (first, other, newest)] == [
        "600", "500", "400"]
    assert [rows[row["id"]]["conversion"]["normalized_unit_price"]
            for row in (first, other, newest)] == ["0.01", "0.012", "0.015"]

    correction = client.patch(f"/api/purchases/{first['id']}/pack-spec", json={
        "reason": "Original label checked: the first bag was 550g",
        "pack_spec": {"mode": "confirmed", "pack_size": "550", "pack_unit": "g"},
    })
    assert correction.status_code == 200, correction.get_json()
    revisions = client.get(f"/api/purchases/{first['id']}/revisions").get_json()["items"]
    assert revisions[0]["action"] == "spec_correction"
    assert "550g" in revisions[0]["reason"]
    changes = client.get(f"/api/prices/pack-specs/{changed.get_json()['id']}/changes").get_json()["items"]
    assert changes[0]["change_kind"] == "product_change"
    rows = history(client, food_id)
    assert rows[first["id"]]["purchase"]["pack_size"] == "550"
    assert rows[other["id"]]["purchase"]["pack_size"] == "500"
    assert rows[newest["id"]]["purchase"]["pack_size"] == "400"
