"""发票、审核草稿与逐行确认的响应序列化（步骤 05）。

依赖方向：invoicing → catalog（内嵌的食材摘要 `food_item_ref_payload`）。

数值借 `services/purchasing/purchases.py` 的 `format_money` / `format_quantity`：
发票行确认之后**就是**一条采购记录，两边必须同一套格式，另写一份就会出现「审核时
看到 1234.5、入账后看到 1234.50」这种看起来像数据出错的差别。

发票整体状态在响应里是**派生的**，不来自单独一列（见 docs/struct.md 分层约定）：
行状态是唯一的事实来源。
"""

from __future__ import annotations

from typing import Any, Iterable

from src.api.schemas.catalog import food_item_ref_payload
from src.services.invoicing.invoices import (
    CategoryTotal,
    ConfirmOutcome,
    ConfirmResult,
    InvoiceFileView,
    InvoiceLineView,
    InvoicePage,
    InvoiceView,
    MatchCandidateView,
    ReconciliationView,
)
from src.services.purchasing.purchases import format_money, format_quantity


def invoice_file_payload(view: InvoiceFileView) -> dict[str, Any]:
    """一个原始文件。`sha256` 给出来是为了让前端能解释「这张传过了」。"""
    return {
        "id": view.id,
        "original_name": view.original_name,
        "size": view.size,
        "sha256": view.sha256,
        "content_type": view.content_type,
        "page_order": view.page_order,
        "created_at": view.created_at.isoformat(),
    }


def match_candidate_payload(view: MatchCandidateView) -> dict[str, Any]:
    """一个匹配候选。

    `same_source` 与 `purchase_count` 是给人看的依据：界面可以写成「这家供应商买过
    7 次」，老板一眼知道该不该用这个候选。候选永远只是候选——确认请求必须显式带上
    选中的 `food_item_id`。

    步骤 10.4 起多三列。`match_reason` 决定界面该怎么说这条候选的来历：
    `description_exact` 可以写成「这句描述你以前确认成它」，`description_fuzzy`
    必须写成「有一句**像**的描述曾经确认成它：<matched_description>」，
    `supplier_history` 则是「这家供应商买过它」。⚠️ `score` 在
    `supplier_history` 上是 `null`——那条候选不是按文本比出来的，摆出一个分数会让
    两种候选看起来是同一把尺子量的。
    """
    return {
        "food_item": food_item_ref_payload(view.food_item),
        "purchase_count": view.purchase_count,
        "last_purchase_id": view.last_purchase_id,
        "last_purchase_date": (
            view.last_purchase_date.isoformat() if view.last_purchase_date else None
        ),
        "same_source": view.same_source,
        "match_reason": view.match_reason,
        "score": view.score,
        "matched_description": view.matched_description,
    }


def match_candidates_payload(
    views: Iterable[MatchCandidateView],
) -> dict[str, Any]:
    return {"candidates": [match_candidate_payload(view) for view in views]}


def invoice_line_payload(view: InvoiceLineView) -> dict[str, Any]:
    """一行草稿。

    四个数值是**可为 null 的字符串**：认不出来的格子就是 null，绝不输出 `"0"`
    ——0 在业务上是「赠品」这种具体含义，「没认出来」不是。

    `raw_fields` 是原始识别证据（原文、状态、置信度、页码与区域），原样给前端：
    点一个字段就能跳到原图对应位置，靠的是这里的 `box`。厂商没给坐标时它是 null，
    不编造。

    `missing_fields` 是「还差什么才能确认」，`match_candidates` 只在详情里有值。
    """
    return {
        "id": view.id,
        "line_no": view.line_no,
        "status": view.status,
        "skip_reason": view.skip_reason,
        "line_kind": view.line_kind,
        "food_item": (
            food_item_ref_payload(view.food_item)
            if view.food_item is not None
            else None
        ),
        "description": view.description,
        "quantity": (
            format_quantity(view.quantity) if view.quantity is not None else None
        ),
        "purchase_unit": view.purchase_unit,
        "unit_price": (
            format_money(view.unit_price) if view.unit_price is not None else None
        ),
        "line_amount": (
            format_money(view.line_amount) if view.line_amount is not None else None
        ),
        "purchase_date": (
            view.purchase_date.isoformat() if view.purchase_date else None
        ),
        "source_name": view.source_name,
        "currency": view.currency,
        "raw_fields": view.raw_fields,
        "review_issues": list(view.review_issues),
        # 步骤 10.C：这一格的食材是怎么来的，或者为什么没能自动来。
        # `reason="needs_base_unit"` 时带着 `suggested_*`，界面据此预填新建表单并把
        # 光标落在基础单位那一格。没有这一列的话，「为什么这一行自动选好了、
        # 那一行没有」在界面上完全看不出来。
        "food_item_match": view.food_item_match,
        "page": view.page,
        "version": view.version,
        "confirmed_at": view.confirmed_at.isoformat() if view.confirmed_at else None,
        "purchase_id": view.purchase_id,
        "missing_fields": list(view.missing_fields),
        "match_candidates": [
            match_candidate_payload(candidate) for candidate in view.match_candidates
        ],
        "created_at": view.created_at.isoformat(),
        "updated_at": view.updated_at.isoformat(),
    }


def reconciliation_payload(view: ReconciliationView) -> dict[str, Any]:
    """整单对账。

    `status` 四态：`not_checked`（还有待确认的行，不对账）、`no_total`（单据总额没
    识别出来，没法对）、`balanced`、`mismatch`。两种「没法对」**不会**输出 0 差额
    ——那会看起来像核对过了。`difference` 在这两种情况下是 null。

    步骤 10.A 起多三项：`by_category`（按分类摊开的金额，从大到小）、
    `adjustment_total`（运费 / 折让那一桶）与 `notes`。
    ⚠️ **`adjustment_total` 是独立字段，不在 `by_category` 里**：摆在一起界面就
    可能把它和分类加在一起，而运费不是某一类食材的成本。
    """
    return {
        "status": view.status,
        "invoice_total": (
            format_money(view.invoice_total) if view.invoice_total is not None else None
        ),
        "confirmed_amount": format_money(view.confirmed_amount) if view.confirmed_amount is not None else None,
        "difference": (
            format_money(view.difference) if view.difference is not None else None
        ),
        "tolerance": format_money(view.tolerance),
        "line_count": view.line_count,
        "pending_count": view.pending_count,
        "confirmed_count": view.confirmed_count,
        "skipped_count": view.skipped_count,
        "by_category": [category_total_payload(row) for row in view.by_category],
        "adjustment_total": (
            category_total_payload(view.adjustment_total)
            if view.adjustment_total is not None
            else None
        ),
        "notes": list(view.notes),
    }


def category_total_payload(row: CategoryTotal) -> dict[str, Any]:
    """收口面板上的一格。金额是**字符串**，与采购记录的数值口径一致（不经 float）。"""
    return {
        "category_id": row.category_id,
        "name": row.name,
        "name_zh": row.name_zh,
        "line_count": row.line_count,
        "amount": format_money(row.amount),
    }


def invoice_payload(view: InvoiceView) -> dict[str, Any]:
    """一张单据。

    `status` 是**派生值**（由各行状态算出来，数据库里没这一列）：
    draft / in_review / ready_to_complete / completed / voided。

    `recognition.is_fake` 为 true 表示这张草稿来自 Fake 识别器——本轮只有它。这个
    标记必须一路传到界面上：演示时不能让假数据看起来像真识别。

    `raw_document_fields` 是单据头的原始识别证据。`invoice_date` 为 null 而这里却有
    原文，意思是「单据上写了，但解析不成日历日」——老板因此知道那不是漏识别。

    `possible_duplicate_invoice_ids` 是**软提示**：来源、单号与总额都相同的其它单据。
    不阻止任何操作，同一张单补拍的照片本来就会是另一份文件。
    """
    return {
        "id": view.id,
        "status": view.status,
        "source_name": view.source_name,
        # 界面按商家排序时用它分段。显示仍用 `source_name`——这一列是规范化后的
        # 比较键，照着显示会把 `NEW MOY'S` 写成小写。
        "source_key": view.source_key,
        "invoice_number": view.invoice_number,
        "invoice_date": view.invoice_date.isoformat() if view.invoice_date else None,
        "currency": view.currency,
        "invoice_total": (
            format_money(view.invoice_total) if view.invoice_total is not None else None
        ),
        "header_reviewed_fields": list(view.header_reviewed_fields),
        "recognition": {
            "provider": view.recognition_provider,
            "is_fake": view.recognition_is_fake,
            "recognized_at": (
                view.recognized_at.isoformat() if view.recognized_at else None
            ),
            "raw_document_fields": view.raw_document_fields,
        },
        "uploaded_at": view.uploaded_at.isoformat(),
        "completed_at": view.completed_at.isoformat() if view.completed_at else None,
        "voided_at": view.voided_at.isoformat() if view.voided_at else None,
        "updated_at": view.updated_at.isoformat(),
        "files": [invoice_file_payload(item) for item in view.files],
        "intake_sources": list(view.intake_sources),
        "lines": [invoice_line_payload(line) for line in view.lines],
        "reconciliation": reconciliation_payload(view.reconciliation),
        "possible_duplicate_invoice_ids": list(view.possible_duplicate_invoice_ids),
        "entry_source": view.entry_source,
        "import_metadata": view.import_metadata,
    }


def invoice_page_payload(page: InvoicePage) -> dict[str, Any]:
    return {
        "items": [invoice_payload(item) for item in page.items],
        "total": page.total,
        "limit": page.limit,
        "offset": page.offset,
    }


def confirm_result_payload(result: ConfirmResult) -> dict[str, Any]:
    """一行的确认结果。失败的行带着自己的错误码，前端可以就地提示那一行。"""
    payload: dict[str, Any] = {
        "line_id": result.line_id,
        "ok": result.ok,
        "purchase_id": result.purchase_id,
    }
    if not result.ok:
        error: dict[str, Any] = {
            "code": result.error_code,
            "message": result.error_message,
        }
        if result.error_details:
            error["details"] = result.error_details
        payload["error"] = error
    return payload


def confirm_outcome_payload(outcome: ConfirmOutcome) -> dict[str, Any]:
    """一次批量确认的结果。

    `confirmed` + `failed` 合起来是这次提交的行数。**部分成功是正常结果**，所以
    HTTP 状态是 200；哪一行为什么失败看 `results`。
    """
    return {
        "confirmed": outcome.confirmed_count,
        "failed": outcome.failed_count,
        "results": [confirm_result_payload(result) for result in outcome.results],
        "invoice": invoice_payload(outcome.invoice),
    }
