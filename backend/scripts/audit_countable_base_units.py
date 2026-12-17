"""清点「价格按什么单位算」还停在计件单位上的食材（U24，2026-12-17）。

### 这个脚本为什么存在

U24 把计件单位（箱 / 袋 / 瓶……）从食材基础单位的白名单里拿掉了，`normalize_base_unit()`
从此拒绝它们。但**库里已经躺着的那些行不会因此消失**：U21 期间（2026-12-07 到
2026-12-17）建的食材照旧带着 `base_unit = 'case'`，而它们的价格看起来和别的食材
一样正常——那正是最危险的地方，因为按箱比价根本抓不到换包装的涨价。

用户 2026-12-17 的决定是「旧的非法值全部清除，要重新设置」，并选了
「只清基础单位，食材和采购记录都留着」那一档。

### ⚠️ 它只报，不改

`food_items.base_unit` 这一列是 `NOT NULL`（见 `models.py`），所以「置空」要先改表。
改表要先问人（而且 `_resolve_conversion()`、各份报表、前端类型全都假设它是个
非空字符串），所以这个脚本**只把要改的东西逐条摆出来**，一个字节都不写。

在人把这些食材重新设好之前，系统不会假装它们没问题：

- 价格响应的 `notes` 里有一句「这个口径已经作废」（`PriceService._package_unit_notes`）；
- 价格那一页在价格**旁边**也印一句（`PriceWorkspace.vue` 的 `legacyBaseUnit`）。

### 怎么跑

    backend/.venv/Scripts/python.exe scripts/audit_countable_base_units.py
    backend/.venv/Scripts/python.exe scripts/audit_countable_base_units.py --db var/other.db

⚠️ 默认读 `var/inventory.db`，那是**用户自己的测试库**。这个脚本只读，所以跑它是
安全的；但别把输出贴到仓库里——里面是合作餐厅的真实商品名。
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
from pathlib import Path

# ⚠️ 故意不 import 应用代码。这个脚本要能在**迁移前后**都跑得起来，而 import
# `src.services.catalog.ingredients` 会把「当前这一版代码认什么单位」带进来——
# 清点旧数据要的恰恰是「按今天的规则哪些不合法」，所以白名单在这里写死一份，
# 与 `COUNTABLE_PACKAGE_UNITS` 一致。两者不一致时以那边为准，改这里。
COUNTABLE_PACKAGE_UNITS = (
    "bag", "bottle", "box", "can", "carton", "case", "cup", "jar", "pack",
)
UNIT_LABELS = {
    "bag": "袋", "bottle": "瓶", "box": "盒", "can": "罐", "carton": "纸盒",
    "case": "箱", "cup": "杯", "jar": "罐子", "pack": "包",
    "g": "克", "kg": "千克", "ml": "毫升", "l": "升", "each": "个", "dozen": "打",
    "lb": "磅", "oz": "盎司", "gallon": "加仑", "qt": "夸脱", "pt": "品脱",
    "fl_oz": "液量盎司",
}


def label(token: str | None) -> str:
    return UNIT_LABELS.get(token or "", token or "")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--db", default="var/inventory.db",
        help="SQLite 文件路径，相对 backend/ 目录（默认 var/inventory.db）",
    )
    args = parser.parse_args()

    path = Path(args.db)
    if not path.exists():
        print(f"找不到数据库：{path.resolve()}", file=sys.stderr)
        return 2

    connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    cursor = connection.cursor()
    placeholders = ",".join("?" * len(COUNTABLE_PACKAGE_UNITS))

    items = cursor.execute(
        f"""
        SELECT id, name, name_zh, specification, base_unit
          FROM food_items
         WHERE base_unit IN ({placeholders})
         ORDER BY id
        """,
        COUNTABLE_PACKAGE_UNITS,
    ).fetchall()

    if not items:
        print("没有一条食材的「价格按什么单位算」停在计件单位上。无事可做。")
        return 0

    print(f"有 {len(items)} 条食材的「价格按什么单位算」停在计件单位上，需要重新设置。\n")

    total_active = 0
    for item in items:
        counts = cursor.execute(
            """
            SELECT COUNT(*) AS total,
                   SUM(CASE WHEN voided_at IS NULL THEN 1 ELSE 0 END) AS active
              FROM purchases WHERE food_item_id = ?
            """,
            (item["id"],),
        ).fetchone()
        active = counts["active"] or 0
        total_active += active
        specs = cursor.execute(
            """
            SELECT purchase_unit_normalized AS outer_unit, pack_size, pack_unit,
                   source_name
              FROM pack_specs WHERE food_item_id = ? ORDER BY id
            """,
            (item["id"],),
        ).fetchall()
        # 单据上实际出现过哪些采购单位——人要填的链从这些单位起头。
        units = cursor.execute(
            """
            SELECT DISTINCT purchase_unit_normalized AS unit
              FROM purchases
             WHERE food_item_id = ? AND purchase_unit_normalized IS NOT NULL
             ORDER BY unit
            """,
            (item["id"],),
        ).fetchall()

        name = item["name"]
        if item["name_zh"]:
            name = f"{name}（{item['name_zh']}）"
        print(f"#{item['id']} {name}")
        print(f"    现在按「{label(item['base_unit'])}」计价 ← 这个口径已作废")
        print(f"    采购记录：{counts['total']} 笔（未作废 {active} 笔），都保留，不动")
        if item["specification"]:
            print(f"    规格栏写着：{item['specification']}")
        if units:
            shown = "、".join(label(row["unit"]) for row in units)
            print(f"    单据上按这些单位买过：{shown}")
        if specs:
            for spec in specs:
                source = f"（{spec['source_name']}）" if spec["source_name"] else "（不限来源）"
                print(
                    f"    已记过的规格：1 {label(spec['outer_unit'])}"
                    f" = {spec['pack_size']} {label(spec['pack_unit'])}{source}"
                )
        else:
            print("    还没记过任何包装规格")
        print(
            f"    要做的事：把「价格按什么单位算」改成克 / 毫升 / 个之类能比较的单位，"
            f"再填一条「1 {label(item['base_unit'])} = 多少」的换算。"
        )
        print()

    print(
        f"合计 {total_active} 笔未作废的采购挂在这些食材上。"
        "它们的金额、日期、供应商都是对的，错的只有单位那一格——"
        "所以这里一条都不删。"
    )
    print(
        "\n⚠️ 这个脚本只读不写。`food_items.base_unit` 是 NOT NULL 列，"
        "「置空等人重填」要先改表，那得先问过人再做。"
    )
    connection.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
