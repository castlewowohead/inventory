"""食材与分类的业务服务（步骤 03）。

职责与边界：

- **事务边界在本层**：每个公开方法用 `Database.unit_of_work()` 包住整次操作
  （见 src/db.py 与 README 第 10 节）。Repository 只拿 Session 做读写。
- **名称规范化只有这一处实现**：写入时落到 `*_normalized` 与 `search_text` 列，
  查询时对关键字用同一个函数，于是「大小写不同、全角半角不同、空格多少不同」
  不会变成两条食材，也不会搜不到。
- **ORM 对象不流出本层**：方法返回下面的只读视图（`CategoryView` / `FoodItemView`），
  在事务内构造完成。API 层因此拿不到游离的 ORM 对象，也不会触发延迟加载。

本模块**不做**单位换算，只校验「基础单位是不是白名单里的那几个」。换算与包装规格属于
步骤 09 的 `services/catalog/units.py`（金额与数量的 Decimal 精度属于步骤 04 的采购记录）。

⚠️ **模糊匹配不在这里，而且不能在这里**（步骤 10）。本模块是单位与名称**词表的
owner**，`services/catalog/units.py` 与 `services/catalog/matching.py` 都 import 它；反向再 import
回来就成了循环。所以步骤 10 的模糊匹配、最近/常用与候选排序落在
`services/catalog/suggestions.py`，它依赖本模块，本模块对它一无所知——与 `units.py` /
`prices.py` 的依赖方向一致。本模块在步骤 10 只多了一个 `never_purchased` 筛选
（10.15，用来回收孤立食材）。
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from src.db import Database
from src.errors import ConflictError, NotFoundError, ValidationError
from src.models import (
    BASE_UNIT_MAX_LENGTH,
    CATEGORY_KIND_FOOD,
    CATEGORY_KINDS,
    CATEGORY_NAME_MAX_LENGTH,
    NAME_MAX_LENGTH,
    SPECIFICATION_MAX_LENGTH,
    Category,
    FoodItem,
)
from src.repositories.catalog.ingredients import CategoryRepository, FoodItemRepository
from src.services.shared.validation import (
    collapse_whitespace,
    optional_text,
    require_limit,
    require_offset,
    require_text,
)

# --- 基础单位 ---------------------------------------------------------------
#
# 步骤 03 只需要「这条食材按什么单位计量」这一个标识，因此用固定白名单校验：
# 写错的单位在录入时就被拒绝，数据库里不会留下 lb / lbs / LB / 磅 四种写法。
#
# 步骤 09 的 `services/catalog/units.py` 会接管单位体系（换算系数、包装规格、制式），
# 届时以它为准；食材的 `base_unit` 取值必须始终是那套规范单位的子集。
#
# ⚠️ **白名单分两段**：下面这段是**计量单位**（有换算系数、同量纲之间能互转）；
# 另一段是**计件单位**（瓶 / 罐 / 箱……，只能和自己换），从 `PACKAGING_UNIT_SYNONYMS`
# 的值域推出来，所以 `BASE_UNITS` 定义在那张表之后。
#
# 两段的区别有两条，别混：**能不能和别的单位互转**（计件单位不能），以及
# **能不能当食材的基础单位**（计件单位不能，U24，2026-12-17 推翻 U21）。
# 食材那一格的白名单是 `FOOD_ITEM_BASE_UNITS`，不是 `BASE_UNITS`——后者还要管
# 采购单位和包装规格的内部单位，那两处计件单位照常合法。

MEASUREMENT_BASE_UNITS: Final[tuple[str, ...]] = (
    "lb",
    "oz",
    "g",
    "kg",
    "gallon",
    "qt",
    "pt",
    "fl_oz",
    "l",
    "ml",
    "each",
    "dozen",
)

# 常见同义写法 → 规范 token。刻意保持短小：它只负责消除同一单位的拼写分叉，
# 不负责解析发票上的任意单位文本（那是步骤 09 的事）。
BASE_UNIT_SYNONYMS: Final[dict[str, str]] = {
    "lbs": "lb",
    "pound": "lb",
    "pounds": "lb",
    "磅": "lb",
    "ounce": "oz",
    "ounces": "oz",
    "gram": "g",
    "grams": "g",
    "gm": "g",
    "克": "g",
    "kgs": "kg",
    "kilogram": "kg",
    "kilograms": "kg",
    "公斤": "kg",
    "千克": "kg",
    "gal": "gallon",
    "gallons": "gallon",
    "quart": "qt",
    "quarts": "qt",
    "pint": "pt",
    "pints": "pt",
    "fl oz": "fl_oz",
    "floz": "fl_oz",
    "fluid ounce": "fl_oz",
    "fluid ounces": "fl_oz",
    "liter": "l",
    "liters": "l",
    "litre": "l",
    "litres": "l",
    "升": "l",
    "milliliter": "ml",
    "milliliters": "ml",
    "millilitre": "ml",
    "毫升": "ml",
    "ea": "each",
    "pc": "each",
    "pcs": "each",
    "piece": "each",
    "pieces": "each",
    "个": "each",
    # ⚠️ 这四个是步骤 09 按真实单据补的：`samples/real/sample_grocery_supplier_invoices.pdf`
    # 上写着 `72 heads`（球生菜）与 `24 bunches`（香菜）。一颗生菜、一把香菜就是
    # 一件，按「个」计价是有意义的；不补的话这些行的单位永远认不出来，老板得逐行
    # 改单位。⚠️ 容器名词（can / cup / jar / bottle）**不在这里**——那些是包装单位，
    # 一罐里有多少必须先有箱规，见下面 PACKAGING_UNITS 的说明。
    "head": "each",
    "heads": "each",
    "bunch": "each",
    "bunches": "each",
    "颗": "each",
    "把": "each",
    "doz": "dozen",
    "dozens": "dozen",
    "打": "dozen",
}

# 包装单位：**不是计量单位**。必须先知道「1 case = 多少 lb」才能和 lb / g / ml
# 这些单位互转，包装规格与换算由步骤 09 的 `services/catalog/units.py` + `pack_specs`
# 表承担。单独识别它们是为了给出能看懂的错误，而不是笼统地说「单位无效」
# （docs/imp_notes.md Feature 2：没有包装规格不能换算）。
#
# ⚠️ **「不是计量单位」≠「不能当基础单位」**（U21，2026-12-07 改口径）。这一整段
# 原先既拦换算也拦基础单位，于是可乐这类商品**建不出来**：纸面上写 `20 箱`，
# 而基础单位只能填 ml，得老板自己算出 `24 × 355 = 8520`，再补一条箱规才看得到
# 第一个价格，而那个价格是 `$/ml`。现在计件单位可以当基础单位
# （见上面的 `COUNTABLE_PACKAGE_UNITS`），**换算仍然只能走箱规**。
#
# ⚠️ **容器名词（can / cup / jar / bottle）是步骤 09 按真实单据补到这里的**，
# 依据与理由（这部分没变，它说的是「不能当体积单位」）：
#
# - `samples/real/sample_grocery_supplier_invoices.pdf` 上写着 `48 cups`（原味酸奶）
#   与 `48 cans`（甜玉米罐头）。
# - `cup` 在美制里**也是一个体积单位**（1 US cup = 236.588 mL）。把它当体积单位
#   加进 `MEASUREMENT_BASE_UNITS` 会出大错：单据上的「48 cups 酸奶」指的是
#   **48 个杯装**，不是 48 杯容积。两种读法差的正好是一杯装里有多少——而那恰恰是
#   箱规要回答的问题。所以 `cup` 作为**计件**单位存在：`48 cup` 就是 48 个杯装，
#   要换成 g 得有一条「1 cup = 170 g」，由人说一次。
# - 同理 `can`：一罐玉米是 15 oz 还是一件，取决于老板怎么盘货，系统不猜。
PACKAGING_UNITS: Final[frozenset[str]] = frozenset(
    {
        "case",
        "cases",
        "cs",
        "pack",
        "packs",
        "pk",
        "package",
        "box",
        "boxes",
        "carton",
        "cartons",
        "ctn",
        "ctns",
        "bag",
        "bags",
        "can",
        "cans",
        "cup",
        "cups",
        "jar",
        "jars",
        "bottle",
        "bottles",
        "箱",
        "包",
        "袋",
        "件",
        "罐",
        "杯",
        "瓶",
    }
)

# 包装单位的规范写法 → token。上面的 `PACKAGING_UNITS` 只是一个「这些是包装单位」
# 的集合（它在那里用于**拒绝**把 case 当基础单位）；采购单位本来就可以是 case，
# 所以这里需要的是归一映射而不是拒绝。两者的取值由
# `tests/test_purchases_service.py::test_packaging_synonyms_cover_step_03_set` 断言一致。
#
# ⚠️ 本表原先住在 `services/purchasing/purchases.py`，于是 `units.py` 想用它就得写一行
# 「局部导入避免环」——底层换算模块反过来 import 服务层。它是**词表**，词表的
# owner 是本模块，搬回来之后那个环自然就没有了。
PACKAGING_UNIT_SYNONYMS: Final[dict[str, str]] = {
    "case": "case",
    "cases": "case",
    "cs": "case",
    "箱": "case",
    "件": "case",
    "pack": "pack",
    "packs": "pack",
    "pk": "pack",
    "package": "pack",
    "包": "pack",
    "box": "box",
    "boxes": "box",
    "carton": "carton",
    "cartons": "carton",
    # `Ctn` / `Ctns`（2026-12-17 用户拍板）。实测依据：用户测试库里 `Ctn` 出现
    # **11 次**，归一不出来，于是那 11 行入库前都要人手挑一次单位。
    #
    # ⚠️ 同一轮里 `pacs` / `pac`（各 2 次）**刻意没加**。差别不是出现次数，是
    # **有没有唯一读法**：`Ctn` 在食品批发里就是 carton 的标准缩写，没有第二种解释；
    # 而 `pacs` 是手写走形，可能是 pack、packs，也可能是别的什么——猜错了不会报错，
    # 只会把一个编出来的单位喂进换算，和 `6X30` 那种裸数字写法不给候选是同一条理由。
    "ctn": "carton",
    "ctns": "carton",
    "bag": "bag",
    "bags": "bag",
    "袋": "bag",
    # 容器名词（步骤 09 按真实单据补）。理由见 `services/catalog/ingredients.py` 的
    # `PACKAGING_UNITS`：`48 cups 酸奶` 是 48 个杯装而不是 48 杯容积，
    # 一杯装里有多少必须由箱规说一次。
    "can": "can",
    "cans": "can",
    "罐": "can",
    "cup": "cup",
    "cups": "cup",
    "杯": "cup",
    "jar": "jar",
    "jars": "jar",
    "bottle": "bottle",
    "bottles": "bottle",
    "瓶": "bottle",
}

# 计件单位：单据上随便写，但**不能**当食材的基础单位（U24，2026-12-17）。
#
# 口径是从 `PACKAGING_UNIT_SYNONYMS` 的值域推出来的，不另列一份：同一个词既是
# 「单据上的采购单位」又是「包装规格的内部单位」，两张表各自演化的后果是某种写法
# 在录入时归成 `bottle`、比价时却不认识它——那些记录从两边同时消失。
#
# ⚠️ **U21（2026-12-07）曾经放开过这一段，U24 把它收了回去。** 两次的理由都要留着，
# 因为这是同一个矛盾的两面：
#
# - U21 放开它，是因为 `$0.0021/ml` 没人看得懂，而老板心里算的是「一箱多少钱」。
# - U24 收回它，是因为**按箱存根本算不出涨价**：供应商把一箱从 24 瓶改成 12 瓶，
#   `$/箱` 一动不动，而这正是这个应用唯一要抓的东西。U21 当初只在价格响应里加了
#   一句 `notes` 提示这件事，等于把系统唯一的产出交给人去留神。
#
# 收回去不等于回到 U21 之前：让 U21 成立的那三条代价是真的，所以 U24 同时配了
# **多级包装链**（`services/catalog/units.py::collapse_pack_chain`）和**展示口径**
# （`services/purchasing/prices.py::display_unit_for`）两件东西：
#
# 1. 老板不用自己乘 24 × 355 了——他一级一级填「1 箱 = 24 罐」「1 罐 = 355 毫升」，
#    乘法在后端做（U21 代价 2）。
# 2. 填完这条链，价格立刻算得出来，不再 `pending_pack_spec`（U21 代价 3）。
# 3. `$0.0021/ml` 不再是产出的主角——界面主显「$0.58/罐」，毫升降成副显的小字
#    （U21 代价 1）。「罐」是从这条链里**派生**出来的，不是另存的一列。
#
# 换算照旧挡着：`convert()` 不认「1 箱 = 1 瓶」，跨计件单位只能靠 `pack_specs`。
COUNTABLE_PACKAGE_UNITS: Final[frozenset[str]] = frozenset(
    PACKAGING_UNIT_SYNONYMS.values()
)

# 系统认识的全部单位 token：计量单位 + 计件单位。
#
# ⚠️ **这不是食材 `base_unit` 的白名单**（那是下面的 `FOOD_ITEM_BASE_UNITS`）。
# 这一张管的是「这个词系统认不认识」：采购单位、包装规格的内部单位、名称归一化时
# 要剥掉的尾缀词，三处都用它，计件单位在那三处都合法。
#
# ⚠️ 顺序有意义：计量单位在前，于是 `/api/prices/units` 与错误提示里先出现
# lb / g / ml 这些**能互相比较**的单位，计件单位排在后面。
BASE_UNITS: Final[tuple[str, ...]] = MEASUREMENT_BASE_UNITS + tuple(
    sorted(COUNTABLE_PACKAGE_UNITS)
)

# 食材 `base_unit` 那一格的白名单（U24，2026-12-17）：**只有计量单位**。
#
# 写成一个单独的名字而不是直接用 `MEASUREMENT_BASE_UNITS`，是为了让「食材按什么
# 计价」这条业务规则有一个能被 grep 到的名字：这两个元组今天相等，但它们相等是
# 巧合不是定义——以后真要放某个计件单位进来（或者把 `dozen` 踢出去），改的是这里，
# 而不是那张带换算系数的表。`tests/test_units.py` 守着两者的关系。
FOOD_ITEM_BASE_UNITS: Final[tuple[str, ...]] = MEASUREMENT_BASE_UNITS


# --- 单位的显示名 -----------------------------------------------------------
#
# ⚠️ 这张表原先在 `units.py`，2026-12-17 搬到这里：`normalize_base_unit()` 的报错
# 要说「价格不能按「袋」算」而不是「不能按 bag 算」，而 `units.py` import 本模块，
# 反过来取就是循环 import。词表的 owner 本来就是本模块（见包 docstring），
# `units.py` 仍以 `UNIT_LABELS` 这个名字 re-export，调用方一个字都不用改。

# 单位目录的显示名；token 仍用于存储和换算。case 与 box 必须区分，中文「箱」归 case。
UNIT_LABELS: Final[dict[str, str]] = {
    "lb": "磅", "oz": "盎司", "g": "克", "kg": "千克",
    "gallon": "加仑", "qt": "夸脱", "pt": "品脱", "fl_oz": "液量盎司",
    "l": "升", "ml": "毫升", "each": "个", "dozen": "打",
    "bag": "袋", "bottle": "瓶", "box": "盒", "can": "罐",
    "carton": "纸盒", "case": "箱", "cup": "杯", "jar": "罐子", "pack": "包",
}

# 国际符号，挂在中文名后面显示成「千克 (kg)」（2026-12-17 用户反馈第 1 条）。
#
# ⚠️ **只有重量和体积这两个量纲有**，`each` / `dozen` 和九个计件单位一律没有：
# 「个 (ea)」「箱 (CS)」这种缩写是行业黑话，写出来只会让人以为那是另一个单位，
# 而「千克 (kg)」里的 kg 是单据上真的会印的那个符号——加符号的理由是帮人把界面上
# 的中文和原件上的英文对上，对不上的就别加。
#
# 写法按 SI / 美国 NIST SP 811：符号不带句点、不随复数变化。`l` 的符号取大写 `L`
# （NIST 允许 l 与 L，但小写 l 和数字 1 在界面字体里几乎分不出来），`fl_oz`
# 取 `fl oz`（两段之间是空格，不是下划线——下划线只是我们的 token 写法）。
UNIT_SYMBOLS: Final[dict[str, str]] = {
    "g": "g",
    "kg": "kg",
    "lb": "lb",
    "oz": "oz",
    "ml": "ml",
    "l": "L",
    "fl_oz": "fl oz",
    "pt": "pt",
    "qt": "qt",
    "gallon": "gal",
}


def unit_label(token: str | None) -> str:
    """单位 token 的中文显示名；不认识就原样返回。"""
    if not token:
        return ""
    return UNIT_LABELS.get(token, token)


def unit_display_label(token: str | None) -> str:
    """给人看的完整单位名：有国际符号的写成「千克 (kg)」，没有的只有中文。

    ⚠️ **不要拿它去拼包装链那句话**（`describe_pack_chain`）：
    「1 箱 = 24 罐 × 355 毫升 (ml)/罐」里那个 `(ml)` 是纯噪音，那句话里单位已经
    有上下文了。符号是给**选单位**那一刻用的——人正拿着单据在界面上找对应项。
    """
    if not token:
        return ""
    label = unit_label(token)
    symbol = UNIT_SYMBOLS.get(token)
    return f"{label} ({symbol})" if symbol else label

# --- 搜索与分页 -------------------------------------------------------------

DEFAULT_LIMIT: Final[int] = 20
MAX_LIMIT: Final[int] = 100
MAX_QUERY_LENGTH: Final[int] = 100

# 「未分类」那条分类的锚点（步骤 10.8）。⚠️ 判定用它，**不拿显示名做判据**——
# `imp_notes.md` 允许老板改分类名，按显示名找这条分类的话他改个名全系统就乱了。
#
# ⚠️ 这个字面值在三处各写了一次：这里、`services/catalog/matching.py` 的
# `UNCATEGORIZED_NAME_NORMALIZED`、以及 seed 它的那条迁移。不互相 import 是有
# 原因的——`matching.py` import 本模块（词表在这里），迁移是历史快照不 import
# 应用代码。一致性由 `tests/` 断言，不靠人记得（同 `normalization.py` 的
# `_TRAILING_UNIT_WORDS`）。
UNCATEGORIZED_NAME_NORMALIZED: Final[str] = "uncategorized"


class _Unset:
    """「这个字段没有出现在请求里」的标记。

    局部更新必须区分「没传这个字段」（保持原值）与「显式传了 null」（清空），
    用 None 无法表达这个差别。
    """

    def __repr__(self) -> str:  # pragma: no cover - 仅用于调试输出
        return "UNSET"


UNSET: Final[Any] = _Unset()


def normalize_name(value: str) -> str:
    """名称的规范化形式：用于唯一判定与搜索匹配。

    三步，顺序有意义：

    1. NFKC —— 把全角字母数字、全角空格、兼容字符折叠成标准形式，于是
       `Ｇｒｏｕｎｄ　Ｂｅｅｆ`（中文输入法下很常见）与 `Ground Beef` 相同；
    2. 按空白切分再用单个空格拼接 —— 吸收首尾空格、重复空格、制表符与换行；
    3. casefold —— 比 `lower()` 更彻底的大小写折叠，对非英文字母同样有效。

    返回值只用于比较与检索，**不用于展示**：展示一律用用户输入的原值。
    """
    return " ".join(unicodedata.normalize("NFKC", value).split()).casefold()


def build_search_text(name: str, name_zh: str | None, specification: str | None) -> str:
    """基础搜索的检索目标：英文名 + 中文名 + 规格的规范化拼接。

    拼成一列，搜索就只需要一个 LIKE 条件，一条食材也只会出现一次。代价是跨字段的
    连续匹配有限（例如同时跨「中文名尾部 + 规格开头」的关键字匹配不到），
    跨字段的连续匹配因此有限（例如同时跨「中文名尾部 + 规格开头」的关键字），
    步骤 10 的模糊层改成把这一列取回内存按相似度打分，绕开了这个限制
    （`services/catalog/suggestions.py`）；本列的生成规则没变。
    """
    parts = [normalize_name(part) for part in (name, name_zh, specification) if part]
    return " ".join(part for part in parts if part)


def normalize_unit_token(value: str | None) -> str:
    """单位原文 → 候选 token。**只做归一，不判断合法性**，空输入返回空串。

    四步：`normalize_name` → 去掉尾部句点 → 同义词映射 → 空格换下划线
    （让 `fl oz` 与 `fl_oz` 落到同一个 token）。

    ⚠️ **同义词映射查两张表**：先计量单位（`lbs.` → `lb`），不中再查包装单位
    （`箱` → `case`、`瓶` → `bottle`）。U21 之后计件单位也能当基础单位，而
    「什么写法算同一个单位」必须只有一处定义——否则 `瓶` 在这里归不出 `bottle`，
    基础单位那一格就还是认不出原件上的写法，U19 那个点不动的按钮会换个地方再长出来。
    ⚠️ 这**不会**让 `canonical_unit()` 认下包装单位：它判的是
    `in UNIT_FACTORS`，而计件单位刻意不在那张系数表里。

    ⚠️ **为什么要去尾部句点**：真实供应商发票上印的是 `lbs.`——步骤 07 的 6 张
    印刷件 Ground Truth 里**每一行**的单位列都带这个句点。不去掉的话 `lbs.` 既
    不在同义词表里也不在白名单里，这些行的单位全部"认不出"，于是步骤 09 一条
    价格也算不出来，老板得为每一行重新敲一次单位。句点是排版习惯，不是单位的
    一部分。

    三个调用方共用本函数（基础单位校验、采购单位归一、步骤 09 的换算层），
    于是「什么写法算同一个单位」只有一处定义。分成三份的后果是同一个单位在录入时
    和统计时归到不同 token——这种错不报错，只会让一部分采购记录静默算不进均价。
    """
    candidate = normalize_name(value or "")
    if not candidate:
        return ""
    candidate = candidate.rstrip(".。").strip()
    mapped = BASE_UNIT_SYNONYMS.get(candidate)
    if mapped is None:
        mapped = PACKAGING_UNIT_SYNONYMS.get(candidate, candidate)
    return mapped.replace(" ", "_")


def normalize_base_unit(value: str) -> str:
    """把用户输入的单位归一到 `FOOD_ITEM_BASE_UNITS`；不认识就抛 ValidationError。

    ⚠️ **计件单位（瓶 / 罐 / 箱……）不是合法的基础单位**（U24，2026-12-17 推翻了
    U21）。理由一句话：按箱存就算不出涨价——供应商把一箱从 24 瓶改成 12 瓶，
    `$/箱` 一动不动。完整的来龙去脉与补偿措施见 `COUNTABLE_PACKAGE_UNITS` 那段。

    报错要说清**下一步做什么**，不是只说「不行」：填表时写「袋」照样合法，缺的是
    「一袋 = 多少克」这条换算，而那条换算有地方填（包装规格那一块）。
    """
    candidate = normalize_unit_token(value)
    if not candidate:
        raise ValidationError("基础单位不能为空。", details={"field": "base_unit"})
    if candidate in FOOD_ITEM_BASE_UNITS:
        return candidate
    if candidate in COUNTABLE_PACKAGE_UNITS:
        label = unit_label(candidate)
        raise ValidationError(
            f"价格不能按「{label}」算：{label}有大有小，"
            f"供应商把一{label}装少一点，单价看起来一分都没涨。"
            f"请选一个能比较的单位（克 / 千克 / 毫升 / 升 / 个 ……），"
            f"再填一条「1 {label} = 多少」的换算。",
            details={
                "field": "base_unit",
                "unit": candidate,
                "reason": "countable_package_unit",
                "allowed": list(FOOD_ITEM_BASE_UNITS),
                "package_units": sorted(COUNTABLE_PACKAGE_UNITS),
            },
        )
    raise ValidationError(
        f"基础单位 {value!r} 不在支持范围内。"
        f"只能按能比较的计量单位算（{', '.join(FOOD_ITEM_BASE_UNITS)}）。",
        details={
            "field": "base_unit",
            "allowed": list(FOOD_ITEM_BASE_UNITS),
            "measurement_units": list(MEASUREMENT_BASE_UNITS),
            "package_units": sorted(COUNTABLE_PACKAGE_UNITS),
        },
    )


# --- 只读视图 ---------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class CategoryView:
    """分类的只读快照。在事务内构造，可以安全地交给 API 层序列化。"""

    id: int
    name: str
    name_zh: str | None
    kind: str
    created_at: datetime
    updated_at: datetime

    @classmethod
    def of(cls, category: Category) -> "CategoryView":
        return cls(
            id=category.id,
            name=category.name,
            name_zh=category.name_zh,
            kind=category.kind,
            created_at=category.created_at,
            updated_at=category.updated_at,
        )


@dataclass(frozen=True, slots=True)
class FoodItemView:
    """标准食材的只读快照，含所属分类（搜索结果要直接显示分类与基础单位）。

    `needs_review` 为真表示**这条是系统按关键词自动建出来的，还没人确认过**
    （步骤 10.13）：名字是从供应商描述里剥的、分类是本地词表猜的。界面要把它和
    老板自己建的食材区分开——不标出来的话，一个猜错的分类会一直装成"他自己选的"。
    """

    id: int
    name: str
    name_zh: str | None
    specification: str | None
    base_unit: str
    category: CategoryView
    needs_review: bool
    created_at: datetime
    updated_at: datetime

    @classmethod
    def of(cls, food_item: FoodItem) -> "FoodItemView":
        return cls(
            id=food_item.id,
            name=food_item.name,
            name_zh=food_item.name_zh,
            specification=food_item.specification,
            base_unit=food_item.base_unit,
            category=CategoryView.of(food_item.category),
            needs_review=food_item.needs_review,
            created_at=food_item.created_at,
            updated_at=food_item.updated_at,
        )


@dataclass(frozen=True, slots=True)
class FoodItemPage:
    """一页搜索结果。`total` 是符合条件的总条数，不是本页条数。"""

    items: tuple[FoodItemView, ...]
    total: int
    limit: int
    offset: int


# --- 服务 -------------------------------------------------------------------


class IngredientService:
    """食材与分类的维护与查询。

    无状态：只持有 `Database`，可以按请求创建。
    """

    def __init__(self, database: Database) -> None:
        self._database = database

    # --- 分类 ---

    def list_categories(self) -> list[CategoryView]:
        with self._database.unit_of_work() as session:
            repository = CategoryRepository(session)
            return [CategoryView.of(row) for row in repository.list_all()]

    @staticmethod
    def _require_kind(kind: Any) -> str:
        """分类的顶层类型。不填按食材算——本轮之前的分类全是食材。

        ⚠️ 认不出来的值**报错而不是落默认值**：把一条清洁用品悄悄算成食材，
        导出的「食材占比」就会偏高，而那个数字看起来完全正常。
        """
        if kind is None:
            return CATEGORY_KIND_FOOD
        if not isinstance(kind, str) or kind not in CATEGORY_KINDS:
            raise ValidationError(
                "分类类型只能是 food（食材）或 supplies（杂货）。",
                details={"field": "kind", "allowed": list(CATEGORY_KINDS)},
            )
        return kind

    def create_category(
        self, *, name: str, name_zh: str | None = None, kind: Any = None
    ) -> CategoryView:
        clean_name = self._require_text(
            name, field="name", max_length=CATEGORY_NAME_MAX_LENGTH
        )
        clean_name_zh = self._optional_text(
            name_zh, field="name_zh", max_length=CATEGORY_NAME_MAX_LENGTH
        )
        clean_kind = self._require_kind(kind)
        normalized = normalize_name(clean_name)

        with self._database.unit_of_work() as session:
            repository = CategoryRepository(session)
            existing = repository.find_by_normalized_name(normalized)
            if existing is not None:
                raise self._category_conflict(existing)
            category = Category(
                name=clean_name,
                name_normalized=normalized,
                name_zh=clean_name_zh,
                kind=clean_kind,
            )
            try:
                repository.add(category)
            except IntegrityError as exc:
                raise self._integrity_conflict("分类名称已存在。", "name") from exc
            return CategoryView.of(category)

    def update_category(
        self,
        category_id: int,
        *,
        name: Any = UNSET,
        name_zh: Any = UNSET,
        kind: Any = UNSET,
    ) -> CategoryView:
        """改分类名称 / 中文名 / 顶层类型。

        ⚠️ **改 `kind` 会让这个类下全部历史采购的归类跟着变**（与步骤 04「统计按
        当前值算」同一口径）：建错了直接改，上个月的「食材 / 杂货」小计会跟着对，
        而那才是事实。
        """
        with self._database.unit_of_work() as session:
            repository = CategoryRepository(session)
            category = repository.get(category_id)
            if category is None:
                raise NotFoundError(f"分类 {category_id} 不存在。")

            if not isinstance(name, _Unset):
                clean_name = self._require_text(
                    name, field="name", max_length=CATEGORY_NAME_MAX_LENGTH
                )
                normalized = normalize_name(clean_name)
                conflict = repository.find_by_normalized_name(normalized)
                if conflict is not None and conflict.id != category.id:
                    raise self._category_conflict(conflict)
                category.name = clean_name
                category.name_normalized = normalized
            if not isinstance(name_zh, _Unset):
                category.name_zh = self._optional_text(
                    name_zh, field="name_zh", max_length=CATEGORY_NAME_MAX_LENGTH
                )
            if not isinstance(kind, _Unset):
                category.kind = self._require_kind(kind)

            try:
                session.flush()
            except IntegrityError as exc:
                raise self._integrity_conflict("分类名称已存在。", "name") from exc
            return CategoryView.of(category)

    def delete_category(self, category_id: int) -> None:
        """删除分类。仍被食材引用时拒绝，不做级联删除。"""
        with self._database.unit_of_work() as session:
            repository = CategoryRepository(session)
            category = repository.get(category_id)
            if category is None:
                raise NotFoundError(f"分类 {category_id} 不存在。")
            if category.name_normalized == UNCATEGORIZED_NAME_NORMALIZED:
                # ⚠️ 「未分类」是系统锚点，不是普通分类（步骤 10.8）。删掉它之后，
                # 10.C 的关键词猜不出分类时就无处可落，而 `category_id` 是 NOT NULL
                # 外键——表现是发票逐行确认那一屏突然不能自动建食材了，而且不报
                # 「分类没了」，只报「建不出来」。**改名随便改**，判定走的是
                # `name_normalized`，不是显示名。
                raise ConflictError(
                    f"{category.name!r} 是系统保留的「未分类」，不能删除："
                    "发票里认不出分类的食材要落在它上面。想换个说法的话改名即可，"
                    "系统不按显示名识别它。",
                    details={"field": "id", "reserved": True},
                )
            in_use = repository.count_food_items(category_id)
            if in_use:
                raise ConflictError(
                    f"分类 {category.name!r} 下还有 {in_use} 种食材，不能删除；"
                    "请先把这些食材改到其它分类。",
                    details={"food_item_count": in_use},
                )
            try:
                repository.delete(category)
            except IntegrityError as exc:
                # 外键兜底：计数与删除之间若有并发写入，由数据库拦住。
                raise ConflictError(f"分类 {category.name!r} 仍被引用，不能删除。") from exc

    # --- 食材 ---

    def search_food_items(
        self,
        *,
        query: str | None = None,
        category_id: int | None = None,
        never_purchased: bool | None = None,
        limit: int = DEFAULT_LIMIT,
        offset: int = 0,
    ) -> FoodItemPage:
        """按名称（中/英/规格）搜索并可按分类筛选。关键字为空时就是分页列表。

        `never_purchased=True` 只留下**一条采购记录都没有引用过**的食材（步骤 10.15）。
        它的用处是回收孤立食材：10.D 把「新建食材」从"确认那一刻才落库"改成"填完即
        落库"之后，中途放弃的新建会在库里留下没人买过的主数据。它们**不进价格历史**
        （统计只读 `purchases`），所以留着不污染任何数字，但该有个地方能把它们找出来。

        ⚠️ **「从没买过」不等于「一定删得掉」**：食材还可能被**发票草稿行**引用，
        那种情况下删除仍然会按步骤 03 的口径返回 409。这个筛选是清理用的入口，
        不是一张"可删清单"——把它说成后者，老板点下去会撞一串 409。
        """
        checked_limit = self._require_limit(limit)
        checked_offset = self._require_offset(offset)
        normalized_query = self._normalize_query(query)

        with self._database.unit_of_work() as session:
            if category_id is not None:
                self._require_category(session, category_id)
            repository = FoodItemRepository(session)
            rows, total = repository.search(
                query_normalized=normalized_query,
                category_id=category_id,
                never_purchased=never_purchased,
                limit=checked_limit,
                offset=checked_offset,
            )
            return FoodItemPage(
                items=tuple(FoodItemView.of(row) for row in rows),
                total=total,
                limit=checked_limit,
                offset=checked_offset,
            )

    def get_food_item(self, food_item_id: int) -> FoodItemView:
        with self._database.unit_of_work() as session:
            return FoodItemView.of(self._load_food_item(session, food_item_id))

    def create_food_item(
        self,
        *,
        name: str,
        category_id: int,
        base_unit: str,
        name_zh: str | None = None,
        specification: str | None = None,
        needs_review: bool = False,
        session: Session | None = None,
    ) -> FoodItemView:
        """快速新增：只要求名称、分类与基础单位，其余可选。

        `session` 供步骤 05 的「确认发票行时当场新建食材」传入外层事务：新建食材与
        确认那一行必须共同提交，否则确认失败会留下一条谁也没要的食材。

        `needs_review=True` **只给步骤 10.C 的自动建食材用**，不开放给接口：
        那条路径上名字是从供应商描述里剥的、分类是词表猜的，必须标出来等人确认。
        老板自己在界面上建的食材是他亲手填的，不需要再确认一次。
        """
        clean_name = self._require_text(name, field="name", max_length=NAME_MAX_LENGTH)
        clean_name_zh = self._optional_text(
            name_zh, field="name_zh", max_length=NAME_MAX_LENGTH
        )
        clean_specification = self._optional_text(
            specification, field="specification", max_length=SPECIFICATION_MAX_LENGTH
        )
        clean_base = self._require_text(
            base_unit, field="base_unit", max_length=BASE_UNIT_MAX_LENGTH
        )
        # ⚠️ 原先这里有一个 `allow_purchase_unit_base` 开关：发票确认那条路要让
        # 包装单位当「首次看到的单位」，而这张表单上同一个值必须被拒绝，于是同一个
        # 字段有两套校验。U21 把计件单位放进 `BASE_UNITS` 之后两套合成了一套，
        # 开关也就没有了——`normalize_base_unit()` 现在是唯一的那道闸门。
        unit = normalize_base_unit(clean_base)

        with self._database.unit_of_work(session) as session:
            self._require_category(session, category_id)
            repository = FoodItemRepository(session)
            self._ensure_names_available(repository, name=clean_name, name_zh=clean_name_zh)
            food_item = FoodItem(
                name=clean_name,
                name_normalized=normalize_name(clean_name),
                name_zh=clean_name_zh,
                name_zh_normalized=(
                    normalize_name(clean_name_zh) if clean_name_zh else None
                ),
                specification=clean_specification,
                base_unit=unit,
                category_id=category_id,
                needs_review=bool(needs_review),
                search_text=build_search_text(
                    clean_name, clean_name_zh, clean_specification
                ),
            )
            try:
                repository.add(food_item)
            except IntegrityError as exc:
                raise self._integrity_conflict(
                    "该名称已被另一条食材使用。", "name"
                ) from exc
            return FoodItemView.of(food_item)

    def update_food_item(
        self,
        food_item_id: int,
        *,
        name: Any = UNSET,
        name_zh: Any = UNSET,
        specification: Any = UNSET,
        base_unit: Any = UNSET,
        category_id: Any = UNSET,
    ) -> FoodItemView:
        """局部更新。未出现的字段保持原值，显式传 null 表示清空可选字段。"""
        with self._database.unit_of_work() as session:
            repository = FoodItemRepository(session)
            food_item = self._load_food_item(session, food_item_id)

            # 先算出目标值并查完重复，**之后**才改对象。顺序反了的话，改完对象再查重复
            # 会触发 SQLAlchemy 的 autoflush：唯一约束先以 IntegrityError 抛出来，
            # 调用方就拿不到「和哪一条冲突」这个信息了。
            new_name = (
                food_item.name
                if isinstance(name, _Unset)
                else self._require_text(name, field="name", max_length=NAME_MAX_LENGTH)
            )
            new_name_zh = (
                food_item.name_zh
                if isinstance(name_zh, _Unset)
                else self._optional_text(
                    name_zh, field="name_zh", max_length=NAME_MAX_LENGTH
                )
            )
            new_specification = (
                food_item.specification
                if isinstance(specification, _Unset)
                else self._optional_text(
                    specification,
                    field="specification",
                    max_length=SPECIFICATION_MAX_LENGTH,
                )
            )
            new_base_unit = (
                food_item.base_unit
                if isinstance(base_unit, _Unset)
                else normalize_base_unit(
                    self._require_text(
                        base_unit, field="base_unit", max_length=BASE_UNIT_MAX_LENGTH
                    )
                )
            )
            new_category_id = food_item.category_id
            if not isinstance(category_id, _Unset):
                self._require_category(session, category_id)
                new_category_id = category_id

            self._ensure_names_available(
                repository,
                name=new_name,
                name_zh=new_name_zh,
                exclude_id=food_item.id,
            )

            food_item.name = new_name
            food_item.name_zh = new_name_zh
            food_item.specification = new_specification
            food_item.base_unit = new_base_unit
            food_item.category_id = new_category_id
            # 老板动过它，「待确认」就结束了（步骤 10.13）。他改的可能只是名字，
            # 但那说明他看过这一条了——而这个标记问的正是"有没有人看过"。
            food_item.needs_review = False
            # 名称可能变了：唯一键与检索列一并重算。
            food_item.name_normalized = normalize_name(new_name)
            food_item.name_zh_normalized = (
                normalize_name(new_name_zh) if new_name_zh else None
            )
            food_item.search_text = build_search_text(
                new_name, new_name_zh, new_specification
            )

            try:
                session.flush()
            except IntegrityError as exc:
                raise self._integrity_conflict(
                    "该名称已被另一条食材使用。", "name"
                ) from exc
            # 换过分类时重新读一次，保证返回的视图里是新分类而不是缓存的旧对象。
            session.refresh(food_item)
            return FoodItemView.of(food_item)

    def delete_food_item(self, food_item_id: int) -> None:
        """没有单据入库关联时，连同独立采购历史一起删除食材。"""
        with self._database.unit_of_work() as session:
            repository = FoodItemRepository(session)
            food_item = self._load_food_item(session, food_item_id)
            references = repository.reference_counts(food_item_id)
            if (
                references["confirmed_invoice_lines"]
                or references["invoice_linked_purchases"]
            ):
                raise ConflictError(
                    "这项食材已有单据入库记录，不能删除。",
                    details=references,
                )
            try:
                repository.clear_unlinked_history(food_item_id)
                repository.delete(food_item)
            except IntegrityError as exc:
                raise ConflictError(
                    "这项食材仍有关联记录，不能直接删除。"
                ) from exc

    # --- 内部辅助 ---

    # 下面五个都是 services/shared/validation.py 的薄包装：步骤 05 的发票服务成了第三个
    # 调用方，按 rule of three 把实现抽到了那里（见那个模块的文档）。签名与错误
    # 文案没有变，所以调用点不动。

    @staticmethod
    def _collapse(value: str) -> str:
        return collapse_whitespace(value)

    @staticmethod
    def _require_text(value: Any, *, field: str, max_length: int) -> str:
        return require_text(value, field=field, max_length=max_length)

    @staticmethod
    def _optional_text(value: Any, *, field: str, max_length: int) -> str | None:
        return optional_text(value, field=field, max_length=max_length)

    @staticmethod
    def _require_limit(limit: Any) -> int:
        return require_limit(limit, max_limit=MAX_LIMIT)

    @staticmethod
    def _require_offset(offset: Any) -> int:
        return require_offset(offset)

    @staticmethod
    def _normalize_query(query: Any) -> str | None:
        """关键字规范化。去空白后为空等于「不筛选」。"""
        if query is None:
            return None
        if not isinstance(query, str):
            raise ValidationError("q 必须是字符串。", details={"field": "q"})
        if len(query) > MAX_QUERY_LENGTH:
            raise ValidationError(
                f"搜索关键字不能超过 {MAX_QUERY_LENGTH} 个字符。",
                details={"field": "q", "max_length": MAX_QUERY_LENGTH},
            )
        return normalize_name(query) or None

    @staticmethod
    def _require_category(session: Session, category_id: Any) -> Category:
        """校验 category_id 的类型与存在性。

        不存在时抛 400 而不是 404：被请求的资源是食材，分类只是请求数据里的一个
        引用，写错了属于请求不合法。
        """
        if not isinstance(category_id, int) or isinstance(category_id, bool):
            raise ValidationError(
                "category_id 必须是整数。", details={"field": "category_id"}
            )
        category = CategoryRepository(session).get(category_id)
        if category is None:
            raise ValidationError(
                f"分类 {category_id} 不存在。", details={"field": "category_id"}
            )
        return category

    @staticmethod
    def _load_food_item(session: Session, food_item_id: int) -> FoodItem:
        food_item = FoodItemRepository(session).get(food_item_id)
        if food_item is None:
            raise NotFoundError(f"食材 {food_item_id} 不存在。")
        return food_item

    def _ensure_names_available(
        self,
        repository: FoodItemRepository,
        *,
        name: str,
        name_zh: str | None,
        exclude_id: int | None = None,
    ) -> None:
        """同名（规范化后）食材已存在就抛 409，并指向已存在的那一条。

        前端据此可以直接改用已有食材，而不是再建一条重复记录
        （docs/imp_notes.md Feature 1：不要让同一种食材产生两条记录）。
        """
        existing = repository.find_by_normalized_name(normalize_name(name))
        if existing is not None and existing.id != exclude_id:
            raise self._food_item_conflict(existing, field="name")
        if name_zh:
            existing_zh = repository.find_by_normalized_name_zh(normalize_name(name_zh))
            if existing_zh is not None and existing_zh.id != exclude_id:
                raise self._food_item_conflict(existing_zh, field="name_zh")

    @staticmethod
    def _food_item_conflict(existing: FoodItem, *, field: str) -> ConflictError:
        zh_part = f"（{existing.name_zh}）" if existing.name_zh else ""
        return ConflictError(
            f"已存在同名食材：{existing.name}{zh_part}。可以直接使用它，或改用其它名称。",
            details={
                "field": field,
                "existing": {
                    "id": existing.id,
                    "name": existing.name,
                    "name_zh": existing.name_zh,
                },
            },
        )

    @staticmethod
    def _category_conflict(existing: Category) -> ConflictError:
        return ConflictError(
            f"已存在同名分类：{existing.name}。",
            details={
                "field": "name",
                "existing": {
                    "id": existing.id,
                    "name": existing.name,
                    "name_zh": existing.name_zh,
                },
            },
        )

    @staticmethod
    def _integrity_conflict(message: str, field: str) -> ConflictError:
        """唯一约束兜底。

        前面已经查过重复，这里只处理「查询与写入之间又被别人插了一条」的情况：
        数据库约束是最终防线，不是注释。
        """
        return ConflictError(message, details={"field": field})
