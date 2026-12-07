"""整理批次的 HTTP 边界（多文件计划 M03）。

验证的是**请求与响应**：一次一个文件、处理状态能不能轮询、页能不能回看、路径里的
两个 id 对不上会不会漏出别的批次的原件。业务规则本身在 `test_intake_ingest.py`。

样本同样是合成的（当场造的 PDF 与图片）；真实原件在被 Git 忽略的 `samples/real/`，
测试不依赖它存在。
"""

from __future__ import annotations

import io

from flask.testing import FlaskClient
from PIL import Image
from pypdf import PdfWriter

INTAKE = "/api/intake-batches"


def pdf_bytes(pages: int) -> bytes:
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=612, height=792)
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def png_bytes() -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (80, 60), (250, 250, 240)).save(buffer, format="PNG")
    return buffer.getvalue()


def new_batch(client: FlaskClient) -> int:
    response = client.post(INTAKE)
    assert response.status_code == 201
    return response.get_json()["id"]


def upload(client: FlaskClient, batch_id: int, name: str, content: bytes):
    return client.post(
        f"{INTAKE}/{batch_id}/files",
        data={"file": (io.BytesIO(content), name)},
        content_type="multipart/form-data",
    )


# --- 建批次与恢复 -----------------------------------------------------------


def test_creating_a_batch_returns_an_open_batch_with_no_files(
    migrated_client: FlaskClient,
) -> None:
    response = migrated_client.post(INTAKE)

    assert response.status_code == 201
    body = response.get_json()
    assert body["status"] == "open"
    assert body["files"] == []
    assert body["closed_at"] is None


def test_no_open_batch_is_a_404_not_an_empty_object(
    migrated_client: FlaskClient,
) -> None:
    """「没有在整理的批次」与「有一个空批次」不能长得一样。

    前端据此决定是"接着整理"还是"新建一批"；返回 `{}` 会让这两件事分不开。
    """
    missing = migrated_client.get(f"{INTAKE}/current")
    assert missing.status_code == 404

    batch_id = new_batch(migrated_client)
    assert migrated_client.get(f"{INTAKE}/current").status_code == 404
    upload(migrated_client, batch_id, "resume.pdf", pdf_bytes(1))
    found = migrated_client.get(f"{INTAKE}/current")
    assert found.status_code == 200
    assert found.get_json()["id"] == batch_id


def test_unfinished_library_finds_older_and_closed_batches(
    migrated_client: FlaskClient,
) -> None:
    """U06：清单按**批次**汇总，最新在前，已收口但还有剩余的那一批也在上面。"""
    first = new_batch(migrated_client)
    upload(migrated_client, first, "first.pdf", pdf_bytes(2))
    first_items = migrated_client.get(f"{INTAKE}/{first}/items").get_json()["items"]
    assert migrated_client.post(f"{INTAKE}/{first}/close").status_code == 200

    second = new_batch(migrated_client)
    upload(migrated_client, second, "second.pdf", pdf_bytes(1))
    assert migrated_client.get(f"{INTAKE}/current").get_json()["id"] == second

    page = migrated_client.get(f"{INTAKE}/unfinished?limit=1").get_json()
    assert page["batch_total"] == 2
    assert page["item_total"] == 3
    assert [batch["id"] for batch in page["batches"]] == [second]
    assert page["batches"][0]["status"] == "open"
    older = migrated_client.get(f"{INTAKE}/unfinished?limit=1&offset=1").get_json()
    assert [batch["id"] for batch in older["batches"]] == [first]
    # 收口不能把剩下的活藏起来：那一批仍在清单上，状态写着「已收口」。
    assert older["batches"][0]["status"] == "closed"
    assert older["batches"][0]["unfinished_item_count"] == 2
    assert [file["original_name"] for file in older["batches"][0]["files"]] == ["first.pdf"]

    assert migrated_client.post(f"{INTAKE}/{first}/reopen").get_json()["status"] == "open"

    archived = migrated_client.post(
        f"{INTAKE}/{first}/items/{first_items[0]['id']}/not-purchase",
        json={"version": first_items[0]["version"]},
    )
    assert archived.status_code == 200
    assert migrated_client.get(f"{INTAKE}/unfinished").get_json()["item_total"] == 2
    assert migrated_client.get(f"{INTAKE}/{first}").get_json()["unfinished_item_count"] == 1

    bad = upload(migrated_client, second, "bad.pdf", b"%PDF-1.4\nnope")
    assert bad.get_json()["file"]["status"] == "failed"
    listing = migrated_client.get(f"{INTAKE}/unfinished").get_json()
    assert listing["file_total"] == 1
    failed = next(batch for batch in listing["batches"] if batch["id"] == second)
    assert [
        file["error"]["message"] for file in failed["files"] if file["status"] == "failed"
    ]


def test_an_empty_batch_is_not_unfinished_work_but_a_filled_one_still_is(
    migrated_client: FlaskClient,
) -> None:
    """U06 的三条判据：空批次不上清单，**一项不剩但还开着的那一批必须上**。

    ⚠️ 第二条是 `docs/multifiles.md` 第 26 节那一条：那种批次
    `unfinished_item_count` 已经是 0，而「确认完成所有填写」只在它的整理页上——
    只按「还有剩余」去筛，就把唯一能点到收口按钮的那条路筛掉了。
    """
    empty = new_batch(migrated_client)
    first = migrated_client.get(f"{INTAKE}/unfinished").get_json()
    assert first["batch_total"] == 0
    assert first["batches"] == []

    upload(migrated_client, empty, "page.pdf", pdf_bytes(1))
    listed = migrated_client.get(f"{INTAKE}/unfinished").get_json()
    assert [batch["id"] for batch in listed["batches"]] == [empty]

    item = migrated_client.get(f"{INTAKE}/{empty}/items").get_json()["items"][0]
    migrated_client.post(
        f"{INTAKE}/{empty}/items/{item['id']}/not-purchase",
        json={"version": item["version"]},
    )
    # 唯一一项归档掉之后这一批没有剩余了，但它还开着、文件还在：
    # 清单留着它，否则收口按钮再也点不到。
    after = migrated_client.get(f"{INTAKE}/unfinished").get_json()
    assert [batch["id"] for batch in after["batches"]] == [empty]
    assert after["batches"][0]["unfinished_item_count"] == 0
    assert after["item_total"] == 0

    assert migrated_client.post(f"{INTAKE}/{empty}/close").status_code == 200
    closed = migrated_client.get(f"{INTAKE}/unfinished").get_json()
    assert closed["batch_total"] == 0
    assert closed["batches"] == []


def test_an_unknown_batch_is_a_404(migrated_client: FlaskClient) -> None:
    assert migrated_client.get(f"{INTAKE}/4242").status_code == 404


# --- 逐文件上传 -------------------------------------------------------------


def test_a_five_page_pdf_shows_up_as_five_viewable_page_refs(
    migrated_client: FlaskClient,
) -> None:
    """M03 验收第一条，走完整的 HTTP 通路。"""
    batch_id = new_batch(migrated_client)

    created = upload(migrated_client, batch_id, "five.pdf", pdf_bytes(5))

    assert created.status_code == 201
    body = created.get_json()
    assert body["queued"] is False  # 测试里没装后台调度器：当场切完
    assert body["reused_bytes"] is False
    assert body["ingest"]["outcome"] == "ingested"
    assert body["ingest"]["page_count"] == 5
    assert body["ingest"]["document_format"] == "pdf"
    assert len(body["ingest"]["item_ids"]) == 5
    assert body["file"]["status"] == "ready"
    assert body["file"]["item_count"] == 5
    # 不透出存储布局的内部引用。
    assert "storage_key" not in body["file"]

    items = migrated_client.get(f"{INTAKE}/{batch_id}/items").get_json()
    assert items["total"] == 5
    assert [item["page_no"] for item in items["items"]] == [1, 2, 3, 4, 5]
    assert {item["kind"] for item in items["items"]} == {"page"}
    assert {item["decided_purchase_date"] for item in items["items"]} == {None}
    assert {item["decided_source_name"] for item in items["items"]} == {None}

    # 五个页引用都能回看原件，页号在响应头里。
    for item in items["items"]:
        page = migrated_client.get(
            f"{INTAKE}/{batch_id}/items/{item['id']}/original"
        )
        assert page.status_code == 200
        assert page.headers["X-Intake-Page"] == str(item["page_no"])
        assert page.headers["X-Intake-Item-Kind"] == "page"
        assert page.data == pdf_bytes(5)


def test_the_status_has_no_fake_percentage(migrated_client: FlaskClient) -> None:
    """对外只有离散状态与"切出了几个内容"，没有进度百分比。"""
    batch_id = new_batch(migrated_client)
    upload(migrated_client, batch_id, "a.pdf", pdf_bytes(2))

    batch = migrated_client.get(f"{INTAKE}/{batch_id}").get_json()

    assert [ref["status"] for ref in batch["files"]] == ["ready"]
    assert batch["files"][0]["item_count"] == 2
    rendered = repr(batch)
    for forbidden in ("percent", "progress", "eta"):
        assert forbidden not in rendered


def test_delete_one_unreviewed_page_and_reupload_after_last_page(migrated_client: FlaskClient) -> None:
    batch_id = new_batch(migrated_client)
    content = pdf_bytes(2)
    assert upload(migrated_client, batch_id, "two.pdf", content).status_code == 201
    items = migrated_client.get(f"{INTAKE}/{batch_id}/items").get_json()["items"]
    first, second = items
    url = f"{INTAKE}/{batch_id}/items/{first['id']}"

    assert migrated_client.delete(url, json={"version": first["version"] + 1}).status_code == 409
    assert migrated_client.delete(url, json={"version": first["version"]}).status_code == 200
    remaining = migrated_client.get(f"{INTAKE}/{batch_id}/items").get_json()
    assert [item["id"] for item in remaining["items"]] == [second["id"]]
    assert migrated_client.get(f"{INTAKE}/{batch_id}").get_json()["files"][0]["item_count"] == 1
    assert upload(migrated_client, batch_id, "same.pdf", content).status_code == 409

    assert migrated_client.delete(
        f"{INTAKE}/{batch_id}/items/{second['id']}", json={"version": second["version"]}
    ).status_code == 200
    assert migrated_client.get(f"{INTAKE}/{batch_id}/items").get_json()["total"] == 0
    assert upload(migrated_client, batch_id, "again.pdf", content).status_code == 201


# --- U07 删除的三层 ---------------------------------------------------------


def start_a_draft(client: FlaskClient, batch_id: int, item: dict) -> int:
    """把一页送进一张草稿，返回它的单据号——U07 要点名的就是这个号。"""
    moved = client.post(
        f"{INTAKE}/{batch_id}/moves",
        json={
            "request_key": f"u07-{item['id']}",
            "action": "group",
            "items": [{"id": item["id"], "version": item["version"]}],
            "purchase_date": "2026-12-04",
            "source_name": "Delete Market",
        },
    )
    assert moved.status_code == 200, moved.get_json()
    fresh = next(
        row
        for row in client.get(f"{INTAKE}/{batch_id}/items").get_json()["items"]
        if row["id"] == item["id"]
    )
    handed = client.post(
        f"{INTAKE}/{batch_id}/reviews",
        json={"items": [{"id": fresh["id"], "version": fresh["version"]}]},
    )
    assert handed.status_code == 201, handed.get_json()
    return handed.get_json()["invoice_id"]


def test_deleting_a_whole_batch_keeps_the_pages_already_being_filled(
    migrated_client: FlaskClient,
) -> None:
    """U07：删其余、留下已填表的那一项，并**点名它的单据号**。

    「整批不要了」不该把人卡在一张填了一半的纸上，也不该悄悄撤销任何已入账的
    采购记录——那张草稿照常存在，要删得去那张单据上删。
    """
    batch_id = new_batch(migrated_client)
    upload(migrated_client, batch_id, "whole.pdf", pdf_bytes(3))
    items = migrated_client.get(f"{INTAKE}/{batch_id}/items").get_json()["items"]
    invoice_id = start_a_draft(migrated_client, batch_id, items[0])

    deleted = migrated_client.delete(f"{INTAKE}/{batch_id}")
    assert deleted.status_code == 200, deleted.get_json()
    body = deleted.get_json()
    assert body["removed_item_count"] == 2
    # 这一份文件还留着那一项，所以它没有被整条撤下。
    assert body["removed_file_count"] == 0
    assert body["kept_items"] == [
        {"item_id": items[0]["id"], "invoice_id": invoice_id, "review_status": "draft"}
    ]
    # ⚠️ 一项还留着，所以这一批**没有**作废：它继续出现在清单上写着「还剩 1 项」。
    assert body["batch"]["status"] == "open"
    assert body["batch"]["item_count"] == 1
    assert body["batch"]["unfinished_item_count"] == 1
    listing = migrated_client.get(f"{INTAKE}/unfinished").get_json()
    assert [batch["id"] for batch in listing["batches"]] == [batch_id]
    assert listing["batches"][0]["unfinished_item_count"] == 1
    # 那张草稿一个字都没动。
    assert migrated_client.get(f"/api/invoices/{invoice_id}").status_code == 200
    remaining = migrated_client.get(f"{INTAKE}/{batch_id}/items").get_json()
    assert [row["id"] for row in remaining["items"]] == [items[0]["id"]]

    # 再删一次：没有东西可删了，但那一项仍然被点名，这一批仍然开着。
    again = migrated_client.delete(f"{INTAKE}/{batch_id}").get_json()
    assert again["removed_item_count"] == 0
    assert [kept["invoice_id"] for kept in again["kept_items"]] == [invoice_id]
    assert again["batch"]["status"] == "open"


def test_deleting_a_whole_closed_batch_with_nothing_filled_discards_it(
    migrated_client: FlaskClient,
) -> None:
    """⚠️ **已收口的批次也能删**：收口是「不再收新文件」，不是「不许动」。

    一项不剩时那一批才真的作废，并从「接着整理」的清单上下来。
    """
    batch_id = new_batch(migrated_client)
    upload(migrated_client, batch_id, "closed.pdf", pdf_bytes(2))
    upload(migrated_client, batch_id, "broken.pdf", b"%PDF-1.4\nnope")
    assert migrated_client.post(f"{INTAKE}/{batch_id}/close").status_code == 200

    body = migrated_client.delete(f"{INTAKE}/{batch_id}").get_json()
    assert body["removed_item_count"] == 2
    # 切炸的那份一页都没有，它也一并撤下。
    assert body["removed_file_count"] == 2
    assert body["kept_items"] == []
    assert body["batch"]["status"] == "discarded"
    assert body["batch"]["files"] == []
    assert migrated_client.get(f"{INTAKE}/unfinished").get_json()["batch_total"] == 0
    # 删过的那一批没有东西可删了。
    assert migrated_client.delete(f"{INTAKE}/{batch_id}").status_code == 409
    assert migrated_client.delete(f"{INTAKE}/4242").status_code == 404


def test_deleting_the_selected_pages_is_all_or_nothing(
    migrated_client: FlaskClient,
) -> None:
    """U07 的多选删除：先全量校验再写，任何一条不过关就一项不动。"""
    batch_id = new_batch(migrated_client)
    upload(migrated_client, batch_id, "selected.pdf", pdf_bytes(3))
    items = migrated_client.get(f"{INTAKE}/{batch_id}/items").get_json()["items"]
    invoice_id = start_a_draft(migrated_client, batch_id, items[0])
    url = f"{INTAKE}/{batch_id}/items"
    # 送审把那一项的版本号推进了，所以要拿当前的那一份来问——否则先撞上的是
    # 版本检查，而这一条要验的是「已经开始填表」。
    items = migrated_client.get(url).get_json()["items"]

    def ids() -> list[int]:
        return [
            row["id"]
            for row in migrated_client.get(url).get_json()["items"]
        ]

    # 已经开始填表的那一项在里面：整批拒绝，另外两项一个都没少。
    with_handed_off = migrated_client.delete(
        url,
        json={
            "request_key": "u07-mixed",
            "items": [
                {"id": row["id"], "version": row["version"]} for row in items[:2]
            ],
        },
    )
    assert with_handed_off.status_code == 409, with_handed_off.get_json()
    assert (
        with_handed_off.get_json()["error"]["details"]["review_invoice_id"]
        == invoice_id
    )
    assert ids() == [row["id"] for row in items]

    # 版本号过期的那一项在里面：同样整批拒绝。
    stale = migrated_client.delete(
        url,
        json={
            "request_key": "u07-stale",
            "items": [
                {"id": items[1]["id"], "version": items[1]["version"]},
                {"id": items[2]["id"], "version": items[2]["version"] + 1},
            ],
        },
    )
    assert stale.status_code == 409
    assert ids() == [row["id"] for row in items]

    done = migrated_client.delete(
        url,
        json={
            "request_key": "u07-selected",
            "items": [
                {"id": row["id"], "version": row["version"]} for row in items[1:]
            ],
        },
    )
    assert done.status_code == 200, done.get_json()
    assert done.get_json() == {
        "deleted": True,
        "item_ids": [items[1]["id"], items[2]["id"]],
        # 那一份文件还留着第一项，所以它没有被撤下。
        "removed_file_count": 0,
    }
    assert ids() == [items[0]["id"]]
    assert migrated_client.get(f"{INTAKE}/{batch_id}").get_json()["files"][0][
        "item_count"
    ] == 1
    # ⚠️ 同一个 request_key 重发不会返回「第一次的结果」：删除不记账，所以它
    # 只能如实说这些内容已经不在了，界面据此刷新。
    repeat = migrated_client.delete(
        url,
        json={
            "request_key": "u07-selected",
            "items": [
                {"id": row["id"], "version": row["version"]} for row in items[1:]
            ],
        },
    )
    assert repeat.status_code == 404


def test_deleting_the_last_selected_page_takes_its_file_out_too(
    migrated_client: FlaskClient,
) -> None:
    """最后一项被删掉时文件一并撤下，那份文件重新上传就是全新的一份（第 16 节）。"""
    batch_id = new_batch(migrated_client)
    content = pdf_bytes(2)
    upload(migrated_client, batch_id, "gone.pdf", content)
    items = migrated_client.get(f"{INTAKE}/{batch_id}/items").get_json()["items"]

    body = migrated_client.delete(
        f"{INTAKE}/{batch_id}/items",
        json={
            "request_key": "u07-last",
            "items": [{"id": row["id"], "version": row["version"]} for row in items],
        },
    ).get_json()
    assert body["removed_file_count"] == 1
    assert migrated_client.get(f"{INTAKE}/{batch_id}").get_json()["files"] == []
    assert upload(migrated_client, batch_id, "gone-again.pdf", content).status_code == 201


def test_the_selected_delete_takes_the_same_shape_as_the_batch_write(
    migrated_client: FlaskClient,
) -> None:
    """请求体与 `POST /<id>/moves` 同一个形状，校验也是同一份实现。"""
    batch_id = new_batch(migrated_client)
    upload(migrated_client, batch_id, "shape.pdf", pdf_bytes(1))
    item = migrated_client.get(f"{INTAKE}/{batch_id}/items").get_json()["items"][0]
    url = f"{INTAKE}/{batch_id}/items"
    one = {"id": item["id"], "version": item["version"]}

    assert migrated_client.delete(url, json={"items": [one]}).status_code == 400
    assert migrated_client.delete(
        url, json={"request_key": "u07", "items": []}
    ).status_code == 400
    assert migrated_client.delete(
        url, json={"request_key": "u07", "items": [one, one]}
    ).status_code == 400
    assert migrated_client.delete(
        url, json={"request_key": "u07", "items": [{"id": item["id"]}]}
    ).status_code == 400
    assert migrated_client.delete(
        url, json={"request_key": "u07", "items": [one], "action": "date"}
    ).status_code == 400
    # 批次结束之后不删内容（整批不要了走 `DELETE /<id>`，它刻意允许已收口的批次）。
    assert migrated_client.post(f"{INTAKE}/{batch_id}/close").status_code == 200
    assert migrated_client.delete(
        url, json={"request_key": "u07", "items": [one]}
    ).status_code == 409
    assert migrated_client.get(url).get_json()["total"] == 1


def test_one_file_per_request(migrated_client: FlaskClient) -> None:
    """字段名是 `file`，一次一个。与 `POST /api/invoices` 的 `files` 刻意不同：
    这里的十几份文件属于不同的单据。"""
    batch_id = new_batch(migrated_client)

    nothing = migrated_client.post(
        f"{INTAKE}/{batch_id}/files", data={}, content_type="multipart/form-data"
    )
    assert nothing.status_code == 400
    assert nothing.get_json()["error"]["details"]["field"] == "file"

    two = migrated_client.post(
        f"{INTAKE}/{batch_id}/files",
        data={"file": [(io.BytesIO(png_bytes()), "a.png"), (io.BytesIO(pdf_bytes(1)), "b.pdf")]},
        content_type="multipart/form-data",
    )
    assert two.status_code == 400

    wrong_field = migrated_client.post(
        f"{INTAKE}/{batch_id}/files",
        data={"files": (io.BytesIO(png_bytes()), "a.png")},
        content_type="multipart/form-data",
    )
    assert wrong_field.status_code == 400


def test_an_unsupported_type_is_refused_with_the_allowed_list(
    migrated_client: FlaskClient,
) -> None:
    batch_id = new_batch(migrated_client)

    response = upload(migrated_client, batch_id, "rows.csv", b"a,b\n1,2\n")

    assert response.status_code == 400
    details = response.get_json()["error"]["details"]
    assert details["allowed_extensions"] == ["jpg", "jpeg", "png", "pdf", "heic"]


def test_the_same_file_twice_in_one_batch_is_a_409_pointing_at_the_existing_one(
    migrated_client: FlaskClient,
) -> None:
    batch_id = new_batch(migrated_client)
    first = upload(migrated_client, batch_id, "a.png", png_bytes())
    assert first.status_code == 201

    again = upload(migrated_client, batch_id, "a-copy.png", png_bytes())

    assert again.status_code == 409
    details = again.get_json()["error"]["details"]
    assert details["batch_file_id"] == first.get_json()["file"]["id"]
    # 批次里仍然只有一个文件、一张卡片。
    batch = migrated_client.get(f"{INTAKE}/{batch_id}").get_json()
    assert len(batch["files"]) == 1
    assert migrated_client.get(f"{INTAKE}/{batch_id}/items").get_json()["total"] == 1


def test_the_second_file_failing_leaves_the_first_one_and_the_batch_usable(
    migrated_client: FlaskClient,
) -> None:
    """M03 验收第二条，走完整的 HTTP 通路。"""
    batch_id = new_batch(migrated_client)
    first = upload(migrated_client, batch_id, "one.pdf", pdf_bytes(3))
    assert first.status_code == 201

    oversized = upload(migrated_client, batch_id, "two.pdf", b"%PDF-1.4" + b"x" * 200_000)
    assert oversized.status_code == 400

    batch = migrated_client.get(f"{INTAKE}/{batch_id}").get_json()
    assert batch["status"] == "open"
    assert [ref["original_name"] for ref in batch["files"]] == ["one.pdf"]
    assert batch["files"][0]["status"] == "ready"
    assert migrated_client.get(f"{INTAKE}/{batch_id}/items").get_json()["total"] == 3
    # 接着传第三个照样可以。
    assert upload(migrated_client, batch_id, "three.png", png_bytes()).status_code == 201


def test_a_broken_file_is_a_201_with_a_failed_status_not_a_500(
    migrated_client: FlaskClient,
) -> None:
    """字节收下了就是 201；解析失败是**文件上的状态**，带可读的原因，可重试。"""
    batch_id = new_batch(migrated_client)

    response = upload(migrated_client, batch_id, "bad.pdf", b"%PDF-1.4\nnope")

    assert response.status_code == 201
    body = response.get_json()
    assert body["ingest"]["outcome"] == "failed"
    assert body["file"]["status"] == "failed"
    assert body["file"]["error"]["code"] == "pdf_unreadable"
    assert body["file"]["error"]["message"]
    assert body["ingest"]["item_ids"] == []
    # 坏文件照样能回看：人要看见自己到底传了什么上来。
    original = migrated_client.get(
        f"{INTAKE}/{batch_id}/files/{body['file']['id']}/original"
    )
    assert original.status_code == 200
    assert original.data == b"%PDF-1.4\nnope"


# --- 驱动队列 ---------------------------------------------------------------


def test_processing_reports_每个文件各自的结果(migrated_client: FlaskClient) -> None:
    """「五份切好三份、两份坏了」是正常结果，所以 200 + 逐项结果。"""
    batch_id = new_batch(migrated_client)
    upload(migrated_client, batch_id, "ok.pdf", pdf_bytes(2))
    bad = upload(migrated_client, batch_id, "bad.pdf", b"%PDF-1.4\nnope").get_json()

    response = migrated_client.post(f"{INTAKE}/{batch_id}/process")

    assert response.status_code == 200
    body = response.get_json()
    # 两个文件都已经处理过了（上传时当场切完），所以队列是空的。
    assert body["results"] == []
    assert body["batch"]["id"] == batch_id

    retry = migrated_client.post(
        f"{INTAKE}/{batch_id}/process", json={"retry_failed": True}
    )
    assert retry.status_code == 200
    results = retry.get_json()["results"]
    assert [item["file"]["original_name"] for item in results] == ["bad.pdf"]
    assert results[0]["outcome"] == "failed"
    assert results[0]["file"]["id"] == bad["file"]["id"]


def test_process_rejects_unknown_fields(migrated_client: FlaskClient) -> None:
    batch_id = new_batch(migrated_client)

    assert migrated_client.post(
        f"{INTAKE}/{batch_id}/process", json={"force": True}
    ).status_code == 400
    assert migrated_client.post(
        f"{INTAKE}/{batch_id}/process", json={"retry_failed": "yes"}
    ).status_code == 400


# --- 移除文件 ---------------------------------------------------------------


def test_removing_a_file_says_whether_the_bytes_are_still_referenced(
    migrated_client: FlaskClient,
) -> None:
    """移除文件不等于能删盘上的字节——别的批次可能还在用同一份。

    第 16 节：这个批次里的记录是**真删**（引用、页、分类、撤销日志一起走），
    但 `intake_files` 那行字节与磁盘上的原件不动，`bytes_still_referenced`
    回答「现在还有没有人用它」。
    """
    content = pdf_bytes(2)
    first_batch = new_batch(migrated_client)
    second_batch = new_batch(migrated_client)
    shared = upload(migrated_client, first_batch, "x.pdf", content).get_json()
    upload(migrated_client, second_batch, "x.pdf", content)

    response = migrated_client.delete(
        f"{INTAKE}/{first_batch}/files/{shared['file']['id']}"
    )

    assert response.status_code == 200
    body = response.get_json()
    assert body["file"]["original_name"] == "x.pdf"  # 删掉之前那条引用的样子
    assert body["removed_item_count"] == 2
    assert body["bytes_still_referenced"] is True
    # 移除之后这个批次的卡片里不再有它的页，别的批次一页不少。
    assert migrated_client.get(f"{INTAKE}/{first_batch}/items").get_json()["total"] == 0
    assert migrated_client.get(f"{INTAKE}/{second_batch}/items").get_json()["total"] == 2
    batch = migrated_client.get(f"{INTAKE}/{first_batch}").get_json()
    assert batch["files"] == []
    # 同一份文件再传回来：全新的一份，照常切出两页。
    again = upload(migrated_client, first_batch, "x.pdf", content)
    assert again.status_code == 201, again.get_json()
    assert migrated_client.get(f"{INTAKE}/{first_batch}/items").get_json()["total"] == 2


# --- 路径里的归属 -----------------------------------------------------------


def test_a_file_from_another_batch_is_a_404_not_someone_elses_original(
    migrated_client: FlaskClient,
) -> None:
    """换个批次号试试，不该变成一条能读到别人原件的路径。"""
    mine = new_batch(migrated_client)
    other = new_batch(migrated_client)
    uploaded = upload(migrated_client, mine, "mine.pdf", pdf_bytes(2)).get_json()
    file_id = uploaded["file"]["id"]
    item_id = migrated_client.get(f"{INTAKE}/{mine}/items").get_json()["items"][0]["id"]

    assert migrated_client.get(
        f"{INTAKE}/{other}/files/{file_id}/original"
    ).status_code == 404
    assert migrated_client.get(
        f"{INTAKE}/{other}/items/{item_id}/original"
    ).status_code == 404
    assert migrated_client.delete(f"{INTAKE}/{other}/files/{file_id}").status_code == 404
    # 自己的批次照样能读。
    assert migrated_client.get(
        f"{INTAKE}/{mine}/files/{file_id}/original"
    ).status_code == 200


def test_an_unknown_file_or_item_is_a_404(migrated_client: FlaskClient) -> None:
    batch_id = new_batch(migrated_client)

    assert migrated_client.get(f"{INTAKE}/{batch_id}/files/777/original").status_code == 404
    assert migrated_client.get(f"{INTAKE}/{batch_id}/items/777/original").status_code == 404


# --- 与旧单张上传路径并存 ---------------------------------------------------


def test_the_legacy_single_upload_api_still_works_alongside(
    migrated_client: FlaskClient,
) -> None:
    """M03 验收第三条：旧单张上传 API 不受影响，而且跨路径重复只提示不阻断。"""
    content = png_bytes()
    legacy = migrated_client.post(
        "/api/invoices",
        data={"files": (io.BytesIO(content), "legacy.png"), "recognize": "false"},
        content_type="multipart/form-data",
    )
    assert legacy.status_code == 201
    invoice_id = legacy.get_json()["id"]

    batch_id = new_batch(migrated_client)
    response = upload(migrated_client, batch_id, "same.png", content)

    assert response.status_code == 201
    assert response.get_json()["same_bytes_invoice_ids"] == [invoice_id]
    assert response.get_json()["ingest"]["outcome"] == "ingested"
    # 旧路径自己的全局重复拦截仍然有效。
    duplicate = migrated_client.post(
        "/api/invoices",
        data={"files": (io.BytesIO(content), "again.png"), "recognize": "false"},
        content_type="multipart/form-data",
    )
    assert duplicate.status_code == 409


def test_marking_a_page_as_not_a_purchase_document_over_http(
    migrated_client, intake_service
) -> None:
    """U01a 的整理页入口：POST 归档、DELETE 撤销，都带乐观锁版本号。"""
    import hashlib

    batch = intake_service.create_batch()
    ref = intake_service.register_file(
        batch.id, storage_key="synthetic/u01a-api.pdf",
        sha256=hashlib.sha256(b"u01a api bytes").hexdigest(), size=64,
        original_name="mixed.pdf", content_type="application/pdf",
    ).ref
    rows = intake_service.record_items(ref.id, pages=[1, 2])
    url = f"/api/intake-batches/{batch.id}/items/{rows[0].id}/not-purchase"

    response = migrated_client.post(url, json={"version": rows[0].version})
    assert response.status_code == 200, response.get_json()
    assert response.get_json()["not_purchase_at"] is not None
    archived_version = response.get_json()["version"]

    # 版本号对不上就 409，与整理页其它写操作一致。
    assert migrated_client.post(url, json={"version": 999}).status_code == 409

    listing = f"/api/intake-batches/{batch.id}/items"
    assert migrated_client.get(listing).get_json()["total"] == 1
    assert migrated_client.get(f"{listing}?not_purchase=true").get_json()["total"] == 1
    assert migrated_client.get(f"{listing}?not_purchase=all").get_json()["total"] == 2
    # 拼错的取值直接报错，不悄悄当成缺省。
    assert migrated_client.get(f"{listing}?not_purchase=yep").status_code == 400

    response = migrated_client.delete(url, json={"version": archived_version})
    assert response.status_code == 200, response.get_json()
    assert response.get_json()["not_purchase_at"] is None
    assert migrated_client.get(listing).get_json()["total"] == 2
