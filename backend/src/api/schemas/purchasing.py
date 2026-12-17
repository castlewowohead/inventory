"""采购记录与标准化价格的响应序列化（步骤 04 / 09）。

依赖方向：purchasing → catalog（内嵌的食材摘要 `food_item_ref_payload`）。

**数值一律输出字符串**（理由见 `purchase_payload`）。格式化函数一律来自 Service
（`format_money` / `format_quantity` / `format_price` / `format_percent`），本层不另写
一份——另写一份就会出现同一个金额在两个接口里位数不同。

⚠️ **一个模块装两段（采购记录 + 价格统计），是因为模块名取自 service 包名。**
`services/purchasing/` 下就是 `purchases.py` 与 `prices.py`，这里跟着它。单独切一个
`schemas/prices.py` 出来会让 schemas 多一个在 `SERVICE_LAYERS` 里找不到的名字，
于是「这个 feature 的序列化在哪」要换一套规则去找，`tests/test_layering.py` 的方向
断言也就无从下手。代价是本文件是 schemas 里最长的一个，两段之间靠横幅分开。
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Iterable

from src.api.schemas.catalog import food_item_ref_payload
from src.services.purchasing.prices import (
    AlertReport,
    AlertSettingsView,
    ComparisonView,
    ConversionView,
    DisplayUnitView,
    ExclusionSummary,
    MonthlyPriceReport,
    PackSpecPage,
    PackSpecView,
    PendingPackSpecRow,
    Period,
    PeriodStats,
    PriceHistoryPage,
    SourceComparisonReport,
    SourceStats,
    WeeklyPriceReport,
    format_percent,
    format_price,
)
from src.services.purchasing.purchases import (
    PurchasePage,
    PurchaseRevisionView,
    PurchaseView,
    format_money,
    format_quantity,
)


# --- 采购记录（步骤 04）-----------------------------------------------------


def purchase_payload(view: PurchaseView) -> dict[str, Any]:
    """一条采购记录。

    三个数值输出**字符串**：JSON 的数字是双精度浮点，前端的 `JSON.parse` 会把
    `1234567.89` 变成 double，再显示出来就可能多出或少掉一分钱。字符串让精确值
    一路走到界面上（见 docs/stru_dev.md 步骤 04 的 API 数值表示）。

    `source_invoice` 在步骤 05 填上了内容：从发票确认出来的记录给出
    `{invoice_id, invoice_line_id, line_no}`，拿它就能回到
    `GET /api/invoices/<invoice_id>` 看原件（步骤 05 验收：能根据采购记录查到原始
    单据）。手工录入与表格导入的记录仍是 null——它们没有单据。

    `line_kind` 为 `"adjustment"` 的行是退货 / 折让 / 其它调整，金额可以为负，
    且 `food_item` 可以为 `null`（整单折让不指向任何一种食材）。前端在画价格相关的
    东西时必须把这类行排除掉——接口默认也不返回它们。
    """
    return {
        "id": view.id,
        "line_kind": view.line_kind,
        "food_item": (
            food_item_ref_payload(view.food_item)
            if view.food_item is not None
            else None
        ),
        "purchase_date": (
            view.purchase_date.isoformat() if view.purchase_date else None
        ),
        "source_name": view.source_name,
        "original_description": view.original_description,
        "quantity": format_quantity(view.quantity),
        "purchase_unit": view.purchase_unit,
        "purchase_unit_normalized": view.purchase_unit_normalized,
        "pack_size": format_quantity(view.pack_size) if view.pack_size is not None else None,
        "pack_unit": view.pack_unit,
        "pack_spec_text": view.pack_spec_text,
        "pack_spec_provenance": view.pack_spec_provenance,
        "unit_price": format_money(view.unit_price),
        "line_amount": format_money(view.line_amount),
        "currency": view.currency,
        "amount_mismatch": view.amount_mismatch,
        "entry_source": view.entry_source,
        "source_invoice": (
            {
                "invoice_id": view.source_invoice.invoice_id,
                "invoice_line_id": view.source_invoice.invoice_line_id,
                "line_no": view.source_invoice.line_no,
                "invoice_number": view.source_invoice.invoice_number,
            }
            if view.source_invoice is not None
            else None
        ),
        "voided_at": view.voided_at.isoformat() if view.voided_at else None,
        "revision_count": view.revision_count,
        "created_at": view.created_at.isoformat(),
        "updated_at": view.updated_at.isoformat(),
    }


def purchase_page_payload(page: PurchasePage) -> dict[str, Any]:
    """分页响应。`total` 是符合条件的总条数，供前端判断还有没有下一页。"""
    return {
        "items": [purchase_payload(item) for item in page.items],
        "total": page.total,
        "limit": page.limit,
        "offset": page.offset,
    }


def purchase_revisions_payload(
    views: Iterable[PurchaseRevisionView],
) -> dict[str, Any]:
    """修改历史。`changed_fields` 里的值已经是字符串，原样输出即可。"""
    return {
        "items": [
            {
                "id": view.id,
                "changed_at": view.changed_at.isoformat(),
                "action": view.action,
                "changed_fields": view.changed_fields,
                "reason": view.reason,
            }
            for view in views
        ]
    }


# --- 标准化价格与价格统计（步骤 09）-----------------------------------------
#
# 三条贯穿本节的输出约定：
#
# 1. **数值一律字符串**（与步骤 04 同口径）。标准化单价最多 4 位小数、至少 2 位；
#    百分比 2 位。
# 2. **算不出来就是 `null`，不是 0。** 0 是一个具体的价格（赠品行就是 0 元），
#    拿它表示「不知道」会让「没算出来」和「真的免费」变成同一个数。
# 3. **每个统计响应都带 `excluded` 与 `notes`。** 前者是「有几条没算进来、为什么」，
#    后者是必须跟着数字一起读的那几句话（不含运费、不混币种、期间天数）。
#    `docs/imp_notes.md` 要求「均价、涨幅和提醒应能追溯到参与计算的采购记录」，
#    `purchase_ids` 就是那条追溯线索。



def _decimal_or_none(value: Decimal | None, formatter: Any) -> str | None:
    """算不出来的值输出 `null`。见本节第 2 条约定。"""
    return None if value is None else formatter(value)


def pack_spec_payload(view: PackSpecView) -> dict[str, Any]:
    """一条箱规：「1 个包装单位 = pack_size 个 pack_unit」。

    `source_name` 为 `null` 表示**不限来源**：这条箱规对任何来源（包括没填来源的
    手工记录）都生效，但精确命中这家供应商的那条优先。
    """
    payload: dict[str, Any] = {
        "id": view.id,
        "food_item_id": view.food_item_id,
        "source_name": view.source_name,
        "source_name_normalized": view.source_name_normalized,
        "purchase_unit": view.purchase_unit,
        "pack_size": format_quantity(view.pack_size),
        "pack_unit": view.pack_unit,
        "spec_text": view.spec_text,
        "note": view.note,
        "created_at": view.created_at.isoformat(),
        "updated_at": view.updated_at.isoformat(),
    }
    if view.food_item is not None:
        payload["food_item"] = food_item_ref_payload(view.food_item)
    return payload


def pack_spec_page_payload(page: PackSpecPage) -> dict[str, Any]:
    return {
        "items": [pack_spec_payload(item) for item in page.items],
        "total": page.total,
        "limit": page.limit,
        "offset": page.offset,
    }


def display_unit_payload(view: DisplayUnitView | None) -> dict[str, Any] | None:
    """「平时怎么数」那个单位（U24，2026-12-17）。没有可派生的规格时是 `null`。

    ⚠️ **这一块只管显示，不是入账口径**。钱怎么算一律看 `base_unit`；这里给的
    `per_base`（1 罐 = 355 毫升）只是为了让界面能把那句话印出来，**前端不要拿它去
    乘**——每一处价格旁边已经附了算好的 `*_in_display_unit`，自己乘会和后端的舍入
    差一分钱，而那一分钱没有人会发现。
    """
    if view is None:
        return None
    return {
        "unit": view.unit,
        "label": view.label,
        "base_unit": view.base_unit,
        "per_base": format_quantity(view.per_base),
        "text": view.text,
    }


def conversion_payload(
    view: ConversionView,
    *,
    display_unit: DisplayUnitView | None = None,
    line_amount: Decimal | None = None,
) -> dict[str, Any]:
    """一行采购记录的换算结果，或者换不出来的原因。

    `status` 四种取值的含义：

    - `available`：算出来了，`normalized_unit_price` 是每 `base_unit` 多少钱。
    - `pending_pack_spec`：按箱/包计价、还没有箱规 → 去 `POST /api/prices/pack-specs`。
    - `unit_unknown`：单位既不是计量单位也不是包装单位 → 改这条记录的单位。
    - `incompatible_unit`：量纲不同（体积 vs 重量），没有密度不能换 → 改基础单位
      或按实际称重录入。
    """
    return {
        "status": view.status,
        "base_unit": view.base_unit,
        "base_quantity": _decimal_or_none(view.base_quantity, format_quantity),
        "normalized_unit_price": _decimal_or_none(
            view.normalized_unit_price, format_price
        ),
        # 同一笔钱按「平时怎么数」那个单位算一遍：每毫升 → 每罐。
        # ⚠️ 从**行金额**重算，不是拿上面那个 `$/ml` 乘 355——理由见
        # `DisplayUnitView.price_per_display_unit()`（误差会放大 355 倍）。
        "normalized_unit_price_in_display_unit": (
            _decimal_or_none(
                display_unit.price_per_display_unit(line_amount, view.base_quantity),
                format_price,
            )
            if display_unit is not None and view.normalized_unit_price is not None
            else None
        ),
        "pack_spec": (
            pack_spec_payload(view.pack_spec) if view.pack_spec is not None else None
        ),
        "pack_spec_match": view.pack_spec_match,
        "reason": view.reason,
    }


def exclusion_payload(view: ExclusionSummary) -> dict[str, Any]:
    """有几条记录没算进这次统计，分别为什么。

    **全是 0 也要输出这一块**：前端据此决定是否显示「有 N 条没算进来」的提示，
    拿不到这一块就只能假设没有。
    """
    return {
        "total": view.total,
        "undated": view.undated,
        "unit_unknown": view.unit_unknown,
        "pending_pack_spec": view.pending_pack_spec,
        "incompatible_unit": view.incompatible_unit,
        "other_currency": view.other_currency,
    }


def period_payload(period: Period) -> dict[str, Any]:
    """一个统计期间。

    `days` 与 `basis` 必须一起读：13 天的本月与 31 天的上月不能当作同一种东西
    比较，`basis=month_to_date` 就是在说这件事。
    """
    return {
        "key": period.key,
        "date_from": period.date_from.isoformat(),
        "date_to": period.date_to.isoformat(),
        "days": period.days,
        "basis": period.basis,
    }


def period_stats_payload(
    stats: PeriodStats, *, display_unit: DisplayUnitView | None = None
) -> dict[str, Any]:
    """一个期间的加权均价与它的构成。

    `weighted_average_unit_price` 为 `null` = 这个期间没有可换算的采购记录，
    **不是**均价为 0。`purchase_ids` 是追溯线索：照它能查到参与计算的那几条。
    """
    return {
        "period": period_payload(stats.period),
        "weighted_average_unit_price": _decimal_or_none(
            stats.weighted_average_unit_price, format_price
        ),
        "weighted_average_unit_price_in_display_unit": (
            _decimal_or_none(
                display_unit.price_per_display_unit(
                    stats.total_amount, stats.total_base_quantity
                ),
                format_price,
            )
            if display_unit is not None
            and stats.weighted_average_unit_price is not None
            else None
        ),
        "total_amount": format_money(stats.total_amount),
        "total_base_quantity": format_quantity(stats.total_base_quantity),
        "purchase_count": stats.purchase_count,
        "zero_amount_count": stats.zero_amount_count,
        "amount_mismatch_count": stats.amount_mismatch_count,
        "purchase_ids": list(stats.purchase_ids),
    }


def _display_change(
    view: ComparisonView, display_unit: DisplayUnitView
) -> Decimal | None:
    """本期与基期在「平时怎么数」那个单位上的差额。

    `change_amount` 为 `None` 时这里也必须是 `None`：那表示两期之中有一期没有可比
    数据，而 0 会被读成「价格没变」——把「没有可比数据」显示成「没变」是在报告一个
    未发生的事实（`comparison_payload` 的 docstring 同一条）。
    """
    if view.change_amount is None:
        return None
    current = display_unit.price_per_display_unit(
        view.current.total_amount, view.current.total_base_quantity
    )
    base = display_unit.price_per_display_unit(
        view.base.total_amount, view.base.total_base_quantity
    )
    if current is None or base is None:
        return None
    return current - base


def comparison_payload(
    view: ComparisonView, *, display_unit: DisplayUnitView | None = None
) -> dict[str, Any]:
    """本期与基期的比较。

    ⚠️ `change_percent` 为 `null` 时**不要显示成 0%**：`status` 说明了是本期没数据、
    基期没数据，还是基期均价为 0（涨幅在数学上没有定义）。把「没有可比数据」
    显示成「价格没变」是在报告一个未发生的事实（docs/stru_dev.md 09.11）。
    """
    return {
        "status": view.status,
        "reason": view.reason,
        "current": period_stats_payload(view.current, display_unit=display_unit),
        "base": period_stats_payload(view.base, display_unit=display_unit),
        "change_amount": _decimal_or_none(view.change_amount, format_price),
        # ⚠️ 差额是**两个显示价相减**，不是把 `$/ml` 的差额乘 355：后者会把两次
        # 舍入的误差一起放大（同 `price_per_display_unit()` 那条）。
        # ⚠️ 涨跌**幅**（百分比）不换单位：比例换算前后是同一个数，再给一份
        # `change_percent_in_display_unit` 只会让人以为那是另一个指标。
        "change_amount_in_display_unit": (
            _decimal_or_none(_display_change(view, display_unit), format_price)
            if display_unit is not None
            else None
        ),
        "change_percent": _decimal_or_none(view.change_percent, format_percent),
    }


def price_history_payload(page: PriceHistoryPage) -> dict[str, Any]:
    """一条食材的采购历史，每行带标准化价格或换不出来的原因。"""
    return {
        "food_item": food_item_ref_payload(page.food_item),
        "currency": page.currency,
        "base_unit": page.base_unit,
        "display_unit": display_unit_payload(page.display_unit),
        "items": [
            {
                "purchase": purchase_payload(row.purchase),
                "conversion": conversion_payload(
                    row.conversion,
                    display_unit=page.display_unit,
                    line_amount=row.purchase.line_amount,
                ),
            }
            for row in page.items
        ],
        "total": page.total,
        "limit": page.limit,
        "offset": page.offset,
        "convertible_count": page.convertible_count,
        "excluded": exclusion_payload(page.excluded),
        "available_currencies": list(page.available_currencies),
        "notes": list(page.notes),
    }


def monthly_prices_payload(report: MonthlyPriceReport) -> dict[str, Any]:
    """月度加权均价序列 + 本期/基期比较。图表由前端画，这里只给可解释的数据。"""
    return {
        "food_item": food_item_ref_payload(report.food_item),
        "currency": report.currency,
        "base_unit": report.base_unit,
        "display_unit": display_unit_payload(report.display_unit),
        "months": [
            period_stats_payload(stats, display_unit=report.display_unit)
            for stats in report.months
        ],
        "comparison": comparison_payload(
            report.comparison, display_unit=report.display_unit
        ),
        "excluded": exclusion_payload(report.excluded),
        "available_currencies": list(report.available_currencies),
        "notes": list(report.notes),
    }


def weekly_prices_payload(report: WeeklyPriceReport) -> dict[str, Any]:
    """每周加权均价序列及本周与上周同期比较。"""
    return {
        "food_item": food_item_ref_payload(report.food_item),
        "currency": report.currency,
        "base_unit": report.base_unit,
        "display_unit": display_unit_payload(report.display_unit),
        "weeks": [
            period_stats_payload(stats, display_unit=report.display_unit)
            for stats in report.weeks
        ],
        "comparison": comparison_payload(
            report.comparison, display_unit=report.display_unit
        ),
        "excluded": exclusion_payload(report.excluded),
        "available_currencies": list(report.available_currencies),
        "notes": list(report.notes),
    }


def source_stats_payload(
    stats: SourceStats, *, display_unit: DisplayUnitView | None = None
) -> dict[str, Any]:
    """一个采购来源的均价。

    `descriptions` 与 `pack_spec` 给出来是为了让人判断**可比性**：系统只保证
    基础计量单位相同，规格与品质（`Ground Beef 80/20` vs `80/20 Ground Chuck`）
    要靠这两样自己看。
    """
    return {
        "source_name": stats.source_name,
        "source_name_normalized": stats.source_name_normalized,
        "weighted_average_unit_price": format_price(
            stats.weighted_average_unit_price
        ),
        "weighted_average_unit_price_in_display_unit": (
            _decimal_or_none(
                display_unit.price_per_display_unit(
                    stats.total_amount, stats.total_base_quantity
                ),
                format_price,
            )
            if display_unit is not None
            else None
        ),
        "total_amount": format_money(stats.total_amount),
        "total_base_quantity": format_quantity(stats.total_base_quantity),
        "purchase_count": stats.purchase_count,
        "first_purchase_date": stats.first_purchase_date.isoformat(),
        "latest_purchase_date": stats.latest_purchase_date.isoformat(),
        "descriptions": list(stats.descriptions),
        "pack_spec": (
            pack_spec_payload(stats.pack_spec)
            if stats.pack_spec is not None
            else None
        ),
    }


def _display_spread(report: SourceComparisonReport) -> Decimal | None:
    """来源之间最贵与最便宜的差，按「平时怎么数」那个单位算。

    ⚠️ 用 `sources` 的首尾而不是把 `spread_amount` 乘一遍：`sources` 已经按均价
    从低到高排好（见 `source_comparison`），首尾就是最便宜与最贵那两家。
    """
    display_unit = report.display_unit
    if display_unit is None or report.spread_amount is None or not report.sources:
        return None
    prices = [
        display_unit.price_per_display_unit(
            stats.total_amount, stats.total_base_quantity
        )
        for stats in report.sources
    ]
    if any(price is None for price in prices):
        return None
    return max(prices) - min(prices)  # type: ignore[type-var]


def source_comparison_payload(report: SourceComparisonReport) -> dict[str, Any]:
    """来源比价。按均价从低到高排，`spread_*` 是最贵与最便宜的差。"""
    return {
        "food_item": food_item_ref_payload(report.food_item),
        "currency": report.currency,
        "base_unit": report.base_unit,
        "display_unit": display_unit_payload(report.display_unit),
        "period": period_payload(report.period),
        "sources": [
            source_stats_payload(stats, display_unit=report.display_unit)
            for stats in report.sources
        ],
        "cheapest_source_normalized": report.cheapest_source_normalized,
        "spread_amount": _decimal_or_none(report.spread_amount, format_price),
        # 最贵与最便宜的差额，同样是**两个显示价相减**而不是乘一遍。
        "spread_amount_in_display_unit": (
            _decimal_or_none(_display_spread(report), format_price)
            if report.display_unit is not None
            else None
        ),
        "spread_percent": _decimal_or_none(report.spread_percent, format_percent),
        "excluded": exclusion_payload(report.excluded),
        "available_currencies": list(report.available_currencies),
        "notes": list(report.notes),
    }


def alert_settings_payload(view: AlertSettingsView) -> dict[str, Any]:
    return {
        "enabled": view.enabled,
        "threshold_percent": format_percent(view.threshold_percent),
        "updated_at": view.updated_at.isoformat(),
    }


def alerts_payload(report: AlertReport) -> dict[str, Any]:
    """涨价提醒。

    `skipped` 按原因统计「比较不了的食材有几个」——那些不是「没涨」，而是算不出
    涨幅，两者在界面上不能长得一样。
    """
    return {
        "settings": alert_settings_payload(report.settings),
        "threshold_percent": format_percent(report.threshold_percent),
        "current_period": period_payload(report.current),
        "base_period": period_payload(report.base),
        "alerts": [
            {
                "food_item": food_item_ref_payload(row.food_item),
                "currency": row.currency,
                "base_unit": row.base_unit,
                "display_unit": display_unit_payload(row.display_unit),
                "comparison": comparison_payload(
                    row.comparison, display_unit=row.display_unit
                ),
            }
            for row in report.alerts
        ],
        "compared_count": report.compared_count,
        "skipped": report.skipped,
        "excluded": exclusion_payload(report.excluded),
        "notes": list(report.notes),
    }


def pending_pack_spec_payload(row: PendingPackSpecRow) -> dict[str, Any]:
    """一组待补箱规的采购记录。

    `suggestion` 是**从原始商品描述里读出来的候选**，没有就是 `null`。
    ⚠️ 它必须人确认才生效：真实单据上 `1000g x 10`（每箱 10×1000g）与 `6X30`
    （6 箱 × 每箱 30 磅）同形不同义，差 6 倍，所以裸数字写法一律不给候选。
    """
    return {
        "food_item": food_item_ref_payload(row.food_item),
        "source_name": row.source_name,
        "source_name_normalized": row.source_name_normalized,
        "purchase_unit": row.purchase_unit,
        "purchase_count": row.purchase_count,
        "total_amount": format_money(row.total_amount),
        "latest_purchase_date": (
            row.latest_purchase_date.isoformat()
            if row.latest_purchase_date is not None
            else None
        ),
        "descriptions": list(row.descriptions),
        "suggestion": (
            {
                "pack_size": format_quantity(row.suggestion.pack_size),
                "pack_unit": row.suggestion.pack_unit,
                "spec_text": row.suggestion.spec_text,
                "from_description": row.suggestion.from_description,
                "confirmation_required": True,
            }
            if row.suggestion is not None
            else None
        ),
    }
