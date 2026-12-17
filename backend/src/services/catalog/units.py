"""单位与包装规格换算（步骤 09）。

职责与边界：

- **纯计算，不碰数据库、不碰 Flask**。本模块只回答两个问题：「这两个单位能不能
  换、换过去是多少」与「这段包装规格原文能读出什么」。哪条箱规适用于哪一行采购
  记录、换不出来的行怎么呈现，是 `services/purchasing/prices.py` 的事。
- **全程 `Decimal`，不经 `float`**。换算系数都是精确值（1 lb = 453.59237 g 是定义，
  不是测量），所以除了真正除不尽的那一步，运算结果都是精确的。舍入只发生在输出，
  由调用方决定（见 `services/purchasing/prices.py`）。
- **不认识就报错，不猜**。`docs/imp_notes.md` Feature 2 要求「不要在没有密度等必要
  信息的情况下把 gallon 与 lb 互转」；本模块把这条做成**异常**而不是返回一个近似值。

### 三条口径（步骤 09 定下，后续步骤引用这里）

1. **制式写明是美制**。`gallon` / `qt` / `pt` / `fl_oz` 一律按**美制液量**
   （1 US gallon = 3.785411784 L，定义值）。英制 gallon 比它大约 20%，同一个
   单词在两种制式下差 20% 却都"看起来合理"，所以必须在代码里写死一种并说出来。
   以后真要支持英制，加的是 `imp_gallon` 这样**另一个 token**，不是改这个的系数。
2. **包装单位不是计量单位，但**（U21，2026-12-07）**可以是一条食材的基础单位**。
   `case` / `pack` / `box` / `bottle` / `can`… 不在 `UNIT_FACTORS` 里：没有「一箱
   等于多少」这个事实之前，一箱换不成 lb / g / ml 中的任何一个。改的是另一件事
   ——它们各自**自成一个量纲**（`package:case`、`package:bottle`），于是
   `convert(20, "case", "case")` 成立而 `convert(1, "case", "bottle")` 仍然报错。
   这让可乐这类商品终于能按「瓶」或「箱」计量：**它根本不需要换算**，纸面上写
   `20 箱`，要的就是「一箱多少钱」。⚠️ 跨计件单位（1 箱 = 24 瓶）照旧只能靠
   `pack_specs`，一个字没放宽；放开的只是「这条食材按什么计量」这一个标识。
3. **同单位也要校验输入**。转写来源（`kitchen-ledger/web/recipes.js` 的 `convert`）
   在 `from === to` 时直接 `return Number(quantity)`，于是 `convert(2,'lbb','lbb')`
   也会返回 2——**拼错的单位被放过去了**。本实现把这条短路去掉：两边都必须是
   认识的 token，只是系数相同时不做乘除。
   ⚠️ `convert(2,'case','case')` 在 U21 之后**是合法的**（按箱计量、按箱入账，
   2 箱就是 2 箱），而 `convert(2,'lbb','lbb')` 仍然报错——放过去的是「认识的
   计件单位」，不是「两边写得一样」。

### 为什么不在这里判断「这一行能不能算价格」

`resolve` 之类的业务判断需要知道食材的基础单位、这家供应商的箱规、这条行是不是
调整行——那是 Service 的知识。识别层与计算层多猜一步，错误就会被当成事实存下来
（`docs/struct.md`「识别层不做业务判断」同一条）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal, localcontext
from collections.abc import Sequence
from typing import Any, Final

from src.errors import ValidationError
from src.services.catalog.ingredients import (
    BASE_UNITS,
    COUNTABLE_PACKAGE_UNITS,
    FOOD_ITEM_BASE_UNITS,
    MEASUREMENT_BASE_UNITS,
    PACKAGING_UNIT_SYNONYMS,
    UNIT_LABELS,
    UNIT_SYMBOLS,
    normalize_name,
    normalize_unit_token,
    unit_display_label,
    unit_label,
)

# --- 量纲与换算系数 ---------------------------------------------------------

DIMENSION_MASS: Final[str] = "mass"
DIMENSION_VOLUME: Final[str] = "volume"
DIMENSION_COUNT: Final[str] = "count"

DIMENSIONS: Final[tuple[str, ...]] = (
    DIMENSION_MASS,
    DIMENSION_VOLUME,
    DIMENSION_COUNT,
)

# 每个量纲的参考单位。系数表里的数字是「1 个该单位等于多少个参考单位」。
# 参考单位取最小的那个（g / ml / each），于是所有系数都 ≥ 1、都是精确值，
# 常见换算（lb → g、gallon → ml）是乘法而不是除法。
DIMENSION_REFERENCE_UNITS: Final[dict[str, str]] = {
    DIMENSION_MASS: "g",
    DIMENSION_VOLUME: "ml",
    DIMENSION_COUNT: "each",
}

# 单位 token → (量纲, 1 个该单位 = 多少个参考单位)。
#
# 键必须与步骤 03 的 `MEASUREMENT_BASE_UNITS` 完全一致——食材的 `base_unit` 取的
# 就是那张白名单的计量单位那一段，这里少一个就会出现「食材建得出来、价格永远算不了」。
# `tests/test_units.py::test_every_step_03_base_unit_is_convertible` 守着这条。
# ⚠️ 白名单的另一段（计件单位）**刻意不在这里**：它们没有系数，见下面
# `PACKAGING_UNIT_TOKENS` 与 `package_dimension()`。
#
# 每个数字的来源都写明，因为它们都是**定义值**，不是测量值，以后不该被"更精确的
# 数据"改掉：
#
# - 1 lb = 453.59237 g：国际码磅定义（1959 年英美协定）。
# - 1 oz = 1/16 lb = 28.349523125 g：精确除尽。
# - 1 US gallon = 231 立方英寸 = 3.785411784 L：精确（1 in = 2.54 cm 是定义）。
# - 1 qt = 1/4 gallon，1 pt = 1/8 gallon，1 fl oz = 1/128 gallon：均精确除尽。
# - 1 dozen = 12 each：定义。
UNIT_FACTORS: Final[dict[str, tuple[str, Decimal]]] = {
    # 质量
    "g": (DIMENSION_MASS, Decimal("1")),
    "kg": (DIMENSION_MASS, Decimal("1000")),
    "lb": (DIMENSION_MASS, Decimal("453.59237")),
    "oz": (DIMENSION_MASS, Decimal("28.349523125")),
    # 体积（美制液量）
    "ml": (DIMENSION_VOLUME, Decimal("1")),
    "l": (DIMENSION_VOLUME, Decimal("1000")),
    "fl_oz": (DIMENSION_VOLUME, Decimal("29.5735295625")),
    "pt": (DIMENSION_VOLUME, Decimal("473.176473")),
    "qt": (DIMENSION_VOLUME, Decimal("946.352946")),
    "gallon": (DIMENSION_VOLUME, Decimal("3785.411784")),
    # 计数
    "each": (DIMENSION_COUNT, Decimal("1")),
    "dozen": (DIMENSION_COUNT, Decimal("12")),
}

# 体积单位按的是**美制**。这不是注释里的免责声明，而是要随统计结果一起输出的事实
# （`api/prices.py` 的 `GET /api/prices/units` 会把它摆出来），否则同一个 "gallon"
# 在英制口径下差 20%，而两个数都"看起来合理"。
VOLUME_SYSTEM: Final[str] = "US"

# 包装单位的 token 集合。与 `catalog/ingredients.py::PACKAGING_UNIT_SYNONYMS` 的**值域**
# 一致，由 `tests/test_units.py::test_packaging_tokens_match_step_04_synonyms` 断言。
#
# 它们**刻意不在** `UNIT_FACTORS` 里：一箱等于多少必须是一条明确的箱规，不是单位
# 体系能回答的问题（`docs/imp_notes.md` Feature 2：「Case、pack 等包装单位必须知道
# 具体包装规格后才能换算」）。
#
# ⚠️ **但它们是合法的基础单位**（U21）。「不在系数表里」管的是换算，不是计量口径：
# 一条食材按「瓶」计量完全说得通，只是 `1 瓶 = ? ml` 要人说一次。实现方式见
# `package_dimension()`——每个 token 自成一个量纲，所以 `case → case` 通、
# `case → bottle` 和 `case → lb` 都不通。
PACKAGING_UNIT_TOKENS: Final[frozenset[str]] = COUNTABLE_PACKAGE_UNITS

# 计件单位的量纲名前缀。**每个 token 自成一个量纲**，这是整条设计的受力点：
#
# - 放进同一个量纲（例如都算 `count`、系数都是 1）会让 `convert(1, "case",
#   "bottle")` 返回 1——「一箱等于一瓶」。那不会报错，只会让 `pack_specs` 这张表
#   连同它守着的那条「差 6 倍」的教训一起**静默失效**。
# - 放进 `count`（和 `each` / `dozen` 同量纲）同样不行：一瓶不是一个。
#
# 量纲名带上 token（`package:bottle`）而不是只写 `package`，是为了让
# `dimension_of()` 的返回值本身就能当「能不能换」的判据——`merging.py` 与
# `prices.py::_require_compatible` 都只比这一个字符串，不必各自再认一遍计件单位。
PACKAGE_DIMENSION_PREFIX: Final[str] = "package"


def package_dimension(token: str) -> str:
    """计件单位的量纲名：`bottle` → `package:bottle`。"""
    return f"{PACKAGE_DIMENSION_PREFIX}:{token}"


# 量纲的中文显示名。**跟着单位目录一起发出去**（`GET /api/prices/units`），
# 不在前端各写一份：那一格在食材库表单与入库前那一页上各有一个，两处分别翻译
# 的后果是同一个分组在两页上叫不同的名字，而这种事没人会去对。
DIMENSION_LABELS: Final[dict[str, str]] = {
    DIMENSION_MASS: "按重量",
    DIMENSION_VOLUME: "按体积",
    DIMENSION_COUNT: "按个数",
    PACKAGE_DIMENSION_PREFIX: "按件计数（瓶 / 罐 / 箱……）",
}

# 中间运算的精度。除不尽的那几步（例如 g → lb）需要足够多的有效位，使得最终
# 量化到 4 位小数时不会受中间截断影响；28 位是 decimal 的默认值，这里写明并
# 上调到 34，与 IEEE 754 decimal128 一致，便于复核。
#
# ⚠️ 不要用它去"顺便"做舍入：舍入是输出那一步的决定，见 `services/purchasing/prices.py`。
CALCULATION_PRECISION: Final[int] = 34


# --- 异常 -------------------------------------------------------------------


class UnitError(ValidationError):
    """换算失败的基类。继承 `ValidationError`，所以经 API 直接是 400。

    统计路径**不会**把它变成 400：`services/purchasing/prices.py` 捕获它并把那一行标成
    「换不出来」连同原因一起返回。接口拒绝的只有「用户明确要求换算一个换不了的
    组合」这种情况（例如维护一条 gallon → lb 的箱规）。
    """


class UnknownUnitError(UnitError):
    """这个单位不在计量单位表里（可能是包装单位，也可能是拼错或自造的写法）。"""


class IncompatibleUnitError(UnitError):
    """两个单位不是同一个量纲：没有密度就不能把体积换成重量。"""


# --- 单位解析 ---------------------------------------------------------------


def canonical_unit(value: str | None) -> str | None:
    """把单位原文归一到计量单位 token；不是计量单位返回 `None`。

    归一复用步骤 03 的 `normalize_unit_token()`（`lbs` / `lbs.` / `磅` / `pounds`
    → `lb`），不另写一张同义词表——两张表各自演化的后果是同一个单位在录入时和统计时
    归到不同 token，而这种错不会报错，只会让一部分采购记录静默地算不进均价。

    返回 `None` 的三种情况由调用方区分：包装单位（`case`）、认不出的写法（`件/2`）、
    空值。判断包装单位用 `is_packaging_unit()`。
    """
    candidate = normalize_unit_token(value)
    if candidate and candidate in UNIT_FACTORS:
        return candidate
    return None


def canonical_base_unit(value: str | None) -> str | None:
    """把单位原文归一到**可以当基础单位**的 token；不是就 `None`。

    比 `canonical_unit()` 宽一层：计件单位（`瓶` → `bottle`、`箱` → `case`）也算。
    用在「这一格该不该接受这个单位」这类问题上——食材的 `base_unit`、箱规的内部
    单位。要问的是「这个单位能不能参与系数换算」就用 `canonical_unit()`。
    """
    candidate = normalize_unit_token(value)
    if candidate and candidate in BASE_UNITS:
        return candidate
    return None


def is_packaging_unit(token: str | None) -> bool:
    """这个 token 是不是包装单位（要先知道箱规才能换算）。

    收的是**已归一的 token**（`purchases.purchase_unit_normalized` 存的就是它），
    不是原文：原文到 token 的归一在步骤 04 的 `normalize_purchase_unit()`。
    """
    return token is not None and token in PACKAGING_UNIT_TOKENS


def require_base_unit(value: str | None, *, field: str) -> str:
    """解析一个**必须能当基础单位**的输入（计量单位或计件单位），不是就抛 400。

    用在「维护箱规」这类接口上：箱规的内部单位必须是一个基础单位。

    ⚠️ **U21 之前这个函数叫 `require_measurement_unit`，并且拒绝一切包装单位**，
    理由是「否则『1 箱 = 6 箱』这种循环定义会存进库里」。那条防护是对的，但它挡
    错了东西：真正不能存的是「1 箱 = N **箱**」，而不是「1 箱 = 24 **瓶**」——
    后者恰恰是箱规这张表最该装的那句话，却因为这道闸门一直写不进来，于是可乐
    只能写成「1 箱 = 8520 ml」。循环定义的防护改到 `save_pack_spec()` 里，
    按「内部单位不能等于那个包装单位」拦，拦得准确得多。
    """
    token = canonical_base_unit(value)
    if token is not None:
        return token
    shown = "" if value is None else str(value)
    raise UnknownUnitError(
        f"字段 {field} 不是支持的单位（收到 {shown!r}）。"
        f"可以按计量单位（{', '.join(MEASUREMENT_BASE_UNITS)}）"
        f"或按件计数（{', '.join(sorted(COUNTABLE_PACKAGE_UNITS))}）。",
        details={"field": field, "allowed": list(BASE_UNITS)},
    )


def canonical_packaging_unit(value: str | None) -> str | None:
    """把包装单位原文归一到 token（`箱` / `CS` / `cases` → `case`）；不是就 `None`。

    用的是 `catalog/ingredients.py` 的那张表，**不另抄一份**：它是词表，词表只有
    一个 owner。
    """
    if value is None:
        return None
    candidate = normalize_name(value)
    if not candidate:
        return None
    return PACKAGING_UNIT_SYNONYMS.get(candidate)


def dimension_of(token: str) -> str:
    """这个单位属于哪个量纲。不认识直接抛 `UnknownUnitError`。

    计件单位各自成一个量纲（`bottle` → `package:bottle`），所以**比较两个
    `dimension_of()` 的返回值就等于判断「这两个单位能不能直接换」**，调用方
    不需要再认一遍计件单位。
    """
    entry = UNIT_FACTORS.get(token)
    if entry is not None:
        return entry[0]
    if token in PACKAGING_UNIT_TOKENS:
        return package_dimension(token)
    raise UnknownUnitError(
        f"{token!r} 不是支持的单位。",
        details={"unit": token, "allowed": list(BASE_UNITS)},
    )


def units_of_dimension(dimension: str) -> tuple[str, ...]:
    """某个量纲下的全部单位，按系数从小到大。供接口列出「能换成什么」。"""
    members = [
        (factor, token)
        for token, (dim, factor) in UNIT_FACTORS.items()
        if dim == dimension
    ]
    return tuple(token for _, token in sorted(members))


# --- 换算 -------------------------------------------------------------------


def convert(quantity: Decimal, from_unit: str | None, to_unit: str | None) -> Decimal:
    """把 `quantity` 从 `from_unit` 换成 `to_unit`。

    两个单位都必须认识且同量纲，否则抛 `UnknownUnitError` /
    `IncompatibleUnitError`。**同一个单位也要校验**（见模块文档第 3 条）：
    `convert(x, "lbb", "lbb")` 会报错，因为 `lbb` 不是任何单位。

    ⚠️ 计件单位只和**自己**通：`convert(2, "case", "case")` 是 2，
    `convert(1, "case", "bottle")` 与 `convert(1, "case", "lb")` 都抛
    `IncompatibleUnitError`——「一箱里有多少」只能来自 `pack_specs`。

    数量必须是 `Decimal`：收 `float` 会把步骤 04 刚解决的精度问题带回来，所以这里
    直接拒绝而不是转换。结果不做量化——除不尽时保留 `CALCULATION_PRECISION` 位
    有效数字，由输出层决定舍入位数。
    """
    if isinstance(quantity, bool) or not isinstance(quantity, Decimal):
        raise UnitError(
            f"换算的数量必须是 Decimal，收到 {type(quantity).__name__}："
            "float 会引入精度损失，请在服务层先解析成 Decimal。",
            details={"field": "quantity"},
        )
    if not quantity.is_finite():
        raise UnitError(
            f"换算的数量不是有效数字（收到 {quantity!r}）。",
            details={"field": "quantity"},
        )

    source = _resolve_for_convert(from_unit, field="from_unit")
    target = _resolve_for_convert(to_unit, field="to_unit")

    source_dimension = dimension_of(source)
    target_dimension = dimension_of(target)
    if source_dimension != target_dimension:
        raise IncompatibleUnitError(
            _incompatible_reason(source, target),
            details={
                "from_unit": source,
                "to_unit": target,
                "from_dimension": source_dimension,
                "to_dimension": target_dimension,
            },
        )
    if source in PACKAGING_UNIT_TOKENS:
        # 同一个计件单位（量纲相同就只能是同一个 token）：按箱计量、按箱入账，
        # 2 箱就是 2 箱。没有系数可乘，也不该有。
        return quantity

    _, source_factor = UNIT_FACTORS[source]
    _, target_factor = UNIT_FACTORS[target]
    if source_factor == target_factor:
        # 同单位（或同系数的别名）：不做乘除，原值返回。校验已经做过了。
        return quantity
    with localcontext() as context:
        context.prec = CALCULATION_PRECISION
        return quantity * source_factor / target_factor


def _resolve_for_convert(value: str | None, *, field: str) -> str:
    """换算入口的单位解析：计量单位与计件单位都认，拼错的不认。

    ⚠️ U21 之前这里对包装单位**直接报错**。现在它们解析得出来，但只和自己同量纲
    ——「不能直接参与换算」这件事移到了量纲比较那一步，于是同一句解释
    （`_incompatible_reason()`）既覆盖 `case → bottle` 也覆盖 `case → lb`，
    不必在解析阶段抢先说一遍。
    """
    token = canonical_base_unit(value)
    if token is not None:
        return token
    shown = "" if value is None else str(value)
    raise UnknownUnitError(
        f"{shown!r} 不是支持的单位，无法换算。"
        f"可选值：{', '.join(BASE_UNITS)}。",
        details={"field": field, "unit": shown, "allowed": list(BASE_UNITS)},
    )


def _incompatible_reason(source: str, target: str) -> str:
    """两个单位换不了的**人话**解释。按「谁是计件单位」分三句，不写成一句笼统的。"""
    source_package = source in PACKAGING_UNIT_TOKENS
    target_package = target in PACKAGING_UNIT_TOKENS
    if source_package and target_package:
        return (
            f"一{unit_label(source)}等于多少{unit_label(target)}不是单位体系能回答的"
            f"问题，要先有一条「1 {unit_label(source)} = 多少 {unit_label(target)}」"
            "的包装规格。"
        )
    if source_package or target_package:
        package, measurement = (
            (source, target) if source_package else (target, source)
        )
        return (
            f"一{unit_label(package)}装多少{unit_label(measurement)}要人说一次，"
            f"所以{unit_label(source)}与{unit_label(target)}之间不能直接换："
            f"请补一条「1 {unit_label(package)} = 多少 {unit_label(measurement)}」"
            "的包装规格。"
        )
    return (
        f"{unit_label(source)}与{unit_label(target)}不是同一类计量"
        f"（{dimension_of(source)} vs {dimension_of(target)}）："
        "没有密度就不能把体积换成重量，反之亦然。"
        "请把食材的价格单位改成同一类，或按实际称重录入。"
    )


# --- 多级包装规格（2026-12-17，第 7 次网页端 UX）-----------------------------

# 一条包装链最多几级。四级足够覆盖「箱 → 盒 → 瓶 → 毫升」这种最深的真实写法；
# 再深的写法在真实单据里没有出现过，而没有上限会让一条写错的链在界面上变成一串
# 填不完的格子。
MAX_PACK_CHAIN_LEVELS: Final[int] = 4


@dataclass(frozen=True, slots=True)
class PackChainLevel:
    """链上的一级：「1 个 `outer_unit` = `pack_size` 个 `pack_unit`」。"""

    outer_unit: str
    pack_size: Decimal
    pack_unit: str


@dataclass(frozen=True, slots=True)
class PackChain:
    """一条折算完的包装链。

    `pack_size` / `pack_unit` 是**乘出来的那一个数**，也就是要冻结到这一笔采购上的
    值（`purchases.pack_size` / `pack_unit`）。`levels` 保留每一级，供界面回显，也供
    「每一级各存一条可复用的规格」那一步使用。`text` 是写给人看的那句话。
    """

    purchase_unit: str
    levels: tuple[PackChainLevel, ...]
    pack_size: Decimal
    pack_unit: str
    text: str


def trim_scale(value: Decimal) -> Decimal:
    """去掉尾随零，但不滑进科学计数法。值不变，只是小数位数变少。

    ⚠️ **乘积必须过一遍这个函数**。链上每一级的数字都是从库里读回来的，
    带着那一列的 4 位小数（`Decimal("24.0000")`），于是两级相乘得到
    `8520.00000000`——8 位小数，四级链就是 16 位。值是对的，但写不回
    `pack_specs.pack_size` / `purchases.pack_size`（都只有 4 位），而那一列**刻意
    拒绝四舍五入**而不是默默截断（`models.py` 的 `DecimalAsInteger`）。
    所以要在算完的那一刻把虚假的精度去掉，而不是到了写库那一步再说。

    `normalize()` 单用会把 `8520.00000000` 变成 `8.52E+3`，写进库和印给人看都不对，
    所以指数为正时再 `quantize` 回整数。
    """
    trimmed = value.normalize()
    exponent = trimmed.as_tuple().exponent
    if isinstance(exponent, int) and exponent > 0:
        trimmed = trimmed.quantize(Decimal(1))
    return trimmed


def _plain(value: Decimal) -> str:
    """把 `Decimal` 写成人看的样子：去尾随零，不用科学计数法。

    ⚠️ 不复用 `services/purchasing/purchases.py::format_decimal`：那是服务层，本模块
    是底层纯计算，反向 import 会把「换算模块依赖服务层」这个环加回来——
    `PACKAGING_UNIT_SYNONYMS` 当初正是因为那个环才搬到 `catalog/ingredients.py`。
    """
    return str(trim_scale(value))


def describe_pack_chain(
    purchase_unit: str,
    levels: tuple[PackChainLevel, ...],
    total: Decimal,
    final_unit: str,
) -> str:
    """把一条链写成人话。

    一级：`1 箱 = 30 磅`。两级：`1 箱 = 24 瓶 × 355 毫升/瓶 = 8520 毫升`。乘积只在
    两级以上才写出来——一级的时候 `= 30 磅` 再写一遍 `= 30 磅` 是废话。
    """
    head = (
        f"1 {unit_label(purchase_unit)} = "
        f"{_plain(levels[0].pack_size)} {unit_label(levels[0].pack_unit)}"
    )
    middle = "".join(
        f" × {_plain(level.pack_size)} {unit_label(level.pack_unit)}"
        f"/{unit_label(level.outer_unit)}"
        for level in levels[1:]
    )
    tail = f" = {_plain(total)} {unit_label(final_unit)}" if len(levels) > 1 else ""
    return head + middle + tail


def collapse_pack_chain(
    purchase_unit: str | None,
    levels: Sequence[tuple[Any, Any]],
    *,
    target_unit: str | None = None,
) -> PackChain:
    """把「1 箱 = 24 瓶」+「1 瓶 = 355 毫升」折成「1 箱 = 8520 毫升」。

    这是需求③「支持多级换算」的受力点。**乘法只发生在这里**：界面提交的是每一级的
    原始数字（`levels`），不是乘积——前端的契约是「数值全程是字符串、不在前端做乘
    除」，让界面自己乘等于把那条契约破在最容易出错的地方，而且界面上显示的数和库里
    冻结的数一旦差一位，没有人会发现。

    ⚠️ **折出来的乘积才是要冻结到采购记录上的值**（2026-12-17 用户拍板）。每一级另外
    各存一条可复用的规格供下次预填，但这一笔采购上冻结的是乘积，所以以后谁改
    「1 瓶 = 355 毫升」都不会改动已经入库的旧账——这正是 `pack_specs` 那条「每笔采购
    保存当时确认的规格快照」的原意。

    拒绝的四种情况，都带人话：

    1. 一级都没有，或者超过 `MAX_PACK_CHAIN_LEVELS` 级。
    2. 链上出现重复的单位（`1 箱 = 6 箱`，或者隔一级绕回来的 `1 箱 = 4 盒` +
       `1 盒 = 2 箱`）：循环定义算不出任何价格。`save_pack_spec()` 原来只拦相邻的
       那一种，隔一级绕回来的拦不住。
    3. 中间某一级的内部单位已经是**计量单位**却还往下接（`1 箱 = 30 磅` + `1 磅 = …`）：
       磅已经能和基础单位比了，再往下接只会让人以为还差一步。
    4. 最后一级的单位和 `target_unit` 不是同一类计量：没有密度就不能把体积换成重量。
    """
    unit = canonical_base_unit(purchase_unit)
    if unit is None:
        shown = "" if purchase_unit is None else str(purchase_unit)
        raise UnknownUnitError(
            f"{shown!r} 不是支持的单位，说不出一{shown}里有多少。",
            details={"field": "purchase_unit", "unit": shown},
        )
    if not levels:
        raise UnitError(
            f"请至少填一级：一{unit_label(unit)}里有多少。",
            details={"field": "levels"},
        )
    if len(levels) > MAX_PACK_CHAIN_LEVELS:
        raise UnitError(
            f"一条包装链最多 {MAX_PACK_CHAIN_LEVELS} 级（收到 {len(levels)} 级）。",
            details={"field": "levels", "max_levels": MAX_PACK_CHAIN_LEVELS},
        )

    seen = [unit]
    parsed: list[PackChainLevel] = []
    outer = unit
    for index, entry in enumerate(levels):
        size_raw, unit_raw = entry
        if isinstance(size_raw, bool) or not isinstance(size_raw, Decimal):
            raise UnitError(
                f"第 {index + 1} 级的数量必须是 Decimal，收到 "
                f"{type(size_raw).__name__}：float 会引入精度损失，"
                "请在服务层先解析成 Decimal。",
                details={"field": f"levels.{index}.pack_size"},
            )
        if not size_raw.is_finite() or size_raw <= 0:
            raise UnitError(
                f"第 {index + 1} 级要填一个大于 0 的数字。",
                details={"field": f"levels.{index}.pack_size"},
            )
        if index > 0 and outer not in PACKAGING_UNIT_TOKENS:
            raise UnitError(
                f"「1 {unit_label(outer)} = ？」这一级多余："
                f"{unit_label(outer)}本身就是能比价的计量单位，到上一级就够了。",
                details={"field": f"levels.{index}", "unit": outer},
            )
        inner = require_base_unit(unit_raw, field=f"levels.{index}.pack_unit")
        if inner in seen:
            raise UnitError(
                f"「1 {unit_label(outer)} = {_plain(size_raw)} {unit_label(inner)}」"
                f"把{unit_label(inner)}绕回了链子上游，这是循环定义，算不出任何价格。"
                "请改成一个这条链上还没出现过的单位。",
                details={
                    "field": f"levels.{index}.pack_unit",
                    "unit": inner,
                    "chain": list(seen),
                },
            )
        parsed.append(
            PackChainLevel(outer_unit=outer, pack_size=size_raw, pack_unit=inner)
        )
        seen.append(inner)
        outer = inner

    final_unit = parsed[-1].pack_unit
    if target_unit is not None:
        target = canonical_base_unit(target_unit)
        if target is None:
            raise UnknownUnitError(
                f"{target_unit!r} 不是支持的单位。",
                details={"field": "target_unit"},
            )
        if dimension_of(final_unit) != dimension_of(target):
            # 这句话**不走 `_incompatible_reason()`**：那一句的出口是「请补一条包装
            # 规格」，而在这里人正站在包装规格的表单上——该说的是「再加一级」，
            # 不是让他去补一条他已经在填的东西。
            if final_unit in PACKAGING_UNIT_TOKENS:
                raise IncompatibleUnitError(
                    f"这条链最后停在{unit_label(final_unit)}，而价格要按"
                    f"{unit_label(target)}算：一{unit_label(final_unit)}装多少"
                    f"{unit_label(target)}要人说一次。请再加一级"
                    f"「1 {unit_label(final_unit)} = 多少 {unit_label(target)}」。",
                    details={
                        "field": "levels",
                        "from_unit": final_unit,
                        "to_unit": target,
                        "needs_more_levels": True,
                    },
                )
            raise IncompatibleUnitError(
                f"这条链最后停在{unit_label(final_unit)}，而价格要按"
                f"{unit_label(target)}算，这两个换算不过来："
                "没有密度就不能把体积换成重量，反之亦然。"
                "请改掉最后一级的单位，或者把这个食材的价格单位改成同一类。",
                details={
                    "field": "levels",
                    "from_unit": final_unit,
                    "to_unit": target,
                },
            )

    with localcontext() as context:
        context.prec = CALCULATION_PRECISION
        total = parsed[0].pack_size
        for level in parsed[1:]:
            total = total * level.pack_size
    # 乘积的小数位数会随链长膨胀（24.0000 × 355.0000 = 8520.00000000），
    # 而它要写进只有 4 位小数的那一列。理由见 `trim_scale()`。
    total = trim_scale(total)

    return PackChain(
        purchase_unit=unit,
        levels=tuple(parsed),
        pack_size=total,
        pack_unit=final_unit,
        text=describe_pack_chain(unit, tuple(parsed), total, final_unit),
    )


# --- 包装规格原文 -----------------------------------------------------------

# 包装规格原文里的乘号：`X` / `x` / `*` / `×`，两侧空格随意。
_PACK_SEPARATOR: Final[re.Pattern[str]] = re.compile(r"\s*[x×*]\s*", re.IGNORECASE)

# 一个「数字 + 可选单位」的片段，例如 `1000g`、`44.10`、`10`、`355 ml`。
_PACK_FACTOR: Final[re.Pattern[str]] = re.compile(
    r"^(?P<number>\d+(?:\.\d+)?)\s*(?P<unit>[^\d\s]*)$", re.ASCII
)


@dataclass(frozen=True, slots=True)
class PackSpecReading:
    """一段包装规格原文读出来的东西。**是候选，不是结论。**

    - `factors`：原文里的各个数字，按出现顺序。`1000g x 10` → `(1000, 10)`。
    - `unit`：原文里出现的计量单位 token；裸数字写法为 `None`。
    - `pack_size` / `pack_unit`：**只有在能唯一确定时**才有值，含义是
      「1 个包装单位 = pack_size pack_unit」。
    - `ambiguous`：读不出唯一结论。`reason` 说明为什么。

    ⚠️ **为什么大多数情况是 `ambiguous`**：真实单据上同样的 `数字X数字` 写法有
    两种互不相容的读法，实测两种都存在（步骤 07 的 Ground Truth）：

    | 原文 | 供应商 | 单据上的数量/单位 | 实际含义 |
    | --- | --- | --- | --- |
    | `1000g x 10` | Kun Kee | `20` `箱` | 每箱 10 × 1000 g = 10 kg |
    | `6X30` | New Moy's | `180` `lbs.` | **6 箱 × 30 磅**，箱规是每箱 30 磅 |

    前者两个数字都属于箱内，后者第一个数字是箱数。**差 6 倍**，而且两种读法
    都算得通。所以裸数字写法一律 `ambiguous`，必须人确认；带单位的写法才给
    `pack_size`。这与步骤 06「逗号含义定不死就拒绝」、步骤 08「两模型分歧就置
    UNREADABLE」是同一条口径：**宁可留空让人填，也不猜一个会被当成事实的数。**
    """

    raw_text: str
    factors: tuple[Decimal, ...]
    unit: str | None
    pack_size: Decimal | None
    pack_unit: str | None
    ambiguous: bool
    reason: str

    @property
    def usable(self) -> bool:
        """能不能直接当候选预填给人确认。"""
        return self.pack_size is not None and self.pack_unit is not None


def parse_pack_spec_text(text: str | None) -> PackSpecReading | None:
    """读一段包装规格原文（`1000g x 10`、`6X30`、`24x355ml`、`1`）。

    返回 `None` 表示这段文本里**没有**包装规格的样子（例如纯中文品名）；返回
    `PackSpecReading` 表示读出了结构，但**是否可用看 `usable`**。

    能给出 `pack_size` 的唯一情况：原文里恰好出现**一个**计量单位，且其余都是
    纯数字。此时各数字相乘、单位取那一个，含义是「一个包装单位里有这么多」。
    `1000g x 10` → `10000 g`。这条规则对 `24 x 355ml` 同样成立（= 8520 ml）。

    ⚠️ 本函数**从不**用「乘出来刚好等于这一行的数量」当判据。步骤 07/08 已经两次
    记下这条：算术自洽的编造完全存在（`8 × 117 = 936`），拿算得平当放行条件等于
    专门给编造开绿灯。`6X30` 恰好等于 New Moy's 那一行的 180 lbs，而它的正确读法
    是「6 箱 × 每箱 30 磅」——用算得平去确认，确认的恰恰是错的那一种。
    """
    if text is None:
        return None
    candidate = normalize_name(text)
    if not candidate:
        return None

    parts = [part for part in _PACK_SEPARATOR.split(candidate) if part]
    if not parts:
        return None

    numbers: list[Decimal] = []
    units: list[str] = []
    for part in parts:
        matched = _PACK_FACTOR.match(part)
        if matched is None:
            return None
        numbers.append(Decimal(matched.group("number")))
        unit_text = matched.group("unit")
        if unit_text:
            token = canonical_unit(unit_text)
            if token is None:
                # 带着一个认不出的后缀（`6X30箱` / `2X4件`）：读出了数字，
                # 但单位不明，仍然算读不出结论。
                return PackSpecReading(
                    raw_text=text,
                    factors=tuple(numbers),
                    unit=None,
                    pack_size=None,
                    pack_unit=None,
                    ambiguous=True,
                    reason=f"包装规格里的 {unit_text!r} 不是支持的计量单位。",
                )
            units.append(token)

    if len(units) > 1 and len(set(units)) > 1:
        return PackSpecReading(
            raw_text=text,
            factors=tuple(numbers),
            unit=None,
            pack_size=None,
            pack_unit=None,
            ambiguous=True,
            reason="包装规格里出现了多个不同的计量单位，读不出唯一结论。",
        )

    if not units:
        return PackSpecReading(
            raw_text=text,
            factors=tuple(numbers),
            unit=None,
            pack_size=None,
            pack_unit=None,
            ambiguous=True,
            reason=(
                "包装规格只有数字、没有单位，无法确定是「每箱的规格」还是"
                "「箱数 × 每箱规格」——真实单据上两种写法都有，差好几倍。"
                "请直接填「一箱等于多少基础单位」。"
            ),
        )

    unit = units[0]
    total = numbers[0]
    for number in numbers[1:]:
        total = total * number
    return PackSpecReading(
        raw_text=text,
        factors=tuple(numbers),
        unit=unit,
        pack_size=total,
        pack_unit=unit,
        ambiguous=False,
        reason="",
    )


def find_pack_spec_in_description(description: str | None) -> PackSpecReading | None:
    """从商品描述里找包装规格（Kun Kee 把 `1000g x 10` 直接写在描述里）。

    实测依据：步骤 07 的 Ground Truth 里，Kun Kee 的包装规格没有独立列，就混在
    Description 中（`samples/real/ground_truth/03_Kunkee_Trading_1p__p01.json`
    与 `tools/gt_printed_invoices.py` 的标注说明）。采购记录里本来就存着
    `original_description`，所以这条候选**不需要任何新数据**。

    只返回 `usable` 的读数（带单位的那种）。裸数字（`6X30`）不返回：那种既读不出
    唯一结论，又会在描述里和品名中的数字（`80/20`、`牛肚6`）混起来，给出来只会
    让人以为系统知道答案。
    """
    if description is None:
        return None
    text = normalize_name(description)
    if not text:
        return None
    # 先整段试：`1000g x 10` 整段才读得出 10000 g，按空白切开只会得到两个片段。
    reading = parse_pack_spec_text(text)
    if reading is not None and reading.usable:
        return reading
    # 描述里嵌着 `1000g x 10` 这样的片段、前后还有品名时，把那一段抠出来再读。
    embedded = re.search(
        r"\d+(?:\.\d+)?\s*[a-z_]+\s*[x×*]\s*\d+(?:\.\d+)?"
        r"|\d+(?:\.\d+)?\s*[x×*]\s*\d+(?:\.\d+)?\s*[a-z_]+",
        text,
    )
    if embedded is not None:
        reading = parse_pack_spec_text(embedded.group(0))
        if reading is not None and reading.usable:
            return reading
    # A single printed contents value ("Rice 600g / bag") is also a candidate.
    # Keep it a suggestion: the invoice may describe a different selling unit.
    singles = []
    for match in re.finditer(r"\d+(?:\.\d+)?\s*[a-zA-Z_\u4e00-\u9fff]+", text):
        reading = parse_pack_spec_text(match.group(0))
        if reading is not None and reading.usable:
            singles.append(reading)
    if len(singles) == 1:
        return singles[0]
    return None


__all__ = [
    "CALCULATION_PRECISION",
    "DIMENSIONS",
    "MAX_PACK_CHAIN_LEVELS",
    "DIMENSION_LABELS",
    "DIMENSION_COUNT",
    "DIMENSION_MASS",
    "DIMENSION_REFERENCE_UNITS",
    "DIMENSION_VOLUME",
    "IncompatibleUnitError",
    "PACKAGE_DIMENSION_PREFIX",
    "PACKAGING_UNIT_TOKENS",
    "PackChain",
    "PackChainLevel",
    "PackSpecReading",
    "UNIT_FACTORS",
    "FOOD_ITEM_BASE_UNITS",
    "UNIT_LABELS",
    "UNIT_SYMBOLS",
    "UnitError",
    "UnknownUnitError",
    "VOLUME_SYSTEM",
    "canonical_base_unit",
    "canonical_packaging_unit",
    "canonical_unit",
    "collapse_pack_chain",
    "convert",
    "describe_pack_chain",
    "dimension_of",
    "find_pack_spec_in_description",
    "is_packaging_unit",
    "package_dimension",
    "parse_pack_spec_text",
    "require_base_unit",
    "trim_scale",
    "unit_display_label",
    "unit_label",
    "units_of_dimension",
]
