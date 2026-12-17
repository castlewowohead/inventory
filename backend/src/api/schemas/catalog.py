"""分类与食材的响应序列化（步骤 03 / 10）。

依赖方向：本模块**不 import 任何其他 schemas 模块**，与 `services/catalog/` 同理——
食材库在依赖链的最下面，上层内嵌它，它对上层一无所知。

⚠️ `food_item_ref_payload`（采购行、发票行、价格统计里内嵌的那份食材摘要）**住在
这里，不在 purchasing**。它格式化的是 `FoodItemView`，是 catalog 的类型；拆分前它在
「采购记录」那一段里，于是 invoicing 与价格统计都要反过来从采购记录那边取一个
catalog 的东西。搬回来之后 schemas 之间只剩两条边，方向都与 services 的链一致。
"""

from __future__ import annotations

from typing import Any

from src.services.catalog.ingredients import CategoryView, FoodItemPage, FoodItemView
from src.services.catalog.merging import MergePlan
from src.services.catalog.suggestions import FoodItemSuggestion, FoodItemSuggestions


def category_payload(view: CategoryView) -> dict[str, Any]:
    return {
        "id": view.id,
        "name": view.name,
        "name_zh": view.name_zh,
        "kind": view.kind,
        "created_at": view.created_at.isoformat(),
        "updated_at": view.updated_at.isoformat(),
    }


def category_ref_payload(view: CategoryView) -> dict[str, Any]:
    """食材里内嵌的分类：只给展示需要的字段，不重复时间戳。

    `kind` 在这里也给：食材列表那一页要能看出哪些是杂货，而只拿到分类名看不出来。
    """
    return {
        "id": view.id,
        "name": view.name,
        "name_zh": view.name_zh,
        "kind": view.kind,
    }


def food_item_payload(view: FoodItemView) -> dict[str, Any]:
    return {
        "id": view.id,
        "name": view.name,
        "name_zh": view.name_zh,
        "specification": view.specification,
        "base_unit": view.base_unit,
        # 「平时怎么数」那个单位由路由层补上，见 api/ingredients.py。
        "display_unit": None,
        "category": category_ref_payload(view.category),
        # 步骤 10.13：这条是系统按关键词自动建的，还没人确认过。界面要标出来，
        # 否则一个猜错的分类会一直装成"老板自己选的"。
        "needs_review": view.needs_review,
        "created_at": view.created_at.isoformat(),
        "updated_at": view.updated_at.isoformat(),
    }


def food_item_page_payload(page: FoodItemPage) -> dict[str, Any]:
    """分页响应。`total` 是符合条件的总条数，供前端判断还有没有下一页。"""
    return {
        "items": [food_item_payload(item) for item in page.items],
        "total": page.total,
        "limit": page.limit,
        "offset": page.offset,
    }


def food_item_suggestion_payload(item: FoodItemSuggestion) -> dict[str, Any]:
    """一条候选食材（步骤 10）。

    `match_reason` 与 `score` 必须一起给界面：只给分数解释不了排序（精确命中与
    包含命中都可能是 1.0），只给理由看不出"有多像"。
    """
    return {
        "food_item": food_item_payload(item.food_item),
        "match_reason": item.match_reason,
        "score": item.score,
        "purchase_count": item.purchase_count,
        "last_purchase_date": (
            item.last_purchase_date.isoformat()
            if item.last_purchase_date is not None
            else None
        ),
        "merged_from": item.merged_from,
    }


def merge_plan_payload(plan: MergePlan) -> dict[str, Any]:
    """合并计划。预览与执行返回**同一个结构**，于是两边说的是同一件事。

    `can_merge` 与 `blockers` 一起给：界面据此决定按钮能不能按，以及按不下去时
    该指到哪一条箱规或哪个单位上。`notes` 里固定带「合并不可逆」那一条。
    """
    return {
        "target": food_item_payload(plan.target),
        "sources": [
            {
                "food_item": food_item_payload(item.food_item),
                "purchase_count": item.purchase_count,
                "invoice_line_count": item.invoice_line_count,
                "pack_spec_count": item.pack_spec_count,
                "duplicate_pack_spec_count": item.duplicate_pack_spec_count,
            }
            for item in plan.sources
        ],
        "can_merge": plan.can_merge,
        "blockers": [
            {"code": item.code, "message": item.message, "details": item.details}
            for item in plan.blockers
        ],
        "moved_purchase_count": plan.moved_purchase_count,
        "moved_invoice_line_count": plan.moved_invoice_line_count,
        "moved_pack_spec_count": plan.moved_pack_spec_count,
        "notes": list(plan.notes),
    }


def food_item_suggestions_payload(result: FoodItemSuggestions) -> dict[str, Any]:
    """建议响应：三条来源各自成列，**不分页**。

    ⚠️ `notes` 不是装饰：扫描触顶、常用窗口排除了哪些记录这类话必须跟着列表一起读
    （与步骤 09 的统计响应同一条原则）。
    """
    return {
        "query": result.query,
        "matches": [food_item_suggestion_payload(item) for item in result.matches],
        "recent": [food_item_suggestion_payload(item) for item in result.recent],
        "frequent": [food_item_suggestion_payload(item) for item in result.frequent],
        "notes": list(result.notes),
    }


def food_item_ref_payload(view: FoodItemView) -> dict[str, Any]:
    """采购记录里内嵌的食材：给展示需要的字段，不重复食材自己的时间戳。

    ⚠️ `needs_review` 在这里**也要给**（步骤 10.13）。发票逐行确认那一屏正是
    自动建出来的食材第一次出现在老板眼前的地方——那一格要是和他自己建的食材
    长得一模一样，一个猜错的分类就会一直装成"他自己选的"。
    """
    return {
        "id": view.id,
        "name": view.name,
        "name_zh": view.name_zh,
        "specification": view.specification,
        "base_unit": view.base_unit,
        "category": category_ref_payload(view.category),
        "needs_review": view.needs_review,
    }
