"""U01a / U01b / U02 的业务测试，跑在第二批 8 张真实单据的夹具上（U04）。

这一组用例对着 `docs/multifiles_update.md` 的三条写：

- **U01a**「这不是进货单」：一下归档，不建草稿、不写采购记录、不要求逐行写原因；
  归档不是删除，可以撤销；已经入账的行会被挡住。整理页与填表页两个入口。
- **U01b** 那句提示：判断题的回答 + 不要模型的硬判据（零行 + 零金额）。
  **只提示**——它不改变任何状态，也不阻止任何操作。
- **U02** 整页对账提前到放行之前：对得平就放行数字格，对不平**只在单格可解释时**
  才定位到那一格；双模型一致的商品名称独立放行。

夹具里的数字是逐张手算核对过的（见 `tests/fixtures_second_batch.py`），
所以这些用例跑的是真实的纸，不是编出来的算例。
"""

from __future__ import annotations

import json
from decimal import Decimal

import pytest

from src.db import Database
from src.errors import ConflictError
from src.integrations.crosscheck import AGREEMENT_NOTE
from src.models import FoodItem, Invoice, InvoiceLine, utcnow
from src.services.catalog.ingredients import FoodItemView, IngredientService
from src.services.purchasing.prices import PriceService
from src.services.invoicing.invoices import (
    HINT_GOODS_KIND,
    HINT_MONEY_DIRECTION,
    HINT_NO_LINES_NO_AMOUNT,
    INVOICE_STATUS_NOT_PURCHASE,
    LOCATED_EXTRA_LINE,
    LOCATED_ONLY_BLANK,
    LOCATED_ROW_ARITHMETIC,
    PAGE_CHECK_BALANCED,
    PAGE_CHECK_MISMATCH,
    PAGE_CHECK_NO_LINES,
    PAGE_CHECK_NO_TOTAL,
    ConfirmOption,
    InvoiceService,
    InvoiceView,
)
from tests.fixtures_second_batch import BY_IDENT, RECONCILABLE, SECOND_BATCH


# --- 造一张「纸面读出来了、草稿还是空的」的单据 -------------------------------
#
# 分歧、单模型结果或尚未预填的数字格仍为空，原文在 `raw_fields` 中。
# U02 要验的是这个形状，所以夹具直接造空草稿与纸面原文。


def paper_cell(raw: str | None) -> dict:
    if raw is None:
        return {"status": "unreadable", "raw_text": None}
    return {"status": "recognized", "raw_text": raw, "confidence": None,
            "page": 1, "box": None}


def handwritten_invoice(
    database: Database,
    *,
    amounts: list[str | None],
    total: str | None,
    quantities: list[str | None] | None = None,
    prices: list[str | None] | None = None,
    descriptions: list[str | None] | None = None,
    units: list[str | None] | None = None,
    agreed_fields: set[str] | None = None,
    description_agreement: str | None = None,
    total_in_header: bool = False,
    purchase_doc: dict | None = None,
    recognized: bool = True,
) -> int:
    """落一张草稿：数字格全空，纸面原文留在 `raw_fields` / `raw_document_fields`。"""
    count = len(amounts)
    quantities = quantities or [None] * count
    prices = prices or [None] * count
    descriptions = descriptions or [None] * count
    units = units or [None] * count
    agreed_fields = agreed_fields or set()
    with database.unit_of_work() as session:
        invoice = Invoice(
            currency="USD",
            invoice_total=Decimal(total) if (total and total_in_header) else None,
            recognized_at=utcnow() if recognized else None,
            recognition_provider="stub",
            recognition_is_fake=False,
            raw_document_fields=json.dumps(
                {
                    "provider": "stub",
                    "fields": {"invoice_total": paper_cell(total)},
                    "purchase_doc": purchase_doc,
                },
                ensure_ascii=False,
            ),
        )
        session.add(invoice)
        session.flush()
        for index, amount in enumerate(amounts, start=1):
            description_cell = paper_cell(descriptions[index - 1])
            if description_agreement is not None or "item_description" in agreed_fields:
                description_cell["agreement"] = description_agreement or AGREEMENT_NOTE
            amount_cell = paper_cell(amount)
            quantity_cell = paper_cell(quantities[index - 1])
            price_cell = paper_cell(prices[index - 1])
            unit_cell = paper_cell(units[index - 1])
            for field, cell in (
                ("line_amount", amount_cell), ("quantity", quantity_cell),
                ("unit_price", price_cell), ("unit", unit_cell),
            ):
                if field in agreed_fields:
                    cell["agreement"] = AGREEMENT_NOTE
            session.add(
                InvoiceLine(
                    invoice_id=invoice.id,
                    line_no=index,
                    raw_fields=json.dumps(
                        {
                            "fields": {
                                "line_amount": amount_cell,
                                "quantity": quantity_cell,
                                "unit_price": price_cell,
                                "item_description": description_cell,
                                "unit": unit_cell,
                            }
                        },
                        ensure_ascii=False,
                    ),
                )
            )
        session.flush()
        return invoice.id


# --- U02：整页对账 ------------------------------------------------------------


@pytest.mark.parametrize("sample", RECONCILABLE, ids=lambda s: s.ident)
def test_every_usable_real_sample_reconciles_to_the_cent(sample) -> None:
    """6 张能用的真实单据，各行金额之和 = 纸面总额，**分毫不差**（第 2.1 节）。

    这一条不碰代码，它守的是**夹具本身**：U02 的全部论证建立在「这个等式在真实的纸
    上成立」之上，夹具抄错一个数，下面那些用例就会在一个假前提上全绿。
    """
    assert sample.reconciles, f"{sample.ident}: {sample.line_sum} != {sample.paper_total}"


@pytest.mark.parametrize("sample", RECONCILABLE, ids=lambda s: s.ident)
def test_a_balanced_page_releases_its_number_cells(
    invoice_service: InvoiceService, migrated_database: Database, sample
) -> None:
    """对得平 → 这一页的数字格放行：空格子一次填好，不再逐格点「此数据正确」。"""
    invoice_id = handwritten_invoice(
        migrated_database,
        amounts=[str(value) for value in sample.line_amounts],
        total=str(sample.paper_total),
    )
    view = invoice_service.get_invoice(invoice_id)

    assert view.page_check.status == PAGE_CHECK_BALANCED
    assert view.page_check.paper_total == sample.paper_total
    assert view.page_check.line_total == sample.line_sum
    assert view.page_check.paper_total_source == "paper_text"
    released = {cell.line_no: cell.value for cell in view.page_check.released}
    assert released == dict(enumerate(sample.line_amounts, start=1))

    stored = invoice_service.accept_page_numbers(invoice_id)
    assert [line.line_amount for line in stored.lines] == list(sample.line_amounts)
    # 放行之后没有东西可再放行：闸门写在数据里，不是界面上的一个开关。
    assert stored.page_check.released == ()
    assert stored.page_check.status == PAGE_CHECK_BALANCED


def test_the_header_total_wins_over_the_paper_text_when_it_is_already_parsed(
    invoice_service: InvoiceService, migrated_database: Database
) -> None:
    """印刷件的总额已经预填进 `invoices.invoice_total`，那就用它，并说明来源。"""
    sample = BY_IDENT["R05"]
    invoice_id = handwritten_invoice(
        migrated_database,
        amounts=[str(value) for value in sample.line_amounts],
        total=str(sample.paper_total),
        total_in_header=True,
    )
    view = invoice_service.get_invoice(invoice_id)
    assert view.page_check.paper_total_source == "header"
    assert view.page_check.status == PAGE_CHECK_BALANCED


def test_row_arithmetic_releases_quantity_and_price_only_when_it_also_balances(
    invoice_service: InvoiceService, migrated_database: Database
) -> None:
    """数量与单价要**第二条独立算术**才放行：行内 数量 × 单价 ≈ 金额。

    R01 第 1 行纸上没有價格那一格，第 2 行写着 `3.5x × 10盒 = 35`。于是三行的金额
    全部放行，而数量/单价只放行第 2 行那一对。
    """
    invoice_id = handwritten_invoice(
        migrated_database,
        amounts=["60", "35", "23.99"],
        quantities=[None, "10", None],
        prices=[None, "3.5", None],
        total="118.99",
    )
    view = invoice_service.get_invoice(invoice_id)

    assert view.page_check.status == PAGE_CHECK_BALANCED
    released = {(cell.line_no, cell.field): cell.basis for cell in view.page_check.released}
    assert released == {
        (1, "line_amount"): "page_total",
        (2, "line_amount"): "page_total",
        (2, "quantity"): LOCATED_ROW_ARITHMETIC,
        (2, "unit_price"): LOCATED_ROW_ARITHMETIC,
        (3, "line_amount"): "page_total",
    }


def test_row_arithmetic_locates_the_single_misread_cell(
    invoice_service: InvoiceService, migrated_database: Database
) -> None:
    """R01 的真实情形：金额第 2 行肉眼读像 `75`。

    `60+75+23.99 = 158.99 ≠ 118.99`，而同一行印着 `價格 3.5x × 數量 10盒`。
    **两条独立算术同时指向「这一格是 35」**，所以定位到那一格、给出 35。
    """
    invoice_id = handwritten_invoice(
        migrated_database,
        amounts=["60", "75", "23.99"],
        quantities=[None, "10", None],
        prices=[None, "3.5", None],
        total="118.99",
    )
    check = invoice_service.get_invoice(invoice_id).page_check

    assert check.status == PAGE_CHECK_MISMATCH
    assert check.difference == Decimal("-40.00")
    assert check.located is not None
    assert (check.located.line_no, check.located.field) == (2, "line_amount")
    assert check.located.current == Decimal("75.00")
    assert check.located.suggested == Decimal("35.00")
    assert check.located.reason == LOCATED_ROW_ARITHMETIC
    assert check.released == ()  # 对不平就一格都不放行


def test_the_difference_names_the_crossed_out_line(
    invoice_service: InvoiceService, migrated_database: Database
) -> None:
    """R02 的真实情形：划掉的总额 577 − 最终总额 554 = 23，正好是那条划掉的行。

    这里把那条划掉的行也读了进来（模型会读到它），于是差额自己说出了多出来的是哪一行。
    """
    sample = BY_IDENT["R02"]
    amounts = [str(value) for value in sample.line_amounts]
    amounts.insert(5, str(sample.crossed_out_amount))
    invoice_id = handwritten_invoice(
        migrated_database, amounts=amounts, total=str(sample.paper_total)
    )
    check = invoice_service.get_invoice(invoice_id).page_check

    assert check.status == PAGE_CHECK_MISMATCH
    assert check.difference == -sample.crossed_out_amount
    assert check.located is not None
    assert check.located.line_no == 6
    assert check.located.current == sample.crossed_out_amount
    assert check.located.reason == LOCATED_EXTRA_LINE
    assert "划掉" in check.located.message


def test_two_possible_corrections_locate_nothing(
    invoice_service: InvoiceService, migrated_database: Database
) -> None:
    """⚠️ 无唯一解时**只标整页，不猜**。

    两行都是 23，去掉哪一行都对平——在多错的单子上指出一格，会给出一个看起来很确定
    的错误答案，那比不定位更糟。
    """
    invoice_id = handwritten_invoice(
        migrated_database, amounts=["60", "23", "23"], total="83"
    )
    check = invoice_service.get_invoice(invoice_id).page_check

    assert check.status == PAGE_CHECK_MISMATCH
    assert check.located is None
    assert any("没有唯一解" in note for note in check.notes)


def test_a_mismatch_that_no_single_cell_explains_marks_the_page_only(
    invoice_service: InvoiceService, migrated_database: Database
) -> None:
    invoice_id = handwritten_invoice(
        migrated_database, amounts=["60", "35", "23.99"], total="500"
    )
    check = invoice_service.get_invoice(invoice_id).page_check

    assert check.status == PAGE_CHECK_MISMATCH
    assert check.located is None
    assert any("只标整页" in note for note in check.notes)


def test_one_blank_amount_is_located_as_the_blank_cell(
    invoice_service: InvoiceService, migrated_database: Database
) -> None:
    """只有一格空着时，差额就是那一格该填的数。"""
    invoice_id = handwritten_invoice(
        migrated_database, amounts=["60", None, "23.99"], total="118.99"
    )
    check = invoice_service.get_invoice(invoice_id).page_check

    assert check.unreadable_lines == 1
    assert check.located is not None
    assert check.located.reason == LOCATED_ONLY_BLANK
    assert check.located.suggested == Decimal("35.00")


def test_two_blank_amounts_give_no_difference_at_all(
    invoice_service: InvoiceService, migrated_database: Database
) -> None:
    """⚠️ 少算了两格的和报出来的差额，看起来像一个具体的错误。所以不报。"""
    invoice_id = handwritten_invoice(
        migrated_database, amounts=["60", None, None], total="118.99"
    )
    check = invoice_service.get_invoice(invoice_id).page_check

    assert check.status == PAGE_CHECK_MISMATCH
    assert check.difference is None
    assert check.located is None
    assert check.unreadable_lines == 2


def test_a_paper_without_a_total_cannot_be_checked_and_says_so(
    invoice_service: InvoiceService, migrated_database: Database
) -> None:
    """没有总额不是 0 差额，是没法对——手写采购单常常如此。"""
    invoice_id = handwritten_invoice(migrated_database, amounts=["60", "35"], total=None)
    check = invoice_service.get_invoice(invoice_id).page_check

    assert check.status == PAGE_CHECK_NO_TOTAL
    assert check.difference is None
    assert check.released == ()


def test_two_models_agree_on_a_description_and_it_is_released(
    invoice_service: InvoiceService, migrated_database: Database
) -> None:
    invoice_id = handwritten_invoice(
        migrated_database, amounts=["12"], total="12",
        descriptions=["  Ｒｉｃｅ  "], description_agreement=AGREEMENT_NOTE,
    )
    check = invoice_service.get_invoice(invoice_id).page_check
    assert check.status == PAGE_CHECK_BALANCED
    text_cells = [cell for cell in check.released if cell.field == "description"]
    assert len(text_cells) == 1
    assert (text_cells[0].value, text_cells[0].raw_text, text_cells[0].basis) == (
        "Rice", "  Ｒｉｃｅ  ", "model_agreement",
    )

    stored = invoice_service.accept_page_numbers(invoice_id)
    assert stored.lines[0].description == "Rice"
    assert stored.page_check.released == ()


def test_agreed_description_is_released_without_a_paper_total(
    invoice_service: InvoiceService, migrated_database: Database
) -> None:
    invoice_id = handwritten_invoice(
        migrated_database, amounts=["12"], total=None,
        descriptions=["Rice"], description_agreement=AGREEMENT_NOTE,
    )
    check = invoice_service.get_invoice(invoice_id).page_check
    assert check.status == PAGE_CHECK_NO_TOTAL
    assert [(cell.field, cell.value, cell.basis) for cell in check.released] == [
        ("description", "Rice", "model_agreement"),
    ]
    stored = invoice_service.accept_page_numbers(invoice_id)
    assert stored.lines[0].description == "Rice"
    assert stored.lines[0].line_amount is None


def test_description_without_model_agreement_is_not_released(
    invoice_service: InvoiceService, migrated_database: Database
) -> None:
    invoice_id = handwritten_invoice(
        migrated_database, amounts=["12"], total=None, descriptions=["Rice"],
    )
    check = invoice_service.get_invoice(invoice_id).page_check
    assert check.status == PAGE_CHECK_NO_TOTAL
    assert check.released == ()
    with pytest.raises(ConflictError):
        invoice_service.accept_page_numbers(invoice_id)
    assert invoice_service.get_invoice(invoice_id).lines[0].description is None


def test_all_five_agreed_line_fields_release_without_a_page_total(
    invoice_service: InvoiceService, migrated_database: Database
) -> None:
    invoice_id = handwritten_invoice(
        migrated_database, amounts=["12"], total=None,
        quantities=["2"], prices=["6"], descriptions=["Rice"], units=["ｌｂｓ．"],
        agreed_fields={"item_description", "quantity", "unit_price", "line_amount", "unit"},
    )
    check = invoice_service.get_invoice(invoice_id).page_check
    assert check.status == PAGE_CHECK_NO_TOTAL
    assert {cell.field: (cell.value, cell.basis) for cell in check.released} == {
        "description": ("Rice", "model_agreement"),
        "purchase_unit": ("lbs.", "model_agreement"),
        "quantity": (Decimal("2"), "model_agreement"),
        "unit_price": (Decimal("6"), "model_agreement"),
        "line_amount": (Decimal("12"), "model_agreement"),
    }
    line_id = invoice_service.get_invoice(invoice_id).lines[0].id
    with migrated_database.unit_of_work() as session:
        line_record = session.get(InvoiceLine, line_id)
        assert line_record is not None
        line_record.review_metadata = json.dumps({"issues": [
            {"field": "unit", "code": "needs_review", "message": "请核对单位"},
        ]}, ensure_ascii=False)
    line = invoice_service.accept_page_numbers(invoice_id).lines[0]
    assert (line.description, line.purchase_unit, line.quantity,
            line.unit_price, line.line_amount) == (
        "Rice", "lbs.", Decimal("2"), Decimal("6"), Decimal("12"),
    )
    assert line.review_issues == ()


def test_agreed_numbers_release_on_mismatch_and_do_not_duplicate_arithmetic(
    invoice_service: InvoiceService, migrated_database: Database
) -> None:
    agreed = {"quantity", "unit_price", "line_amount", "unit"}
    mismatch_id = handwritten_invoice(
        migrated_database, amounts=["13"], total="12", quantities=["2"], prices=["6"],
        units=["lbs."], agreed_fields=agreed,
    )
    mismatch = invoice_service.get_invoice(mismatch_id).page_check
    assert mismatch.status == PAGE_CHECK_MISMATCH
    assert {cell.field for cell in mismatch.released} == {
        "quantity", "unit_price", "line_amount", "purchase_unit",
    }
    assert all(cell.basis == "model_agreement" for cell in mismatch.released)

    balanced_id = handwritten_invoice(
        migrated_database, amounts=["12"], total="12", quantities=["2"], prices=["6"],
        units=["lbs."], agreed_fields=agreed,
    )
    balanced = invoice_service.get_invoice(balanced_id).page_check
    assert [(cell.field, cell.basis) for cell in balanced.released] == [
        ("line_amount", "page_total"), ("quantity", "row_arithmetic"),
        ("unit_price", "row_arithmetic"), ("purchase_unit", "model_agreement"),
    ]


def test_releasing_an_unbalanced_page_is_refused(
    invoice_service: InvoiceService, migrated_database: Database
) -> None:
    """闸门在服务端，不在界面上。"""
    invoice_id = handwritten_invoice(
        migrated_database, amounts=["60", "75", "23.99"], total="118.99"
    )
    with pytest.raises(ConflictError) as error:
        invoice_service.accept_page_numbers(invoice_id)
    assert error.value.details["page_check_status"] == PAGE_CHECK_MISMATCH


def test_release_never_overwrites_a_value_a_person_typed(
    invoice_service: InvoiceService, migrated_database: Database
) -> None:
    """放行是给**空格子**的。人填过的那一格不在 `released` 里。"""
    invoice_id = handwritten_invoice(
        migrated_database, amounts=["60", "35", "23.99"], total="118.99"
    )
    view = invoice_service.get_invoice(invoice_id)
    second = next(line for line in view.lines if line.line_no == 2)
    invoice_service.update_line(invoice_id, second.id, line_amount="35.00")

    check = invoice_service.get_invoice(invoice_id).page_check
    assert check.status == PAGE_CHECK_BALANCED
    assert {cell.line_no for cell in check.released} == {1, 3}


def test_a_row_with_no_printed_unit_price_gets_one_from_the_amount(
    invoice_service: InvoiceService, migrated_database: Database
) -> None:
    """R01 第 1 行的形状：纸上只印了金额，数量是 1，单价那一格是空的。

    真发票一般单价与数量都印；没印单价的那种多半是数量为 1，让人把金额再敲一遍
    是白敲。⚠️ 它只是**候选**——`unit_price` 本身仍然是空的，要人在界面上点过
    「此数据正确」才落进草稿，所以进价格历史的单价仍然每一个都是人点头过的。
    """
    invoice_id = handwritten_invoice(
        migrated_database, amounts=["60", "35", "23.99"], total="118.99"
    )
    first = next(
        line for line in invoice_service.get_invoice(invoice_id).lines if line.line_no == 1
    )
    invoice_service.update_line(invoice_id, first.id, quantity="1", line_amount="60.00")

    line = next(
        item for item in invoice_service.get_invoice(invoice_id).lines if item.line_no == 1
    )
    assert line.unit_price is None
    assert line.unit_price_from_amount == Decimal("60")


def test_the_derived_unit_price_divides_by_the_quantity_not_just_by_one(
    invoice_service: InvoiceService, migrated_database: Database
) -> None:
    """数量不是 1 也照算，只要除得尽：R01 第 2 行是 `10 罐 × 3.50 = 35`。"""
    invoice_id = handwritten_invoice(
        migrated_database, amounts=["60", "35", "23.99"], total="118.99"
    )
    second = next(
        line for line in invoice_service.get_invoice(invoice_id).lines if line.line_no == 2
    )
    invoice_service.update_line(invoice_id, second.id, quantity="10", line_amount="35.00")

    line = next(
        item for item in invoice_service.get_invoice(invoice_id).lines if item.line_no == 2
    )
    assert line.unit_price_from_amount == Decimal("3.5")


def test_a_unit_price_that_does_not_divide_evenly_is_not_offered(
    invoice_service: InvoiceService, migrated_database: Database
) -> None:
    """⚠️ 除不尽就不给，**而且不留容差**。

    `60 ÷ 7 = 8.5714…`，量化到 4 位再乘回 7 是 `59.9998`。按容差判会把它放过去
    （四舍五入到分正好是 `60.00`），于是系统亲手造出一行「数量 × 单价 ≠ 金额」
    ——那正是 U14 要当场喊出来的那种错。宁可让人自己填。
    """
    invoice_id = handwritten_invoice(
        migrated_database, amounts=["60", "35", "23.99"], total="118.99"
    )
    first = next(
        line for line in invoice_service.get_invoice(invoice_id).lines if line.line_no == 1
    )
    invoice_service.update_line(invoice_id, first.id, quantity="7", line_amount="60.00")

    line = next(
        item for item in invoice_service.get_invoice(invoice_id).lines if item.line_no == 1
    )
    assert line.unit_price_from_amount is None


def test_no_derived_unit_price_when_the_row_already_has_one(
    invoice_service: InvoiceService, migrated_database: Database
) -> None:
    """已经有单价就不再给候选——它是填空的，不是拿算出来的值去盖人填的值。"""
    invoice_id = handwritten_invoice(
        migrated_database, amounts=["60", "35", "23.99"], total="118.99"
    )
    first = next(
        line for line in invoice_service.get_invoice(invoice_id).lines if line.line_no == 1
    )
    invoice_service.update_line(
        invoice_id, first.id, quantity="1", unit_price="60.00", line_amount="60.00"
    )

    line = next(
        item for item in invoice_service.get_invoice(invoice_id).lines if item.line_no == 1
    )
    assert line.unit_price_from_amount is None


def test_a_row_still_waiting_for_its_quantity_gets_no_derived_unit_price(
    invoice_service: InvoiceService, migrated_database: Database
) -> None:
    """只有金额、数量还空着就算不出单价——`金额 ÷ 数量` 要两个数都在。"""
    invoice_id = handwritten_invoice(
        migrated_database, amounts=["60", "35", "23.99"], total="118.99"
    )
    first = next(
        line for line in invoice_service.get_invoice(invoice_id).lines if line.line_no == 1
    )
    invoice_service.update_line(invoice_id, first.id, line_amount="60.00")

    line = next(
        item for item in invoice_service.get_invoice(invoice_id).lines if item.line_no == 1
    )
    assert line.quantity is None
    assert line.unit_price_from_amount is None


def test_skipped_lines_leave_the_page_check(
    invoice_service: InvoiceService, migrated_database: Database
) -> None:
    """标成「移除这一行」的行不参与对账：人已经说过它不算数了。"""
    invoice_id = handwritten_invoice(
        migrated_database, amounts=["60", "23", "35", "23.99"], total="118.99"
    )
    view = invoice_service.get_invoice(invoice_id)
    extra = next(line for line in view.lines if line.line_no == 2)
    invoice_service.update_line(invoice_id, extra.id, status="skipped",
                                skip_reason="纸上这一行被划掉了")

    check = invoice_service.get_invoice(invoice_id).page_check
    assert check.counted_lines == 3
    assert check.status == PAGE_CHECK_BALANCED


def test_r08_passes_the_page_check_which_is_exactly_why_u01_exists(
    invoice_service: InvoiceService, migrated_database: Database
) -> None:
    """⚠️ 样本 R08（外卖平台出餐单）**对得平**：203.40 + 18.04 = 221.44。

    整页对账在它身上完全通过——U02 抓不到「把各行与总额一起改成自洽」的形状。
    把它和真发票分开的是钱的方向与商品性质，那两条归 U01。**两道闸门各管各的，
    不互相兜底**，所以这一条用例是故意断言「U02 放行了一张不是进货单的纸」。
    """
    invoice_id = handwritten_invoice(
        migrated_database, amounts=["203.40", "18.04"], total="221.44",
        purchase_doc={"money_direction": "we_receive", "goods_kind": "prepared_food",
                      "evidence": "Miso Ramen"},
    )
    view = invoice_service.get_invoice(invoice_id)

    assert view.page_check.status == PAGE_CHECK_BALANCED
    assert view.purchase_doc_hint is not None
    assert view.purchase_doc_hint.message == "本页可能不是进货单，请核实"
    assert set(view.purchase_doc_hint.reasons) == {HINT_MONEY_DIRECTION, HINT_GOODS_KIND}


# --- U01b：那一句提示 ---------------------------------------------------------


def test_a_real_invoice_gets_no_hint(
    invoice_service: InvoiceService, migrated_database: Database
) -> None:
    sample = BY_IDENT["R03"]
    invoice_id = handwritten_invoice(
        migrated_database,
        amounts=[str(value) for value in sample.line_amounts],
        total=str(sample.paper_total),
        purchase_doc={"money_direction": "we_pay",
                      "goods_kind": "ingredients_or_supplies", "evidence": "BILL TO"},
    )
    assert invoice_service.get_invoice(invoice_id).purchase_doc_hint is None


def test_the_hard_rule_catches_the_oil_pickup_slip_without_any_model(
    invoice_service: InvoiceService, migrated_database: Database
) -> None:
    """R06：零行 + 零金额。**一次模型调用都不用**。"""
    invoice_id = handwritten_invoice(
        migrated_database, amounts=[], total=None, purchase_doc=None
    )
    view = invoice_service.get_invoice(invoice_id)

    assert view.page_check.status == PAGE_CHECK_NO_LINES
    assert view.purchase_doc_hint is not None
    assert view.purchase_doc_hint.reasons == (HINT_NO_LINES_NO_AMOUNT,)


def test_an_invoice_that_has_not_been_read_yet_is_not_called_suspicious(
    invoice_service: InvoiceService, migrated_database: Database
) -> None:
    """⚠️ 「还没读」与「读完了纸上什么也没有」必须分得开。

    刚上传、识别还没跑的单据也是 0 行 0 金额；给它挂一句「可能不是进货单」是假话。
    与 M05 的 `recognition_status` 分 `done` 与 NULL 是同一条。
    """
    invoice_id = handwritten_invoice(
        migrated_database, amounts=[], total=None, recognized=False
    )
    assert invoice_service.get_invoice(invoice_id).purchase_doc_hint is None


def test_an_unknown_answer_from_the_model_never_raises_a_hint(
    invoice_service: InvoiceService, migrated_database: Database
) -> None:
    """拿不准就是拿不准：越界与 `unclear` 都不产生提示。"""
    invoice_id = handwritten_invoice(
        migrated_database, amounts=["60"], total="60",
        purchase_doc={"money_direction": "unclear", "goods_kind": "unclear",
                      "evidence": None},
    )
    assert invoice_service.get_invoice(invoice_id).purchase_doc_hint is None


def test_the_hint_blocks_nothing(
    invoice_service: InvoiceService, migrated_database: Database,
    food_item: FoodItemView,
) -> None:
    """**只提示，不折叠、不跳过、不自动归档。** 挂着提示的单据照样能填、能入账。"""
    invoice_id = handwritten_invoice(
        migrated_database, amounts=["203.40"], total="203.40",
        purchase_doc={"money_direction": "we_receive", "goods_kind": "prepared_food",
                      "evidence": "Miso Ramen"},
    )
    view = invoice_service.get_invoice(invoice_id)
    assert view.purchase_doc_hint is not None
    assert view.not_purchase_at is None  # 没有被自动归档

    line = view.lines[0]
    invoice_service.update_line(
        invoice_id, line.id, quantity="1", purchase_unit="each",
        unit_price="203.40", line_amount="203.40", food_item_id=food_item.id,
        purchase_date="2026-12-04",
    )
    outcome = invoice_service.confirm_lines(invoice_id)
    assert outcome.confirmed_count == 1


def test_booking_uses_a_new_measurement_unit_for_existing_food_but_not_a_bag(
    invoice_service: InvoiceService, migrated_database: Database,
    ingredient_service: IngredientService, food_item: FoodItemView,
) -> None:
    def book(unit: str) -> None:
        invoice_id = handwritten_invoice(migrated_database, amounts=["20"], total="20")
        line = invoice_service.get_invoice(invoice_id).lines[0]
        invoice_service.update_line(
            invoice_id, line.id, description="Ground Beef", quantity="1",
            purchase_unit=unit, unit_price="20", line_amount="20",
            food_item_id=food_item.id, purchase_date="2026-12-04",
        )
        outcome = invoice_service.confirm_lines(invoice_id)
        assert outcome.confirmed_count == 1, outcome.results

    book("袋")
    assert ingredient_service.get_food_item(food_item.id).base_unit == "lb"

    book("kg")
    assert ingredient_service.get_food_item(food_item.id).base_unit == "kg"


def test_legacy_bag_base_asks_for_conversion_and_adopts_confirmed_unit(
    invoice_service: InvoiceService, migrated_database: Database,
    ingredient_service: IngredientService, price_service: PriceService,
    food_item: FoodItemView,
) -> None:
    with migrated_database.unit_of_work() as session:
        session.get(FoodItem, food_item.id).base_unit = "bag"

    context = price_service.pack_spec_context(
        food_item_id=food_item.id, purchase_unit="bag", source_name="Supplier A")
    assert context["is_packaging"] is True
    assert context["needs_confirmation"] is True

    invoice_id = handwritten_invoice(migrated_database, amounts=["20"], total="20")
    line = invoice_service.get_invoice(invoice_id).lines[0]
    invoice_service.update_line(
        invoice_id, line.id, description="Ground Beef", quantity="1",
        purchase_unit="bag", unit_price="20", line_amount="20",
        food_item_id=food_item.id, purchase_date="2026-12-04",
        source_name="Supplier A",
    )
    result = invoice_service.confirm_lines(invoice_id, options=(ConfirmOption(
        line_id=line.id, pack_spec={"mode": "confirmed", "purchase_unit": "bag",
                                    "levels": [{"pack_size": "10", "pack_unit": "lb"}]},
    ),))
    assert result.confirmed_count == 1, result.results
    assert ingredient_service.get_food_item(food_item.id).base_unit == "lb"
    assert price_service.pack_spec_context(
        food_item_id=food_item.id, purchase_unit="bag", source_name="Supplier A"
    )["needs_confirmation"] is False

    # 旧数据若已经有完整的袋→磅规格，也应直接沿用，不再问一遍。
    with migrated_database.unit_of_work() as session:
        session.get(FoodItem, food_item.id).base_unit = "bag"
    assert price_service.pack_spec_context(
        food_item_id=food_item.id, purchase_unit="bag", source_name="Supplier A"
    )["needs_confirmation"] is False
    another = handwritten_invoice(migrated_database, amounts=["20"], total="20")
    next_line = invoice_service.get_invoice(another).lines[0]
    invoice_service.update_line(
        another, next_line.id, description="Ground Beef", quantity="1",
        purchase_unit="bag", unit_price="20", line_amount="20",
        food_item_id=food_item.id, purchase_date="2026-12-04",
        source_name="Supplier A",
    )
    assert invoice_service.confirm_lines(another).confirmed_count == 1
    assert ingredient_service.get_food_item(food_item.id).base_unit == "lb"


# --- U01a：「这不是进货单」按钮（单据侧）--------------------------------------


def test_archiving_an_invoice_keeps_everything_and_writes_no_purchase(
    invoice_service: InvoiceService, migrated_database: Database
) -> None:
    """一下归档：不建草稿、不写采购记录、不要求逐行写跳过原因，原件与行都留着。"""
    invoice_id = handwritten_invoice(
        migrated_database, amounts=["203.40", "18.04"], total="221.44"
    )
    before = invoice_service.get_invoice(invoice_id)

    view = invoice_service.mark_not_purchase(invoice_id)

    assert view.status == INVOICE_STATUS_NOT_PURCHASE
    assert view.not_purchase_at is not None
    assert len(view.lines) == len(before.lines)
    assert all(line.purchase_id is None for line in view.lines)
    assert all(line.skip_reason is None for line in view.lines)


def test_archiving_is_not_voiding(
    invoice_service: InvoiceService, migrated_database: Database
) -> None:
    """⚠️ 归档与作废是两件事：作废连原件一起删，归档一个字都不删，而且撤得回来。"""
    invoice_id = handwritten_invoice(migrated_database, amounts=["60"], total="60")
    invoice_service.mark_not_purchase(invoice_id)
    archived = invoice_service.get_invoice(invoice_id)
    assert archived.voided_at is None

    restored = invoice_service.clear_not_purchase(invoice_id)
    assert restored.not_purchase_at is None
    assert restored.status != INVOICE_STATUS_NOT_PURCHASE
    assert len(restored.lines) == 1


def test_an_archived_invoice_cannot_be_booked(
    invoice_service: InvoiceService, migrated_database: Database,
    food_item: FoodItemView,
) -> None:
    """归档之后不许入账：拦的是**会产生事实的那一下**。"""
    invoice_id = handwritten_invoice(migrated_database, amounts=["60"], total="60")
    view = invoice_service.get_invoice(invoice_id)
    line = view.lines[0]
    invoice_service.update_line(
        invoice_id, line.id, quantity="1", purchase_unit="each", unit_price="60",
        line_amount="60", food_item_id=food_item.id, purchase_date="2026-09-21",
    )
    invoice_service.mark_not_purchase(invoice_id)

    outcome = invoice_service.confirm_lines(
        invoice_id, options=(ConfirmOption(line_id=line.id),)
    )
    assert outcome.failed_count == 1
    with pytest.raises(ConflictError, match="已归档"):
        invoice_service.complete_invoice(invoice_id)


def test_a_booked_line_blocks_archiving_and_the_message_says_what_to_do(
    invoice_service: InvoiceService, migrated_database: Database,
    food_item: FoodItemView,
) -> None:
    """已经进了价格历史的数字不能被一次归档悄悄带走。"""
    invoice_id = handwritten_invoice(migrated_database, amounts=["60"], total="60")
    line = invoice_service.get_invoice(invoice_id).lines[0]
    invoice_service.update_line(
        invoice_id, line.id, quantity="1", purchase_unit="each", unit_price="60",
        line_amount="60", food_item_id=food_item.id, purchase_date="2026-09-21",
    )
    invoice_service.confirm_lines(invoice_id)

    with pytest.raises(ConflictError) as error:
        invoice_service.mark_not_purchase(invoice_id)
    assert error.value.details["booked_line_nos"] == [1]
    assert "撤销入账" in str(error.value)


def test_archiving_twice_is_refused(
    invoice_service: InvoiceService, migrated_database: Database
) -> None:
    invoice_id = handwritten_invoice(migrated_database, amounts=["60"], total="60")
    invoice_service.mark_not_purchase(invoice_id)
    with pytest.raises(ConflictError, match="已经归档"):
        invoice_service.mark_not_purchase(invoice_id)
    invoice_service.clear_not_purchase(invoice_id)
    with pytest.raises(ConflictError, match="没有归档过"):
        invoice_service.clear_not_purchase(invoice_id)


def test_the_eight_samples_split_into_six_purchases_and_two_not() -> None:
    """守住计划第 2 节的样本清单、行数，以及两张非采购单的数据边界。"""
    expected_rows = {
        "R01": 3, "R02": 10, "R03": 2, "R04": 5,
        "R05": 4, "R06": 0, "R07": 3, "R08": 12,
    }
    assert [s.ident for s in SECOND_BATCH] == list(expected_rows)
    assert {s.ident: s.rows for s in SECOND_BATCH} == expected_rows
    assert set(BY_IDENT) == set(expected_rows)
    not_purchases = [s.ident for s in SECOND_BATCH if not s.is_purchase_document]
    assert not_purchases == ["R06", "R08"]
    assert [s.ident for s in RECONCILABLE] == [
        "R01", "R02", "R03", "R04", "R05", "R07"
    ]
    assert all(len(s.line_amounts) == s.rows for s in RECONCILABLE)
    assert BY_IDENT["R06"].line_amounts == ()
    assert BY_IDENT["R06"].paper_total is None
    # R08 的 12 个商品金额在照片上读不全；保留行数和纸面总额，不推算逐行金额。
    assert BY_IDENT["R08"].line_amounts == ()
    assert BY_IDENT["R08"].paper_total == Decimal("221.44")


# --- U01a：「这不是进货单」按钮（整理页侧）------------------------------------
#
# 这一侧的入口是**一页一次**：要归档整份文件，前端把那个文件的几页逐个发过来。
# 「整份」与「其中几页」因此不需要两套接口。


def _batch_with_pages(intake, count: int = 3):
    import hashlib

    batch = intake.create_batch()
    ref = intake.register_file(
        batch.id, storage_key="synthetic/u01a.pdf",
        sha256=hashlib.sha256(b"u01a synthetic bytes").hexdigest(), size=100,
        original_name="mixed.pdf", content_type="application/pdf",
    ).ref
    return batch.id, intake.record_items(ref.id, pages=list(range(1, count + 1)))


def test_archiving_a_page_removes_it_from_the_board_but_not_from_the_batch(
    intake_service, migrated_database
) -> None:
    """归档的卡片不再出现在分组与待归类里，但仍然在批次里查得到、撤得回。"""
    from src.services.intake.moves import IntakeMoveService

    batch_id, rows = _batch_with_pages(intake_service)
    moves = IntakeMoveService(migrated_database)

    view = intake_service.set_item_not_purchase(
        batch_id, rows[0].id, version=rows[0].version, not_purchase=True
    )
    assert view.not_purchase_at is not None

    # 建议分组里少了那一页；待归类那一桶也少了它。
    pending = next(
        group for group in moves.suggested_groups(batch_id).groups
        if group.purchase_date is None and group.source_name_normalized is None
    )
    assert pending.item_count == len(rows) - 1

    # 默认列表不含它，`not_purchase=true` 只要它，`all` 两边都要。
    assert intake_service.list_items(batch_id).total == len(rows) - 1
    archived = intake_service.list_items(batch_id, not_purchase=True)
    assert [row.id for row in archived.items] == [rows[0].id]
    assert intake_service.list_items(batch_id, not_purchase=None).total == len(rows)

    restored = intake_service.set_item_not_purchase(
        batch_id, rows[0].id, version=view.version, not_purchase=False
    )
    assert restored.not_purchase_at is None
    assert intake_service.list_items(batch_id).total == len(rows)


def test_archiving_a_page_keeps_the_date_and_seller_a_person_confirmed(
    intake_service, migrated_database
) -> None:
    """归档不是删除：人确认过的日期与商家原样留着，撤销之后组也原样回来。"""
    from src.services.intake.moves import IntakeMoveService

    batch_id, rows = _batch_with_pages(intake_service, 2)
    moves = IntakeMoveService(migrated_database)
    moves.move(batch_id, request_key="u01a-group", action="group",
               items=[{"id": rows[0].id, "version": rows[0].version}],
               purchase_date="2026-12-04", source_name="Sharebite")
    current = intake_service.get_item(rows[0].id)

    archived = intake_service.set_item_not_purchase(
        batch_id, rows[0].id, version=current.version, not_purchase=True
    )
    assert archived.decided_purchase_date is not None
    assert archived.decided_source_name == "Sharebite"
    assert all(
        group.source_name_normalized != "sharebite"
        for group in moves.groups(batch_id).groups
    )

    intake_service.set_item_not_purchase(
        batch_id, rows[0].id, version=archived.version, not_purchase=False
    )
    assert any(
        group.source_name_normalized == "sharebite"
        for group in moves.groups(batch_id).groups
    )


def test_archiving_the_same_page_twice_does_not_burn_a_version(
    intake_service
) -> None:
    """连点两次、两个标签页：状态已经对了就原样返回，不空转版本号。"""
    batch_id, rows = _batch_with_pages(intake_service, 1)
    first = intake_service.set_item_not_purchase(
        batch_id, rows[0].id, version=rows[0].version, not_purchase=True
    )
    again = intake_service.set_item_not_purchase(
        batch_id, rows[0].id, version=first.version, not_purchase=True
    )
    assert again.version == first.version


def test_a_page_already_in_review_is_told_where_the_button_is(
    intake_service, migrated_database
) -> None:
    """已经开始填表的那一页不走整理页这条路——归档的单位是那张草稿。"""
    from src.models import IntakeItem

    batch_id, rows = _batch_with_pages(intake_service, 1)
    with migrated_database.unit_of_work() as session:
        session.get(IntakeItem, rows[0].id).handed_off_at = utcnow()
    current = intake_service.get_item(rows[0].id)

    with pytest.raises(ConflictError, match="填表页"):
        intake_service.set_item_not_purchase(
            batch_id, rows[0].id, version=current.version, not_purchase=True
        )


# --- U03：入库前的食材页 ------------------------------------------------------
#
# ⚠️ **开工前查过的那件事**：`invoice_lines` 能不能派生出「数据定稿但未入库」。
# 能——`pending` + 四个必填值齐 + 没有拦路的待核对问题，就是那个状态。所以 U03
# **没有加列**。下面第一条用例就是那个派生的可执行形式。


def complete_line(service: InvoiceService, invoice_id: int, line, **extra):
    return service.update_line(
        invoice_id, line.id, quantity="1", purchase_unit="each",
        unit_price=str(line.line_amount or "10"), line_amount=str(line.line_amount or "10"),
        purchase_date="2026-12-04", **extra,
    )


def test_data_settled_but_not_booked_is_derived_not_stored(
    invoice_service: InvoiceService, migrated_database: Database,
    food_item: FoodItemView,
) -> None:
    """「数据定稿但未入库」= pending + 必填值齐 + 没有拦路问题。**没有新列**。"""
    from src.models import Invoice as InvoiceModel

    invoice_id = handwritten_invoice(migrated_database, amounts=["60"], total="60")
    view = invoice_service.get_invoice(invoice_id)
    line = view.lines[0]

    # 数字还没齐 → 不在这一页上，也不会入库。
    page = invoice_service.food_item_intake([invoice_id])
    assert page.incomplete_line_count == 1
    assert page.entries == ()

    complete_line(invoice_service, invoice_id, line, food_item_id=food_item.id)

    # 数字齐了、食材是系统挂的、这句描述以前没确认过 → 初次入库，上这一页。
    page = invoice_service.food_item_intake([invoice_id])
    assert page.needs_food_item_line_count == 1
    assert page.ready_line_count == 0
    assert [entry.line_count for entry in page.entries] == [1]

    # 这一切都没有在数据库上多出一列：行上还是 pending，采购记录一条都没有。
    with migrated_database.unit_of_work() as session:
        stored = session.get(InvoiceModel, invoice_id)
        assert [row.status for row in stored.lines] == ["pending"]
        assert all(not row.purchases for row in stored.lines)


def test_food_item_intake_suggests_separate_names_for_bilingual_description(
    invoice_service: InvoiceService, migrated_database: Database,
) -> None:
    from src.api.schemas.invoicing import food_item_intake_entry_payload

    invoice_id = handwritten_invoice(migrated_database, amounts=["60"], total="60")
    line = invoice_service.get_invoice(invoice_id).lines[0]
    raw = "白魚丸(散裝)(*8BT551) *White Fish Ball"
    complete_line(invoice_service, invoice_id, line, description=raw)

    entry = invoice_service.food_item_intake([invoice_id]).entries[0]
    payload = food_item_intake_entry_payload(entry)
    assert payload["description"] == raw
    assert payload["suggested_name"] == "White Fish Ball"
    assert payload["suggested_name_zh"] == "白魚丸散裝"


def test_an_exact_hit_in_the_purchase_history_books_without_asking_anyone(
    invoice_service: InvoiceService, migrated_database: Database,
    food_item: FoodItemView,
) -> None:
    """判据是**采购历史上的精确命中**：命中 → 人不需要做任何决定，直接入库。

    这条判据随使用次数单调递减——第二张同样描述的单子，这一页就是空的。
    """
    first = handwritten_invoice(migrated_database, amounts=["60"], total="60")
    line = invoice_service.get_invoice(first).lines[0]
    complete_line(invoice_service, first, line, description="White Fish Ball",
                  food_item_id=food_item.id)
    page = invoice_service.food_item_intake([first])
    assert page.needs_food_item_line_count == 1  # 初次入库

    invoice_service.assign_food_item(
        [first], description_normalized="white fish ball", food_item_id=food_item.id)
    outcome = invoice_service.book_ready_lines([first])
    assert outcome["booked"] == 1

    # 第二张单据写着同一句描述：这一页是空的，直接入库。
    second = handwritten_invoice(migrated_database, amounts=["60"], total="60")
    line = invoice_service.get_invoice(second).lines[0]
    complete_line(invoice_service, second, line, description="white  fish ball",
                  food_item_id=food_item.id)

    page = invoice_service.food_item_intake([second])
    assert page.entries == ()
    assert page.ready_line_count == 1
    assert any("没有初次入库" in note for note in page.notes)
    assert invoice_service.book_ready_lines([second])["booked"] == 1


def test_the_page_dedupes_by_normalized_description_across_invoices(
    invoice_service: InvoiceService, migrated_database: Database,
    food_item: FoodItemView,
) -> None:
    """⚠️ 按规范化描述去重，**整批一页**：同一句话在两张单上只问一次。

    R04 的「Frozen Tofu Puffs 10BAGx908G/CTN」与中文那一列是同一行的两种写法，
    去重之后人只点一次，而那一次把两张单上的两行一起挂上。
    """
    first = handwritten_invoice(migrated_database, amounts=["140"], total="140")
    second = handwritten_invoice(migrated_database, amounts=["140"], total="140")
    for invoice_id in (first, second):
        line = invoice_service.get_invoice(invoice_id).lines[0]
        complete_line(invoice_service, invoice_id, line,
                      description="Frozen Tofu Puffs 10BAGx908G/CTN")

    page = invoice_service.food_item_intake([first, second])
    assert len(page.entries) == 1
    entry = page.entries[0]
    assert entry.line_count == 2
    assert entry.invoice_ids == (first, second)

    page = invoice_service.assign_food_item(
        [first, second],
        description_normalized=entry.description_normalized,
        food_item_id=food_item.id,
    )
    assert page.entries == ()
    assert len(page.selected_entries) == 1
    assert page.selected_entries[0].food_item.id == food_item.id
    assert page.ready_line_count == 2
    page = invoice_service.unassign_food_item(
        [first, second], description_normalized=entry.description_normalized,
    )
    assert len(page.entries) == 1
    assert page.selected_entries == ()
    assert page.entries[0].line_count == 2
    assert page.ready_line_count == 0
    with migrated_database.unit_of_work() as session:
        for invoice_id in (first, second):
            stored = session.get(Invoice, invoice_id)
            assert stored.lines[0].food_item_id is None
            assert not stored.lines[0].purchases

    page = invoice_service.assign_food_item(
        [first, second], description_normalized=entry.description_normalized,
        food_item_id=food_item.id,
    )
    assert page.ready_line_count == 2
    assert invoice_service.book_ready_lines([first, second])["booked"] == 2


def test_creating_food_with_pack_spec_also_confirms_this_purchase_after_reload(
    invoice_service: InvoiceService, migrated_database: Database,
) -> None:
    invoice_id = handwritten_invoice(migrated_database, amounts=["20"], total="20")
    line = invoice_service.get_invoice(invoice_id).lines[0]
    description = "Shrimp Balls 20*250g"
    complete_line(invoice_service, invoice_id, line, description=description)
    invoice_service.update_line(invoice_id, line.id, purchase_unit="袋", source_name="Vendor A")
    other_invoice_id = handwritten_invoice(migrated_database, amounts=["30"], total="30")
    other_line = invoice_service.get_invoice(other_invoice_id).lines[0]
    complete_line(invoice_service, other_invoice_id, other_line, description=description)
    invoice_service.update_line(other_invoice_id, other_line.id,
                                purchase_unit="袋", source_name="Vendor B")

    page = invoice_service.create_and_assign_food_item(
        [invoice_id, other_invoice_id], description_normalized=normalized(description),
        item={"name": "Shrimp Balls", "name_zh": None, "category_id": 1,
              "base_unit": "g", "specification": None},
        pack_spec={"mode": "confirmed", "purchase_unit": "bag", "pack_size": "500",
                   "pack_unit": "g", "spec_text": "500g", "source_name": "Vendor A"},
    )
    assert page.ready_line_count == 2
    assert page.ready_lines[0]["pack_spec_decision"]["pack_size"] == "500"
    assert page.ready_lines[1]["pack_spec_decision"] is None
    assert invoice_service.food_item_intake([invoice_id]).ready_lines[0]["pack_spec_decision"]["pack_size"] == "500"

    assert invoice_service.book_ready_lines([invoice_id])["booked"] == 1
    with migrated_database.unit_of_work() as session:
        purchase = session.get(Invoice, invoice_id).lines[0].purchases[0]
        assert purchase.pack_size == Decimal("500")
        assert purchase.pack_unit == "g"
        assert purchase.pack_spec_provenance == "confirmed"


def test_the_page_does_not_block_the_lines_that_are_ready(
    invoice_service: InvoiceService, migrated_database: Database,
    food_item: FoodItemView, other_food_item: FoodItemView,
) -> None:
    """⚠️ **不阻断**：挂好食材的行照常入库，没挂的留在「待建食材」，不进价格历史。"""
    invoice_id = handwritten_invoice(migrated_database, amounts=["60", "35"], total="95")
    view = invoice_service.get_invoice(invoice_id)
    complete_line(invoice_service, invoice_id, view.lines[0], description="Known Item")
    complete_line(invoice_service, invoice_id, view.lines[1], description="Brand New Item")
    invoice_service.assign_food_item(
        [invoice_id], description_normalized="known item", food_item_id=food_item.id)

    outcome = invoice_service.book_ready_lines([invoice_id])
    assert outcome["booked"] == 1
    assert outcome["intake"].needs_food_item_line_count == 1
    after = invoice_service.get_invoice(invoice_id)
    assert [line.status for line in after.lines] == ["confirmed", "pending"]


def book_description(service: InvoiceService, database: Database, description: str,
                     food_item_id: int) -> None:
    """造一条「这句描述 → 这个食材」的采购历史。"""
    invoice_id = handwritten_invoice(database, amounts=["60"], total="60")
    line = service.get_invoice(invoice_id).lines[0]
    complete_line(service, invoice_id, line, description=description)
    service.assign_food_item(
        [invoice_id], description_normalized=normalized(description),
        food_item_id=food_item_id)
    assert service.book_ready_lines([invoice_id])["booked"] == 1


def normalized(text: str) -> str:
    from src.services.catalog.ingredients import normalize_name
    return normalize_name(text)


def test_a_unique_history_hit_needs_no_decision_even_without_a_food_item_on_the_line(
    invoice_service: InvoiceService, migrated_database: Database,
    food_item: FoodItemView,
) -> None:
    """U03 的原话：命中 → **人不需要做任何决定**，这一行直接入库。

    草稿上有没有挂着那条食材不是判据——挂上去的那一下由入库时补，值来自老板自己
    以前确认过的采购记录。⚠️ 这条路对**手写件**尤其重要：10.C 的关键词认食材在
    手写件上根本不跑，草稿上永远没有食材。
    """
    book_description(invoice_service, migrated_database, "Fish Ball", food_item.id)

    later = handwritten_invoice(migrated_database, amounts=["60"], total="60")
    line = invoice_service.get_invoice(later).lines[0]
    complete_line(invoice_service, later, line, description="fish  ball")
    assert invoice_service.get_invoice(later).lines[0].food_item is None

    page = invoice_service.food_item_intake([later])
    assert page.entries == ()
    assert page.ready_line_count == 1
    assert invoice_service.book_ready_lines([later])["booked"] == 1
    booked = invoice_service.get_invoice(later).lines[0]
    assert booked.food_item is not None and booked.food_item.id == food_item.id


def test_two_historical_food_items_for_one_description_still_ask(
    invoice_service: InvoiceService, migrated_database: Database,
    food_item: FoodItemView, other_food_item: FoodItemView,
) -> None:
    """⚠️ 一句描述历史上指向过**不止一个**食材时不猜（05.6「只排序、不猜」）。

    系统替人挑一个，挑错了是看不出来的。那时这句描述仍然上食材页，候选里把两条
    都摆出来。
    """
    book_description(invoice_service, migrated_database, "Mixed Item", food_item.id)
    book_description(invoice_service, migrated_database, "Mixed Item", other_food_item.id)

    later = handwritten_invoice(migrated_database, amounts=["60"], total="60")
    line = invoice_service.get_invoice(later).lines[0]
    complete_line(invoice_service, later, line, description="Mixed Item")

    page = invoice_service.food_item_intake([later])
    assert page.needs_food_item_line_count == 1
    assert {c.food_item.id for c in page.entries[0].candidates} == {
        food_item.id, other_food_item.id}


def test_a_choice_made_on_the_page_beats_the_history(
    invoice_service: InvoiceService, migrated_database: Database,
    food_item: FoodItemView, other_food_item: FoodItemView,
) -> None:
    """⚠️ 人刚在这一页上点的那一下，排在历史前面——否则一次纠正会被悄悄撤销。"""
    book_description(invoice_service, migrated_database, "Beef Stomach", food_item.id)

    later = handwritten_invoice(migrated_database, amounts=["60"], total="60")
    line = invoice_service.get_invoice(later).lines[0]
    complete_line(invoice_service, later, line, description="Beef Stomach")
    invoice_service.assign_food_item(
        [later], description_normalized="beef stomach", food_item_id=other_food_item.id)

    assert invoice_service.book_ready_lines([later])["booked"] == 1
    booked = invoice_service.get_invoice(later).lines[0]
    assert booked.food_item is not None and booked.food_item.id == other_food_item.id


def test_booking_nothing_says_why(
    invoice_service: InvoiceService, migrated_database: Database
) -> None:
    invoice_id = handwritten_invoice(migrated_database, amounts=["60"], total="60")
    with pytest.raises(ConflictError, match="没有可以入库的行"):
        invoice_service.book_ready_lines([invoice_id])


def test_an_archived_invoice_never_reaches_the_food_item_page(
    invoice_service: InvoiceService, migrated_database: Database
) -> None:
    """U01a 与 U03 的接口：归档成「不是进货单」的单据不会要求任何人建食材。"""
    invoice_id = handwritten_invoice(migrated_database, amounts=["203.40"], total="203.40")
    line = invoice_service.get_invoice(invoice_id).lines[0]
    complete_line(invoice_service, invoice_id, line, description="Miso Ramen")
    assert invoice_service.food_item_intake([invoice_id]).needs_food_item_line_count == 1

    invoice_service.mark_not_purchase(invoice_id)
    page = invoice_service.food_item_intake([invoice_id])
    assert page.entries == ()
    assert page.needs_food_item_line_count == 0
