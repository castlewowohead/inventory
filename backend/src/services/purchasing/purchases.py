"""采购记录的业务服务（步骤 04）。

职责与边界：

- **事务边界在本层**，与 `services/catalog/ingredients.py` 一致。`create_purchase()` 另外
  接受一个 `session` 参数：步骤 05 的逐行确认要把发票行与采购记录放在同一个事务里，
  传入外层 Session 即可加入（见 `src/db.py` 的嵌套说明），不会提前提交。
- **数值解析只有这一处实现**：`parse_decimal()` 把字符串/整数解析成 `Decimal`，
  并在这里拒绝 `float`、科学计数法、千分位、NaN、负数与超位数的输入。模型层的
  `DecimalAsInteger` 是最后一道防线，不负责给出可读的错误。
- **ORM 对象不流出本层**，返回下面的只读视图。

本模块**不做**单位换算，`purchase_unit` 按原文保留、另存一个可空的规范化 token；
换算、标准化价格与月度统计属于步骤 09 的 `services/catalog/units.py` 与 `services/purchasing/prices.py`。

三条关键口径（决定见 `docs/stru_dev.md` 步骤 04）：

1. **行金额是权威。** 不拿单价反算金额。`|数量 × 单价 − 行金额| > $0.05` 时抛
   `AmountMismatchError`，调用方带 `accept_amount_mismatch=True` 重试才能入账，
   存下来的行 `amount_mismatch=True`。容差只盖供应商按分舍入那个量级。
2. **采购日期可空。** 识别不出就允许留空，不编造。代价是这些记录进不了步骤 09 的
   月度均价，所以查询支持 `undated=True` 筛出「待补日期」清单。
3. **纠错是直接修改 + 修改日志。** `update_purchase()` 可以改数值，但每次都往
   `purchase_revisions` 追加一行改动前后的值。统计按当前值算，所以均价会随修正
   变化——能不能解释清楚全靠这份日志。
4. **调整行（退货 / 折让 / 其它调整）金额可以为负。** `line_kind="adjustment"` 的行
   放宽了符号限制，留在库里是为了对账；它们**默认不出现在查询结果里**，也不该参与
   步骤 09 的价格统计。默认排除而不是默认包含，是因为两种错法的代价不对称：对账时
   漏了调整行，发票各行相加对不上总额，一眼就看得出；而把一笔退货混进加权均价只会
   让价格悄悄偏低，没人会发现。要对账就显式传 `kind="all"`。

`_require_text` / `_optional_text` / `_require_choice` 现在只是
`services/shared/validation.py` 的薄包装：步骤 05 的发票服务成了第三个调用方，按 rule of
three 把实现抽了过去（原来刻意保留的那份重复到此结束）。调用点与错误文案没有变。
"""

from __future__ import annotations

import json
import re
from calendar import monthrange
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any, Callable, Final, Iterable

from sqlalchemy.orm import Session

from src.db import Database
from src.errors import AmountMismatchError, ConflictError, NotFoundError, ValidationError
from src.models import (
    AMOUNT_SCALE,
    CATEGORY_KIND_FOOD,
    CATEGORY_KIND_SUPPLIES,
    DESCRIPTION_MAX_LENGTH,
    LINE_KIND_ADJUSTMENT,
    LINE_KIND_PURCHASE,
    MAX_INTEGER_DIGITS,
    PURCHASE_UNIT_MAX_LENGTH,
    QUANTITY_SCALE,
    SOURCE_NAME_MAX_LENGTH,
    UNIT_PRICE_SCALE,
    Purchase,
    PurchaseRevision,
    utcnow,
)
from src.repositories.catalog.ingredients import FoodItemRepository
from src.repositories.invoicing.invoices import InvoiceRepository
from src.repositories.purchasing.purchases import PurchaseRepository, PurchaseRevisionRepository
from src.repositories.purchasing.prices import PackSpecRepository
from src.services.catalog.ingredients import (
    BASE_UNITS,
    DEFAULT_LIMIT,
    MAX_LIMIT,
    PACKAGING_UNIT_SYNONYMS,
    PACKAGING_UNITS,
    UNSET,
    FoodItemView,
    normalize_name,
    normalize_unit_token,
)
from src.services.shared.validation import (
    optional_text,
    require_choice,
    require_limit,
    require_offset,
    require_text,
)

# --- 口径常量 ---------------------------------------------------------------

# 数量 × 单价 与行金额的容差。供应商按分舍入最多就差几分（11.3 × $6.35 = $71.755，
# 单据上印 $71.76，差 $0.005）；真印错的那种（3 × $10 印成 $35）差得远不止这个量级。
AMOUNT_TOLERANCE: Final[Decimal] = Decimal("0.05")

# 币种白名单。只是标识，本轮不做汇率换算；不同币种不混算由步骤 09 负责。
DEFAULT_CURRENCY: Final[str] = "USD"
CURRENCIES: Final[tuple[str, ...]] = ("USD", "CNY")

# 明细页上的「类型」。⚠️ **推出来的，不是存着的字段**：系统里没有"单据类型"这个
# 概念，小计为负的那一组是退货 / 折让。编一个存起来会让它看着像经过确认的事实。
TRANSACTION_KIND_BILL: Final[str] = "Bill 进货"
TRANSACTION_KIND_CREDIT: Final[str] = "Vendor Credit 退货/折让"

# 按类别费用报表（E04 版式）的两个上限。
# 月份数与步骤 09 的 `MAX_MONTHS` 同一个量级：36 个月的列已经宽到要横着滚。
EXPENSE_REPORT_MAX_MONTHS: Final[int] = 36
# 一次报表最多取多少条采购记录。**触顶是报错，不是截断**——与步骤 09 的
# `STATISTICS_ROW_LIMIT` 同一条：少了尾巴的总额看起来完全像个正常数字。
EXPENSE_REPORT_ROW_LIMIT: Final[int] = 20_000

# 每周进货成本报表（E03 版式）一次最多几周。53 周 = 一年，再长的区间横着滚到看不见
# 列名——与 EXPENSE_REPORT_MAX_MONTHS 同一条理由。条数上限与费用报表共用
# EXPENSE_REPORT_ROW_LIMIT：取数的查询是同一个。
WEEKLY_REPORT_MAX_WEEKS: Final[int] = 53

# 行类别。`purchase` 正常采购行，`adjustment` 退货 / 折让 / 其它调整行。
# 取值常量定义在 `src/models.py`：迁移给既有行回填的也是这个字符串。
LINE_KINDS: Final[tuple[str, ...]] = (LINE_KIND_PURCHASE, LINE_KIND_ADJUSTMENT)

# 查询时的 `kind` 取值。`all` 不是一种行类别，只是「两种都要」的筛选选项。
KIND_ALL: Final[str] = "all"
SEARCH_KINDS: Final[tuple[str, ...]] = LINE_KINDS + (KIND_ALL,)

# 记录来源。手工（04）、发票确认（05）、表格导入（06）写同一张表，步骤 11 要按
# 三条入口分别核对，所以必须能分得出来。
ENTRY_SOURCE_MANUAL: Final[str] = "manual"
ENTRY_SOURCE_INVOICE: Final[str] = "invoice"
ENTRY_SOURCE_IMPORT: Final[str] = "import"
ENTRY_SOURCES: Final[tuple[str, ...]] = (
    ENTRY_SOURCE_MANUAL,
    ENTRY_SOURCE_INVOICE,
    ENTRY_SOURCE_IMPORT,
)

REVISION_ACTION_UPDATE: Final[str] = "update"
REVISION_ACTION_VOID: Final[str] = "void"
REVISION_REASON_MAX_LENGTH: Final[int] = 300

# 采购日期的合理范围。OCR 很容易把 2026 读成 2062，手输也会敲错年份；放过这种值
# 会让月度统计里凭空出现一个几十年后的月份。+1 天是给时区留的余量。
EARLIEST_PURCHASE_YEAR: Final[int] = 2000
FUTURE_DATE_SLACK: Final[timedelta] = timedelta(days=1)


# 规范十进制：可选符号 + 整数部分 + 可选小数部分。刻意不接受科学计数法（`1e5`）、
# 千分位（`1,234.56`）、货币符号（`$6.00`）与 `NaN` / `Infinity`：
# 带符号和分隔符的清洗属于步骤 06 的表格导入，本层只收规范写法。
#
# `re.ASCII` 不是摆设：`\d` 默认匹配所有 Unicode 十进制数字，中文输入法下很容易
# 打出全角的 `６.００`，而 `Decimal` 认得它——不限定成 ASCII 的话，同一个数字会有
# 半角和全角两种写法混进数据库。
DECIMAL_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"^[+-]?\d+(\.\d+)?$", re.ASCII
)


# --- 数值解析与格式化 -------------------------------------------------------


def parse_decimal(
    value: Any,
    *,
    field: str,
    scale: int,
    allow_zero: bool,
    allow_negative: bool = False,
) -> Decimal:
    """把请求里的数值解析成 `Decimal`。全程不经 `float`。

    接受字符串与整数；**拒绝 JSON 小数**——`12.345` 在 JSON 里是 double，Python 的
    解析器拿到的已经是浮点数，客户端的 JavaScript 在序列化之前也已经过了一遍 double。
    只有拒绝它才能真正做到步骤 04 要求的「不经 float / Number 中转」，所以这里给出
    明确的错误而不是悄悄接受。

    小数位数超过该列的 `scale` 时**拒绝而不是四舍五入**：舍入是无声地改数据，
    和「不要自动篡改原始识别结果」相抵（`docs/imp_notes.md` 4.5）。
    """
    # bool 是 int 的子类，不先挡住的话 `True` 会被当成 1。
    if isinstance(value, bool):
        raise ValidationError(
            f"字段 {field} 必须是数字（用字符串或整数表示），不能是布尔值。",
            details={"field": field},
        )
    if isinstance(value, float):
        raise ValidationError(
            f"字段 {field} 不能用 JSON 小数传递（收到 {value!r}）："
            "JSON 的小数是浮点数，会在传输途中丢精度。请用字符串，例如 \"12.345\"。",
            details={"field": field},
        )
    if isinstance(value, Decimal):
        # 已经是精确值：`update_purchase()` 把未修改的原值传回来时走这一支，
        # 不必绕一圈字符串。NaN / Infinity 仍然要挡住。
        if not value.is_finite():
            raise ValidationError(
                f"字段 {field} 不是有效数字（收到 {value!r}）。",
                details={"field": field},
            )
        number = value
    elif isinstance(value, int):
        number = Decimal(value)
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            raise ValidationError(f"字段 {field} 不能为空。", details={"field": field})
        if not DECIMAL_PATTERN.match(text):
            raise ValidationError(
                f"字段 {field} 不是规范的十进制数字（收到 {text!r}）。"
                "请用形如 \"12.345\" 的写法：不要带货币符号、千分位逗号或科学计数法。",
                details={"field": field},
            )
        number = Decimal(text)
    else:
        raise ValidationError(
            f"字段 {field} 必须是数字字符串或整数。", details={"field": field}
        )

    shown = format(number, "f")

    if number < 0 and not allow_negative:
        raise ValidationError(
            f"字段 {field} 不能为负数（收到 {shown!r}）。"
            "退货、折让与其它调整请用 line_kind=\"adjustment\" 录入，"
            "那种行的数量与金额可以为负。",
            details={"field": field, "hint_line_kind": LINE_KIND_ADJUSTMENT},
        )
    if number == 0 and not allow_zero:
        raise ValidationError(
            f"字段 {field} 必须大于 0（收到 {shown!r}）。", details={"field": field}
        )

    exponent = number.as_tuple().exponent
    assert isinstance(exponent, int)  # 前面已排除 NaN / Infinity
    if -exponent > scale:
        raise ValidationError(
            f"字段 {field} 的小数位数最多 {scale} 位（收到 {shown!r}）。"
            "超出的位数不会被四舍五入掉，请自己确认要存哪个值。",
            details={"field": field, "max_decimal_places": scale},
        )

    # 用 "f" 格式而不是 str()：`Decimal("1E+3")` 的 str() 是 "1E+3"，数不出位数。
    integer_digits = len(shown.lstrip("+-").split(".")[0])
    if integer_digits > MAX_INTEGER_DIGITS:
        raise ValidationError(
            f"字段 {field} 的整数部分最多 {MAX_INTEGER_DIGITS} 位（收到 {shown!r}）。",
            details={"field": field, "max_integer_digits": MAX_INTEGER_DIGITS},
        )
    return number


def format_decimal(value: Decimal, *, min_scale: int = 0) -> str:
    """把 `Decimal` 格式化成 API 要输出的字符串。

    数值列按固定 scale 存，所以 `12.345` 读回来是 `12.3450`。直接输出会让「原值进
    原值出」看起来不成立，因此这里去掉尾随零，再按列的性质补一个最小位数：
    数量输出 `12.345`、`10`，而金额与单价至少两位（`0.07`、`60.00`），不会出现
    `$5.8` 这种不像钱的写法。

    `normalize()` 会把 `100.00` 变成 `1E+2`，所以指数为正时要先拉回定点写法。
    """
    trimmed = value.normalize()
    if trimmed.as_tuple().exponent > 0:  # type: ignore[operator]
        trimmed = trimmed.quantize(Decimal(1))
    exponent = trimmed.as_tuple().exponent
    assert isinstance(exponent, int)
    if -exponent < min_scale:
        trimmed = trimmed.quantize(Decimal(1).scaleb(-min_scale))
    return str(trimmed)


def format_quantity(value: Decimal) -> str:
    return format_decimal(value)


def format_money(value: Decimal) -> str:
    return format_decimal(value, min_scale=2)


def normalize_purchase_unit(value: str) -> str | None:
    """把发票上的单位原文归一到一个 token；认不出返回 `None`。

    **认不出不是错误。** 单据上写着 `件/2` 或某个供应商自造的缩写时，记录仍然要能
    存下来——原文已经保住了，换算到步骤 09 再处理（`docs/imp_notes.md` Feature 2：
    缺少包装规格等换算依据时不生成伪标准价）。

    与步骤 03 的 `normalize_base_unit()` 的区别：那个函数对 `case` / `pack` **抛错**
    （它们不能当食材的基础单位），而采购单位本来就可以是 case，所以这里把包装单位
    归一成 token 并照常返回。
    """
    candidate = normalize_unit_token(value)
    if not candidate:
        return None
    if candidate in BASE_UNITS:
        return candidate
    # 包装单位的键里有 `fl oz` 这类带空格的写法吗？没有——所以用下划线前的写法
    # 查一次即可；`normalize_unit_token` 不会改写单字词。
    packaging = PACKAGING_UNIT_SYNONYMS.get(candidate.replace("_", " "))
    if packaging is not None:
        return packaging
    return PACKAGING_UNIT_SYNONYMS.get(candidate)


def parse_purchase_date(value: Any) -> date | None:
    """解析采购日期。`None` 与空字符串都表示「没有日期」，按用户确认允许留空。"""
    if value is None:
        return None
    # `update_purchase()` 把未修改的原值（一个 date）传回来时走这一支。
    # datetime 是 date 的子类，但「带时刻的采购日期」本身就是口径错误，挡住它。
    if isinstance(value, date) and not isinstance(value, datetime):
        return _check_date_range(value)
    if not isinstance(value, str):
        raise ValidationError(
            "purchase_date 必须是 YYYY-MM-DD 形式的字符串或 null。",
            details={"field": "purchase_date"},
        )
    text = value.strip()
    if not text:
        return None
    try:
        parsed = date.fromisoformat(text)
    except ValueError as exc:
        raise ValidationError(
            f"purchase_date 必须是 YYYY-MM-DD 形式的日历日（收到 {text!r}）。",
            details={"field": "purchase_date"},
        ) from exc
    return _check_date_range(parsed)


def _check_date_range(parsed: date) -> date:
    """日期的合理范围。年份敲错或被 OCR 读错（2026 → 2062）会凭空多出一个月份。"""
    if parsed.year < EARLIEST_PURCHASE_YEAR:
        raise ValidationError(
            f"purchase_date 过早（{parsed.isoformat()}），请确认年份。",
            details={"field": "purchase_date"},
        )
    if parsed > date.today() + FUTURE_DATE_SLACK:
        raise ValidationError(
            f"purchase_date 不能是未来日期（收到 {parsed.isoformat()}）。"
            "年份容易敲错或被识别错，请确认后再录。",
            details={"field": "purchase_date"},
        )
    return parsed


def _require_text(value: Any, *, field: str, max_length: int) -> str:
    return require_text(value, field=field, max_length=max_length)


def _optional_text(value: Any, *, field: str, max_length: int) -> str | None:
    return optional_text(value, field=field, max_length=max_length)


def _require_choice(value: Any, *, field: str, allowed: Iterable[str]) -> str:
    """白名单取值。币种按大写比较（`usd` 与 `USD` 是同一个），其余按小写。"""
    return require_choice(
        value,
        field=field,
        allowed=allowed,
        case="upper" if field == "currency" else "lower",
    )


# --- 月份区间（按类别费用报表用）---------------------------------------------
#
# ⚠️ `services/purchasing/prices.py` 里有同名的 `month_start` / `month_end`，这里**没有复用**：
# 那个模块 import 本模块，反向 import 就是循环。两边都只是对 `calendar.monthrange`
# 的一行包装，不是"两份口径"。

MONTH_PATTERN: Final[re.Pattern[str]] = re.compile(r"^(\d{4})-(\d{2})$")
DAY_PATTERN: Final[re.Pattern[str]] = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _parse_month(value: Any, *, field: str) -> date:
    """`YYYY-MM` → 该月 1 号。只认这一种写法，理由见调用方。"""
    if not isinstance(value, str):
        raise ValidationError(
            "请按 2026-11 这样的格式填写月份。", details={"field": field}
        )
    matched = MONTH_PATTERN.match(value.strip())
    if matched is None:
        raise ValidationError(
            f"月份 {value!r} 格式不对，请写成 2026-11 这样。",
            details={"field": field},
        )
    year, month = int(matched.group(1)), int(matched.group(2))
    if not 1 <= month <= 12:
        raise ValidationError(
            f"月份 {value!r} 里的月不在 1—12 之间。", details={"field": field}
        )
    return _check_date_range(date(year, month, 1))


def _next_month(day: date) -> date:
    if day.month == 12:
        return day.replace(year=day.year + 1, month=1, day=1)
    return day.replace(month=day.month + 1, day=1)


def _last_day_of_month(day: date) -> date:
    return day.replace(day=monthrange(day.year, day.month)[1])


def _parse_day(value: Any, *, field: str) -> date:
    """`YYYY-MM-DD` → 日历日。

    ⚠️ 先过一遍正则再交给 `date.fromisoformat`：3.11 起它还认 `20261102` 和
    `2026-W45-1`，而「周报表的起始日写成一个周号」两边理解一定不一样。
    """
    if not isinstance(value, str) or DAY_PATTERN.match(value.strip()) is None:
        raise ValidationError(
            f"日期 {value!r} 格式不对，请写成 2026-11-02 这样。",
            details={"field": field},
        )
    try:
        parsed = date.fromisoformat(value.strip())
    except ValueError as exc:
        raise ValidationError(
            f"{value!r} 不是一个真实存在的日期。", details={"field": field}
        ) from exc
    return _check_date_range(parsed)


# --- 只读视图 ---------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class PurchaseRevisionView:
    """一条修改日志的只读快照。`changed_fields` 已解析成字典。"""

    id: int
    changed_at: datetime
    action: str
    changed_fields: dict[str, dict[str, str | None]]
    reason: str | None

    @classmethod
    def of(cls, revision: PurchaseRevision) -> "PurchaseRevisionView":
        return cls(
            id=revision.id,
            changed_at=revision.changed_at,
            action=revision.action,
            changed_fields=json.loads(revision.changed_fields),
            reason=revision.reason,
        )


@dataclass(frozen=True, slots=True)
class SourceInvoiceView:
    """采购记录指回原始单据的最小引用（步骤 05 验收：能根据采购记录查到原始单据）。

    只给单据 id、行 id、行号与单号。前三个够前端拼出一个链接去
    `GET /api/invoices/<invoice_id>` 看原件，也不用在每条采购记录里重复一份单据头。

    `invoice_number` 是**单据上印的那个单号**（可空：手写件常常没有）。它在这里而
    不是让调用方自己再查一次单据，因为 E01 采购清单每一行都要它——一行一次查询
    就是一次 N+1。
    """

    invoice_id: int
    invoice_line_id: int
    line_no: int
    invoice_number: str | None

    @classmethod
    def of(cls, purchase: Purchase) -> "SourceInvoiceView | None":
        line = purchase.invoice_line
        if line is None:
            return None
        invoice = line.invoice
        return cls(
            invoice_id=line.invoice_id,
            invoice_line_id=line.id,
            line_no=line.line_no,
            invoice_number=invoice.invoice_number if invoice is not None else None,
        )


@dataclass(frozen=True, slots=True)
class PurchaseView:
    """采购记录的只读快照。

    数值保持 `Decimal`，由 API 层用 `format_quantity` / `format_money` 转成字符串；
    视图里不提前变成字符串，这样步骤 09 的统计可以直接拿它们做精确运算。
    """

    id: int
    line_kind: str
    # 调整行可以没有食材（整单折让不指向任何一种食材）。
    food_item: FoodItemView | None
    # 这条记录是从哪一张单据的哪一行确认出来的；手工录入与表格导入为 None。
    source_invoice: "SourceInvoiceView | None"
    purchase_date: date | None
    source_name: str | None
    original_description: str | None
    quantity: Decimal
    purchase_unit: str
    purchase_unit_normalized: str | None
    pack_size: Decimal | None
    pack_unit: str | None
    pack_spec_text: str | None
    pack_spec_provenance: str | None
    unit_price: Decimal
    line_amount: Decimal
    currency: str
    amount_mismatch: bool
    entry_source: str
    voided_at: datetime | None
    revision_count: int
    created_at: datetime
    updated_at: datetime

    @classmethod
    def of(cls, purchase: Purchase) -> "PurchaseView":
        return cls(
            id=purchase.id,
            line_kind=purchase.line_kind,
            food_item=(
                FoodItemView.of(purchase.food_item)
                if purchase.food_item is not None
                else None
            ),
            source_invoice=SourceInvoiceView.of(purchase),
            purchase_date=purchase.purchase_date,
            source_name=purchase.source_name,
            original_description=purchase.original_description,
            quantity=purchase.quantity,
            purchase_unit=purchase.purchase_unit,
            purchase_unit_normalized=purchase.purchase_unit_normalized,
            pack_size=purchase.pack_size,
            pack_unit=purchase.pack_unit,
            pack_spec_text=purchase.pack_spec_text,
            pack_spec_provenance=purchase.pack_spec_provenance,
            unit_price=purchase.unit_price,
            line_amount=purchase.line_amount,
            currency=purchase.currency,
            amount_mismatch=purchase.amount_mismatch,
            entry_source=purchase.entry_source,
            voided_at=purchase.voided_at,
            revision_count=len(purchase.revisions),
            created_at=purchase.created_at,
            updated_at=purchase.updated_at,
        )


# --- 按类别费用报表（E04 版式）的只读视图 -----------------------------------


@dataclass(frozen=True, slots=True)
class ExpenseCategoryRow:
    """报表上的一行：一个分类（或「调整」那一桶）在各个月的金额。

    `kind` / `category_*` 全为 None 的那一行是**调整桶**（运费 / 折让 / 税 / 退货）。
    它不混进任何分类——与步骤 10 收口面板的 `adjustment_total` 同一条：摆在一起的话，
    一笔整单折让会让某个分类的成本看起来比实际低，而那一行看上去完全正常。
    """

    kind: str | None
    category_id: int | None
    category_name: str | None
    category_name_zh: str | None
    # 与 ExpenseReport.periods 一一对应，长度相同。
    amounts: tuple[Decimal, ...]
    total: Decimal


@dataclass(frozen=True, slots=True)
class ExpenseTransactionRow:
    """明细页上的一行：**一张单据在一个分类上的小计**。

    不是一行一条采购记录：E04 的明细页是「每个科目一行」的会计软件导出，一张发票
    跨两个分类就是两行。所以分组键是（采购日期, 单据, 供应商, 分类）——手工录入的
    记录没有单据，于是按（日期, 供应商, 分类）聚成一行。

    ⚠️ `transaction_kind` 是**按小计金额的正负推出来的**，不是存着的字段：负数那行
    是退货 / 折让（E04 的 `Vendor Credit`）。系统里没有"单据类型"这个概念，推不出
    比编一个更诚实。
    """

    purchase_date: date
    invoice_id: int | None
    invoice_number: str | None
    source_name: str | None
    kind: str | None
    category_name: str | None
    category_name_zh: str | None
    line_count: int
    amount: Decimal
    transaction_kind: str


@dataclass(frozen=True, slots=True)
class ExpenseReport:
    """一份按类别摊开的费用报表（E04 两页的数据来源）。

    `periods` 是 `YYYY-MM` 的月份列，按时间升序；`categories` 里每一行的 `amounts`
    与它一一对应。`undated_count` 是**没有采购日期、因此一个月都进不了**的记录条数
    ——报出来是为了让总额偏低这件事看得见（手写单常常不写日期）。
    """

    period_from: str
    period_to: str
    periods: tuple[str, ...]
    currency: str | None
    available_currencies: tuple[str, ...]
    categories: tuple[ExpenseCategoryRow, ...]
    adjustment: ExpenseCategoryRow | None
    totals: tuple[Decimal, ...]
    grand_total: Decimal
    transactions: tuple[ExpenseTransactionRow, ...]
    undated_count: int


@dataclass(frozen=True, slots=True)
class WeekSpan:
    """一个自然周：周一到周日。

    `label` 用 ISO 周号（`2026-W45`）而不是样例里的 `W1 / W2`：后者是「这个月的
    第几周」，跨月导出时同一个标签会出现两次，而两次指的不是同一周。
    """

    label: str
    start: date
    end: date


@dataclass(frozen=True, slots=True)
class WeeklyCostReport:
    """每周「食材 vs 杂货」进货成本（E03 版式的数据来源）。

    与 `ExpenseReport` 共用 `ExpenseCategoryRow`：同一批钱、同一套分类，只是分桶
    键从月换成了周，`amounts` 与 `weeks` 一一对应。

    `food_totals` / `supplies_totals` 按 `Category.kind` 分别加总。⚠️ 两者之和
    **不一定等于** `totals`：调整桶（运费 / 折让 / 税）不属于任何一边，类型异常的
    分类也不并进去——硬凑成相等就得把它们塞进某一个小计，那个小计从此是假的。
    """

    weeks: tuple[WeekSpan, ...]
    currency: str | None
    available_currencies: tuple[str, ...]
    categories: tuple[ExpenseCategoryRow, ...]
    adjustment: ExpenseCategoryRow | None
    food_totals: tuple[Decimal, ...]
    supplies_totals: tuple[Decimal, ...]
    totals: tuple[Decimal, ...]
    grand_total: Decimal
    undated_count: int


@dataclass(frozen=True, slots=True)
class PurchasePage:
    """一页采购记录。`total` 是符合条件的总条数，不是本页条数。"""

    items: tuple[PurchaseView, ...]
    total: int
    limit: int
    offset: int


# --- 按类别费用报表的聚合 ---------------------------------------------------


def _period_of(day: date) -> str:
    return f"{day.year:04d}-{day.month:02d}"


def _week_of(day: date) -> str:
    """这一天落在哪个 ISO 周（周一起算）。跨年那一周归 ISO 年，不归日历年。"""
    iso = day.isocalendar()
    return f"{iso.year:04d}-W{iso.week:02d}"


def _kind_totals(
    categories: Iterable[ExpenseCategoryRow], kind: str, width: int
) -> tuple[Decimal, ...]:
    """某一类（食材 / 杂货）每一期的小计。"""
    rows = [row for row in categories if row.kind == kind]
    return tuple(
        sum((row.amounts[position] for row in rows), Decimal(0))
        for position in range(width)
    )


def _category_key(purchase: Purchase) -> tuple[str, int] | None:
    """这条记录归到哪个分类桶。`None` = 调整桶（运费 / 折让 / 税 / 退货）。

    ⚠️ 判据是 `line_kind`，**不是金额的正负**：一条正数的运费行也是调整行，拿符号
    判就会把它算进某个食材分类的成本里。食材为空的记录（整单折让）同样落调整桶。
    """
    if purchase.line_kind != LINE_KIND_PURCHASE:
        return None
    food = purchase.food_item
    if food is None or food.category is None:
        return None
    return (food.category.kind, food.category.id)


def _summarize_by_category(
    rows: Iterable[Purchase],
    periods: tuple[str, ...],
    *,
    period_of: Callable[[date], str] = _period_of,
) -> tuple[tuple[ExpenseCategoryRow, ...], ExpenseCategoryRow | None, tuple[Decimal, ...], Decimal]:
    """（分类行, 调整行, 各期合计, 总合计）。

    `period_of` 决定一条记录落进哪一列：按月是 E04，按周是 E03。两张报表取的是
    同一批钱、同一套分类，只有分桶键不同——复制一份聚合会让两张表慢慢对不上账。

    排序：先食材、再杂货，组内按**总金额从大到小**（花得多的在上面，记账员先看那几行）；
    金额相同时按分类名，免得同额的两行次序在两次导出之间跳。
    """
    index = {period: position for position, period in enumerate(periods)}
    buckets: dict[tuple[str, int] | None, dict[str, Any]] = {}
    for purchase in rows:
        position = index.get(period_of(purchase.purchase_date))
        if position is None:  # 区间已经在 SQL 里筛过，这里只是防御。
            continue
        key = _category_key(purchase)
        bucket = buckets.get(key)
        if bucket is None:
            category = (
                purchase.food_item.category
                if key is not None and purchase.food_item is not None
                else None
            )
            bucket = {
                "kind": category.kind if category is not None else None,
                "category_id": category.id if category is not None else None,
                "name": category.name if category is not None else None,
                "name_zh": category.name_zh if category is not None else None,
                "amounts": [Decimal(0)] * len(periods),
            }
            buckets[key] = bucket
        bucket["amounts"][position] += purchase.line_amount

    adjustment: ExpenseCategoryRow | None = None
    categories: list[ExpenseCategoryRow] = []
    for key, bucket in buckets.items():
        row = ExpenseCategoryRow(
            kind=bucket["kind"],
            category_id=bucket["category_id"],
            category_name=bucket["name"],
            category_name_zh=bucket["name_zh"],
            amounts=tuple(bucket["amounts"]),
            total=sum(bucket["amounts"], Decimal(0)),
        )
        if key is None:
            adjustment = row
        else:
            categories.append(row)

    kind_order = {CATEGORY_KIND_FOOD: 0, CATEGORY_KIND_SUPPLIES: 1}
    categories.sort(
        key=lambda row: (
            kind_order.get(row.kind or "", 9),
            -row.total,
            row.category_name or "",
        )
    )

    everything = categories + ([adjustment] if adjustment is not None else [])
    totals = tuple(
        sum((row.amounts[position] for row in everything), Decimal(0))
        for position in range(len(periods))
    )
    return tuple(categories), adjustment, totals, sum(totals, Decimal(0))


def _summarize_transactions(rows: Iterable[Purchase]) -> tuple[ExpenseTransactionRow, ...]:
    """明细页：按（采购日期, 单据, 供应商, 分类）聚成一行，按日期升序。

    一张发票跨两个分类就是两行——E04 的明细页本来就是「每个科目一行」的会计软件
    导出。手工录入的记录没有单据，于是同一天同一来源同一分类聚成一行。
    """
    groups: dict[tuple[Any, ...], dict[str, Any]] = {}
    for purchase in rows:
        line = purchase.invoice_line
        invoice = line.invoice if line is not None else None
        key = _category_key(purchase)
        group_key = (
            purchase.purchase_date,
            invoice.id if invoice is not None else None,
            purchase.source_name or "",
            key,
        )
        group = groups.get(group_key)
        if group is None:
            category = (
                purchase.food_item.category
                if key is not None and purchase.food_item is not None
                else None
            )
            group = {
                "purchase_date": purchase.purchase_date,
                "invoice_id": invoice.id if invoice is not None else None,
                "invoice_number": invoice.invoice_number if invoice is not None else None,
                "source_name": purchase.source_name,
                "kind": category.kind if category is not None else None,
                "name": category.name if category is not None else None,
                "name_zh": category.name_zh if category is not None else None,
                "line_count": 0,
                "amount": Decimal(0),
            }
            groups[group_key] = group
        group["line_count"] += 1
        group["amount"] += purchase.line_amount

    ordered = sorted(
        groups.values(),
        key=lambda group: (
            group["purchase_date"],
            group["invoice_id"] or 0,
            group["name"] or "",
        ),
    )
    return tuple(
        ExpenseTransactionRow(
            purchase_date=group["purchase_date"],
            invoice_id=group["invoice_id"],
            invoice_number=group["invoice_number"],
            source_name=group["source_name"],
            kind=group["kind"],
            category_name=group["name"],
            category_name_zh=group["name_zh"],
            line_count=group["line_count"],
            amount=group["amount"],
            transaction_kind=(
                TRANSACTION_KIND_CREDIT if group["amount"] < 0 else TRANSACTION_KIND_BILL
            ),
        )
        for group in ordered
    )


# --- 服务 -------------------------------------------------------------------


class PurchaseService:
    """采购记录的录入、查询与纠错。无状态，可以按请求创建。"""

    def __init__(self, database: Database) -> None:
        self._database = database

    # --- 录入 ---

    def create_purchase(
        self,
        *,
        quantity: Any,
        purchase_unit: Any,
        unit_price: Any,
        line_amount: Any,
        food_item_id: Any = None,
        line_kind: Any = LINE_KIND_PURCHASE,
        purchase_date: Any = None,
        source_name: Any = None,
        original_description: Any = None,
        currency: Any = DEFAULT_CURRENCY,
        entry_source: str = ENTRY_SOURCE_MANUAL,
        invoice_line_id: int | None = None,
        accept_amount_mismatch: bool = False,
        session: Session | None = None,
        pack_spec: dict[str, Any] | None = None,
    ) -> PurchaseView:
        """新增一条采购记录或调整行。每次采购追加，不覆盖旧价格。

        `line_kind="adjustment"` 用于退货、折让与其它调整：数量与金额可以为负，
        食材可以不填（整单折让）。调整行默认不出现在查询结果里，也不参与价格统计。

        `session` 供步骤 05 传入外层事务：发票行的状态变更与采购记录的写入必须
        共同提交或共同回滚，否则会出现「行标成已确认、采购却没存进去」。

        `invoice_line_id` 是这条记录的来源行。它上面有一条**排除已作废记录的局部
        唯一索引**（见 `models.Purchase.__table_args__`），所以同一行被确认两次时，
        第二次会撞约束而不是悄悄记两次价。
        """
        kind = _require_choice(line_kind, field="line_kind", allowed=LINE_KINDS)
        clean = self._validate_fields(
            line_kind=kind,
            quantity=quantity,
            purchase_unit=purchase_unit,
            unit_price=unit_price,
            line_amount=line_amount,
            purchase_date=purchase_date,
            source_name=source_name,
            original_description=original_description,
            currency=currency,
        )
        source = _require_choice(
            entry_source, field="entry_source", allowed=ENTRY_SOURCES
        )
        mismatch = self._check_amount(
            quantity=clean["quantity"],
            unit_price=clean["unit_price"],
            line_amount=clean["line_amount"],
            accept_amount_mismatch=accept_amount_mismatch,
        )

        with self._database.unit_of_work(session) as active:
            self._require_food_item_for_line(active, food_item_id, line_kind=kind)
            pack_snapshot = self._purchase_pack_snapshot(
                active, food_item_id, clean, pack_spec
            )
            purchase = Purchase(
                line_kind=kind,
                food_item_id=food_item_id,
                purchase_date=clean["purchase_date"],
                source_name=clean["source_name"],
                source_name_normalized=clean["source_name_normalized"],
                original_description=clean["original_description"],
                original_description_normalized=clean[
                    "original_description_normalized"
                ],
                quantity=clean["quantity"],
                purchase_unit=clean["purchase_unit"],
                purchase_unit_normalized=clean["purchase_unit_normalized"],
                pack_size=pack_snapshot[0],
                pack_unit=pack_snapshot[1],
                pack_spec_text=pack_snapshot[2],
                pack_spec_provenance=pack_snapshot[3],
                pack_spec_reference_id=pack_snapshot[4],
                pack_spec_match=pack_snapshot[5],
                unit_price=clean["unit_price"],
                line_amount=clean["line_amount"],
                currency=clean["currency"],
                amount_mismatch=mismatch,
                entry_source=source,
                invoice_line_id=invoice_line_id,
            )
            PurchaseRepository(active).add(purchase)
            return PurchaseView.of(purchase)

    @staticmethod
    def _purchase_pack_snapshot(
        session: Session, food_item_id: int | None,
        clean: dict[str, Any], decision: dict[str, Any] | None,
    ) -> tuple[Decimal | None, str | None, str | None, str | None, int | None, str | None]:
        """Freeze a confirmed package at booking; a later template edit is irrelevant."""
        from src.services.catalog.units import (
            MAX_PACK_CHAIN_LEVELS,
            canonical_packaging_unit, canonical_base_unit, collapse_pack_chain, convert,
            find_pack_spec_in_description, require_base_unit, UnitError,
        )
        unit = canonical_packaging_unit(clean["purchase_unit"])
        if unit is None or food_item_id is None:
            if decision is not None:
                raise ValidationError("这行不是包装单位，不能填写包装规格。",
                                      details={"field": "pack_spec"})
            return None, None, None, None, None, None
        if decision is not None:
            if not isinstance(decision, dict) or decision.get("mode") not in ("confirmed", "unknown", "existing"):
                raise ValidationError("包装规格选择无效。", details={"field": "pack_spec"})
            chosen_unit = decision.get("purchase_unit")
            if chosen_unit is not None and canonical_packaging_unit(chosen_unit) != unit:
                raise ValidationError("包装规格的采购单位与本行不一致。",
                                      details={"field": "pack_spec.purchase_unit"})
            if decision["mode"] == "unknown":
                return None, None, None, "unknown", None, None
            if decision["mode"] == "confirmed":
                item = FoodItemRepository(session).get(food_item_id)
                assert item is not None
                text = optional_text(decision.get("spec_text"), field="spec_text", max_length=60)
                # 多级写法（2026-12-17，第 7 次）：界面送上来的是**每一级的原始数字**，
                # 乘法在 `collapse_pack_chain()` 里做。冻结到这一笔采购上的是乘积，
                # 所以以后谁改「1 瓶 = 355 毫升」都不会改动这一笔的价格。
                levels = decision.get("levels")
                if levels is not None:
                    if decision.get("pack_size") is not None or decision.get("pack_unit") is not None:
                        raise ValidationError(
                            "包装规格要么按一级填（pack_size / pack_unit），"
                            "要么按多级填（levels），不能两种一起送。",
                            details={"field": "levels"})
                    if not isinstance(levels, list) or not levels:
                        raise ValidationError("levels 必须是至少一级的数组。",
                                              details={"field": "levels"})
                    parsed: list[tuple[Decimal, Any]] = []
                    for index, level in enumerate(levels):
                        if not isinstance(level, dict) or set(level) - {"pack_size", "pack_unit"}:
                            raise ValidationError(
                                f"第 {index + 1} 级只能有 pack_size 与 pack_unit 两个字段。",
                                details={"field": f"levels.{index}"})
                        parsed.append((
                            parse_decimal(level.get("pack_size"),
                                          field=f"levels.{index}.pack_size",
                                          scale=QUANTITY_SCALE, allow_zero=False),
                            level.get("pack_unit"),
                        ))
                    try:
                        chain = collapse_pack_chain(unit, parsed, target_unit=item.base_unit)
                    except UnitError as exc:
                        raise ValidationError(str(exc), details=exc.details or {"field": "levels"}) from exc
                    return chain.pack_size, chain.pack_unit, text, "confirmed", None, "confirmed"
                size = parse_decimal(decision.get("pack_size"), field="pack_size",
                                     scale=QUANTITY_SCALE, allow_zero=False)
                inner = require_base_unit(decision.get("pack_unit"), field="pack_unit")
                if inner == unit:
                    raise ValidationError("包装内容单位不能与采购包装单位相同。",
                                          details={"field": "pack_unit"})
                try:
                    convert(size, inner, item.base_unit)
                except UnitError as exc:
                    raise ValidationError(str(exc), details={"field": "pack_unit"}) from exc
                return size, inner, text, "confirmed", None, "confirmed"
        # 顺着常用规格走出整条链（2026-12-17，第 7 次）。走到底才冻结，理由见下。
        chain = PackSpecRepository(session).chain_for_purchase(
            food_item_id=food_item_id,
            source_name_normalized=clean["source_name_normalized"],
            purchase_unit_normalized=unit,
            max_levels=MAX_PACK_CHAIN_LEVELS,
        )
        if not chain:
            return None, None, None, "unknown", None, None
        spec = chain[0]
        candidate = find_pack_spec_in_description(clean["original_description"])
        if candidate and candidate.usable and (
            candidate.pack_size != spec.pack_size or candidate.pack_unit != spec.pack_unit
        ):
            # The paper suggests a changed package.  Never silently use the old one.
            if decision is None or decision["mode"] != "existing":
                return None, None, candidate.raw_text, "unknown", None, None
        # ⚠️ **冻结的是整条链的乘积，不是最外面那一级**（2026-12-17）。
        #
        # 原先这里只冻 `chain[0]`，于是可乐这种两级的商品会冻下「1 箱 = 24 瓶」，
        # 而算价格那一步要的是毫升——`convert(24, 'bottle', 'ml')` 报错，这一行就
        # 永远停在 `incompatible_unit`。**走多级链这件事从入库那一侧看是通的
        # （界面送 `levels`），从「按常用规格自动推定」这一侧原先是断的**，
        # 而后者才是第二次买同一样东西时走的那条路。
        #
        # 链子走不到计量单位时（人只确认了外面那一级）**不冻任何东西**：
        # 冻一个半截的乘积等于把「我还不知道里面装多少」写成一个具体的数。
        item = FoodItemRepository(session).get(food_item_id)
        assert item is not None
        try:
            collapsed = collapse_pack_chain(
                unit,
                [(level.pack_size, level.pack_unit) for level in chain],
                target_unit=item.base_unit,
            )
        except UnitError:
            # 链子还没接到能比价的单位上，或者接错了量纲。两种都当「还不知道」处理
            # ——价格那一侧会把这一行标成待补规格，并把原因说给人听。
            return None, None, spec.spec_text, "unknown", None, None
        return (collapsed.pack_size, collapsed.pack_unit, spec.spec_text, "preferred",
                spec.id,
                "exact_source" if spec.source_name_normalized is not None else "any_source")

    # --- 查询 ---

    def get_purchase(self, purchase_id: int) -> PurchaseView:
        with self._database.unit_of_work() as session:
            return PurchaseView.of(self._load_purchase(session, purchase_id))

    def search_purchases(
        self,
        *,
        food_item_id: int | None = None,
        source: str | None = None,
        date_from: Any = None,
        date_to: Any = None,
        undated: bool | None = None,
        kind: Any = LINE_KIND_PURCHASE,
        include_voided: bool = False,
        limit: int = DEFAULT_LIMIT,
        offset: int = 0,
        session: Session | None = None,
    ) -> PurchasePage:
        """按食材、来源、日期区间查询采购历史（原始单位）。

        `undated=True` 返回「待补日期」清单：这些记录进不了步骤 09 的月度均价，
        不给一条路把它们找出来，老板就永远不知道它们存在。

        `kind` 默认只返回正常采购行。退货 / 折让等调整行要显式传 `"adjustment"`
        或 `"all"`——**对账必须用 `"all"`**，否则发票各行相加对不上单据总额。
        默认排除的理由见模块文档字符串第 4 条。
        """
        checked_kind = _require_choice(kind, field="kind", allowed=SEARCH_KINDS)
        checked_limit = self._require_limit(limit)
        checked_offset = self._require_offset(offset)
        parsed_from = parse_purchase_date(date_from) if date_from else None
        parsed_to = parse_purchase_date(date_to) if date_to else None
        if parsed_from and parsed_to and parsed_from > parsed_to:
            raise ValidationError(
                f"date_from（{parsed_from.isoformat()}）不能晚于 "
                f"date_to（{parsed_to.isoformat()}）。",
                details={"field": "date_from"},
            )
        source_normalized = (
            normalize_name(source) or None if source is not None else None
        )

        with self._database.unit_of_work(session) as active:
            if food_item_id is not None:
                self._require_existing_food_item(active, food_item_id)
            rows, total = PurchaseRepository(active).search(
                food_item_id=food_item_id,
                source_normalized=source_normalized,
                date_from=parsed_from,
                date_to=parsed_to,
                undated=undated,
                line_kind=None if checked_kind == KIND_ALL else checked_kind,
                include_voided=include_voided,
                limit=checked_limit,
                offset=checked_offset,
            )
            return PurchasePage(
                items=tuple(PurchaseView.of(row) for row in rows),
                total=total,
                limit=checked_limit,
                offset=checked_offset,
            )

    def export_selected_invoices(self, invoice_ids: Any) -> tuple[PurchaseView, ...]:
        """Export only active purchase rows from explicitly selected completed invoices."""
        if (not isinstance(invoice_ids, list) or not invoice_ids
                or len(invoice_ids) > 200 or any(type(id_) is not int or id_ < 1 for id_ in invoice_ids)
                or len(set(invoice_ids)) != len(invoice_ids)):
            raise ValidationError("请选择 1 至 200 张不同的已完成单据。", details={"field": "invoice_ids"})
        with self._database.unit_of_work() as session:
            statuses = InvoiceRepository(session).export_statuses(invoice_ids)
            invalid = [id_ for id_ in invoice_ids if not statuses.get(id_, False)]
            if invalid:
                raise ConflictError("所选单据中有待处理、已作废或不存在的单据，请刷新后重新勾选。",
                                    details={"invoice_ids": invalid})
            rows = PurchaseRepository(session).for_invoices(invoice_ids, limit=10001)
            if len(rows) > 10000:
                raise ValidationError("一次最多导出 10000 条采购明细，请减少勾选的单据。")
            return tuple(PurchaseView.of(row) for row in rows)

    # --- 按类别费用报表（E04 版式）---

    def expense_report(
        self, month_from: Any, month_to: Any, *, currency: Any = None
    ) -> ExpenseReport:
        """把一段月份区间内已入账的采购，按「类别 × 月」摊开，并给出可对回单据的明细。

        口径（每一条都有既有先例，不是这一轮新发明的）：

        - **只统计已入账的采购记录**，不含待确认的草稿行（它们还不在 `purchases` 里）
          与已作废的记录。
        - **调整行单列一桶**，不混进任何分类（步骤 10 收口面板同一条）。
        - **不同币种不相加**：窗口内有多种币种且调用方没指定时报 400 并列出可选值
          （步骤 09 同一条）。
        - **没有采购日期的记录一条都进不来**，条数单独报出。
        - **触顶报错不截断**：少了尾巴的总额看起来完全像个正常数字。
        """
        start, end, periods = self._require_month_window(month_from, month_to)

        with self._database.unit_of_work() as session:
            repository = PurchaseRepository(session)
            rows = repository.for_expense_report(
                date_from=start, date_to=end, limit=EXPENSE_REPORT_ROW_LIMIT + 1
            )
            if len(rows) > EXPENSE_REPORT_ROW_LIMIT:
                raise ValidationError(
                    f"这段区间内的采购记录超过 {EXPENSE_REPORT_ROW_LIMIT} 条，"
                    "报表会算不全。请缩短月份区间后重试。",
                    details={"field": "month_to", "max_rows": EXPENSE_REPORT_ROW_LIMIT},
                )
            available = tuple(sorted({row.currency for row in rows}))
            chosen = self._require_report_currency(currency, available)
            if chosen is not None:
                rows = [row for row in rows if row.currency == chosen]
            undated = repository.count_undated_in_window()

        categories, adjustment, totals, grand_total = _summarize_by_category(rows, periods)
        return ExpenseReport(
            period_from=periods[0],
            period_to=periods[-1],
            periods=periods,
            currency=chosen,
            available_currencies=available,
            categories=categories,
            adjustment=adjustment,
            totals=totals,
            grand_total=grand_total,
            transactions=_summarize_transactions(rows),
            undated_count=undated,
        )

    # --- 每周进货成本报表（E03 版式）---

    def weekly_cost_report(
        self, date_from: Any, date_to: Any, *, currency: Any = None
    ) -> WeeklyCostReport:
        """把一段日期区间内已入账的采购，按「分类 × 自然周」摊开。

        口径与 `expense_report` **逐条相同**（同一个查询、同一套分桶、同一条
        多币种与未填日期的处理），差别只有两处：

        - **分桶键是周不是月**，周一到周日；
        - **区间向外对齐到完整的自然周**。起止日落在周中时，那半周的钱要么整周都算、
          要么悄悄消失一半——选前者，并把真正导出的周范围写在表头上，看得见。
        """
        weeks = self._require_week_window(date_from, date_to)
        labels = tuple(week.label for week in weeks)

        with self._database.unit_of_work() as session:
            repository = PurchaseRepository(session)
            rows = repository.for_expense_report(
                date_from=weeks[0].start,
                date_to=weeks[-1].end,
                limit=EXPENSE_REPORT_ROW_LIMIT + 1,
            )
            if len(rows) > EXPENSE_REPORT_ROW_LIMIT:
                raise ValidationError(
                    f"这段区间内的采购记录超过 {EXPENSE_REPORT_ROW_LIMIT} 条，"
                    "报表会算不全。请缩短日期区间后重试。",
                    details={"field": "date_to", "max_rows": EXPENSE_REPORT_ROW_LIMIT},
                )
            available = tuple(sorted({row.currency for row in rows}))
            chosen = self._require_report_currency(currency, available)
            if chosen is not None:
                rows = [row for row in rows if row.currency == chosen]
            undated = repository.count_undated_in_window()

        categories, adjustment, totals, grand_total = _summarize_by_category(
            rows, labels, period_of=_week_of
        )
        return WeeklyCostReport(
            weeks=weeks,
            currency=chosen,
            available_currencies=available,
            categories=categories,
            adjustment=adjustment,
            food_totals=_kind_totals(categories, CATEGORY_KIND_FOOD, len(labels)),
            supplies_totals=_kind_totals(categories, CATEGORY_KIND_SUPPLIES, len(labels)),
            totals=totals,
            grand_total=grand_total,
            undated_count=undated,
        )

    @staticmethod
    def _require_week_window(date_from: Any, date_to: Any) -> tuple[WeekSpan, ...]:
        """把起止日期对齐成一串完整的自然周（周一–周日）。"""
        start = _parse_day(date_from, field="date_from")
        end = _parse_day(date_to, field="date_to")
        if end < start:
            raise ValidationError(
                "起始日期不能晚于结束日期。", details={"field": "date_from"}
            )
        cursor = start - timedelta(days=start.weekday())
        last = end + timedelta(days=6 - end.weekday())
        weeks: list[WeekSpan] = []
        while cursor <= last:
            if len(weeks) >= WEEKLY_REPORT_MAX_WEEKS:
                raise ValidationError(
                    f"一次最多导出 {WEEKLY_REPORT_MAX_WEEKS} 周。",
                    details={"field": "date_to", "max": WEEKLY_REPORT_MAX_WEEKS},
                )
            weeks.append(
                WeekSpan(_week_of(cursor), cursor, cursor + timedelta(days=6))
            )
            cursor += timedelta(days=7)
        return tuple(weeks)

    @staticmethod
    def _require_month_window(
        month_from: Any, month_to: Any
    ) -> tuple[date, date, tuple[str, ...]]:
        """把 `YYYY-MM` 的起止月解析成（区间首日, 区间末日, 月份列）。

        ⚠️ **只认 `YYYY-MM`，不认 `YYYY-M` 也不认日期**：`2026-9` 与 `2026-09-01`
        都会被拒。报表的列名直接是这个字符串，放宽格式就会出现同一个月两种写法。
        """
        start = _parse_month(month_from, field="month_from")
        end = _parse_month(month_to, field="month_to")
        if end < start:
            raise ValidationError(
                "起始月不能晚于结束月。", details={"field": "month_from"}
            )
        periods: list[str] = []
        cursor = start
        while cursor <= end:
            periods.append(f"{cursor.year:04d}-{cursor.month:02d}")
            if len(periods) > EXPENSE_REPORT_MAX_MONTHS:
                raise ValidationError(
                    f"一次最多导出 {EXPENSE_REPORT_MAX_MONTHS} 个月。",
                    details={"field": "month_to", "max": EXPENSE_REPORT_MAX_MONTHS},
                )
            cursor = _next_month(cursor)
        return start, _last_day_of_month(end), tuple(periods)

    @staticmethod
    def _require_report_currency(
        currency: Any, available: tuple[str, ...]
    ) -> str | None:
        """报表用哪种币种。**多币种时不猜**——与步骤 09 的 `_select_currency` 同一条。"""
        if currency is not None:
            if not isinstance(currency, str):
                raise ValidationError(
                    "currency 必须是字符串。", details={"field": "currency"}
                )
            token = currency.strip().upper()
            if token not in CURRENCIES:
                raise ValidationError(
                    f"币种 {currency!r} 不在支持范围内，可选值：{', '.join(CURRENCIES)}。",
                    details={"field": "currency", "allowed": list(CURRENCIES)},
                )
            return token
        if len(available) <= 1:
            return available[0] if available else None
        raise ValidationError(
            f"这段区间内有 {len(available)} 种币种（{', '.join(available)}），"
            "不能相加成一个费用总额。请用 currency 指定一种——本轮不做汇率换算。",
            details={"field": "currency", "available": list(available)},
        )

    def list_revisions(self, purchase_id: int) -> list[PurchaseRevisionView]:
        with self._database.unit_of_work() as session:
            self._load_purchase(session, purchase_id)
            rows = PurchaseRevisionRepository(session).list_for_purchase(purchase_id)
            return [PurchaseRevisionView.of(row) for row in rows]

    # --- 纠错 ---

    def update_purchase(
        self,
        purchase_id: int,
        *,
        food_item_id: Any = UNSET,
        purchase_date: Any = UNSET,
        source_name: Any = UNSET,
        original_description: Any = UNSET,
        quantity: Any = UNSET,
        purchase_unit: Any = UNSET,
        unit_price: Any = UNSET,
        line_amount: Any = UNSET,
        currency: Any = UNSET,
        reason: Any = None,
        accept_amount_mismatch: bool = False,
    ) -> PurchaseView:
        """直接修改一条采购记录（含数值），并把改动前后的值写进修改日志。

        按 2026-11-10 的用户确认，纠错不强制作废重录：食材选错直接改，数字录错也
        直接改。**代价是上个月的月度均价会随修正变化**（修正后的值才是事实），所以
        每次修改都必须留下日志，否则老板下次看到不同的数字时无从解释。

        未出现的字段保持原值；显式传 `null` 表示清空可选字段。什么都没变时不写日志，
        也不更新 `updated_at`——「点了保存但没改东西」不该在历史里留一条空记录。
        """
        clean_reason = _optional_text(
            reason, field="reason", max_length=REVISION_REASON_MAX_LENGTH
        )

        with self._database.unit_of_work() as session:
            purchase = self._load_purchase(session, purchase_id)
            if purchase.voided_at is not None:
                raise ConflictError(
                    f"采购记录 {purchase_id} 已作废，不能再修改；请新录一条。",
                    details={"voided_at": purchase.voided_at.isoformat()},
                )

            target_food_item_id = purchase.food_item_id
            if food_item_id is not UNSET:
                self._require_food_item_for_line(
                    session, food_item_id, line_kind=purchase.line_kind
                )
                target_food_item_id = food_item_id

            clean = self._validate_fields(
                line_kind=purchase.line_kind,
                quantity=(
                    purchase.quantity if quantity is UNSET else quantity
                ),
                purchase_unit=(
                    purchase.purchase_unit
                    if purchase_unit is UNSET
                    else purchase_unit
                ),
                unit_price=(
                    purchase.unit_price if unit_price is UNSET else unit_price
                ),
                line_amount=(
                    purchase.line_amount if line_amount is UNSET else line_amount
                ),
                purchase_date=(
                    purchase.purchase_date
                    if purchase_date is UNSET
                    else purchase_date
                ),
                source_name=(
                    purchase.source_name if source_name is UNSET else source_name
                ),
                original_description=(
                    purchase.original_description
                    if original_description is UNSET
                    else original_description
                ),
                currency=(purchase.currency if currency is UNSET else currency),
            )
            mismatch = self._check_amount(
                quantity=clean["quantity"],
                unit_price=clean["unit_price"],
                line_amount=clean["line_amount"],
                accept_amount_mismatch=accept_amount_mismatch,
            )

            changed = self._diff(
                purchase,
                food_item_id=target_food_item_id,
                clean=clean,
                amount_mismatch=mismatch,
            )
            identity_changed = (
                target_food_item_id != purchase.food_item_id
                or clean["purchase_unit"] != purchase.purchase_unit
                or clean["source_name_normalized"] != purchase.source_name_normalized
            )
            if identity_changed and purchase.pack_size is not None:
                for key, before in (("pack_size", purchase.pack_size),
                                    ("pack_unit", purchase.pack_unit),
                                    ("pack_spec_provenance", purchase.pack_spec_provenance)):
                    changed[key] = {"before": str(before) if before is not None else None,
                                    "after": None if key != "pack_spec_provenance" else "unknown"}
            if not changed:
                return PurchaseView.of(purchase)

            purchase.food_item_id = target_food_item_id
            purchase.purchase_date = clean["purchase_date"]
            purchase.source_name = clean["source_name"]
            purchase.source_name_normalized = clean["source_name_normalized"]
            purchase.original_description = clean["original_description"]
            purchase.original_description_normalized = clean[
                "original_description_normalized"
            ]
            purchase.quantity = clean["quantity"]
            purchase.purchase_unit = clean["purchase_unit"]
            purchase.purchase_unit_normalized = clean["purchase_unit_normalized"]
            purchase.unit_price = clean["unit_price"]
            purchase.line_amount = clean["line_amount"]
            purchase.currency = clean["currency"]
            purchase.amount_mismatch = mismatch
            if identity_changed:
                # An old package confirmation belongs to the old item/unit/source.
                purchase.pack_size = None
                purchase.pack_unit = None
                purchase.pack_spec_text = None
                purchase.pack_spec_provenance = "unknown"
                purchase.pack_spec_reference_id = None
                purchase.pack_spec_match = None

            PurchaseRevisionRepository(session).add(
                PurchaseRevision(
                    purchase_id=purchase.id,
                    action=REVISION_ACTION_UPDATE,
                    changed_fields=json.dumps(changed, ensure_ascii=False),
                    reason=clean_reason,
                )
            )
            session.flush()
            session.refresh(purchase)
            return PurchaseView.of(purchase)

    def correct_pack_spec(
        self, purchase_id: int, *, decision: dict[str, Any], reason: Any,
    ) -> PurchaseView:
        """Correct one purchase's contents with an explicit audit entry.

        This differs from changing a supplier's preferred package for future
        invoices: only this purchase and its derived price can change.
        """
        clean_reason = optional_text(reason, field="reason", max_length=REVISION_REASON_MAX_LENGTH)
        if not clean_reason:
            raise ValidationError("更正已入库规格时请填写原因。", details={"field": "reason"})
        with self._database.unit_of_work() as session:
            purchase = self._load_purchase(session, purchase_id)
            if purchase.voided_at is not None:
                raise ConflictError("已作废的采购不能更正规格。")
            values = {"purchase_unit": purchase.purchase_unit,
                      "source_name_normalized": purchase.source_name_normalized,
                      "original_description": purchase.original_description}
            snapshot = self._purchase_pack_snapshot(
                session, purchase.food_item_id, values, decision)
            old = (purchase.pack_size, purchase.pack_unit, purchase.pack_spec_text,
                   purchase.pack_spec_provenance, purchase.pack_spec_reference_id,
                   purchase.pack_spec_match)
            new = snapshot
            if old == new:
                return PurchaseView.of(purchase)
            changed = {
                key: {"before": str(before) if before is not None else None,
                      "after": str(after) if after is not None else None}
                for key, before, after in zip(
                    ("pack_size", "pack_unit", "pack_spec_text", "pack_spec_provenance",
                     "pack_spec_reference_id", "pack_spec_match"),
                    old, new,
                ) if before != after
            }
            (purchase.pack_size, purchase.pack_unit, purchase.pack_spec_text,
             purchase.pack_spec_provenance, purchase.pack_spec_reference_id,
             purchase.pack_spec_match) = snapshot
            PurchaseRevisionRepository(session).add(PurchaseRevision(
                purchase_id=purchase.id, action="spec_correction",
                changed_fields=json.dumps(changed, ensure_ascii=False),
                reason=clean_reason,
            ))
            session.flush()
            session.refresh(purchase)
            return PurchaseView.of(purchase)

    def void_purchase(
        self,
        purchase_id: int,
        *,
        reason: Any = None,
        session: Session | None = None,
    ) -> None:
        """作废一条采购记录（软删）。

        不硬删：步骤 05 的发票行要能追溯到它，物理删掉就只剩一个悬空的行状态。
        已作废的记录默认不出现在查询结果里，也不该参与步骤 09 的统计。

        `session` 供步骤 05 的「撤销确认」传入外层事务：作废采购记录与把发票行退回
        待确认必须共同提交，否则会出现「行退回去了、采购记录还在」这种重复记价。
        """
        clean_reason = _optional_text(
            reason, field="reason", max_length=REVISION_REASON_MAX_LENGTH
        )
        with self._database.unit_of_work(session) as session:
            purchase = self._load_purchase(session, purchase_id)
            if purchase.voided_at is not None:
                raise ConflictError(
                    f"采购记录 {purchase_id} 已经作废过了。",
                    details={"voided_at": purchase.voided_at.isoformat()},
                )
            moment = utcnow()
            purchase.voided_at = moment
            PurchaseRevisionRepository(session).add(
                PurchaseRevision(
                    purchase_id=purchase.id,
                    action=REVISION_ACTION_VOID,
                    changed_fields=json.dumps(
                        {"voided_at": {"before": None, "after": moment.isoformat()}},
                        ensure_ascii=False,
                    ),
                    reason=clean_reason,
                )
            )
            session.flush()

    # --- 内部辅助 ---

    @staticmethod
    def _validate_fields(
        *,
        line_kind: str,
        quantity: Any,
        purchase_unit: Any,
        unit_price: Any,
        line_amount: Any,
        purchase_date: Any,
        source_name: Any,
        original_description: Any,
        currency: Any,
    ) -> dict[str, Any]:
        """校验并规范化所有业务字段。新增与修改共用，于是两条路口径一致。

        `line_kind` 只影响数值的**符号**规则：调整行的数量、单价与行金额可以为负，
        且行金额不能为 0（0 元的退货/折让没有意义）。其余字段的规则两类行一样。
        """
        is_adjustment = line_kind == LINE_KIND_ADJUSTMENT
        clean_source = _optional_text(
            source_name, field="source_name", max_length=SOURCE_NAME_MAX_LENGTH
        )
        clean_description = _optional_text(
            original_description,
            field="original_description",
            max_length=DESCRIPTION_MAX_LENGTH,
        )
        clean_unit = _require_text(
            purchase_unit,
            field="purchase_unit",
            max_length=PURCHASE_UNIT_MAX_LENGTH,
        )
        clean_amount = parse_decimal(
            line_amount,
            field="line_amount",
            scale=AMOUNT_SCALE,
            # 调整行的金额必须非 0：0 元的退货或折让没有意义，放过只会留下一条
            # 既不影响对账也说不清是什么的行。
            allow_zero=not is_adjustment,
            allow_negative=is_adjustment,
        )
        return {
            "quantity": parse_decimal(
                quantity,
                field="quantity",
                scale=QUANTITY_SCALE,
                allow_zero=False,
                allow_negative=is_adjustment,
            ),
            # 单价与行金额允许为 0：赠品、促销与「买十送一」的那一行就是 0 元
            # （数量仍然必须大于 0）。是否计入步骤 09 的加权均价由那一步决定。
            "unit_price": parse_decimal(
                unit_price,
                field="unit_price",
                scale=UNIT_PRICE_SCALE,
                allow_zero=True,
                allow_negative=is_adjustment,
            ),
            "line_amount": clean_amount,
            "purchase_date": parse_purchase_date(purchase_date),
            "source_name": clean_source,
            "source_name_normalized": (
                normalize_name(clean_source) if clean_source else None
            ),
            "original_description": clean_description,
            "original_description_normalized": (
                normalize_name(clean_description) if clean_description else None
            ),
            "purchase_unit": clean_unit,
            "purchase_unit_normalized": normalize_purchase_unit(clean_unit),
            "currency": _require_choice(
                currency, field="currency", allowed=CURRENCIES
            ),
        }

    @staticmethod
    def _check_amount(
        *,
        quantity: Decimal,
        unit_price: Decimal,
        line_amount: Decimal,
        accept_amount_mismatch: bool,
    ) -> bool:
        """校验「数量 × 单价 ≈ 行金额」。返回「是否带着差额入账」。

        乘法用 `Decimal`，结果是精确值（不量化），于是差额本身也是精确的。
        """
        expected = quantity * unit_price
        difference = abs(expected - line_amount)
        if difference <= AMOUNT_TOLERANCE:
            return False
        if accept_amount_mismatch:
            return True
        raise AmountMismatchError(
            f"数量 × 单价 = {format_money(expected)}，但行金额填的是 "
            f"{format_money(line_amount)}，差 {format_money(difference)}，"
            f"超过了允许的误差 {format_money(AMOUNT_TOLERANCE)}。"
            "请对照单据核对。如果单据上的金额确实如此，可以选择按填写的行金额入账。",
            details={
                "field": "line_amount",
                "expected": format_money(expected),
                "line_amount": format_money(line_amount),
                "difference": format_money(difference),
                "tolerance": format_money(AMOUNT_TOLERANCE),
            },
        )

    @staticmethod
    def _diff(
        purchase: Purchase,
        *,
        food_item_id: int,
        clean: dict[str, Any],
        amount_mismatch: bool,
    ) -> dict[str, dict[str, str | None]]:
        """算出哪些字段变了，值一律转成字符串。

        数值以字符串入日志，不经 JSON 的浮点数中转——否则日志自己就会丢精度，
        而它恰恰是用来解释精确数字的。
        """

        def text(value: Any) -> str | None:
            if value is None:
                return None
            if isinstance(value, Decimal):
                return format_decimal(value, min_scale=2)
            if isinstance(value, date):
                return value.isoformat()
            if isinstance(value, bool):
                return "true" if value else "false"
            return str(value)

        candidates: dict[str, tuple[Any, Any]] = {
            # line_kind 不在此列：行类别不可改。退货行录成了采购行（或反之）属于
            # 录错了类别，作废重录比原地改类别清楚——原地改会让同一条记录的历史
            # 跨越两种语义，统计口径也跟着变。
            "food_item_id": (purchase.food_item_id, food_item_id),
            "purchase_date": (purchase.purchase_date, clean["purchase_date"]),
            "source_name": (purchase.source_name, clean["source_name"]),
            "original_description": (
                purchase.original_description,
                clean["original_description"],
            ),
            "quantity": (purchase.quantity, clean["quantity"]),
            "purchase_unit": (purchase.purchase_unit, clean["purchase_unit"]),
            "unit_price": (purchase.unit_price, clean["unit_price"]),
            "line_amount": (purchase.line_amount, clean["line_amount"]),
            "currency": (purchase.currency, clean["currency"]),
            "amount_mismatch": (purchase.amount_mismatch, amount_mismatch),
        }
        changed: dict[str, dict[str, str | None]] = {}
        for field, (before, after) in candidates.items():
            if before == after:
                continue
            changed[field] = {"before": text(before), "after": text(after)}
        return changed

    @staticmethod
    def _require_existing_food_item(session: Session, food_item_id: Any) -> None:
        """校验 food_item_id 的类型与存在性（不管行类别）。

        不存在时抛 400 而不是 404：被操作的资源是采购记录，食材只是请求数据里的一个
        引用，写错了属于请求不合法（与步骤 03 对 `category_id` 的处理一致）。

        查询的筛选参数也走这里——那里只有一个 id，没有「行」，谈不上行类别。
        """
        if not isinstance(food_item_id, int) or isinstance(food_item_id, bool):
            raise ValidationError(
                "food_item_id 必须是整数或 null。",
                details={"field": "food_item_id"},
            )
        if FoodItemRepository(session).get(food_item_id) is None:
            raise ValidationError(
                f"食材 {food_item_id} 不存在。", details={"field": "food_item_id"}
            )

    @staticmethod
    def _require_food_item_for_line(
        session: Session, food_item_id: Any, *, line_kind: str
    ) -> None:
        """一条记录的食材引用：**只有调整行可以不填**。

        整单折让在单据上不指向任何一种食材，强行挂到某个食材上会污染那个食材的采购
        历史。正常采购行必须指向食材——数据库那一列放宽成可空是为了能表达整单级调整，
        不是放弃这条规则，所以规则在这里强制。
        """
        if food_item_id is None:
            if line_kind == LINE_KIND_ADJUSTMENT:
                return
            raise ValidationError(
                "正常采购行必须指定 food_item_id。"
                f"不指向具体食材的整单折让请用 line_kind=\"{LINE_KIND_ADJUSTMENT}\"。",
                details={"field": "food_item_id"},
            )
        PurchaseService._require_existing_food_item(session, food_item_id)

    @staticmethod
    def _load_purchase(session: Session, purchase_id: int) -> Purchase:
        purchase = PurchaseRepository(session).get(purchase_id)
        if purchase is None:
            raise NotFoundError(f"采购记录 {purchase_id} 不存在。")
        return purchase

    @staticmethod
    def _require_limit(limit: Any) -> int:
        return require_limit(limit, max_limit=MAX_LIMIT)

    @staticmethod
    def _require_offset(offset: Any) -> int:
        return require_offset(offset)


__all__ = [
    "AMOUNT_TOLERANCE",
    "KIND_ALL",
    "LINE_KINDS",
    "LINE_KIND_ADJUSTMENT",
    "LINE_KIND_PURCHASE",
    "SEARCH_KINDS",
    "CURRENCIES",
    "DEFAULT_CURRENCY",
    "EXPENSE_REPORT_MAX_MONTHS",
    "EXPENSE_REPORT_ROW_LIMIT",
    "WEEKLY_REPORT_MAX_WEEKS",
    "WeekSpan",
    "WeeklyCostReport",
    "ExpenseCategoryRow",
    "ExpenseReport",
    "ExpenseTransactionRow",
    "TRANSACTION_KIND_BILL",
    "TRANSACTION_KIND_CREDIT",
    "ENTRY_SOURCES",
    "ENTRY_SOURCE_MANUAL",
    "ENTRY_SOURCE_INVOICE",
    "PurchasePage",
    "PurchaseRevisionView",
    "PurchaseService",
    "PurchaseView",
    "SourceInvoiceView",
    "format_decimal",
    "format_money",
    "format_quantity",
    "normalize_purchase_unit",
    "parse_decimal",
    "parse_purchase_date",
]
