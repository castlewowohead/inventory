"""Table import previews/drafts and the E01-shaped purchase ledger export.

Excel is an input, not an editor: 导入建的是待审核草稿，改数据要回程序里改。
导出那一半是「采购清单导出」——版式对齐客户实际在用的采购台账（E01），
只出库里真有的列，缺的几列与原因见本文件 `EXPORT_HEADERS` 上方的注释。
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from src.errors import ValidationError
from src.integrations.spreadsheets import read_table, write_table, write_workbook
from src.models import CATEGORY_KIND_FOOD, CATEGORY_KIND_SUPPLIES
from src.services.catalog.ingredients import CategoryView, normalize_name
from src.services.invoicing.invoices import InvoiceService, UploadedFile
from src.services.purchasing.purchases import (
    DEFAULT_CURRENCY, ExpenseCategoryRow, ExpenseReport, PurchaseService, PurchaseView,
    WeeklyCostReport, format_money, format_quantity, parse_decimal,
)
from src.services.spreadsheets.parsing import (
    ParsedTable, options_for, parse_table, parse_value,
)
from src.integrations.spreadsheets import Cell

TEMPLATE_HEADERS = ["商品描述", "数量", "单位", "单价", "金额", "采购日期", "采购来源", "币种", "行类型"]

# --- 采购清单导出（E01 版式）-------------------------------------------------
#
# 列与顺序照客户实际在用的采购台账（`samples/second_batch/receipt-excel-samples`
# 的 E01）。⚠️ **E01 上有、库里没有的列一概不出**：税、含税、付款状态、付款方式、
# 付款日。出一个空列比不出更坏——老板会以为那一列是"这次没填"，而实际上系统从来
# 不存这些；对账时他会对着一列空白找自己的录入错误。缺哪几列与原因见 README 第 7 节。
#
# 比 E01 多一列 `币种`：E01 是一家美国餐厅，整本台账只有一个币种，而本系统的采购
# 记录逐行带币种。没有这一列，底部那行合计在多币种下就是把两种钱加在一起——
# 与步骤 09「不同币种不相加」同一条。
EXPORT_SHEET_NAME = "采购清单"
EXPORT_HEADERS = ["日期 Date", "供应商 Vendor", "单号 Invoice #",
                  "品名(中) Item (CN)", "品名(英) Item (EN)", "规格 Pack",
                  "数量 Qty", "单位 Unit", "单价 Unit Price", "金额 Amount",
                  "币种 Currency", "类别 Category", "小类 Sub-category"]
# 自由文本列：可能以 = + - @ 开头，CSV 在 Excel 里打开会被当成公式执行。
# 日期与三个数值列不在其中（它们由 format_* 产出，形状受控）。
TEXT_EXPORT_COLUMNS = {1, 2, 3, 4, 5, 7, 10, 11, 12}
EXPORT_AMOUNT_COLUMN = 9
EXPORT_TOTAL_LABEL_COLUMN = 8
EXPORT_CURRENCY_COLUMN = 10
EXPORT_TOTAL_LABEL = "合计 TOTAL"
CATEGORY_KIND_LABELS = {CATEGORY_KIND_FOOD: "食材 Food", CATEGORY_KIND_SUPPLIES: "杂货 Supplies"}

# --- 按类别费用导出（E04 版式）-----------------------------------------------
#
# 两页：按类别 × 月的汇总，加一页能对回单据的交易明细。版式照客户记账员在用的那份
# （E04），**但不含科目号与科目路径**（`5010 COGS:Food:Produce`）。那是记账员自己
# 那套账的编码，本系统造一套自己的只会多出一层要对齐的映射；导出给他们，他们在
# Excel 里加一列科目号比我们猜要准。
EXPENSE_SUMMARY_SHEET = "按类别汇总"
EXPENSE_DETAIL_SHEET = "交易明细"
EXPENSE_SUMMARY_LEAD = ["类别 Category", "小类 Sub-category"]
EXPENSE_SUMMARY_TAIL = "合计 Total"
EXPENSE_DETAIL_HEADERS = ["日期 Date", "类型 Type", "单号 Num", "供应商 Name",
                          "摘要 Memo", "类别 Category", "小类 Sub-category", "金额 Amount"]
ADJUSTMENT_KIND_LABEL = "调整 Adjustment"
ADJUSTMENT_SUB_LABEL = "运费 / 折让 / 税 Freight, discounts & tax"

# --- 每周食材 vs 杂货成本导出（E03 版式）------------------------------------
#
# 一页：行是自然周，列是分类，两个小计把食材与杂货分开。版式照客户在用的那份
# （E03），少三列多一列，两处都是刻意的：
#
# ⚠️ **不出营业额与两列占比**（食材占比 / 杂货占比）。那三列的分母是营业额，而本
# 系统里一条销售数据都没有（`models.py` 没有任何销售表，Sales 还在 docs/imp_notes.md
# 的长期路线上）。出一列空占比比不出更坏——报表上的百分比看起来总像是算过的。
# 要算成本率，导出后在 Excel 里自己补一列营业额，与科目号同一条理由。
#
# **多一列「调整」**：运费 / 折让 / 税不混进任何分类（与 E04 同一条口径），但要
# 算进进货合计。样例那张表把一笔 -94.29 的退货整个漏掉了，于是它的「进货合计」
# 与记账员那份按科目费用表对不上账——两张报表口径不一致比多一列难查得多。
WEEKLY_SHEET_NAME = "每周成本"
WEEKLY_LEAD_HEADERS = ["周 Week", "起 From", "止 To"]
WEEKLY_FOOD_TOTAL = "食材小计 Food Total"
WEEKLY_SUPPLIES_TOTAL = "杂货小计 Supplies Total"
WEEKLY_GRAND_TOTAL = "进货合计 Total"
WEEKLY_TOTAL_LABEL = "合计 Total"


class SpreadsheetService:
    def __init__(self, invoices: InvoiceService, purchases: PurchaseService, *, max_bytes: int):
        self._invoices = invoices
        self._purchases = purchases
        self._max_bytes = max_bytes

    def _parse(self, upload: UploadedFile, raw_options: object) -> tuple[ParsedTable, dict, dict]:
        return self.parse_upload(upload, raw_options, max_bytes=self._max_bytes)


    @staticmethod
    def parse_upload(upload: UploadedFile, raw_options: object, *, max_bytes: int) -> tuple[ParsedTable, dict, dict]:
        if not upload.content or len(upload.content) > max_bytes:
            raise ValidationError("文件为空或超过上传大小限制。", details={"field": "file", "max_bytes": max_bytes})
        if len(upload.original_name) > 255:
            raise ValidationError("文件名最多 255 字符。", details={"field": "file"})
        options = options_for(raw_options)
        extension = upload.original_name.rsplit(".", 1)[-1].lower()
        table = read_table(upload.content, extension, sheet=options.get("sheet"),
                           encoding=options["encoding"], delimiter=options["delimiter"])
        header = {}
        # Defaults are explicit user input. Invalid defaults fail the request;
        # invalid file cells stay attached to individual review rows instead.
        for field, value in options["defaults"].items():
            parsed = parse_value(field, Cell(value or ""), options)
            header["invoice_date" if field == "purchase_date" else field] = parsed
        header["currency"] = header.get("currency") or DEFAULT_CURRENCY
        if header.get("invoice_date"):
            header["invoice_date"] = date.fromisoformat(header["invoice_date"])
        source = header.get("source_name")
        header["source_name_normalized"] = normalize_name(source) if source else None
        number = options.get("invoice_number")
        if number and len(number) > 100:
            raise ValidationError("单号最多填写 100 个字符。", details={"field": "invoice_number"})
        header["invoice_number"] = number or None
        header["invoice_number_normalized"] = normalize_name(number) if number else None
        if options.get("invoice_total") is not None:
            header["invoice_total"] = parse_decimal(options["invoice_total"], field="invoice_total",
                                                    scale=2, allow_zero=True)
        parsed = parse_table(table, options)
        return parsed, options, header

    @staticmethod
    def _metadata(parsed: ParsedTable, options: dict) -> dict:
        return {"sheet": parsed.table.sheet, "options": options,
                "mapping": {field: index + 1 for field, index in parsed.mapping.items()},
                "row_count": len(parsed.rows), "blank_rows_ignored": parsed.blank_rows,
                "encoding": parsed.table.encoding,
                "notice": "需要修改时，请打开导入后的单据编辑。重新上传同一份表格可能产生重复记录。"}

    def preview(self, upload: UploadedFile, options: object) -> dict:
        parsed, normalized_options, header = self._parse(upload, options)
        return {"filename": upload.original_name, "sheets": list(parsed.table.sheets),
                "import_metadata": self._metadata(parsed, normalized_options),
                "defaults": {key: str(value) if value is not None else None for key, value in header.items()},
                "rows": [{"source_row": row.number, "values": row.values,
                          "raw_fields": row.evidence, "review_issues": row.review["issues"]}
                         for row in parsed.rows]}

    def create(self, upload: UploadedFile, options: object):
        parsed, normalized_options, header = self._parse(upload, options)
        rows = []
        for row in parsed.rows:
            values = dict(row.values)
            for name in ("quantity", "unit_price", "line_amount"):
                values[name] = Decimal(values[name]) if values[name] is not None else None
            if values["purchase_date"]:
                values["purchase_date"] = date.fromisoformat(values["purchase_date"])
            rows.append({"values": values, "evidence": row.evidence, "review": row.review})
        return self._invoices.create_import(upload, header=header,
            metadata=self._metadata(parsed, normalized_options), rows=rows)

    def export(self, extension: str, invoice_ids: object) -> bytes:
        """采购清单导出：勾选的已完成单据 → E01 版式的一行一品项台账。"""
        if extension not in ("csv", "xlsx"):
            raise ValidationError("请选择 CSV 或 XLSX 格式。", details={"field": "format"})
        records = self._purchases.export_selected_invoices(invoice_ids)
        rows = [_ledger_row(item) for item in records] + _total_rows(records)
        if extension == "csv":
            rows = [_escape_formula_text(values) for values in rows]
        return write_table(EXPORT_HEADERS, rows, extension, sheet=EXPORT_SHEET_NAME)

    def export_expenses(self, extension: str, month_from: object, month_to: object,
                        currency: object = None) -> bytes:
        """按类别费用导出：一段月份区间 → E04 版式的两页工作簿。

        ⚠️ **只有 XLSX**。两页装不进一个 CSV，理由见
        `integrations/spreadsheets.py` 的 `write_workbook`。
        """
        if extension != "xlsx":
            raise ValidationError(
                "按类别费用导出只有 XLSX：它是两页的工作簿（汇总 + 交易明细），"
                "一个 CSV 文件装不下两页。",
                details={"field": "format", "allowed": ["xlsx"]},
            )
        report = self._purchases.expense_report(month_from, month_to, currency=currency)
        return write_workbook([
            (EXPENSE_SUMMARY_SHEET, _expense_summary_sheet(report)),
            (EXPENSE_DETAIL_SHEET, _expense_detail_sheet(report)),
        ])

    def export_weekly_costs(self, extension: str, date_from: object, date_to: object,
                            currency: object = None) -> bytes:
        """每周食材 vs 杂货成本导出：一段日期区间 → E03 版式的一页汇总。

        ⚠️ **只有 XLSX**。表头上的标题行与口径说明行只有一格，和下面的数据行列数
        不一样；写成 CSV 就是一个列数中途变化的文件，任何解析器都读不对。这张表是
        给人看的汇总，不是给程序读的数据源——要按行取数请用采购清单导出。
        """
        if extension != "xlsx":
            raise ValidationError(
                "每周成本导出只有 XLSX：表头的标题与口径说明行和数据行列数不同，"
                "写成 CSV 读不对。",
                details={"field": "format", "allowed": ["xlsx"]},
            )
        report = self._purchases.weekly_cost_report(date_from, date_to, currency=currency)
        return write_workbook([(WEEKLY_SHEET_NAME, _weekly_cost_sheet(report))])


def template(extension: str) -> bytes:
    return write_table(TEMPLATE_HEADERS, [], extension)


# --- 采购清单的一行与底部合计 -----------------------------------------------


def _labels_of(kind: str | None, name: str | None, name_zh: str | None) -> tuple[str, str]:
    """（类别, 小类）。类别是顶层类型，小类是分类名本身（`中文名 English`）。

    ⚠️ 认不出的 `kind` 原样输出而不是落成「食材」：导出不是改数据的地方，而把一个
    没见过的值显示成食材，会让一条杂货悄悄计进食材小计。
    `kind` 为 None 的那一行是费用报表的**调整桶**（运费 / 折让 / 税），不是某个分类。
    """
    if kind is None and name is None:
        return ADJUSTMENT_KIND_LABEL, ADJUSTMENT_SUB_LABEL
    if name is None:
        return CATEGORY_KIND_LABELS.get(kind or "", kind or ""), ""
    return (
        CATEGORY_KIND_LABELS.get(kind or "", kind or ""),
        f"{name_zh} {name}" if name_zh else name,
    )


def _category_labels(category: CategoryView | None) -> tuple[str, str]:
    """采购清单那一行的（类别, 小类）。没有食材（理论上不会出现）时两格都留空。"""
    if category is None:
        return "", ""
    return _labels_of(category.kind, category.name, category.name_zh)


def _ledger_row(item: PurchaseView) -> list[str]:
    food, source = item.food_item, item.source_invoice
    kind, sub_category = _category_labels(food.category if food is not None else None)
    return [
        item.purchase_date.isoformat() if item.purchase_date else "",
        item.source_name or "",
        (source.invoice_number or "") if source else "",
        (food.name_zh or "") if food else "",
        food.name if food else "",
        (food.specification or "") if food else "",
        format_quantity(item.quantity),
        item.purchase_unit,
        format_money(item.unit_price),
        format_money(item.line_amount),
        item.currency,
        kind,
        sub_category,
    ]


def _total_rows(records: tuple[PurchaseView, ...]) -> list[list[str]]:
    """底部合计，**每种币种一行**。

    E01 底部有一行「合计 TOTAL」。多币种时不并成一行——与步骤 09「不同币种不相加」
    同一条：两种钱加出来的数看起来完全像个总额。一条记录都没有时不出合计行，
    免得一张空表底下挂个 0.00 让人以为这批单据真的是 0 元。
    """
    totals: dict[str, Decimal] = {}
    for item in records:
        totals[item.currency] = totals.get(item.currency, Decimal(0)) + item.line_amount
    rows = []
    for currency in sorted(totals):
        values = [""] * len(EXPORT_HEADERS)
        values[EXPORT_TOTAL_LABEL_COLUMN] = EXPORT_TOTAL_LABEL
        values[EXPORT_AMOUNT_COLUMN] = format_money(totals[currency])
        values[EXPORT_CURRENCY_COLUMN] = currency
        rows.append(values)
    return rows


# --- 按类别费用导出的两页 ---------------------------------------------------


def _period_change(current: Decimal, base: Decimal) -> str:
    """最后一个月对上一个月的变化，百分比字符串。

    ⚠️ **缺基期不显示 0%**（步骤 09 同一条）：上个月没买过这一类时，"0% 变化"
    读起来像"价格没动"，而事实是没有可比的基数。
    """
    if base == 0:
        return ""
    ratio = (current - base) / base * 100
    return f"{ratio.quantize(Decimal('0.01'))}%"


def _expense_row(row: ExpenseCategoryRow, *, with_change: bool) -> list[str]:
    kind, sub = _labels_of(row.kind, row.category_name, row.category_name_zh)
    values = [kind, sub]
    values.extend(format_money(amount) for amount in row.amounts)
    values.append(format_money(row.total))
    if with_change:
        values.append(_period_change(row.amounts[-1], row.amounts[-2]))
    return values


def _expense_summary_sheet(report: ExpenseReport) -> list[list[str]]:
    """第一页：类别 × 月。调整桶在分类下面单独一行，最后一行是总合计。"""
    with_change = len(report.periods) >= 2
    headers = [*EXPENSE_SUMMARY_LEAD, *report.periods, EXPENSE_SUMMARY_TAIL]
    if with_change:
        headers.append(f"环比 {report.periods[-1]} vs {report.periods[-2]}")

    notes = ["口径：已入账的采购行；运费 / 折让 / 税单列一行，不混进任何分类；"
             "不含待确认的草稿行与已作废记录。"]
    if report.undated_count:
        notes.append(
            f"⚠️ 另有 {report.undated_count} 条采购没有填日期，进不了任何月份，"
            "没算在本表内。"
        )
    rows: list[list[str]] = [
        [f"按类别费用 Expenses by Category — {report.period_from} 至 {report.period_to}"
         + (f" · {report.currency}" if report.currency else "")],
        ["".join(notes)],
        [],
        headers,
    ]
    rows.extend(_expense_row(row, with_change=with_change) for row in report.categories)
    if report.adjustment is not None:
        rows.append(_expense_row(report.adjustment, with_change=with_change))

    total_row = [EXPENSE_SUMMARY_TAIL, ""]
    total_row.extend(format_money(amount) for amount in report.totals)
    total_row.append(format_money(report.grand_total))
    if with_change:
        total_row.append(_period_change(report.totals[-1], report.totals[-2]))
    rows.append(total_row)
    return rows


def _expense_detail_sheet(report: ExpenseReport) -> list[list[str]]:
    """第二页：一行 = 一张单据在一个分类上的小计，能对回原始单据。"""
    rows: list[list[str]] = [
        [f"交易明细 Transaction Detail — {report.period_from} 至 {report.period_to}"
         + (f" · {report.currency}" if report.currency else "")],
        ["一行 = 一张单据在一个分类上的小计；手工录入的记录没有单号。"
         "「类型」按小计金额的正负推出，系统里没有存「单据类型」这个字段。"],
        [],
        EXPENSE_DETAIL_HEADERS,
    ]
    for item in report.transactions:
        kind, sub = _labels_of(item.kind, item.category_name, item.category_name_zh)
        rows.append([
            item.purchase_date.isoformat(),
            item.transaction_kind,
            item.invoice_number or "",
            item.source_name or "",
            f"{item.line_count} 行 · {sub}",
            kind,
            sub,
            format_money(item.amount),
        ])
    return rows


# --- 每周成本那一页 ---------------------------------------------------------


def _sub_label(row: ExpenseCategoryRow) -> str:
    """分类列的表头：`中文名 English`（E03 的「蔬菜 Produce」就是这个形状）。"""
    return _labels_of(row.kind, row.category_name, row.category_name_zh)[1]


def _weekly_cost_sheet(report: WeeklyCostReport) -> list[list[str]]:
    """一行一周，列按「食材各分类 → 食材小计 → 杂货各分类 → 杂货小计」排。

    分类列**按库里实际有的分类生成**，不写死样例那五个：客户自己加一条「饮料」
    分类，下次导出就自己多一列；写死的列名在改过分类以后只会对不上。
    """
    food = [row for row in report.categories if row.kind == CATEGORY_KIND_FOOD]
    supplies = [row for row in report.categories if row.kind == CATEGORY_KIND_SUPPLIES]
    # 类型既不是食材也不是杂货的分类。服务层写入时校验过，正常进不来；真有一条时
    # 给它自己的列并算进合计，但**不并进任何小计**——并进去那个小计就是假的。
    other = [row for row in report.categories
             if row.kind not in (CATEGORY_KIND_FOOD, CATEGORY_KIND_SUPPLIES)]
    zeros = tuple(Decimal(0) for _ in report.weeks)
    adjustments = report.adjustment.amounts if report.adjustment is not None else zeros

    notes = ["口径：已入账的采购行；周按周一到周日，起止日期已向外对齐到完整的自然周；"
             "运费 / 折让 / 税单列一列，不混进任何分类；"
             "不含待确认的草稿行与已作废记录。"]
    if report.undated_count:
        notes.append(
            f"⚠️ 另有 {report.undated_count} 条采购没有填日期，进不了任何一周，"
            "没算在本表内。"
        )

    rows: list[list[str]] = [
        [f"每周进货成本 Weekly Food vs. Supplies Cost — "
         f"{report.weeks[0].start.isoformat()} 至 {report.weeks[-1].end.isoformat()}"
         + (f" · {report.currency}" if report.currency else "")],
        ["".join(notes)],
        [],
        [*WEEKLY_LEAD_HEADERS,
         *(_sub_label(row) for row in food), WEEKLY_FOOD_TOTAL,
         *(_sub_label(row) for row in supplies), WEEKLY_SUPPLIES_TOTAL,
         *(_sub_label(row) for row in other),
         ADJUSTMENT_KIND_LABEL, WEEKLY_GRAND_TOTAL],
    ]
    for position, week in enumerate(report.weeks):
        rows.append([
            week.label, week.start.isoformat(), week.end.isoformat(),
            *(format_money(row.amounts[position]) for row in food),
            format_money(report.food_totals[position]),
            *(format_money(row.amounts[position]) for row in supplies),
            format_money(report.supplies_totals[position]),
            *(format_money(row.amounts[position]) for row in other),
            format_money(adjustments[position]),
            format_money(report.totals[position]),
        ])
    rows.append([
        WEEKLY_TOTAL_LABEL, "", "",
        *(format_money(row.total) for row in food),
        format_money(sum(report.food_totals, Decimal(0))),
        *(format_money(row.total) for row in supplies),
        format_money(sum(report.supplies_totals, Decimal(0))),
        *(format_money(row.total) for row in other),
        format_money(sum(adjustments, Decimal(0))),
        format_money(report.grand_total),
    ])
    return rows


def _escape_formula_text(values: list[str]) -> list[str]:
    """CSV 的公式注入防护：自由文本列以 = + - @ 开头时加一个前导单引号。

    数值列**不加**，否则负数金额会变成文本（步骤 06 定的口径，这里只是跟着新列号走）。
    """
    escaped = list(values)
    for index in TEXT_EXPORT_COLUMNS:
        text = escaped[index]
        if text.lstrip().startswith(("=", "+", "-", "@")) or text.startswith(("\t", "\r", "\n")):
            escaped[index] = "'" + text
    return escaped
