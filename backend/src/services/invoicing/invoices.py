"""原始单据、审核草稿与逐行确认（步骤 05）。

本模块是 Feature 4 的核心数据流程：**上传 → 草稿 → 修改 / 匹配 → 逐行确认 → 采购
历史**。手工录入（步骤 04）、表格导入（步骤 06）与真实 OCR（步骤 08）最终都走这一套
审核与写入规则。

几条贯穿全模块的口径（决定见 docs/stru_dev.md 步骤 05）：

1. **系统从不自己把数据写进采购历史。** 唯一的入口是老板对某一行点确认，确认时调用
   步骤 04 的 `PurchaseService.create_purchase()`——同一套数值解析、同一套
   「数量 × 单价 ≈ 行金额」容差、同一套错误码。本模块不另立一份数值口径。
2. **认不出来不等于 0。** 行上的当前值全部可空；缺必填值的行**不能确认**，报错里
   列出缺哪几个字段。原始识别证据另存在 `raw_fields`，确认之后也不改动——那是单据
   事实，老板后来把数字改对了，差异由 `purchase_revisions` 解释。
3. **逐行独立。** 批量确认里一行失败不回滚其它行（`imp_notes.md` 4.7：不应因为
   一两个模糊商品而阻止其他正确商品的保存）。每行各自一个事务。
4. **重复确认两道防线。** 服务层先查「这一行有没有未作废的采购记录」给出能看懂的
   409；数据库上 `purchases` 的局部唯一索引挡并发（连点两次、两个标签页）。
5. **匹配只预填候选，不自动确认。** 「这句原始描述以前确认到哪个食材」直接查步骤 04
   的采购历史（规范化后精确命中），同来源优先、最近优先，最多给 5 个候选。确认请求
   必须显式带上选中的食材——系统猜的东西不会自己变成事实。
   步骤 10 在精确命中之后补了一层**模糊**匹配（只在精确层空手时才跑），
   并给每个候选加上 `match_reason` / `score` / `matched_description`。

**本模块不做**：真实 OCR（步骤 07 评估、步骤 08 接入；这里只调注入的识别器，当前
是明确标识的 Fake）、多页归并与图像预处理（步骤 08）、单位换算与价格统计（步骤 09）、
模糊匹配与映射记忆复用（步骤 10）、发票审批流与强制供应商 / 单号 / USD（刻意不做）。
"""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass, replace
from datetime import date, datetime
from decimal import Decimal
from typing import Any, BinaryIO, Final, Iterable, Mapping, Sequence

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from src.contracts import (
    DOCUMENT_FIELDS,
    FAKE_PROVIDER,
    FIELD_CURRENCY,
    FIELD_INVOICE_DATE,
    FIELD_INVOICE_NUMBER,
    FIELD_INVOICE_TOTAL,
    FIELD_ITEM_DESCRIPTION,
    FIELD_LINE_AMOUNT,
    FIELD_QUANTITY,
    FIELD_SUPPLIER,
    FIELD_UNIT,
    FIELD_UNIT_PRICE,
    LINE_FIELDS,
    RecognitionRequest,
    RecognitionResult,
    RecognizedField,
    RecognizedLine,
)
from src.db import Database
from src.errors import AppError, ConflictError, NotFoundError, ValidationError
from src.integrations.crosscheck import AGREEMENT_NOTE
from src.integrations.file_storage import LocalFileStorage
from src.integrations.ocr import Recognizer
from src.models import (
    AMOUNT_SCALE,
    DESCRIPTION_MAX_LENGTH,
    EXTRACTION_STATUS_QUEUED,
    EXTRACTION_STATUS_RUNNING,
    INVOICE_NUMBER_MAX_LENGTH,
    LINE_KIND_ADJUSTMENT,
    LINE_KIND_PURCHASE,
    LINE_STATUS_CONFIRMED,
    LINE_STATUS_PENDING,
    LINE_STATUS_SKIPPED,
    PURCHASE_UNIT_MAX_LENGTH,
    QUANTITY_SCALE,
    SKIP_REASON_MAX_LENGTH,
    SOURCE_NAME_MAX_LENGTH,
    UNIT_PRICE_SCALE,
    Invoice,
    InvoiceFile,
    InvoiceLine,
    PurchaseRevision,
    utcnow,
)
from src.repositories.invoicing.invoices import (
    LIST_ORDERS,
    ORDER_BY_CREATED_AT,
    UNSOURCED_KEY,
    InvoiceFileRepository,
    InvoiceLineRepository,
    InvoiceRepository,
)
from src.repositories.invoicing.extraction import ExtractionJobRepository
from src.repositories.intake.moves import IntakeMoveRepository
from src.repositories.intake.reviews import IntakeReviewRepository
from src.normalization import (
    NUMBER_FORMAT_AUTO,
    fold_width,
    normalize_date_text,
    normalize_number_text,
)
from src.repositories.catalog.ingredients import FoodItemRepository
from src.repositories.purchasing.purchases import PurchaseRepository, PurchaseRevisionRepository
from src.repositories.purchasing.prices import PackSpecRepository
from src.services.catalog import matching
from src.services.catalog.ingredients import (
    COUNTABLE_PACKAGE_UNITS,
    DEFAULT_LIMIT,
    FOOD_ITEM_BASE_UNITS,
    MAX_LIMIT,
    UNSET,
    FoodItemView,
    IngredientService,
    normalize_name,
    unit_label,
)
from src.services.purchasing.purchases import (
    AMOUNT_TOLERANCE,
    CURRENCIES,
    DEFAULT_CURRENCY,
    ENTRY_SOURCE_INVOICE,
    ENTRY_SOURCE_IMPORT,
    LINE_KINDS,
    PurchaseService,
    REVISION_ACTION_UPDATE,
    parse_decimal,
    parse_purchase_date,
    normalize_purchase_unit,
)
from src.services.shared.validation import (
    optional_text,
    require_choice,
    require_limit,
    require_offset,
    require_text,
)

logger = logging.getLogger(__name__)

# --- 口径常量 ---------------------------------------------------------------

# 允许上传的扩展名。`heic` 收下但**不识别**：iPhone 原图常常是它，保留原件是本步骤
# 的职责，解码留给步骤 08（真接上 OCR 时若厂商不吃 HEIC，再加转码依赖）。
ALLOWED_UPLOAD_EXTENSIONS: Final[tuple[str, ...]] = ("jpg", "jpeg", "png", "pdf", "heic")
RECOGNIZABLE_EXTENSIONS: Final[tuple[str, ...]] = ("jpg", "jpeg", "png", "pdf")

# 提取任务「还没结束」的两种状态怎么说给人听。错误消息是给老板看的，
# 不该出现 queued / running 这种词；原始状态另外放进 details 里给排查用。
_EXTRACTION_IN_PROGRESS: Final[dict[str, str]] = {
    EXTRACTION_STATUS_QUEUED: "还在排队等着识别",
    EXTRACTION_STATUS_RUNNING: "正在识别",
}

# 一张单据最多挂多少个文件。多页单据 + 补拍，20 个够用；给个上限是为了别让一次
# 误操作把几百个文件挂到同一张单上。
MAX_FILES_PER_INVOICE: Final[int] = 20

# 单据的整体状态。**不存列**，由各行状态算出来（见 `_invoice_status`）：
# 行状态是唯一的事实来源，再存一列就会出现两份互相打架的真相。
INVOICE_STATUS_DRAFT: Final[str] = "draft"
INVOICE_STATUS_IN_REVIEW: Final[str] = "in_review"
INVOICE_STATUS_READY: Final[str] = "ready_to_complete"
INVOICE_STATUS_COMPLETED: Final[str] = "completed"
INVOICE_STATUS_VOIDED: Final[str] = "voided"
# U01a：人点过「这不是进货单」。它与 `voided` 分开，因为**后果不同**：作废会连原件
# 和整理页上的那几页一起删，归档一个字都不删。界面上两者也不该说同一句话——
# 「删掉了」与「这不是进货单，已归档」是两件事。
INVOICE_STATUS_NOT_PURCHASE: Final[str] = "not_purchase"

# 对账结果。`not_checked` 与 `no_total` 是两种不同的「没法对」，不能都显示成 0 差额。
RECONCILIATION_NOT_CHECKED: Final[str] = "not_checked"
RECONCILIATION_NO_TOTAL: Final[str] = "no_total"
RECONCILIATION_BALANCED: Final[str] = "balanced"
RECONCILIATION_MISMATCH: Final[str] = "mismatch"

# 行匹配：最多给几个候选，以及回看多少条历史采购。200 条足够覆盖同一句描述的历史，
# 又不会在大表上扫出性能问题。
MATCH_CANDIDATE_LIMIT: Final[int] = 5
MATCH_HISTORY_LIMIT: Final[int] = 200

# 步骤 10.4 的模糊层一次最多比较多少条「描述 → 食材」映射（已按描述+食材+来源聚合，
# 所以这是**不同描述**的条数，不是采购记录条数）。
#
# ⚠️ 截断按 `MAX(purchases.id) DESC`，即**最近确认过的映射一定在里面**。
# 这条功能最容易被察觉的失败方式是「老板刚纠正过的映射，下一张单据就没用上」，
# 按别的顺序截断就会撞上它。精确命中那一层走索引、不受这个上限影响。
MATCH_MAPPING_LIMIT: Final[int] = 2000

# 确认一行必须齐备的四个值。食材另算（调整行可以没有食材）。
REQUIRED_LINE_FIELDS: Final[tuple[str, ...]] = (
    "quantity",
    "purchase_unit",
    "unit_price",
    "line_amount",
)

LINE_STATUSES_EDITABLE: Final[tuple[str, ...]] = (
    LINE_STATUS_PENDING,
    LINE_STATUS_SKIPPED,
)


# --- 上传入参 ---------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class UploadedFile:
    """一个待保存的上传文件。

    `content` 是**字节**而不是流：上传后立刻要算 `sha256` 判重，流读完就没了。
    单文件上限由配置的 `UPLOAD_MAX_BYTES` 约束，所以整份读进内存是可接受的。
    """

    content: bytes
    original_name: str
    content_type: str | None = None


# --- 只读视图 ---------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class InvoiceFileView:
    id: int
    original_name: str
    size: int
    sha256: str
    content_type: str | None
    page_order: int
    created_at: datetime

    @classmethod
    def of(cls, invoice_file: InvoiceFile) -> "InvoiceFileView":
        return cls(
            id=invoice_file.id,
            original_name=invoice_file.original_name,
            size=invoice_file.size,
            sha256=invoice_file.sha256,
            content_type=invoice_file.content_type,
            page_order=invoice_file.page_order,
            created_at=invoice_file.created_at,
        )


@dataclass(frozen=True, slots=True)
class MatchCandidateView:
    """「这句原始描述以前确认到哪个食材」的一个候选。

    `purchase_count` 与 `last_purchase_date` 是给人看的依据——老板能判断这是常买的
    那个还是偶然一次。`same_source` 为真表示同一个采购来源也对上了，这种候选排在前面：
    同一家供应商的同一句描述，几乎一定是同一样东西。

    步骤 10.4 加了两列：

    - `match_reason`：`description_exact`（05.6 那一层）/ `description_fuzzy`
      （10.4 新增）/ `supplier_history`（08.3i）。**理由必须跟着候选一起给界面**
      ——「这句描述你以前就确认成它」和「有一句**像**的描述曾经确认成它」对老板
      的下一步动作完全不同，前者可以扫一眼就过，后者必须看清楚；
    - `score`：模糊命中的相似度（精确命中是 1.0，供应商历史是 `None`——那条候选
      根本不是按文本像不像来的，给个分数会让人以为它也是比出来的）。
    - `matched_description`：模糊命中时，**命中的是历史上哪一句描述**。不给这句话，
      老板就无从判断这个候选该不该用。
    """

    food_item: FoodItemView
    purchase_count: int
    last_purchase_id: int
    last_purchase_date: date | None
    same_source: bool
    match_reason: str = matching.REASON_DESCRIPTION_EXACT
    score: float | None = 1.0
    matched_description: str | None = None


@dataclass(frozen=True, slots=True)
class InvoiceLineView:
    """一行的只读快照。

    数值保持 `Decimal`，由 API 层转成字符串（与步骤 04 一致，不经 float）。
    `missing_fields` 是「还差什么才能确认」，`match_candidates` 只在详情视图里算
    （列表页逐行查历史会变成 N+1，而列表页也用不到它）。

    `food_item_match` 是步骤 10.C 留下的**痕迹**：这一格的食材是怎么来的，
    或者为什么没能自动来。三种 `reason`——

    - `description_exact`：老板确认过的那句描述又出现了，直接选中；
    - `keyword_exact` / `keyword_created`：关键词命中食材库 / 按关键词自动建了一条；
    - `needs_base_unit`：关键词剥出来了，但**单位归一不出来所以没有建**。
      这一条带着 `suggested_name` / `suggested_name_zh` / `suggested_category_id`,
      界面据此把新建表单预填好、光标落在基础单位那一格。

    ⚠️ 没有这一列的话，「为什么这一行自动选好了、那一行没有」在界面上完全看不出来。
    """

    id: int
    line_no: int
    status: str
    skip_reason: str | None
    line_kind: str
    food_item: FoodItemView | None
    description: str | None
    quantity: Decimal | None
    purchase_unit: str | None
    # 采购单位原文归一到单位目录的 token（`CS` → `case`、`lbs.` → `lb`），
    # 认不出就是 `None`。**派生值，不落列**（2026-12-17，第 7 次网页端 UX）：
    # 界面要把「原件上写的是 pacs」和「你选的是哪一个」分开摆，而前端自己拿
    # `aliases` 做字符串相等比较认不出 `lbs.` 这类带标点的写法——归一逻辑只有
    # 一个 owner（`normalize_purchase_unit`），不在前端抄第二份。
    purchase_unit_token: str | None
    unit_price: Decimal | None
    line_amount: Decimal | None
    purchase_date: date | None
    source_name: str | None
    currency: str | None
    raw_fields: dict[str, Any] | None
    review_issues: tuple[dict[str, Any], ...]
    food_item_match: dict[str, Any] | None
    page: int | None
    version: int
    confirmed_at: datetime | None
    purchase_id: int | None
    missing_fields: tuple[str, ...]
    match_candidates: tuple[MatchCandidateView, ...]
    amount_check: "RowAmountCheck"
    unit_price_from_amount: Decimal | None
    created_at: datetime
    updated_at: datetime

    @classmethod
    def of(
        cls,
        line: InvoiceLine,
        *,
        candidates: tuple[MatchCandidateView, ...] = (),
    ) -> "InvoiceLineView":
        active = _active_purchase(line)
        return cls(
            id=line.id,
            line_no=line.line_no,
            status=line.status,
            skip_reason=line.skip_reason,
            line_kind=line.line_kind,
            food_item=(
                FoodItemView.of(line.food_item) if line.food_item is not None else None
            ),
            description=line.description,
            quantity=line.quantity,
            purchase_unit=line.purchase_unit,
            purchase_unit_token=normalize_purchase_unit(line.purchase_unit or ""),
            unit_price=line.unit_price,
            line_amount=line.line_amount,
            purchase_date=line.purchase_date,
            source_name=line.source_name,
            currency=line.currency,
            raw_fields=json.loads(line.raw_fields) if line.raw_fields else None,
            review_issues=tuple(_review_metadata(line).get("issues", [])),
            food_item_match=_review_metadata(line).get("food_item_match"),
            page=line.page,
            version=line.version,
            confirmed_at=line.confirmed_at,
            purchase_id=active.id if active is not None else None,
            missing_fields=_missing_fields(line, food_item_id=line.food_item_id),
            match_candidates=candidates,
            amount_check=RowAmountCheck.of(line),
            unit_price_from_amount=_unit_price_from_amount(line),
            created_at=line.created_at,
            updated_at=line.updated_at,
        )


def _unit_price_from_amount(line: InvoiceLine) -> Decimal | None:
    """纸上没印单价时，用 `金额 ÷ 数量` 算出来的单价**候选**（2026-12-07 用户决定）。

    真发票一般单价与数量都印；没印单价的那种多半是数量为 1（R01 第 1 行就是：
    数量 1、金额 60，纸上没有单价那一格）。那种行以前只能让人把金额再敲一遍。

    ⚠️ **它是候选，不是放行。** `_released_cells()` 填的是**纸面读数**，纸上有，
    算术只是复核；这个值纸面上一个字都没有，是系统算的。所以它不进草稿——界面
    把它当 `suggestion` 显示成灰字，人点过「此数据正确」才落下去。进价格历史的
    每一个单价仍然是人点头过的。

    ⚠️ **除不尽就不给，而且这一步不许量化、不许留容差。** 量化到
    `UNIT_PRICE_SCALE` 之后乘回数量，必须**精确**等于纸面金额。
    `60 ÷ 7 = 8.5714` 乘回去是 `59.9998`：给出去就等于由系统亲手造一行
    「数量 × 单价 ≠ 金额」，而那正是 U14 要当场喊出来的错。
    ⚠️ 乘回去之后**再 quantize 一次就白检查了**——`59.9998` 四舍五入到分正好是
    `60.00`，于是除不尽的行全部通过。这一条是实跑测试撞出来的，不是看代码看出来的。

    ⚠️ **不落列**，每次读单据重算，与 `RowAmountCheck`、标准化价格同一条。
    """
    quantity, amount = line.quantity, line.line_amount
    if line.unit_price is not None or quantity is None or amount is None:
        return None
    # 录入那一层已经不收 0 和负数（`parse_decimal`），这里仍然自己挡一次：
    # 这个函数不该靠调用方的校验才不会把一个除零崩在读单据的路上。
    if quantity <= 0:
        return None
    price = (amount / quantity).quantize(Decimal(1).scaleb(-UNIT_PRICE_SCALE))
    if price * quantity != amount:
        return None
    return price


@dataclass(frozen=True, slots=True)
class RowAmountCheck:
    """这一行自己的 `数量 × 单价 ≈ 金额` 对不对得上。**派生值，不落列。**

    `status` 三种：

    - `unknown`：三个数里有一个还空着，算不了。**不是「没问题」**，界面别说它对。
    - `balanced`：算得平。
    - `mismatch`：差额超过 `AMOUNT_TOLERANCE`，`expected` / `difference` 写出来。

    ⚠️ **这条算术在 2026-12-07 之前就已经在算了，只是结果被丢掉了一半。**
    `_released_cells()` 每次读单据都算同一个乘法，算得平就放行那两格、算不平
    `continue`——于是「这一行对不平」这件事**算出来了却没有任何地方显示**，
    人要一直填到最后点入账，才在 `create_purchase` 里撞上一个 400。
    入账收口到整张单据之后那更难受：一张单填完了才告诉你第 3 行有问题。

    ⚠️ **它不是 `review_issues`。** 那些是提取时记下来、PATCH 掉才消失的问题，
    而这一条是**现在这三个数算出来的**：人把金额改对，它自己就没了，没有任何
    状态要清。所以它跟「标准化价格不落列」同一条——落一列回填就会出现
    「列里存着旧结论，而它看起来仍然像个可信的判断」。

    ⚠️ **它也不改 `_line_stage()`。** 对不平的行仍然算 `READY`：能不能入账是
    `create_purchase` 的闸门（没有 `accept_amount_mismatch` 就是 400），
    **「要不要让人先看一眼」是界面的判断**，写在界面上，不写进这里——
    与「识别层不做业务判断」同一条。
    """

    status: str
    expected: Decimal | None
    difference: Decimal | None
    tolerance: Decimal

    @classmethod
    def of(cls, line: InvoiceLine) -> "RowAmountCheck":
        quantity, price, amount = line.quantity, line.unit_price, line.line_amount
        if quantity is None or price is None or amount is None:
            return cls(status="unknown", expected=None, difference=None,
                       tolerance=AMOUNT_TOLERANCE)
        expected = (quantity * price).quantize(Decimal(1).scaleb(-AMOUNT_SCALE))
        difference = expected - amount
        return cls(
            status="balanced" if abs(difference) <= AMOUNT_TOLERANCE else "mismatch",
            expected=expected, difference=difference, tolerance=AMOUNT_TOLERANCE,
        )


@dataclass(frozen=True, slots=True)
class CategoryTotal:
    """收口面板上的一格：这张单据里某一类食材花了多少钱（步骤 10.A）。

    金额口径沿用 `_reconciliation()` 现成的那一条——**以采购记录上的金额为准**
    （那是真正入账的数字，校验过、必要时老板显式确认过），不拿行上的值重算。
    """

    category_id: int | None
    name: str
    name_zh: str | None
    line_count: int
    amount: Decimal


@dataclass(frozen=True, slots=True)
class ReconciliationView:
    """整单对账结果。

    只有所有行都 `confirmed` 或 `skipped` 之后才真的比总额；还有待确认行时
    `status` 是 `not_checked`，单据总额没识别出来时是 `no_total`——这两种「没法对」
    必须和「对上了」分得开，否则界面上会显示成 0 差额，看起来像核对过了。

    差额超过容差也**只是提示**：它不阻止确认任何一行，也不阻止把单据标成完成。
    容差沿用步骤 04 的 `AMOUNT_TOLERANCE`，不另立阈值。
    """

    status: str
    invoice_total: Decimal | None
    confirmed_amount: Decimal | None
    difference: Decimal | None
    tolerance: Decimal
    line_count: int
    pending_count: int
    confirmed_count: int
    skipped_count: int
    by_category: tuple[CategoryTotal, ...] = ()
    """这张单据按分类摊开的金额（步骤 10.A），金额从大到小。

    **它是「让老板理解分类在干什么」的主力**：解释一个字段最有效的方式不是加说明
    文字，是把它的产物摆在旁边。他审完最后一行点「完成单据」，30 秒后就看见自己
    那几次点击变成了一张看得懂的账。

    ⚠️ 它同时是**分类粒度的验收尺子**：分类一旦变得过细，这个面板就退化成行列表
    的重印，它的全部价值（把 15 行压成 4 个数）归零。
    """

    adjustment_total: CategoryTotal | None = None
    """⚠️ **`adjustment` 行单列一桶，不混进任何分类**——与步骤 09 的价格统计同一条
    口径：运费与整单折让不是某一类食材的成本。摆成独立字段而不是 `by_category`
    里的一行，是为了让界面**不可能**把它和分类加在一起。"""

    notes: tuple[str, ...] = ()
    """必须跟着数字一起读的话（同步骤 09 的统计响应）。"""


@dataclass(frozen=True, slots=True)
class InvoiceView:
    """一张单据的只读快照。`status` 是派生值，见 `_invoice_status`。"""

    id: int
    status: str
    source_name: str | None
    #: 分组用的来源键（规范化来源名，没填来源时是 `UNSOURCED_KEY`）。
    #: 界面按商家排序时拿它分组，才不会把 `Costco` 与 `COSTCO` 排成两段。
    source_key: str
    invoice_number: str | None
    invoice_date: date | None
    currency: str | None
    invoice_total: Decimal | None
    recognition_provider: str | None
    recognition_is_fake: bool | None
    recognized_at: datetime | None
    raw_document_fields: dict[str, Any] | None
    header_reviewed_fields: tuple[str, ...]
    completed_at: datetime | None
    voided_at: datetime | None
    not_purchase_at: datetime | None
    uploaded_at: datetime
    updated_at: datetime
    files: tuple[InvoiceFileView, ...]
    lines: tuple[InvoiceLineView, ...]
    reconciliation: ReconciliationView
    page_check: PageCheckView
    """U02：放行之前的整页对账。与 `reconciliation` 不是一回事——那一个比的是
    **入账之后的采购记录**，来得太晚，救不回逐格确认的那一百多次点击。"""
    purchase_doc_hint: PurchaseDocHintView | None
    """U01b：可疑时那一句「本页可能不是进货单，请核实」，不可疑时是 None。"""
    possible_duplicate_invoice_ids: tuple[int, ...]
    entry_source: str
    import_metadata: dict[str, Any] | None
    intake_sources: tuple[dict[str, Any], ...] = ()


@dataclass(frozen=True, slots=True)
class InvoicePage:
    items: tuple[InvoiceView, ...]
    total: int
    limit: int
    offset: int


@dataclass(frozen=True, slots=True)
class ConfirmOption:
    """确认一行时的逐行选项。

    `food_item_id` 为 `UNSET` 表示「用行上已有的食材」；`new_food_item` 是当场新建
    （只要名称、分类与基础单位），两者只能给一个。`version` 给了就做乐观锁检查。
    """

    line_id: int
    version: int | None = None
    food_item_id: Any = UNSET
    new_food_item: Mapping[str, Any] | None = None
    accept_amount_mismatch: bool = False
    pack_spec: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class ConfirmResult:
    """确认一行的结果。失败的行带着自己的错误码回来，不影响其它行。"""

    line_id: int
    ok: bool
    purchase_id: int | None = None
    error_code: str | None = None
    error_message: str | None = None
    error_details: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class ConfirmOutcome:
    """一次批量确认的整体结果，连同确认之后的单据快照。"""

    results: tuple[ConfirmResult, ...]
    invoice: InvoiceView

    @property
    def confirmed_count(self) -> int:
        return sum(1 for result in self.results if result.ok)

    @property
    def failed_count(self) -> int:
        return sum(1 for result in self.results if not result.ok)


# --- 模块级辅助 -------------------------------------------------------------


def _filter_date(value: Any, *, field: str) -> date | None:
    """解析列表筛选用的日历日。空值表示「这一端不限」。

    与录入用的 `parse_purchase_date` 分开，是因为两者该拦的东西不一样：录入时
    拦住未来日期能挡下敲错的年份；**筛选**时拦住它反而会让「这个月」用不了——
    今天是月中时，这个月的区间末端本来就在未来。筛出 0 条是无害的，拦下来却是
    一个没法解释给用户听的报错。
    """
    if value is None:
        return None
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if not isinstance(value, str):
        raise ValidationError(
            f"{field} 必须是 YYYY-MM-DD 形式的字符串。", details={"field": field}
        )
    text = value.strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text)
    except ValueError as exc:
        raise ValidationError(
            f"{field} 必须是 YYYY-MM-DD 形式的日历日（收到 {text!r}）。",
            details={"field": field},
        ) from exc


def _expire_collections(session: Session, invoice: Invoice) -> None:
    """让 `files` / `lines` 下次访问时重新查库。

    这两个集合是带 `selectinload` 查出来的，已经"加载过"了；新行是带外键直接插的，
    不会自动出现在集合里。不作废它们的话，刚上传的文件在同一次响应里看不见——
    而那正是前端拿来刷新界面的那份数据。
    """
    session.expire(invoice, ["files", "lines"])


def _active_purchase(line: InvoiceLine):
    """这一行当前有效（未作废）的那条采购记录。

    撤销确认是把采购记录软删，所以一行可能挂着若干已作废的旧记录；有效的最多一条，
    由 `purchases` 上的局部唯一索引保证。
    """
    for purchase in line.purchases:
        if purchase.voided_at is None:
            return purchase
    return None


def _unit_unrecognized(line: InvoiceLine) -> bool:
    """采购单位填了，但单位目录里没有这个写法。

    采购行才判：调整行（运费 / 折让）没有单位这一说。
    """
    return (
        line.line_kind == LINE_KIND_PURCHASE
        and line.purchase_unit is not None
        and normalize_purchase_unit(line.purchase_unit) is None
    )


def _missing_fields(line: InvoiceLine, *, food_item_id: int | None) -> tuple[str, ...]:
    """确认这一行还缺哪些值。

    未识别的数值**不补 0**，所以这些格子就是空的；缺什么必须说清楚，否则老板只会
    看到一句「不能确认」。正常采购行还必须有食材；调整行（退货 / 折让 / 整单让价）
    可以没有。

    ⚠️ **填了、但单位目录里没有这个写法，也算缺**（2026-12-17 用户拍板，第 7 次
    网页端 UX）。原件上写 `pacs`、`件/2` 这类写法时，这一行照样存得下去，错要等到
    价格那一页才说「采购单位 'pacs' 既不是计量单位也不是包装单位」——**错在填表那
    一刻，提示在几步之后的另一页**。现在采购单位改成从目录里选，这里把闸门挪到
    入库之前：原文仍然原样留在 `purchase_unit` 上作为证据，界面把它印在那一格旁边，
    由人从目录里挑一个对应单位。用的是同一个字段名 `purchase_unit`，所以填表页上
    现成的「这一格还缺」提示位置不用另开一处。
    """
    missing = [
        name for name in REQUIRED_LINE_FIELDS if getattr(line, name) is None
    ]
    if _unit_unrecognized(line):
        missing.append("purchase_unit")
    if line.line_kind == LINE_KIND_PURCHASE and food_item_id is None:
        missing.append("food_item_id")
    return tuple(missing)


def _invoice_status(invoice: Invoice) -> str:
    """单据的整体状态，由各行状态派生。

    - `voided`：整张单据作废；
    - `draft`：一行都还没处理（或者还没有任何行）；
    - `in_review`：处理了一部分，还有待确认的行；
    - `ready_to_complete`：所有行都已确认或跳过，但老板还没做收口确认；
    - `completed`：老板点过「完成」。

    `ready_to_complete` 与 `completed` 分开，是因为那一次点击是**漏行唯一会被拦住
    的时刻**：识别少读了一整行，各行之和与单据总额对不上能抓到一部分，但手写单常常
    连总额都没有，那时只剩人眼这一关。
    """
    if invoice.voided_at is not None:
        return INVOICE_STATUS_VOIDED
    # U01a：归档排在 `completed` 之前。一张**所有行都跳过之后收了口**的单据后来被
    # 判成「不是进货单」时，两个时刻都在库里；界面要说的是后一句。撤销归档之后
    # 它原样回到 `completed`，没有任何东西被覆盖。
    if invoice.not_purchase_at is not None:
        return INVOICE_STATUS_NOT_PURCHASE
    if invoice.completed_at is not None:
        return INVOICE_STATUS_COMPLETED
    lines = invoice.lines
    if not lines:
        return INVOICE_STATUS_DRAFT
    pending = sum(1 for line in lines if line.status == LINE_STATUS_PENDING)
    if pending == 0:
        return INVOICE_STATUS_READY
    if pending == len(lines):
        return INVOICE_STATUS_DRAFT
    return INVOICE_STATUS_IN_REVIEW


def _review_metadata(line: InvoiceLine) -> dict:
    return json.loads(line.review_metadata) if line.review_metadata else {}


def _intake_pack_decision(line: InvoiceLine, source_name: str | None) -> dict | None:
    """Reuse the package choice made while creating this ingredient, if the draft still matches."""
    from src.services.catalog.units import canonical_packaging_unit

    saved = _review_metadata(line).get("intake_pack_spec") or {}
    decision = saved.get("decision")
    if not isinstance(decision, dict) or line.food_item_id != saved.get("food_item_id"):
        return None
    if normalize_name(line.description or "") != saved.get("description_normalized"):
        return None
    if normalize_name(source_name or "") != saved.get("source_name_normalized"):
        return None
    if canonical_packaging_unit(line.purchase_unit) != saved.get("purchase_unit"):
        return None
    return decision


def _inherited(line: InvoiceLine, invoice: Invoice, field: str):
    # 表格中明确写过的值（包括异常值后来被人工清空）不回退成另一个日期或币种。
    if field in _review_metadata(line).get("overrides", []):
        return getattr(line, field)
    header_field = "invoice_date" if field == "purchase_date" else field
    return getattr(line, field) or getattr(invoice, header_field)


# --- U03：入库前的食材页 -----------------------------------------------------
#
# **现在的样子**：食材是确认一行的前置条件，于是员工在逐行核对数字的中途被要求做
# 一件完全不同的事——给一个新食材挑分类。
#
# **改成**：行数据定稿 → 草稿定稿（**还没进采购历史**）→ 整批数据都定稿后，入库前
# 单独一页，只列**初次入库**的食材，人在这一页建食材、选分类 → 挂上食材的那一下
# 才写 `purchases`。
#
# **「初次入库」的判据**：`purchases.original_description_normalized` 上的**精确
# 命中**（索引已在）。命中 → 食材已知，人不需要做任何决定；没命中 → 进这一页。
# ⚠️ 判据是**采购历史**，不是「这一行有没有 food_item_id」：10.C 会按关键词自动
# 建一条食材，那是系统猜的，不是人确认过的事实。把自动建的那条当成「已知」，
# 就等于让一次猜测绕过这一页——而这一页存在的唯一理由就是让人看它一眼。
# 自动建的那条仍然有用：它是这一页上的**预填**。
#
# **这条判据随使用次数单调递减**：第一周每张单可能 5—8 个新描述，一个月后同一家
# 供应商的单基本全部命中，那一页是空的，员工直接点保存。
#
# ⚠️ **不建新表。** 「这条描述以前确认到哪个食材」从采购历史派生，与 M07「三样记忆
# 只有一样落表」同源。「数据定稿但未入库」也是**派生**的，见 `_line_stage()`。

LINE_STAGE_SKIPPED: Final[str] = "skipped"
LINE_STAGE_BOOKED: Final[str] = "booked"
LINE_STAGE_INCOMPLETE: Final[str] = "incomplete"
"""数字还没齐，或者还挂着一条拦路的待核对问题。"""
LINE_STAGE_NEEDS_FOOD_ITEM: Final[str] = "needs_food_item"
"""数据定稿了，但这句描述是**初次入库**——等人在食材页上确认挂到哪个食材。"""
LINE_STAGE_READY: Final[str] = "ready"
"""数据定稿、食材已知，这一行不需要人再做任何决定，可以直接入库。"""


FOOD_ITEM_FROM_INTAKE_PAGE: Final[str] = "intake_page"
"""`review_metadata.food_item_match.reason` 的一个取值：**人在食材页上点的**。

它存在的理由是一个时序问题：人在这一页上给一句初次入库的描述挂上食材之后，
采购历史里**仍然没有**这句描述（`purchases` 要等入库那一下才写）。只看历史命中，
这一行就永远停在「待建食材」上，入不了库。所以人点过的那一下要留个记号——
记号落在 10.C 已经在用的那个地方，不另开列。"""


def _food_item_settled(line: InvoiceLine, *, history_food_item_id: int | None) -> bool:
    """这一行的食材算不算「定了」——定了就不必上食材页。

    三条，任一成立即可：

    1. **采购历史上精确命中过这句描述，而且只命中一个食材**。U03 的原话是
       「命中 → 食材已知，**人不需要做任何决定**，这一行直接入库」，所以这一条
       不要求这一行已经挂上了那条食材——挂上去的那一下由 `_ready_options` 在
       入库时补（见那里的说明）。
       ⚠️ 一句描述历史上指向过**不止一个**食材时 `history_food_item_id` 是 None
       （05.6 的「只排序、不猜」），那时人必须在这一页上点一下。
    2. **人在这一页上点过**（`FOOD_ITEM_FROM_INTAKE_PAGE`）。
    3. 行上挂着食材，而且历史也命中到同一条。

    ⚠️ **「这一行有没有 food_item_id」本身不算判据**：10.C 会按关键词自动建一条
    食材，那是系统猜的，不是人确认过的事实——那一条只能当这一页上的预填。
    """
    match = _review_metadata(line).get("food_item_match") or {}
    if line.food_item_id is not None and match.get("reason") == FOOD_ITEM_FROM_INTAKE_PAGE:
        # ⚠️ **人点过的那一下排在历史前面。** 历史是老板以前的决定，这一页上的
        # 点击是他刚做的决定；让历史压过它，就等于把一次纠正悄悄撤销。
        return True
    if history_food_item_id is not None:
        return line.food_item_id is None or line.food_item_id == history_food_item_id
    return False


def _history_food_item_id(purchases: PurchaseRepository, description: str | None) -> int | None:
    """这句描述以前**唯一**确认到过的那个食材；没命中或指向多个都返回 None。

    与 `extraction._lookup_by_description` 同一条规则（05.6「只排序、不猜」），
    但那边读的是草稿写入那一刻、这边读的是入库那一刻——两次之间老板可能刚纠正过
    一条映射，而**最近纠正过的映射下一张单据就用不上**正是这条功能最容易被察觉的
    失败方式。
    """
    normalized = normalize_name(description or "")
    if not normalized:
        return None
    rows = purchases.description_history(normalized, limit=MATCH_HISTORY_LIMIT)
    found = {row.food_item_id for row in rows}
    return next(iter(found)) if len(found) == 1 else None


def _line_stage(line: InvoiceLine, *, history_food_item_id: int | None) -> str:
    """这一行走到哪一步了。**全部派生，没有新增列**。

    `invoice_lines` 上已经有的三个状态（pending / confirmed / skipped）加上
    「四个必填值齐不齐」「还有没有拦路的待核对问题」，正好表达得出 U03 需要的
    那个中间态：**数据定稿但未入库** = `pending` + 必填值齐 + 没有拦路问题。
    所以本次更新**不加列**。

    ⚠️ 「人看过没有」**不单独记**，理由是这一步的设计本身：真正产生事实的那一下
    是食材页上的入库，而**初次入库的描述一定会在那一页上被看到**；已经命中历史的
    描述按 U03 的决定「人不需要做任何决定」。再记一个「看过了」的标记，就是给一个
    没有人会去维护的状态找位置。
    """
    if line.status == LINE_STATUS_SKIPPED:
        return LINE_STAGE_SKIPPED
    if line.status == LINE_STATUS_CONFIRMED or _active_purchase(line) is not None:
        return LINE_STAGE_BOOKED
    if (any(getattr(line, name) is None for name in REQUIRED_LINE_FIELDS)
            or _unit_unrecognized(line)):
        return LINE_STAGE_INCOMPLETE
    if _review_metadata(line).get("issues"):
        # 这些问题在 `_confirm_one` 里本来就会拦住入账，所以这一行还没定稿。
        return LINE_STAGE_INCOMPLETE
    if line.line_kind == LINE_KIND_ADJUSTMENT:
        # 运费 / 折让没有食材，也不需要这一页。
        return LINE_STAGE_READY
    return (
        LINE_STAGE_READY
        if _food_item_settled(line, history_food_item_id=history_food_item_id)
        else LINE_STAGE_NEEDS_FOOD_ITEM
    )


@dataclass(frozen=True, slots=True)
class FoodItemIntakeEntry:
    """食材页上的一条：一句**初次入库**的商品描述。

    ⚠️ **按规范化描述去重，整批一页**（2026-12-05 已定），不按单据、不按供应商
    分页。R04 的「Frozen Tofu Puffs 10BAGx908G/CTN」与「油豆泡 908gx10袋/箱」是
    同一行的中英两列，去重后只问一次。
    """

    description: str
    description_normalized: str
    suggested_name: str
    suggested_name_zh: str | None
    line_count: int
    invoice_ids: tuple[int, ...]
    line_ids: tuple[int, ...]
    food_item: FoodItemView | None
    """当前挂着的食材。它可能是 10.C 按关键词**自动建**的那一条——所以这一页要
    让人看一眼，而不是直接入库。"""
    food_item_match: dict | None
    """这个食材是怎么来的（10.C 记的那一条），界面据此说明来历。"""
    purchase_unit: str | None
    source_name: str | None
    candidates: tuple[MatchCandidateView, ...]
    """挂到**已有**食材的候选。⚠️ 候选永远只是候选：挂哪一条由人点。"""


@dataclass(frozen=True, slots=True)
class FoodItemIntakeView:
    """入库前那一页。

    ⚠️ **这一页不阻断**：`ready_line_count` 那些行照常入库，`entries` 里的那些
    挂「待建食材」，不进价格历史。
    """

    entries: tuple[FoodItemIntakeEntry, ...]
    selected_entries: tuple[FoodItemIntakeEntry, ...]
    """这次入库前已由人选定的描述，供重新打开页面时恢复选中态。"""
    invoice_ids: tuple[int, ...]
    ready_line_count: int
    ready_lines: tuple[dict[str, Any], ...]
    needs_food_item_line_count: int
    incomplete_line_count: int
    booked_line_count: int
    notes: tuple[str, ...]



# --- U01b：「这可能不是进货单」那一句提示 -------------------------------------
#
# ⚠️ **只提示，不折叠、不跳过、不自动归档。** 员工看到提示，要么继续填，要么点
# U01a 那个按钮归档。判断权始终在人手里——判断题提示词没有经过步骤 07 那轮评测，
# 模型答错是可能的，而它的产出只是一句话，答错最多让人多看一眼。

HINT_MONEY_DIRECTION: Final[str] = "money_direction"
HINT_GOODS_KIND: Final[str] = "goods_kind"
HINT_NO_LINES_NO_AMOUNT: Final[str] = "no_lines_no_amount"
"""不要模型的硬判据：读完了，纸上既没有商品行也没有金额。样本 R06（废油回收单）
就是这一张——它连 `goods_kind` 都不必问。"""


@dataclass(frozen=True, slots=True)
class PurchaseDocHintView:
    """「本页可能不是进货单，请核实」。只有**可疑**时才存在。"""

    message: str
    reasons: tuple[str, ...]
    details: tuple[str, ...]
    money_direction: str | None
    goods_kind: str | None
    evidence: str | None


def _purchase_doc_hint(
    invoice: Invoice, check: PageCheckView
) -> PurchaseDocHintView | None:
    """两个来源合成一句提示：U01b 的判断题，加一条不要模型的硬判据。"""
    header = (
        json.loads(invoice.raw_document_fields) if invoice.raw_document_fields else {}
    )
    answer = header.get("purchase_doc") if isinstance(header, dict) else None
    answer = answer if isinstance(answer, dict) else {}
    direction = answer.get("money_direction")
    goods = answer.get("goods_kind")
    evidence = answer.get("evidence")

    reasons: list[str] = []
    details: list[str] = []
    if direction == "we_receive":
        reasons.append(HINT_MONEY_DIRECTION)
        details.append("这张纸上的钱看起来是别人付给我们的，不是我们付出去的。")
    if goods == "prepared_food":
        reasons.append(HINT_GOODS_KIND)
        details.append("纸上列的像是做好的菜，不是原料与物料。")
    # ⚠️ 硬判据要等识别跑完才算数：还没读过的单据也是 0 行 0 金额，那是「没读」，
    # 不是「纸上什么也没有」——M05 的 `recognition_status` 分的也是这两件事。
    if (
        invoice.recognized_at is not None
        and check.counted_lines == 0
        and check.paper_total is None
    ):
        reasons.append(HINT_NO_LINES_NO_AMOUNT)
        details.append("这张纸上既没有读出商品行，也没有读出金额。")
    if not reasons:
        return None
    return PurchaseDocHintView(
        message="本页可能不是进货单，请核实",
        reasons=tuple(reasons),
        details=tuple(details),
        money_direction=direction if isinstance(direction, str) else None,
        goods_kind=goods if isinstance(goods, str) else None,
        evidence=evidence if isinstance(evidence, str) else None,
    )


# --- U02：放行之前的整页对账 -------------------------------------------------
#
# `_reconciliation()`（下面那一个）比的是**采购记录上的金额**，而且只在所有行都
# confirmed / skipped 之后才真的比——它是**收口报告**，回答「入账的数字和纸面对得上
# 吗」。本节这一个比的是**草稿值与纸面原文**，在提取结束那一刻就成立，回答的是另一个
# 问题：「模型读出来的这些数字，有没有本地可复核的落地证据」。
#
# ⚠️ **两者都要留着，不是一个取代另一个。** 删掉收口那一个就等于删掉「漏了一整行」
# 唯一会被拦住的时刻（见 `_invoice_status` 的说明）；而收口那一个来得太晚，救不回
# 逐格确认的那一百多次点击。
#
# **为什么这是「默认相信识别结果」的前提。** 步骤 07 实测手写件中文商品名跨模型
# 分歧率 96.0%、数字 66.9%，而且模型读不出来时会**编造**，编造出来的值看起来和
# 真值一样；同一轮里「问模型有没有把握」的每一种手段都被实测否决了。所以能用的
# 判据只有一条：**这个值有没有本地可复核的落地证据**。整页对账就是那条证据——
# 第二批 8 张真实单据里能用的 6 张上，各行金额之和 = 纸面总额，6/6 分毫不差。
#
# ⚠️ **纸面总额必须来自纸面。** `CONTENT_PROMPT` 第 4 条禁止模型把各行相加填进
# `invoice_total`，这条规则是本节成立的**前提**，放宽它对账就变成拿一个数跟它自己比。
# ⚠️ **对账抓不到「模型把各行与总额一起改成自洽」的编造**，样本 R08（外卖平台出餐单）
# 就是那个形状：203.40 + 18.04 = 221.44 完美自洽，整页对账照样通过。它归 U01 管，
# 不归这里管——两道闸门各管各的，不互相兜底。

PAGE_CHECK_BALANCED: Final[str] = "balanced"
PAGE_CHECK_MISMATCH: Final[str] = "mismatch"
PAGE_CHECK_NO_TOTAL: Final[str] = "no_total"
"""纸面上没有总额（或者没读出来）。**不是 0 差额**，是没法对。"""
PAGE_CHECK_NO_LINES: Final[str] = "no_lines"
"""没有参与对账的行。"""

LOCATED_ROW_ARITHMETIC: Final[str] = "row_arithmetic"
LOCATED_ONLY_BLANK: Final[str] = "only_blank"
LOCATED_EXTRA_LINE: Final[str] = "extra_line"

RELEASED_PAGE_TOTAL: Final[str] = "page_total"
RELEASED_MODEL_AGREEMENT: Final[str] = "model_agreement"
"""第三条放行依据：**两个模型逐字读出同一个值**（`crosscheck.AGREEMENT_NOTE`）。

⚠️ 它与前两条的差别是**证据的种类**，所以闸门也不一样：前两条是本地算术，
只在纸面有总额且对得平时成立；这一条是提取结束那一刻就定下的事实，与这一页对不
对得平无关。见 `_agreed_cells()`。
"""

TOTAL_FROM_HEADER: Final[str] = "header"
TOTAL_FROM_PAPER_TEXT: Final[str] = "paper_text"


@dataclass(frozen=True, slots=True)
class ReleasedCell:
    """一格被放行的读数：纸面原文、落进草稿的值，以及放行的依据。

    `basis` 三种，**依据的种类不同，闸门也不同**：

    1. `page_total`——整页对账过了（金额）。
    2. `row_arithmetic`——这一行自己的 数量 × 单价 = 金额 也算得平（数量、单价）。
       1 与 2 都是本地算术，只在 `status == balanced` 时给。R01 第 2 行正是靠这
       两条同时指向 35 的。
    3. `model_agreement`——两个模型读出同一个值（行内五格）。它背后没有算术，
       所以**不跟着整页对账一起关**：那个事实在提取结束那一刻就定了。

    ⚠️ `value` 可能是文本或 Decimal；`basis` 记录证据，不表示值的类型。
    """

    line_id: int
    line_no: int
    field: str
    value: Decimal | str
    raw_text: str
    basis: str


@dataclass(frozen=True, slots=True)
class LocatedCell:
    """差额定位到的那一格。

    ⚠️ **只在单格可解释时才有值**：存在**唯一**一格，改掉它就对平。多格同时错、
    或者无唯一解时这里是 None，界面只标整页。不划这条线，定位算法会在多错的单子上
    给出一个看起来很确定的错误答案——那比不定位更糟。
    """

    line_id: int
    line_no: int
    field: str
    current: Decimal | None
    suggested: Decimal | None
    reason: str
    message: str


@dataclass(frozen=True, slots=True)
class PageCheckView:
    """提取结束那一刻的整页对账（U02）。

    它是**派生值**，每次读单据时重算，不落列——与「标准化价格不落列」同一条：
    人改掉一格之后对账结果必须立刻跟着变，落一列回填就会出现「列里存着旧结论，
    而它看起来仍然像个可信的判断」。
    """

    status: str
    paper_total: Decimal | None
    paper_total_source: str | None
    line_total: Decimal | None
    difference: Decimal | None
    tolerance: Decimal
    counted_lines: int
    unreadable_lines: int
    """金额既没填、纸面原文也解析不出来的行数。≥2 时**不给差额**：拿一个少算了
    两格的和去报差额，看起来像一个具体的错误。"""
    released: tuple[ReleasedCell, ...]
    """算术放行只在对平时给；双模型一致的行内读数与整页对账结果无关。"""
    located: LocatedCell | None
    notes: tuple[str, ...]


def _paper_number(raw_fields: dict | None, field: str) -> tuple[Decimal | None, str | None]:
    """从原始识别证据里取一个数值格的（解析值, 原文）。

    只认 `recognized` 的格子：`unreadable` 与 `missing` 本来就没有值，
    而把破折号之类的原文硬解析成数字正是 `normalization` 明确拒绝的事。
    """
    found = (raw_fields or {}).get(field)
    if not isinstance(found, dict) or found.get("status") != "recognized":
        return None, None
    raw = found.get("raw_text")
    if not isinstance(raw, str) or not raw.strip():
        return None, None
    normalized = normalize_number_text(raw, number_format=NUMBER_FORMAT_AUTO)
    if not normalized.ok:
        return None, raw
    return _page_decimal(normalized.text, field=field), raw


def _page_decimal(text: str, *, field: str) -> Decimal | None:
    scale = QUANTITY_SCALE if field == "quantity" else (
        UNIT_PRICE_SCALE if field == "unit_price" else AMOUNT_SCALE
    )
    try:
        return parse_decimal(
            text, field=field, scale=scale, allow_zero=True, allow_negative=True
        )
    except ValidationError:
        return None


def _paper_text(
    raw_fields: dict | None, field: str, *, max_length: int
) -> tuple[str | None, str | None]:
    """从原始识别证据里取一个文本格的（值, 原文）——**只在两个模型读法一致时**。

    文本格没有算术可复核，它的落地证据是 `crosscheck` 写下的 `agreement`。
    少了它，单模型配置（含 `OCR_PROVIDER=fake`、以及某个模型调用失败
    之后只剩一个证人的那一页）下一个**没有任何证人**的读数也会被自动填进草稿——
    而步骤 07 实测过：模型读不出来的时候会编造，编造出来的值看起来和真值一样。

    ⚠️ 只做全角转半角，不清洗、不猜——与 `extraction._prepare_value` 对文本字段
    同一份口径。
    """
    found = (raw_fields or {}).get(field)
    if not isinstance(found, dict) or found.get("status") != "recognized":
        return None, None
    if found.get("agreement") != AGREEMENT_NOTE:
        return None, None
    raw = found.get("raw_text")
    if not isinstance(raw, str) or not raw.strip():
        return None, None
    folded, _ = fold_width(raw)
    text = folded.strip()[:max_length]
    return (text or None), raw


def _cell_value(line: InvoiceLine, field: str, raw_fields: dict | None):
    """这一格现在算哪个值：草稿值优先，草稿是空的就用纸面原文。

    返回（值, 原文, 是否来自纸面）。分歧格或不足两个模型时草稿仍可能为空；
    原文提供对账证据。
    """
    stored = getattr(line, field)
    if stored is not None:
        return stored, None, False
    # ⚠️ 证据摊在 `raw_fields["fields"]` 下面（`extraction._draft_from_fields` 与
    # `_raw_document_json` 同一个形状），不是顶层。
    value, raw = _paper_number((raw_fields or {}).get("fields"), field)
    return value, raw, value is not None


def _page_check(invoice: Invoice) -> PageCheckView:
    """算一次放行之前的整页对账。口径见 `PageCheckView` 与本节开头的说明。"""
    notes: list[str] = []
    paper_total = invoice.invoice_total
    paper_total_source = TOTAL_FROM_HEADER if paper_total is not None else None
    if paper_total is None:
        header = (
            json.loads(invoice.raw_document_fields)
            if invoice.raw_document_fields
            else {}
        )
        value, _ = _paper_number(header.get("fields") if isinstance(header, dict) else None,
                                 FIELD_INVOICE_TOTAL)
        if value is not None:
            paper_total = value
            paper_total_source = TOTAL_FROM_PAPER_TEXT
            notes.append(
                "纸面总额取自识别出来的原文——单据头未能预填，"
                "所以 `invoices.invoice_total` 是空的。它仍然是**纸面上印着/写着的"
                "那个数**，不是各行相加出来的。"
            )

    counted: list[tuple[InvoiceLine, dict | None]] = []
    for line in invoice.lines:
        if line.status == LINE_STATUS_SKIPPED:
            continue
        counted.append((line, json.loads(line.raw_fields) if line.raw_fields else None))

    if not counted:
        return PageCheckView(
            status=PAGE_CHECK_NO_LINES, paper_total=paper_total,
            paper_total_source=paper_total_source, line_total=None, difference=None,
            tolerance=AMOUNT_TOLERANCE, counted_lines=0, unreadable_lines=0,
            released=(), located=None, notes=tuple(notes),
        )

    # 双模型一致的行内读数与整页对账无关，`no_total` / `mismatch` 也可放行。
    agreed_cells = _agreed_cells(counted)

    amounts: dict[int, Decimal] = {}
    blanks: list[InvoiceLine] = []
    for line, raw_fields in counted:
        value, _, _ = _cell_value(line, "line_amount", raw_fields)
        if value is None:
            blanks.append(line)
        else:
            amounts[line.id] = value
    line_total = sum(amounts.values(), Decimal("0.00"))

    if paper_total is None:
        notes.append(
            "纸面上没有总额，整页对账这道闸门对这张纸不成立——手写采购单常常如此。"
            "没有双模型一致证据的数字格仍然逐格由人核对。"
        )
        return PageCheckView(
            status=PAGE_CHECK_NO_TOTAL, paper_total=None, paper_total_source=None,
            line_total=line_total, difference=None, tolerance=AMOUNT_TOLERANCE,
            counted_lines=len(counted), unreadable_lines=len(blanks),
            released=agreed_cells, located=None, notes=tuple(notes),
        )

    difference = paper_total - line_total

    if len(blanks) >= 2:
        notes.append(
            f"有 {len(blanks)} 行的金额既没填、纸面原文也解析不出来，"
            "这一页对不了账——少算了两格的和报出来的差额会看起来像一个具体的错误。"
        )
        return PageCheckView(
            status=PAGE_CHECK_MISMATCH, paper_total=paper_total,
            paper_total_source=paper_total_source, line_total=line_total,
            difference=None, tolerance=AMOUNT_TOLERANCE, counted_lines=len(counted),
            unreadable_lines=len(blanks), released=agreed_cells, located=None,
            notes=tuple(notes),
        )

    if len(blanks) == 1:
        located = None
        if difference > AMOUNT_TOLERANCE:
            located = LocatedCell(
                line_id=blanks[0].id, line_no=blanks[0].line_no, field="line_amount",
                current=None, suggested=difference, reason=LOCATED_ONLY_BLANK,
                message=(
                    f"只有第 {blanks[0].line_no} 行的金额是空的，"
                    f"纸面总额减去其余各行正好是 {difference}。请对着原件核对这一格。"
                ),
            )
        else:
            notes.append(
                f"第 {blanks[0].line_no} 行的金额是空的，而其余各行已经等于纸面总额——"
                "要么这一行是 0 元，要么有一行多读了。请对着原件看一眼。"
            )
        return PageCheckView(
            status=PAGE_CHECK_MISMATCH, paper_total=paper_total,
            paper_total_source=paper_total_source, line_total=line_total,
            difference=difference, tolerance=AMOUNT_TOLERANCE,
            counted_lines=len(counted), unreadable_lines=1, released=agreed_cells,
            located=located, notes=tuple(notes),
        )

    if abs(difference) <= AMOUNT_TOLERANCE:
        arithmetic_cells = _released_cells(counted, amounts)
        arithmetic_fields = {(cell.line_id, cell.field) for cell in arithmetic_cells}
        return PageCheckView(
            status=PAGE_CHECK_BALANCED, paper_total=paper_total,
            paper_total_source=paper_total_source, line_total=line_total,
            difference=difference, tolerance=AMOUNT_TOLERANCE,
            counted_lines=len(counted), unreadable_lines=0,
            released=arithmetic_cells + tuple(
                cell for cell in agreed_cells
                if (cell.line_id, cell.field) not in arithmetic_fields
            ), located=None,
            notes=tuple(notes),
        )

    located, extra_notes = _locate_single_cell(counted, amounts, difference)
    notes.extend(extra_notes)
    return PageCheckView(
        status=PAGE_CHECK_MISMATCH, paper_total=paper_total,
        paper_total_source=paper_total_source, line_total=line_total,
        difference=difference, tolerance=AMOUNT_TOLERANCE,
        counted_lines=len(counted), unreadable_lines=0, released=agreed_cells,
        located=located, notes=tuple(notes),
    )


def _released_cells(
    counted: Sequence[tuple[InvoiceLine, dict | None]], amounts: dict[int, Decimal]
) -> tuple[ReleasedCell, ...]:
    """对平之后，哪些空格子可以直接用纸面读数填上。

    两层，依据不同，所以 `basis` 分开记：

    1. **金额**——整页对账刚刚验过这一列的和。
    2. **数量与单价**——只在这一行自己的 `数量 × 单价 ≈ 金额` 也算得平时才放行。
       那是**第二条独立算术**；算不平就不给，哪怕整页是平的。

    ⚠️ 已经有草稿值的格子不在其中：放行是给空格子的，不是拿模型读数去覆盖人填的值。
    ⚠️ **本函数只认算术证据**。双模型一致的行内读数在 `_agreed_cells()` 里，
    不跟着整页对账一起关；同一格两种证据都有时保留算术依据，不重复放行。
    """
    released: list[ReleasedCell] = []
    for line, raw_fields in counted:
        amount, amount_raw, amount_from_paper = _cell_value(line, "line_amount", raw_fields)
        if amount_from_paper and amount_raw is not None and amount is not None:
            released.append(ReleasedCell(
                line_id=line.id, line_no=line.line_no, field="line_amount",
                value=amount, raw_text=amount_raw, basis=RELEASED_PAGE_TOTAL,
            ))
        quantity, quantity_raw, quantity_from_paper = _cell_value(line, "quantity", raw_fields)
        price, price_raw, price_from_paper = _cell_value(line, "unit_price", raw_fields)
        if quantity is None or price is None or amount is None:
            continue
        product = (quantity * price).quantize(Decimal(1).scaleb(-AMOUNT_SCALE))
        if abs(product - amount) > AMOUNT_TOLERANCE:
            continue
        if quantity_from_paper and quantity_raw is not None:
            released.append(ReleasedCell(
                line_id=line.id, line_no=line.line_no, field="quantity",
                value=quantity, raw_text=quantity_raw, basis=LOCATED_ROW_ARITHMETIC,
            ))
        if price_from_paper and price_raw is not None:
            released.append(ReleasedCell(
                line_id=line.id, line_no=line.line_no, field="unit_price",
                value=price, raw_text=price_raw, basis=LOCATED_ROW_ARITHMETIC,
            ))
    return tuple(released)


_TEXT_RELEASE_FIELDS: Final[dict[str, tuple[str, int]]] = {
    "description": (FIELD_ITEM_DESCRIPTION, DESCRIPTION_MAX_LENGTH),
    "purchase_unit": (FIELD_UNIT, PURCHASE_UNIT_MAX_LENGTH),
}
_NUMBER_RELEASE_FIELDS: Final[dict[str, str]] = {
    "quantity": FIELD_QUANTITY,
    "unit_price": FIELD_UNIT_PRICE,
    "line_amount": FIELD_LINE_AMOUNT,
}


def _agreed_cells(
    counted: Sequence[tuple[InvoiceLine, dict | None]]
) -> tuple[ReleasedCell, ...]:
    """行内五格：两个模型读法一致就放行，**不看整页对账**。

    ⚠️ **商品名称不是食材。** 它是纸面上印着/写着的那一行字（`pork A`、`pork CT`），
    「这一行字对应后台哪个食材」是另一件事——一个 `pork` 可以对应好几种写法——
    在入库前那一页上统一问（U03 / U13）。这里一个字都不动 `food_item_id`。
    原先这一格被挡在放行之外，写的理由是「品名归 U03 管：从食材库里选，不是让人
    改文字」，那条理由把这两件事当成了一件：**选食材是一道决定，抄一行字不是**。

    `purchase_unit` 保留纸面写法；是否能归一为 `lb` 等 token 是入账与标准价的
    后续判断，认不出的写法也能存草稿。数字先按现有数值口径解析，不能解析就不放行。
    数量 0 仍需人工核对：模型曾把税率代码当数量，且算术不能发现这种错误。
    """
    released: list[ReleasedCell] = []
    for line, raw_fields in counted:
        fields = (raw_fields or {}).get("fields")
        for column, (evidence_field, max_length) in _TEXT_RELEASE_FIELDS.items():
            if getattr(line, column) is not None:
                continue
            value, raw = _paper_text(fields, evidence_field, max_length=max_length)
            if value is None or raw is None:
                continue
            released.append(ReleasedCell(
                line_id=line.id, line_no=line.line_no, field=column,
                value=value, raw_text=raw, basis=RELEASED_MODEL_AGREEMENT,
            ))
        for column, evidence_field in _NUMBER_RELEASE_FIELDS.items():
            if getattr(line, column) is not None:
                continue
            evidence = (fields or {}).get(evidence_field)
            if not isinstance(evidence, dict) or evidence.get("agreement") != AGREEMENT_NOTE:
                continue
            value, raw = _paper_number(fields, evidence_field)
            if value is None or raw is None or (column == "quantity" and value == 0):
                continue
            released.append(ReleasedCell(
                line_id=line.id, line_no=line.line_no, field=column,
                value=value, raw_text=raw, basis=RELEASED_MODEL_AGREEMENT,
            ))
    return tuple(released)


def _locate_single_cell(
    counted: Sequence[tuple[InvoiceLine, dict | None]],
    amounts: dict[int, Decimal],
    difference: Decimal,
) -> tuple[LocatedCell | None, list[str]]:
    """差额定位：**只在存在唯一一格、改掉它就对平时**才指出那一格。

    两类候选，都是样本 2.2 里真实发生过的：

    - **这一格读错了**（R01）：这一行印着 `價格 3.5x × 數量 10盒`，行内算术说金额
      该是 35，而纸面上那一格肉眼读像 `75`。把它换成 35，整页就从 158.99 变成
      118.99 = 纸面总额。**两条独立算术同时指向同一格**。
    - **这一行是划掉的**（R02）：被划掉的总额 577 减最终总额 554 = 23，正好是那条
      划掉的行的金额——差额自己说出了多出来的是哪一行。

    ⚠️ 两类候选加起来多于一个就**什么都不指**。
    """
    candidates: list[LocatedCell] = []
    for line, raw_fields in counted:
        amount = amounts.get(line.id)
        if amount is None:
            continue
        quantity, _, _ = _cell_value(line, "quantity", raw_fields)
        price, _, _ = _cell_value(line, "unit_price", raw_fields)
        if quantity is not None and price is not None:
            product = (quantity * price).quantize(Decimal(1).scaleb(-AMOUNT_SCALE))
            if abs(difference - (product - amount)) <= AMOUNT_TOLERANCE and product != amount:
                candidates.append(LocatedCell(
                    line_id=line.id, line_no=line.line_no, field="line_amount",
                    current=amount, suggested=product, reason=LOCATED_ROW_ARITHMETIC,
                    message=(
                        f"第 {line.line_no} 行：这一行写着的 数量 × 单价 = {product}，"
                        f"而金额那一格读成了 {amount}。改成 {product} 整页就对平了——"
                        "请对着原件核对这一格。"
                    ),
                ))
        if abs(difference + amount) <= AMOUNT_TOLERANCE:
            candidates.append(LocatedCell(
                line_id=line.id, line_no=line.line_no, field="line_amount",
                current=amount, suggested=None, reason=LOCATED_EXTRA_LINE,
                message=(
                    f"第 {line.line_no} 行的金额 {amount} 正好等于这一页多出来的差额。"
                    "纸上这一行是不是被划掉了？确实划掉了就移除这一行。"
                ),
            ))
    if len(candidates) == 1:
        return candidates[0], []
    if not candidates:
        return None, [
            "差额对不上任何单独一格，所以**只标整页、不猜是哪一格**。"
            "请对着原件把这一页的数字看一遍。"
        ]
    return None, [
        f"有 {len(candidates)} 种改法都能让这一页对平，没有唯一解，"
        "所以只标整页、不指某一格——在多错的单子上指出一格会给出一个"
        "看起来很确定的错误答案。"
    ]


def _reconciliation(invoice: Invoice) -> ReconciliationView:
    """算一次整单对账。口径见 `ReconciliationView` 的文档。"""
    pending = confirmed = skipped = 0
    total_confirmed = Decimal("0.00")
    currencies: set[str] = set()
    # 步骤 10.A：按分类分桶。`None` 这个键是**调整行那一桶**，与任何分类都不相加。
    buckets: dict[int | None, dict[str, Any]] = {}
    for line in invoice.lines:
        if line.status == LINE_STATUS_PENDING:
            pending += 1
        elif line.status == LINE_STATUS_SKIPPED:
            skipped += 1
        else:
            confirmed += 1
            purchase = _active_purchase(line)
            # 以采购记录上的金额为准：那是真正入账的数字（校验过、必要时老板显式
            # 确认过）。行上的值可能在确认之后被改过，拿它对账会对出假差额。
            amount = purchase.line_amount if purchase is not None else line.line_amount
            if amount is not None:
                total_confirmed += amount
                currencies.add(purchase.currency if purchase is not None else
                               (_inherited(line, invoice, "currency") or DEFAULT_CURRENCY))
                _add_to_category(buckets, line, purchase, amount)

    if pending > 0:
        status = RECONCILIATION_NOT_CHECKED
        difference = None
    elif invoice.invoice_total is None:
        status = RECONCILIATION_NO_TOTAL
        difference = None
    elif len(currencies) > 1:
        status, difference = "mixed_currencies", None
    elif invoice.entry_source == ENTRY_SOURCE_IMPORT and not invoice.currency:
        status, difference = "currency_required", None
    elif currencies and currencies != {invoice.currency or DEFAULT_CURRENCY}:
        status, difference = "currency_mismatch", None
    else:
        difference = invoice.invoice_total - total_confirmed
        status = (
            RECONCILIATION_BALANCED
            if abs(difference) <= AMOUNT_TOLERANCE
            else RECONCILIATION_MISMATCH
        )

    by_category, adjustment_total, notes = _category_totals(
        buckets, mixed_currencies=len(currencies) > 1
    )
    return ReconciliationView(
        status=status,
        invoice_total=invoice.invoice_total,
        confirmed_amount=total_confirmed if len(currencies) <= 1 else None,
        difference=difference,
        tolerance=AMOUNT_TOLERANCE,
        line_count=len(invoice.lines),
        pending_count=pending,
        confirmed_count=confirmed,
        skipped_count=skipped,
        by_category=by_category,
        adjustment_total=adjustment_total,
        notes=notes,
    )


# 调整行那一桶的固定名字。它不是一条分类，所以不从数据库里取名。
ADJUSTMENT_BUCKET_NAME: Final[str] = "Adjustments (freight / credits)"
ADJUSTMENT_BUCKET_NAME_ZH: Final[str] = "运费 / 折让等调整"


def _add_to_category(
    buckets: dict[int | None, dict[str, Any]],
    line: InvoiceLine,
    purchase,
    amount: Decimal,
) -> None:
    """把一行已确认的金额记进它所属的桶（步骤 10.A）。

    ⚠️ **调整行一律进 `None` 那一桶**，判据是采购记录上的 `line_kind`
    （步骤 04 定下的那一列），不靠"金额是不是负的"去推断——靠符号推断意味着
    一笔 0 元或正数的费用调整会被算进某一类食材的成本。与步骤 09 的价格统计
    同一条口径：运费与整单折让不是某一类食材的成本。
    """
    kind = purchase.line_kind if purchase is not None else line.line_kind
    if kind == LINE_KIND_ADJUSTMENT:
        bucket = buckets.setdefault(
            None,
            {
                "name": ADJUSTMENT_BUCKET_NAME,
                "name_zh": ADJUSTMENT_BUCKET_NAME_ZH,
                "line_count": 0,
                "amount": Decimal("0.00"),
            },
        )
        bucket["line_count"] += 1
        bucket["amount"] += amount
        return

    food_item = (
        purchase.food_item
        if purchase is not None and purchase.food_item is not None
        else line.food_item
    )
    if food_item is None or food_item.category is None:
        # 采购行必须有食材（步骤 04 的规则，由服务层强制），所以这里理论上到不了。
        # 真到了也不编一个分类出来——宁可少一格，不要凭空多一类。
        return  # pragma: no cover
    category = food_item.category
    bucket = buckets.setdefault(
        category.id,
        {
            "name": category.name,
            "name_zh": category.name_zh,
            "line_count": 0,
            "amount": Decimal("0.00"),
        },
    )
    bucket["line_count"] += 1
    bucket["amount"] += amount


def _category_totals(
    buckets: dict[int | None, dict[str, Any]], *, mixed_currencies: bool
) -> tuple[tuple[CategoryTotal, ...], CategoryTotal | None, tuple[str, ...]]:
    """分桶结果 → 面板上的那几格 + 必须跟着读的话。"""
    notes: list[str] = []
    if mixed_currencies:
        # ⚠️ 币种不混算（步骤 09 的硬规则）。几个币种的钱加在一起得到的数字没有
        # 任何含义，而它看起来仍然像个总额。这种情况下整张面板不出，并说明原因。
        return (), None, (
            "这张单据里有多个币种，所以**不按分类汇总**——几个币种的金额相加"
            "得到的数字没有含义。本轮没有汇率换算（步骤 09 的口径）。",
        )

    adjustment_bucket = buckets.get(None)
    adjustment_total = (
        CategoryTotal(
            category_id=None,
            name=adjustment_bucket["name"],
            name_zh=adjustment_bucket["name_zh"],
            line_count=adjustment_bucket["line_count"],
            amount=adjustment_bucket["amount"],
        )
        if adjustment_bucket is not None
        else None
    )
    if adjustment_total is not None:
        notes.append(
            "运费和折让已单独列出，不计入食材分类金额。"
        )
    rows = [
        CategoryTotal(
            category_id=category_id,
            name=bucket["name"],
            name_zh=bucket["name_zh"],
            line_count=bucket["line_count"],
            amount=bucket["amount"],
        )
        for category_id, bucket in buckets.items()
        if category_id is not None
    ]
    # 金额从大到小；同额按分类名，保证两次请求的顺序一致。
    rows.sort(key=lambda row: (-row.amount, row.name))
    return tuple(rows), adjustment_total, tuple(notes)


def upload_extension(original_name: str) -> str:
    """取小写扩展名。没有扩展名就返回空串，由调用方按白名单拒绝。

    公开给整理批次的摄入通路复用（`services/intake/ingest.py`）：
    白名单与"扩展名怎么算"必须只有一份，否则会出现「单张上传拦住、批次上传放过」。
    """
    _, _, suffix = original_name.rpartition(".")
    return suffix.strip().lower() if suffix and suffix != original_name else ""


def _try_decimal(raw: str | None, *, scale: int) -> Decimal | None:
    """把识别出来的原文试着解析成精确数值；解析不了就返回 None。

    草稿阶段**不能因为识别结果难看就报错**（那会让整张单传不进来），所以这里是
    「试一下」；真正的拒绝发生在确认那一刻，用的是步骤 04 同一个 `parse_decimal`。
    允许负数：调整行的金额本来就可以是负的。
    """
    if raw is None:
        return None
    try:
        return parse_decimal(
            raw, field="draft", scale=scale, allow_zero=True, allow_negative=True
        )
    except ValidationError:
        return None


def _try_date(raw: str | None) -> date | None:
    """把识别出来的原文试着解析成日历日；解析不了就返回 None（不编造日期）。"""
    if raw is None:
        return None
    normalized = normalize_date_text(raw, allow_short_year=True)
    if not normalized.ok:
        return None
    try:
        return parse_purchase_date(normalized.text)
    except ValidationError:
        return None


def _invoice_date_input(value: Any) -> date | None:
    """接受单据上可明确读出的常见日期写法，保存前统一为日历日。"""
    if isinstance(value, str) and value.strip():
        normalized = normalize_date_text(value, allow_short_year=True)
        if not normalized.ok:
            raise ValidationError(
                "日期写法无法确定，请核对后填写完整日期，例如 2026-06-29。",
                details={"field": "invoice_date"},
            )
        value = normalized.text
    try:
        return parse_purchase_date(value)
    except ValidationError as exc:
        raise ValidationError(
            "单据日期无效，请核对后填写真实日期。",
            details={"field": "invoice_date"},
        ) from exc


def _field_payload(recognized: RecognizedField) -> dict[str, Any]:
    """一个字段的原始证据，照原样保留：状态、原文、置信度、页码与区域。

    厂商没给坐标时 `box` 就是 None——**不编造坐标**（步骤 02 的契约已经这么要求）。
    """
    box = recognized.box
    return {
        "status": str(recognized.status),
        "raw_text": recognized.raw_text,
        "confidence": recognized.confidence,
        "page": recognized.page,
        "box": (
            {
                "left": box.left,
                "top": box.top,
                "width": box.width,
                "height": box.height,
                "space": str(box.space),
            }
            if box is not None
            else None
        ),
    }


def _raw_fields_json(line: RecognizedLine) -> str:
    payload: dict[str, Any] = {
        "line_text": line.raw_text,
        "fields": {
            name: _field_payload(found)
            for name in LINE_FIELDS
            if (found := line.get(name)) is not None
        },
    }
    return json.dumps(payload, ensure_ascii=False)


def _raw_document_fields_json(result: RecognitionResult) -> str:
    payload: dict[str, Any] = {
        "provider": result.provider,
        "is_fake": result.is_fake,
        "model": result.model,
        "warnings": list(result.warnings),
        "fields": {
            name: _field_payload(found)
            for name in DOCUMENT_FIELDS
            if (found := result.document_field(name)) is not None
        },
    }
    return json.dumps(payload, ensure_ascii=False)


def _recognized_text(recognized: RecognizedField | None) -> str | None:
    return recognized.raw_text if recognized is not None else None


def _maybe_json(raw: str | None) -> dict[str, Any]:
    """读一列 JSON 文本。坏了就当空——**不让一条坏证据挡住整张单据**。"""
    if not raw:
        return {}
    try:
        value = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    return value if isinstance(value, dict) else {}


# --- 服务 -------------------------------------------------------------------


class InvoiceService:
    """单据的上传、草稿维护、行匹配与逐行确认。无状态，可以按请求创建。"""

    def __init__(
        self,
        database: Database,
        *,
        file_storage: LocalFileStorage,
        recognizer: Recognizer,
        upload_max_bytes: int,
        extraction_scheduler: Any = None,
    ) -> None:
        self._database = database
        self._storage = file_storage
        self._recognizer = recognizer
        self._upload_max_bytes = upload_max_bytes
        # 两个被复用的服务：确认走步骤 04 的写入，当场新建食材走步骤 03 的快速新增。
        # 它们都只依赖同一个 Database，所以直接构造，不引入 DI 容器。
        self._purchases = PurchaseService(database)
        self._ingredients = IngredientService(database)
        # 步骤 08 的提取调度器（`services/extraction.ExtractionService`）。
        #
        # 为什么是注入的、而且可以为 None：提取服务要调用本服务写草稿
        # （`apply_extraction`），本服务要触发提取——双向依赖。用一个只有
        # `schedule(invoice_id)` 的小接口把方向打断：提取服务依赖本服务，
        # 本服务只拿到一个调度钩子。
        #
        # 为 None 时走步骤 05 原来的同步路径（`_recognize_into`）：那是
        # 「只有 Fake 识别器」时期的通路，上传即出草稿。步骤 05 的测试仍然测它。
        self._extraction = extraction_scheduler

    def attach_extraction(self, scheduler: Any) -> None:
        """装上提取调度器。

        两个服务互相需要（提取要写草稿、上传要触发提取），构造时解不开这个环，
        所以先各造一个、再把钩子装上。**只在装配处调用**（`factory.build_services`
        与 `worker.build_service`），业务代码不碰。
        """
        self._extraction = scheduler

    # --- 上传与文件 ---

    def create_invoice(
        self, uploads: Sequence[UploadedFile], *, recognize: bool = True
    ) -> InvoiceView:
        """保存文件并建出一张单据的草稿。

        `recognize=False` 时只存文件、不调识别器：老板可以对着照片手工加行
        （真实 OCR 没接通之前这是最实在的一条路）。
        """
        if not uploads:
            raise ValidationError(
                "请先选择要上传的单据文件。没有单据的零散采购可以单独录入。",
                details={"field": "files"},
            )
        self._check_file_count(0, len(uploads))

        with self._database.unit_of_work() as session:
            invoice = InvoiceRepository(session).add(Invoice(currency=DEFAULT_CURRENCY))
            stored = self._store_files(session, invoice, uploads, start_order=1)
            if recognize and self._extraction is None:
                self._recognize_into(session, invoice, stored)
            session.flush()
            _expire_collections(session, invoice)
            view = self._view(session, invoice, with_candidates=True)
            invoice_id = invoice.id

        if recognize and self._extraction is not None:
            # 提取走步骤 08 的调度器。它自己决定本地即时路径（数字 PDF 文字层、
            # Fake）当场跑完，还是入队给 worker（手写件约 15 秒，不挂在 HTTP
            # 请求里）。⚠️ **调度在上传事务之外**：提取失败不该把刚传上来的
            # 单据一起回滚掉——原始文件是证据，先存住再谈识别。
            self._extraction.schedule(invoice_id)
            return self.get_invoice(invoice_id)
        return view

    def create_import(
        self, upload: UploadedFile, *, header: dict, metadata: dict, rows: Sequence[dict]
    ) -> InvoiceView:
        """Persist one spreadsheet review batch atomically, without calling OCR.

        The original file hash stays unique even after a batch is voided. A retry
        returns the existing batch reference; changing options cannot overwrite it.
        """
        saved_keys: list[str] = []
        try:
            with self._database.unit_of_work() as session:
                invoice = InvoiceRepository(session).add(Invoice(
                    entry_source=ENTRY_SOURCE_IMPORT,
                    **{**header, "currency": header.get("currency") or DEFAULT_CURRENCY},
                ))
                stored = self._store_files(session, invoice, [upload], start_order=1,
                                           allowed_extensions=("csv", "xlsx"))
                record = stored[0][0]
                saved_keys.append(record.storage_key)
                invoice.import_metadata = json.dumps(
                    {**metadata, "source_file_id": record.id}, ensure_ascii=False
                )
                repository = InvoiceLineRepository(session)
                for number, item in enumerate(rows, start=1):
                    repository.add(InvoiceLine(
                        invoice_id=invoice.id, line_no=number, status=LINE_STATUS_PENDING,
                        raw_fields=json.dumps({**item["evidence"], "file_id": record.id,
                                               "filename": upload.original_name}, ensure_ascii=False),
                        review_metadata=json.dumps(item["review"], ensure_ascii=False),
                        **item["values"],
                    ))
                session.flush()
                _expire_collections(session, invoice)
                return self._view(session, invoice, with_candidates=True)
        except IntegrityError as exc:
            self._cleanup_import_files(saved_keys)
            with self._database.unit_of_work() as session:
                existing = InvoiceFileRepository(session).find_by_sha256(hashlib.sha256(upload.content).hexdigest())
                if existing:
                    raise ConflictError("此文件已导入，请在原批次继续审核。", details={
                        "invoice_id": existing.invoice_id, "invoice_file_id": existing.id}) from exc
            raise
        except Exception:
            self._cleanup_import_files(saved_keys)
            raise

    def _cleanup_import_files(self, keys: Sequence[str]) -> None:
        # A commit failure can leave an unknown outcome. Delete only if a fresh
        # database read proves that no committed row points at these bytes.
        try:
            with self._database.unit_of_work() as session:
                repository = InvoiceFileRepository(session)
                for key in keys:
                    if not repository.has_storage_key(key):
                        self._storage.delete(key)
        except Exception:
            logger.exception("import cleanup deferred; preserving original files")

    def add_files(self, invoice_id: int, uploads: Sequence[UploadedFile]) -> InvoiceView:
        """给已有单据补传文件（漏拍了一页、或者重拍一张更清楚的）。"""
        if not uploads:
            raise ValidationError("没有要上传的文件。", details={"field": "files"})
        with self._database.unit_of_work() as session:
            invoice = self._load_invoice(session, invoice_id)
            self._require_not_voided(invoice)
            self._check_file_count(len(invoice.files), len(uploads))
            next_order = max((item.page_order for item in invoice.files), default=0) + 1
            self._store_files(session, invoice, uploads, start_order=next_order)
            session.flush()
            _expire_collections(session, invoice)
            return self._view(session, invoice, with_candidates=True)

    def delete_file(self, invoice_id: int, file_id: int) -> InvoiceView:
        """删掉一个文件（拍坏了、拍歪了）。

        **不能删到一个不剩**：单据必须至少有一个原始文件，否则它就只是一堆没有凭据
        的数字。磁盘上那份字节也一并删除——它是刚上传的废片，留着没有意义；已经确认
        入账的行引用的是单据，不是某个具体文件。

        **指着这个文件的提取任务先处理掉**（见 `_release_extraction_jobs`）：
        `extraction_jobs.invoice_file_id` 上有外键，不先处理就是一条
        `FOREIGN KEY constraint failed` 的 500。

        **已经识别出来的草稿行不跟着删**：人可能已经改过那些行，而「删掉一张拍坏的
        照片」不该顺手抹掉人的劳动。它们的证据里仍记着这个文件编号，界面上据此显示
        「原件已删除、看不了原图」；下一次重新提取会替换掉其中没人碰过的自动行
        （见 `_drop_previous_extraction`）。
        """
        with self._database.unit_of_work() as session:
            invoice = self._load_invoice(session, invoice_id)
            self._require_not_voided(invoice)
            target = self._load_file(session, invoice, file_id)
            if invoice.import_metadata and json.loads(invoice.import_metadata).get("source_file_id") == file_id:
                raise ConflictError("导入表格是这些明细的原始凭据，不能删除；可以作废整个批次。",
                                    details={"invoice_id": invoice_id, "file_id": file_id})
            if len(invoice.files) <= 1:
                raise ConflictError(
                    "这是单据上最后一个文件，不能删除——发票必须保留至少一份原始"
                    "文件。要换一张照片，请先上传新的再删旧的。",
                    details={"invoice_id": invoice_id, "file_id": file_id},
                )
            self._release_extraction_jobs(session, target)
            storage_key = target.storage_key
            try:
                InvoiceFileRepository(session).delete(target)
                session.flush()
            except IntegrityError as exc:
                # 还有东西指着这个文件行。上面那一步已经把提取任务处理过了，所以能
                # 走到这里只有一种情况：刚好有另一次提取在这中间入队。报 409 让人
                # 重试，而不是把数据库的约束名抛成 500。
                raise ConflictError(
                    "这个文件刚刚被另一次操作占用了（很可能是同时发起的重新提取），"
                    "没有删除。请刷新页面再试一次。",
                    details={"invoice_id": invoice_id, "file_id": file_id},
                ) from exc
            # 字节也删掉：它是刚上传的废片。已确认的行引用的是单据，不是某个文件。
            self._storage.delete(storage_key)
            _expire_collections(session, invoice)
            return self._view(session, invoice, with_candidates=True)

    def _release_extraction_jobs(self, session: Session, target: InvoiceFile) -> None:
        """删文件之前，先处理指着它的提取任务（步骤 08.5 的 `extraction_jobs`）。

        两种情况分开对待：

        - **还在排队、或正在跑**：不许删。worker 已经（或即将）按这个文件的
          `storage_key` 去读字节，删掉它只会换来一条看不懂的失败，而那次模型调用
          的钱照样要花。等它跑完或失败再删——提取状态面板上看得见进度，卡住的任务
          另有出口（`recover_stale`）。
        - **已经跑完（成功或失败）**：任务记录留着，只把 `invoice_file_id` 置空，
          并把文件的编号与名字写进 `warnings`。历史任务不删——它是事后唯一能解释
          「这张单当初怎么没出行」的东西。

        ⚠️ **刻意不给那个外键加 `ON DELETE SET NULL`。** 「能不能删」是业务判断：
        正在跑的任务必须拦住，而数据库那一层分不清排队中和已跑完，一律置空等于把
        一次正在花钱的识别悄悄变成一条指向空气的记录。外键保持严格，它正是这个
        缺陷能被发现的原因。
        """
        repository = ExtractionJobRepository(session)
        jobs = repository.for_file(target.id)
        active = next(
            (
                job
                for job in jobs
                if job.status in (EXTRACTION_STATUS_QUEUED, EXTRACTION_STATUS_RUNNING)
            ),
            None,
        )
        if active is not None:
            raise ConflictError(
                f"这个文件{_EXTRACTION_IN_PROGRESS.get(active.status, '还在识别流程里')}"
                f"（提取任务 #{active.id}，状态 {active.status}）。现在删掉它，识别就会"
                "对着一个不存在的文件跑，而那次模型调用的钱照样要花。等这一次提取"
                "跑完或失败之后再删。",
                details={
                    "invoice_id": target.invoice_id,
                    "file_id": target.id,
                    "extraction_job_id": active.id,
                    "status": active.status,
                },
            )
        note_time = utcnow().isoformat(timespec="seconds")
        for job in jobs:
            repository.detach_file(
                job,
                note=(
                    f"这次提取针对的原件（#{target.id} {target.original_name}）"
                    f"已于 {note_time} 被删除；任务记录保留，原件本身看不了了。"
                ),
            )

    def open_file(self, invoice_id: int, file_id: int) -> tuple[InvoiceFileView, BinaryIO]:
        """打开一个原始文件供回看。调用方负责关闭返回的流。"""
        with self._database.unit_of_work() as session:
            invoice = self._load_invoice(session, invoice_id)
            target = self._load_file(session, invoice, file_id)
            view = InvoiceFileView.of(target)
            return view, self._storage.open(target.storage_key)

    # --- 查询 ---

    def get_invoice(self, invoice_id: int) -> InvoiceView:
        with self._database.unit_of_work() as session:
            invoice = self._load_invoice(session, invoice_id)
            return self._view(session, invoice, with_candidates=True)

    def search_invoices(
        self,
        *,
        completed: bool | None = None,
        source: str | None = None,
        date_from: Any = None,
        date_to: Any = None,
        order: Any = ORDER_BY_CREATED_AT,
        include_voided: bool = False,
        limit: int = DEFAULT_LIMIT,
        offset: int = 0,
    ) -> InvoicePage:
        """按「做完了没有」、采购来源与采购日期区间查单据。

        `completed=False` 就是老板的待办清单。列表不算行匹配候选（见
        `InvoiceLineView` 的说明）。

        `date_from` / `date_to` 是闭区间，按**单据上的采购日期**筛，于是界面上的
        界面上选定的时间范围就是这一对参数，后端不必认识「周」这个概念。
        ⚠️ 区间**排除**没有日期的单据，它们落在任何区间之外。

        `order` 三种：`created_at`（默认，刚录进来的在最前）、`invoice_date`
        （单据上的采购日期）与 `source_name`（按采购商家成组，见仓储层的
        `_source_ordering()`）。六月一日补录一张五月二十二日的单子，前两者差着十
        天，所以待办清单用第一种、翻历史用第二种，不能拿一个冒充另一个。
        """
        clean_limit = require_limit(limit, max_limit=MAX_LIMIT)
        clean_offset = require_offset(offset)
        clean_source = optional_text(
            source, field="source", max_length=SOURCE_NAME_MAX_LENGTH
        )
        parsed_from = _filter_date(date_from, field="date_from")
        parsed_to = _filter_date(date_to, field="date_to")
        if parsed_from and parsed_to and parsed_from > parsed_to:
            raise ValidationError(
                f"date_from（{parsed_from.isoformat()}）不能晚于 "
                f"date_to（{parsed_to.isoformat()}）。",
                details={"field": "date_from"},
            )
        if order not in LIST_ORDERS:
            raise ValidationError(
                f"order 只能是 {' 或 '.join(sorted(LIST_ORDERS))}，收到 {order!r}。",
                details={"field": "order"},
            )
        with self._database.unit_of_work() as session:
            rows, total = InvoiceRepository(session).search(
                completed=completed,
                source_normalized=(
                    normalize_name(clean_source) if clean_source else None
                ),
                date_from=parsed_from,
                date_to=parsed_to,
                order=order,
                include_voided=include_voided,
                limit=clean_limit,
                offset=clean_offset,
            )
            return InvoicePage(
                items=tuple(
                    self._view(session, invoice, with_candidates=False)
                    for invoice in rows
                ),
                total=total,
                limit=clean_limit,
                offset=clean_offset,
            )

    def invoice_months(
        self, *, completed: bool | None = None, date_from: Any = None,
        date_to: Any = None, order: Any = ORDER_BY_CREATED_AT,
        source: str | None = None,
    ) -> list[dict[str, int | str | None]]:
        """Group jump positions for the same visible invoice list.

        月份或商家，取决于 `order`——见仓储层 `month_index()` 的说明。
        """
        parsed_from = _filter_date(date_from, field="date_from")
        parsed_to = _filter_date(date_to, field="date_to")
        clean_source = optional_text(source, field="source", max_length=SOURCE_NAME_MAX_LENGTH)
        if parsed_from and parsed_to and parsed_from > parsed_to:
            raise ValidationError("开始日期不能晚于结束日期。", details={"field": "date_from"})
        if order not in LIST_ORDERS:
            raise ValidationError(
                f"order 只能是 {' 或 '.join(sorted(LIST_ORDERS))}，收到 {order!r}。",
                details={"field": "order"},
            )
        with self._database.unit_of_work() as session:
            return InvoiceRepository(session).month_index(
                completed=completed, date_from=parsed_from,
                date_to=parsed_to, order=order,
                source_normalized=normalize_name(clean_source) if clean_source else None,
            )

    def invoice_sources(
        self, *, completed: bool | None = None, date_from: Any = None,
        date_to: Any = None,
    ) -> list[dict[str, str | int]]:
        parsed_from = _filter_date(date_from, field="date_from")
        parsed_to = _filter_date(date_to, field="date_to")
        if parsed_from and parsed_to and parsed_from > parsed_to:
            raise ValidationError("开始日期不能晚于结束日期。", details={"field": "date_from"})
        with self._database.unit_of_work() as session:
            return InvoiceRepository(session).source_index(
                completed=completed, date_from=parsed_from, date_to=parsed_to,
            )

    def match_candidates_for(
        self, description: str, *, source_name: str | None = None
    ) -> tuple[MatchCandidateView, ...]:
        """「这句原始商品描述以前确认到哪个食材」——独立调用版本。

        前端在老板手输一句描述时可以直接问这个接口，不必先把它存成一行。
        """
        with self._database.unit_of_work() as session:
            return self._match_candidates(
                session, description=description, source_name=source_name
            )

    # --- 单据头与行的维护 ---

    def update_invoice(
        self,
        invoice_id: int,
        *,
        source_name: Any = UNSET,
        invoice_number: Any = UNSET,
        invoice_date: Any = UNSET,
        currency: Any = UNSET,
        invoice_total: Any = UNSET,
    ) -> InvoiceView:
        """修改单据头。未出现的字段保持原值，显式传 null 表示清空。

        单据头修正会同步仍沿用旧单据头值的已确认采购，并留下修改日志。
        行内覆盖值及后来单独修正过的采购值不受影响。
        """
        with self._database.unit_of_work() as session:
            invoice = self._load_invoice(session, invoice_id)
            self._require_not_voided(invoice)
            if (source_name is not UNSET or invoice_date is not UNSET) and \
                    IntakeReviewRepository(session).links_for_invoice(invoice_id):
                raise ConflictError(
                    "整理批次送审后的日期/商家须明确按整张草稿修改，请使用批次审核分类接口。",
                    details={"invoice_id": invoice_id, "scope": "invoice"},
                )
            old_header = {
                "purchase_date": invoice.invoice_date,
                "source_name": invoice.source_name,
                "currency": invoice.currency or DEFAULT_CURRENCY,
            }

            if source_name is not UNSET:
                clean = optional_text(
                    source_name, field="source_name", max_length=SOURCE_NAME_MAX_LENGTH
                )
                invoice.source_name = clean
                invoice.source_name_normalized = normalize_name(clean) if clean else None
            if invoice_number is not UNSET:
                clean = optional_text(
                    invoice_number,
                    field="invoice_number",
                    max_length=INVOICE_NUMBER_MAX_LENGTH,
                )
                invoice.invoice_number = clean
                invoice.invoice_number_normalized = (
                    normalize_name(clean) if clean else None
                )
            if invoice_date is not UNSET:
                invoice.invoice_date = _invoice_date_input(invoice_date)
            if currency is not UNSET:
                invoice.currency = (
                    None
                    if currency is None
                    else require_choice(
                        currency, field="currency", allowed=CURRENCIES, case="upper"
                    )
                )
            if invoice_total is not UNSET:
                invoice.invoice_total = (
                    None
                    if invoice_total is None
                    else parse_decimal(
                        invoice_total,
                        field="invoice_total",
                        scale=AMOUNT_SCALE,
                        allow_zero=True,
                        allow_negative=False,
                    )
                )
            reviewed = set(json.loads(invoice.header_reviewed_fields or "[]"))
            for name, value in (
                ("source_name", source_name),
                ("invoice_number", invoice_number),
                ("invoice_date", invoice_date),
                ("currency", currency),
                ("invoice_total", invoice_total),
            ):
                if value is not UNSET:
                    reviewed.add(name)
            invoice.header_reviewed_fields = json.dumps(sorted(reviewed))
            self._sync_confirmed_header_fields(session, invoice, old_header)
            session.flush()
            return self._view(session, invoice, with_candidates=True)

    @staticmethod
    def _sync_confirmed_header_fields(
        session: Session, invoice: Invoice, old_header: dict[str, Any]
    ) -> None:
        new_header = {
            "purchase_date": invoice.invoice_date,
            "source_name": invoice.source_name,
            "currency": invoice.currency or DEFAULT_CURRENCY,
        }
        changed_fields = [key for key in old_header if old_header[key] != new_header[key]]
        if not changed_fields:
            return
        purchases = PurchaseRepository(session)
        revisions = PurchaseRevisionRepository(session)
        for line in invoice.lines:
            if line.status != LINE_STATUS_CONFIRMED:
                continue
            purchase = purchases.find_active_by_invoice_line(line.id)
            if purchase is None:
                continue
            overrides = set(_review_metadata(line).get("overrides", []))
            changes: dict[str, dict[str, str | None]] = {}
            for key in changed_fields:
                if key in overrides or getattr(line, key):
                    continue
                before = old_header[key]
                after = new_header[key]
                if getattr(purchase, key) != before:
                    continue
                setattr(purchase, key, after)
                if key == "source_name":
                    purchase.source_name_normalized = normalize_name(after) if after else None
                changes[key] = {
                    "before": before.isoformat() if isinstance(before, date) else before,
                    "after": after.isoformat() if isinstance(after, date) else after,
                }
            if changes:
                revisions.add(PurchaseRevision(
                    purchase_id=purchase.id,
                    action=REVISION_ACTION_UPDATE,
                    changed_fields=json.dumps(changes, ensure_ascii=False),
                    reason="Corrected invoice header",
                ))

    def add_line(
        self,
        invoice_id: int,
        *,
        description: Any = None,
        quantity: Any = None,
        purchase_unit: Any = None,
        unit_price: Any = None,
        line_amount: Any = None,
        food_item_id: Any = None,
        line_kind: Any = LINE_KIND_PURCHASE,
        purchase_date: Any = None,
        source_name: Any = None,
        currency: Any = None,
    ) -> InvoiceLineView:
        """手工加一行（识别漏了一行，或者压根没识别，老板对着照片敲）。

        所有字段都可以先不填——草稿本来就是边看边填的。手工加的行 `raw_fields` 为
        NULL，这同时标记了「它不是识别出来的」，于是它可以被删除，而识别出来的行
        只能标成 `skipped`（删掉就对不上原件了）。
        """
        with self._database.unit_of_work() as session:
            invoice = self._load_invoice(session, invoice_id)
            self._require_not_voided(invoice)
            kind = require_choice(line_kind, field="line_kind", allowed=LINE_KINDS)
            values = self._clean_line_values(
                session,
                kind=kind,
                description=description,
                quantity=quantity,
                purchase_unit=purchase_unit,
                unit_price=unit_price,
                line_amount=line_amount,
                food_item_id=food_item_id,
                purchase_date=purchase_date,
                source_name=source_name,
                currency=currency,
            )
            line = InvoiceLine(
                invoice_id=invoice.id,
                line_no=InvoiceRepository(session).next_line_no(invoice.id),
                status=LINE_STATUS_PENDING,
                line_kind=kind,
                **values,
            )
            InvoiceLineRepository(session).add(line)
            invoice.completed_at = None
            session.flush()
            _expire_collections(session, invoice)
            return InvoiceLineView.of(
                line,
                candidates=self._match_candidates(
                    session,
                    description=line.description,
                    source_name=line.source_name or invoice.source_name,
                ),
            )

    def update_line(
        self,
        invoice_id: int,
        line_id: int,
        *,
        version: int | None = None,
        status: Any = UNSET,
        skip_reason: Any = UNSET,
        line_kind: Any = UNSET,
        description: Any = UNSET,
        quantity: Any = UNSET,
        purchase_unit: Any = UNSET,
        unit_price: Any = UNSET,
        line_amount: Any = UNSET,
        food_item_id: Any = UNSET,
        purchase_date: Any = UNSET,
        source_name: Any = UNSET,
        currency: Any = UNSET,
    ) -> InvoiceLineView:
        """修改一行：改数值、改食材、改类别，或者把它标成跳过 / 改回待确认。

        **已确认的行不能在这里改**：那条数据已经进了采购历史，改它要么改采购记录
        （`PATCH /api/purchases/<id>`，有修改日志），要么先撤销确认。原地改一个已经
        入账的行只会让两处数字对不上。

        `status` 只在 `pending` 与 `skipped` 之间切换；确认必须走确认接口，否则
        「确认」这件事就有两个入口、两套校验。
        """
        with self._database.unit_of_work() as session:
            invoice = self._load_invoice(session, invoice_id)
            self._require_not_voided(invoice)
            line = self._load_line(session, invoice, line_id)
            self._check_version(line, version)
            if line.status == LINE_STATUS_CONFIRMED:
                active = _active_purchase(line)
                raise ConflictError(
                    f"第 {line.line_no} 行已经确认入账，不能直接改。"
                    "改数字请改采购记录（会留下修改日志），换食材请先撤销确认。",
                    details={
                        "line_id": line.id,
                        "purchase_id": active.id if active is not None else None,
                    },
                )

            kind = (
                require_choice(line_kind, field="line_kind", allowed=LINE_KINDS)
                if line_kind is not UNSET
                else line.line_kind
            )
            given = {
                "description": description,
                "quantity": quantity,
                "purchase_unit": purchase_unit,
                "unit_price": unit_price,
                "line_amount": line_amount,
                "food_item_id": food_item_id,
                "purchase_date": purchase_date,
                "source_name": source_name,
                "currency": currency,
            }
            changes = {
                name: value for name, value in given.items() if value is not UNSET
            }
            values = self._clean_line_values(session, kind=kind, **changes)
            for name, value in values.items():
                setattr(line, name, value)
            line.line_kind = kind

            if line.review_metadata:
                review = _review_metadata(line)
                reviewed = set(changes)
                if line_kind is not UNSET:
                    reviewed.add("line_kind")
                review["issues"] = [issue for issue in review.get("issues", [])
                                    if issue["field"] not in reviewed]
                review["overrides"] = sorted(set(review.get("overrides", [])) |
                                             (reviewed & {"purchase_date", "source_name", "currency"}))
                line.review_metadata = json.dumps(review, ensure_ascii=False)

            if status is not UNSET:
                new_status = require_choice(
                    status, field="status", allowed=LINE_STATUSES_EDITABLE
                )
                line.status = new_status
                if new_status == LINE_STATUS_PENDING:
                    # 改回待确认就把跳过原因清掉：留着会让界面显示一行自相矛盾的话。
                    line.skip_reason = None
                invoice.completed_at = None
            if skip_reason is not UNSET:
                line.skip_reason = optional_text(
                    skip_reason, field="skip_reason", max_length=SKIP_REASON_MAX_LENGTH
                )

            line.version += 1
            session.flush()
            return InvoiceLineView.of(
                line,
                candidates=self._match_candidates(
                    session,
                    description=line.description,
                    source_name=line.source_name or invoice.source_name,
                ),
            )

    # --- U03：入库前的食材页 ------------------------------------------------

    def food_item_intake(self, invoice_ids: Sequence[int]) -> FoodItemIntakeView:
        """入库前那一页：这一批里**初次入库**的商品描述，按规范化描述去重。

        **判据是采购历史上的精确命中**（`purchases.original_description_normalized`，
        索引已在）。命中 → 食材已知，这一行不需要人做任何决定；没命中 → 进这一页。

        ⚠️ **不拿「这一行有没有 food_item_id」当判据**：10.C 会按关键词自动建一条
        食材，那是系统猜的。它仍然有用——它是这一页上的预填，而这一页存在的理由
        就是让人看它一眼。

        ⚠️ **整批一页，不按单据、不按供应商分页**（2026-12-05 已定）。R04 的
        「Frozen Tofu Puffs 10BAGx908G/CTN」与「油豆泡 908gx10袋/箱」是同一行的
        中英两列，去重后只问一次。

        ⚠️ **U02 的对账不是这里的硬闸门。** 「数据定稿」只要求四个必填值齐、没有
        拦路的待核对问题。把 `page_check == balanced` 做成硬条件会把**纸面上根本
        没有总额**的手写单全部挡在入库之外——而那是常态（样本 R01/R02 有总额，
        更多的手写单没有）。对账结果在单据响应里，界面照常摆出来。
        """
        ids = sorted({int(value) for value in invoice_ids})
        if not ids:
            raise ValidationError("请至少指定一张单据。", details={"field": "invoice_ids"})
        with self._database.unit_of_work() as session:
            repository = InvoiceRepository(session)
            purchases = PurchaseRepository(session)
            ready = needs = incomplete = booked = 0
            ready_lines: list[dict[str, Any]] = []
            grouped: dict[str, dict[str, Any]] = {}
            selected_grouped: dict[str, dict[str, Any]] = {}
            known: dict[str, int | None] = {}
            for invoice_id in ids:
                invoice = repository.get(invoice_id)
                if invoice is None:
                    raise NotFoundError(
                        f"单据 {invoice_id} 不存在。", details={"invoice_id": invoice_id}
                    )
                if invoice.voided_at is not None or invoice.not_purchase_at is not None:
                    # 作废的与归档成「不是进货单」的都不进这一页：它们不会入库。
                    continue
                for line in invoice.lines:
                    key = normalize_name(line.description or "")
                    if key and key not in known:
                        known[key] = _history_food_item_id(purchases, line.description)
                    stage = _line_stage(
                        line, history_food_item_id=known.get(key) if key else None
                    )
                    if (
                        line.status == LINE_STATUS_PENDING
                        and line.line_kind == LINE_KIND_PURCHASE
                        and line.food_item_id is not None
                        and (_review_metadata(line).get("food_item_match") or {}).get("reason")
                        == FOOD_ITEM_FROM_INTAKE_PAGE
                    ):
                        selected = selected_grouped.setdefault(key, {
                            "description": line.description or "",
                            "invoice_ids": [], "line_ids": [], "line": line,
                        })
                        selected["invoice_ids"].append(invoice.id)
                        selected["line_ids"].append(line.id)
                    if stage == LINE_STAGE_SKIPPED:
                        continue
                    if stage == LINE_STAGE_BOOKED:
                        booked += 1
                        continue
                    if stage == LINE_STAGE_INCOMPLETE:
                        incomplete += 1
                        continue
                    if stage == LINE_STAGE_READY:
                        ready += 1
                        item = line.food_item
                        if item is None and known.get(key) is not None:
                            item = FoodItemRepository(session).get(known[key])
                        ready_lines.append({
                            "invoice_id": invoice.id, "line_id": line.id,
                            "food_item_id": item.id if item is not None else None,
                            "base_unit": item.base_unit if item is not None else None,
                            "purchase_unit": line.purchase_unit,
                            "source_name": line.source_name or invoice.source_name,
                            "description": line.description,
                            "pack_spec_decision": _intake_pack_decision(
                                line, line.source_name or invoice.source_name),
                        })
                        continue
                    needs += 1
                    entry = grouped.setdefault(key, {
                        "description": line.description or "",
                        "invoice_ids": [],
                        "line_ids": [],
                        "line": line,
                    })
                    entry["invoice_ids"].append(invoice.id)
                    entry["line_ids"].append(line.id)
            def entry_view(key: str, data: dict[str, Any]) -> FoodItemIntakeEntry:
                keywords = matching.extract_keywords(data["description"])
                return FoodItemIntakeEntry(
                    description=data["description"],
                    description_normalized=key,
                    suggested_name=(
                        keywords.name or keywords.name_zh or data["description"]
                    ),
                    suggested_name_zh=(keywords.name_zh if keywords.name else None),
                    line_count=len(data["line_ids"]),
                    invoice_ids=tuple(sorted(set(data["invoice_ids"]))),
                    line_ids=tuple(data["line_ids"]),
                    food_item=(
                        FoodItemView.of(data["line"].food_item)
                        if data["line"].food_item is not None
                        else None
                    ),
                    food_item_match=_review_metadata(data["line"]).get("food_item_match"),
                    purchase_unit=data["line"].purchase_unit,
                    source_name=(
                        data["line"].source_name or data["line"].invoice.source_name
                    ),
                    candidates=self._match_candidates(
                        session,
                        description=data["description"],
                        source_name=(
                            data["line"].source_name or data["line"].invoice.source_name
                        ),
                    ),
                )

            entries = tuple(entry_view(key, data) for key, data in grouped.items())
            selected_entries = tuple(
                entry_view(key, data) for key, data in selected_grouped.items()
            )
            notes: list[str] = []
            if not entries and not selected_entries and (ready or booked):
                notes.append(
                    "这一批没有初次入库的商品——每一句描述以前都确认过食材，"
                    "直接入库即可。"
                )
            if incomplete:
                notes.append(
                    f"还有 {incomplete} 行的数字没填齐（或者挂着待核对的问题），"
                    "它们不在这一页上，也不会入库。"
                )
            return FoodItemIntakeView(
                entries=entries,
                selected_entries=selected_entries,
                invoice_ids=tuple(ids),
                ready_line_count=ready,
                ready_lines=tuple(ready_lines),
                needs_food_item_line_count=needs,
                incomplete_line_count=incomplete,
                booked_line_count=booked,
                notes=tuple(notes),
            )

    def assign_food_item(
        self,
        invoice_ids: Sequence[int],
        *,
        description_normalized: Any,
        food_item_id: Any,
    ) -> FoodItemIntakeView:
        """在食材页上把一句描述挂到一个食材上——**这一批里所有写着这句话的行一起挂**。

        去重的代价在这里兑现：人点一下，同一句描述在三张单上的五行一起挂上。
        ⚠️ 它**只改草稿上的 `food_item_id`，不写 `purchases`**。写采购记录仍然只有
        一个入口——`confirm_lines`（步骤 05 的规则一个字都没改，只是「确认」那一下
        挪到了这一页之后）。
        """
        ids = sorted({int(value) for value in invoice_ids})
        key = require_text(
            description_normalized, field="description_normalized",
            max_length=DESCRIPTION_MAX_LENGTH,
        )
        if type(food_item_id) is not int or food_item_id < 1:
            raise ValidationError(
                "food_item_id 必须是正整数。", details={"field": "food_item_id"}
            )
        with self._database.unit_of_work() as session:
            if FoodItemRepository(session).get(food_item_id) is None:
                raise NotFoundError(
                    f"食材 {food_item_id} 不存在。", details={"food_item_id": food_item_id}
                )
            repository = InvoiceRepository(session)
            touched = 0
            for invoice_id in ids:
                invoice = repository.get(invoice_id)
                if invoice is None:
                    raise NotFoundError(
                        f"单据 {invoice_id} 不存在。", details={"invoice_id": invoice_id}
                    )
                if invoice.voided_at is not None or invoice.not_purchase_at is not None:
                    continue
                for line in invoice.lines:
                    if line.status != LINE_STATUS_PENDING:
                        continue
                    if line.line_kind != LINE_KIND_PURCHASE:
                        continue
                    if normalize_name(line.description or "") != key:
                        continue
                    line.food_item_id = food_item_id
                    # 人点过的那一下要留个记号：采购历史要等入库才写，只看历史命中
                    # 这一行会永远停在「待建食材」上。记号落在 10.C 已经在用的
                    # 那个地方，不另开列。
                    review = _review_metadata(line)
                    review.pop("intake_pack_spec", None)
                    review["food_item_match"] = {
                        "reason": FOOD_ITEM_FROM_INTAKE_PAGE,
                        "food_item_id": food_item_id,
                    }
                    line.review_metadata = json.dumps(review, ensure_ascii=False)
                    line.version += 1
                    touched += 1
            if touched == 0:
                raise ConflictError(
                    "这一批里已经没有写着这句描述、还没入库的行了，请刷新这一页。",
                    details={"description_normalized": key},
                )
            session.flush()
        logger.info(
            "food-item intake: %s lines mapped to food item %s", touched, food_item_id
        )
        return self.food_item_intake(ids)

    def create_and_assign_food_item(
        self, invoice_ids: Sequence[int], *, description_normalized: Any,
        item: dict[str, Any], pack_spec: dict[str, Any] | None,
    ) -> FoodItemIntakeView:
        """Create item, preferred package, and draft assignments atomically."""
        from src.services.purchasing.prices import PriceService
        from src.services.catalog.units import canonical_packaging_unit
        ids = sorted({int(value) for value in invoice_ids})
        key = require_text(description_normalized, field="description_normalized",
                           max_length=DESCRIPTION_MAX_LENGTH)
        with self._database.unit_of_work() as session:
            created = PriceService(self._database).create_food_item_with_pack_spec(
                session=session, item=item, pack_spec=pack_spec)
            repository = InvoiceRepository(session)
            touched = 0
            for invoice_id in ids:
                invoice = repository.get(invoice_id)
                if invoice is None:
                    raise NotFoundError(f"单据 {invoice_id} 不存在。")
                if invoice.voided_at is not None or invoice.not_purchase_at is not None:
                    continue
                for line in invoice.lines:
                    if (line.status != LINE_STATUS_PENDING or line.line_kind != LINE_KIND_PURCHASE
                            or normalize_name(line.description or "") != key):
                        continue
                    line.food_item_id = created.id
                    review = _review_metadata(line)
                    review.pop("intake_pack_spec", None)
                    source_name = line.source_name or invoice.source_name
                    if (pack_spec is not None
                            and canonical_packaging_unit(line.purchase_unit) is not None
                            and canonical_packaging_unit(line.purchase_unit)
                            == canonical_packaging_unit(pack_spec.get("purchase_unit"))
                            and normalize_name(source_name or "")
                            == normalize_name(pack_spec.get("source_name") or "")):
                        review["intake_pack_spec"] = {
                            "decision": pack_spec,
                            "food_item_id": created.id,
                            "description_normalized": key,
                            "source_name_normalized": normalize_name(source_name or ""),
                            "purchase_unit": canonical_packaging_unit(line.purchase_unit),
                        }
                    review["food_item_match"] = {
                        "reason": FOOD_ITEM_FROM_INTAKE_PAGE,
                        "food_item_id": created.id,
                    }
                    line.review_metadata = json.dumps(review, ensure_ascii=False)
                    line.version += 1
                    touched += 1
            if touched == 0:
                raise ConflictError("这一批已没有可挂接的行；食材和规格都没有创建。")
            session.flush()
        return self.food_item_intake(ids)

    def unassign_food_item(
        self, invoice_ids: Sequence[int], *, description_normalized: Any
    ) -> FoodItemIntakeView:
        """撤销食材页上的人工选择；只处理尚未入账且由此页挂上的行。"""
        ids = sorted({int(value) for value in invoice_ids})
        key = require_text(
            description_normalized, field="description_normalized",
            max_length=DESCRIPTION_MAX_LENGTH,
        )
        with self._database.unit_of_work() as session:
            repository = InvoiceRepository(session)
            touched = 0
            for invoice_id in ids:
                invoice = repository.get(invoice_id)
                if invoice is None:
                    raise NotFoundError(
                        f"单据 {invoice_id} 不存在。", details={"invoice_id": invoice_id}
                    )
                if invoice.voided_at is not None or invoice.not_purchase_at is not None:
                    continue
                for line in invoice.lines:
                    if line.status != LINE_STATUS_PENDING or line.line_kind != LINE_KIND_PURCHASE:
                        continue
                    if normalize_name(line.description or "") != key:
                        continue
                    review = _review_metadata(line)
                    if (review.get("food_item_match") or {}).get("reason") != FOOD_ITEM_FROM_INTAKE_PAGE:
                        continue
                    line.food_item_id = None
                    review.pop("intake_pack_spec", None)
                    review.pop("food_item_match", None)
                    line.review_metadata = json.dumps(review, ensure_ascii=False)
                    line.version += 1
                    touched += 1
            if touched == 0:
                raise ConflictError(
                    "这句描述没有可取消的食材选择，请刷新这一页。",
                    details={"description_normalized": key},
                )
            session.flush()
        return self.food_item_intake(ids)

    def book_ready_lines(
        self, invoice_ids: Sequence[int], *, accept_amount_mismatch: bool = False,
        pack_specs: dict[int, dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """把「数据定稿、食材已知」的行入库——**挂上食材的那一下才写 `purchases`**。

        ⚠️ **不阻断**：没挂上食材的行原样留着（「待建食材」），不进价格历史，
        也不拦住同一批里别的行。这正是 1.3 定的那一条。

        入账走的仍然是 `confirm_lines`——步骤 05 的「采购记录的唯一入口是对某一行
        点确认」一个字都没改，只是那一下从逐行核对的中途挪到了这一页。

        ⚠️ `accept_amount_mismatch` 是**这条路唯一的放宽**，2026-12-07 加的：
        入账收口到整张单据之后，逐行的「仍按纸面金额入账」没有了入口，而
        `AmountMismatchError` 是**人才答得上来的问题**（「原件上写的确实是这个数
        吗」）——不给它一条路，一张行内算术对不平的单子就谁也入不了账。
        默认仍是 `False`：第一次 book 照旧把那几行报成 `failed`，**人看过差额、
        点过那一下**才带 `True` 重发。⚠️ 它作用在这一次 book 的**所有**行上，
        不是只放过某几行——界面在重发之前要把是哪几行、差多少写出来。
        """
        ids = sorted({int(value) for value in invoice_ids})
        view = self.food_item_intake(ids)
        if view.ready_line_count == 0:
            raise ConflictError(
                "这一批没有可以入库的行：要么数字还没填齐，要么还在等食材。",
                details={
                    "needs_food_item_line_count": view.needs_food_item_line_count,
                    "incomplete_line_count": view.incomplete_line_count,
                },
            )
        results: list[ConfirmResult] = []
        pack_specs = pack_specs or {}
        ready_ids = {line["line_id"] for line in view.ready_lines}
        saved_decisions = {line["line_id"]: line["pack_spec_decision"]
                           for line in view.ready_lines if line["pack_spec_decision"] is not None}
        if set(pack_specs) - ready_ids:
            raise ValidationError("包装规格里有当前不能入库的行。", details={"field": "pack_specs"})
        for invoice_id in ids:
            options = self._ready_options(
                invoice_id, accept_amount_mismatch=accept_amount_mismatch
            )
            if options:
                results.extend(
                    self._confirm_one(invoice_id, replace(
                        option, pack_spec=pack_specs.get(option.line_id, saved_decisions.get(option.line_id))))
                    for option in options
                )
        booked = sum(1 for result in results if result.ok)
        return {
            "booked": booked,
            "failed": len(results) - booked,
            "results": tuple(results),
            "intake": self.food_item_intake(ids),
        }

    def _ready_options(
        self, invoice_id: int, *, accept_amount_mismatch: bool = False
    ) -> tuple[ConfirmOption, ...]:
        """这张单据上哪几行现在就能入库。读一次，确认在各自的事务里跑。"""
        with self._database.unit_of_work() as session:
            invoice = InvoiceRepository(session).get(invoice_id)
            if invoice is None or invoice.voided_at is not None:
                return ()
            if invoice.not_purchase_at is not None:
                return ()
            purchases = PurchaseRepository(session)
            known: dict[str, int | None] = {}
            chosen: list[ConfirmOption] = []
            for line in invoice.lines:
                key = normalize_name(line.description or "")
                if key and key not in known:
                    known[key] = _history_food_item_id(purchases, line.description)
                history_food_item_id = known.get(key) if key else None
                if _line_stage(
                    line, history_food_item_id=history_food_item_id
                ) != LINE_STAGE_READY:
                    continue
                # ⚠️ 行上还没挂食材、而历史**唯一**指向一条时，在这里把它带上。
                # 入库仍然要求显式给出 `food_item_id`（步骤 05 的规则没改），
                # 而这个值来自老板自己以前确认过的那些采购记录，不是系统猜的。
                chosen.append(ConfirmOption(
                    line_id=line.id,
                    version=line.version,
                    food_item_id=(
                        history_food_item_id
                        if line.food_item_id is None and history_food_item_id is not None
                        else UNSET
                    ),
                    accept_amount_mismatch=accept_amount_mismatch,
                ))
            return tuple(chosen)

    def accept_page_numbers(self, invoice_id: int) -> InvoiceView:
        """整页放行：把有落地证据的读数一次写进草稿（U02）。

        导师第 1 条的原话是「从首页到存好一张两行的单子要点大约 30 下，每多一行再多
        约 9 下」，那 9 下里有一半是逐格的「此数据正确」。这个方法把它们合成**一下**。

        **闸门写在数据里，不写在界面上**：这个接口写的就是 `PageCheckView.released`
        里的那些格子，一格不多。界面少判断一次，也就少一处可以绕过闸门的地方。

        ⚠️ **判据是 `released` 非空，不是 `status == balanced`**（2026-12-07）。
        两者原先是一回事，因为放行只有算术这一种证据；双模型一致的行内读数与
        整页是否对平无关。纸上无总额时，也能自动填好有一致证据的格子。

        **一次事务**：这是人点的**一下**，不是十次。⚠️ 这与「逐行确认一行失败不
        回滚其它行」不冲突——那条规矩是给**入账**定的，一行一条采购记录；这里写的
        是草稿值，没有任何一行会因此进价格历史。

        **只填空格子**，不覆盖人填过的值（`_released_cells` 与 `_agreed_cells`
        各自已经保证）。采购单位保存纸面原文，规范化留到入账时。
        """
        with self._database.unit_of_work() as session:
            invoice = self._load_invoice(session, invoice_id)
            self._require_not_voided(invoice)
            self._require_not_archived(invoice)
            check = _page_check(invoice)
            if not check.released:
                if check.status != PAGE_CHECK_BALANCED:
                    raise ConflictError(
                        "这一页还没对平，而且没有一格是两个模型读法一致的，不能整页"
                        "放行。请逐格核对，或者先按提示改掉指出来的那一格。",
                        details={
                            "invoice_id": invoice_id,
                            "page_check_status": check.status,
                        },
                    )
                raise ConflictError(
                    "这一页能放行的格子已经都填好了，没有需要放行的格子。",
                    details={"invoice_id": invoice_id},
                )
            by_line: dict[int, list[ReleasedCell]] = {}
            for cell in check.released:
                by_line.setdefault(cell.line_id, []).append(cell)
            for line in invoice.lines:
                cells = by_line.get(line.id)
                if not cells:
                    continue
                for cell in cells:
                    setattr(line, cell.field, cell.value)
                if line.review_metadata:
                    review = _review_metadata(line)
                    # ⚠️ 两套名字：`cell.field` 是草稿列名，`issues` 里的 `field` 是
                    # 识别契约里的字段名（`LINE_FIELDS`）。三格数字两边同名，商品名称
                    # 不同（`description` vs `item_description`），所以两个都放进去。
                    filled = {cell.field for cell in cells}
                    filled |= {
                        _TEXT_RELEASE_FIELDS[name][0]
                        for name in filled
                        if name in _TEXT_RELEASE_FIELDS
                    }
                    review["issues"] = [
                        issue for issue in review.get("issues", [])
                        if issue["field"] not in filled
                    ]
                    line.review_metadata = json.dumps(review, ensure_ascii=False)
                line.version += 1
            session.flush()
            logger.info(
                "invoice %s page-released %s cells on %s lines",
                invoice_id, len(check.released), len(by_line),
            )
            return self._view(session, invoice, with_candidates=True)

    def delete_line(self, invoice_id: int, line_id: int) -> None:
        """删掉一行。

        只允许删**手工加的**行（`raw_fields` 为 NULL）：识别出来的行是单据上真实存在
        的内容，删掉就和原件对不上了——那种情况请标成 `skipped` 并写一句原因。
        已确认的行也不能删，要先撤销确认。
        """
        with self._database.unit_of_work() as session:
            invoice = self._load_invoice(session, invoice_id)
            self._require_not_voided(invoice)
            line = self._load_line(session, invoice, line_id)
            if line.status == LINE_STATUS_CONFIRMED:
                raise ConflictError(
                    f"第 {line.line_no} 行已经确认入账，不能删除；请先撤销确认。",
                    details={"line_id": line.id},
                )
            if line.raw_fields is not None:
                raise ConflictError(
                    f"第 {line.line_no} 行来自单据识别结果，不能删除——"
                    "删了就和原件对不上了。不该入账的行请标成 skipped 并写一句原因。",
                    details={"line_id": line.id},
                )
            InvoiceLineRepository(session).delete(line)
            session.flush()

    # --- 逐行确认 ---

    def confirm_lines(
        self, invoice_id: int, *, options: Sequence[ConfirmOption] | None = None
    ) -> ConfirmOutcome:
        """确认选定的行；`options` 为 None 表示「把所有待确认的行都确认掉」。

        **每行一个事务，逐行独立**：成功的行入账，失败的行原样留着并带回自己的错误。
        这正是验收里「三行只确认两行时只有两条采购记录」那一条，也是
        `imp_notes.md` 4.7 的要求——不能因为一两行模糊就卡住其它正确的行。
        """
        if options is None:
            with self._database.unit_of_work() as session:
                invoice = self._load_invoice(session, invoice_id)
                self._require_not_voided(invoice)
                self._require_not_archived(invoice)
                options = tuple(
                    ConfirmOption(line_id=line.id)
                    for line in invoice.lines
                    if line.status == LINE_STATUS_PENDING
                )
        if not options:
            raise ValidationError(
                "这张单据上没有待确认的行。",
                details={"invoice_id": invoice_id},
            )

        results = tuple(self._confirm_one(invoice_id, option) for option in options)
        return ConfirmOutcome(results=results, invoice=self.get_invoice(invoice_id))

    def unconfirm_line(
        self, invoice_id: int, line_id: int, *, version: int | None = None, reason: Any = None
    ) -> InvoiceLineView:
        """撤销一行的确认：作废它的采购记录，行退回待确认。

        作废而不是删除——采购记录要能解释「这个数字曾经存在过、什么时候被撤销的」
        （步骤 04 的软删 + 修改日志）。行上的**原始识别值不动**，那是单据事实。
        """
        with self._database.unit_of_work() as session:
            invoice = self._load_invoice(session, invoice_id)
            line = self._load_line(session, invoice, line_id)
            self._check_version(line, version)
            if line.status != LINE_STATUS_CONFIRMED:
                raise ConflictError(
                    f"第 {line.line_no} 行当前不是已确认状态（{line.status}），"
                    "没有可撤销的确认。",
                    details={"line_id": line.id, "status": line.status},
                )
            active = _active_purchase(line)
            if active is not None:
                clean_reason = optional_text(
                    reason, field="reason", max_length=SKIP_REASON_MAX_LENGTH
                )
                self._purchases.void_purchase(
                    active.id,
                    reason=clean_reason
                    or f"撤销发票 #{invoice.id} 第 {line.line_no} 行的确认",
                    session=session,
                )
            line.status = LINE_STATUS_PENDING
            line.confirmed_at = None
            line.version += 1
            invoice.completed_at = None
            session.flush()
            session.refresh(line)
            return InvoiceLineView.of(
                line,
                candidates=self._match_candidates(
                    session,
                    description=line.description,
                    source_name=line.source_name or invoice.source_name,
                ),
            )

    # --- 收口与作废 ---

    def reopen_invoice(self, invoice_id: int) -> InvoiceView:
        """让已完成单据重新进入审核；已确认的采购记录保持原样。"""
        with self._database.unit_of_work() as session:
            invoice = self._load_invoice(session, invoice_id)
            self._require_not_voided(invoice)
            if invoice.completed_at is None:
                raise ConflictError(
                    "这张单据已经可以编辑，请重新读取详情。",
                    details={"invoice_id": invoice_id},
                )
            invoice.completed_at = None
            session.flush()
            return self._view(session, invoice, with_candidates=True)

    def mark_not_purchase(self, invoice_id: int) -> InvoiceView:
        """「这不是进货单」：一下归档整张单据（U01a）。

        导师第 8 条：废油回收单（R06，没有金额）与外卖平台出餐单（R08，是销售）
        现在只能删掉，或者一行行写原因跳过。这个方法是第三条路。

        **归档做的事与不做的事**：

        - **不建草稿、不写采购记录、不要求逐行写跳过原因。** 行留在原地，原件留在
          原地，整理页上那几页也留在原地——只是这张单据不再要求任何人处理它。
        - **可撤销**（`clear_not_purchase`），撤销之后一个字都没变。

        **一道拦路：已经入账的行。** 有未作废的采购记录时报 409 并指出下一步——
        那条路是「撤销确认」或作废单据加采购修订，不能让归档顺手把价格历史里的
        数字删掉。⚠️ 这与 `void_invoice` 刻意不同：那个方法会作废采购记录，所以它
        要求调用方把已确认行的 id 核对一遍；归档不碰采购记录，于是只需要挡住。

        **整理页上的那几页一起归档。** 这张草稿是从哪几页来的，`intake_review_links`
        知道；不一起标的话，整理页上那几张卡片会继续说「填表中」，而填表这件事
        已经不存在了——那是界面上看得见、却与事实相反的残留（与第 17 节 ④ 同一条
        理由，只是那边的处置是删、这边是归档）。
        """
        with self._database.unit_of_work() as session:
            invoice = self._load_invoice(session, invoice_id)
            self._require_not_voided(invoice)
            if invoice.not_purchase_at is not None:
                raise ConflictError(
                    f"单据 {invoice_id} 已经归档为「不是进货单」了。",
                    details={
                        "invoice_id": invoice_id,
                        "not_purchase_at": invoice.not_purchase_at.isoformat(),
                    },
                )
            booked = [
                line for line in invoice.lines if _active_purchase(line) is not None
            ]
            if booked:
                raise ConflictError(
                    f"这张单据有 {len(booked)} 行已经入账（第 "
                    f"{', '.join(str(line.line_no) for line in booked)} 行）。"
                    "请先在那几行上点「修改此行」撤销入账，再归档。",
                    details={
                        "invoice_id": invoice_id,
                        "booked_line_nos": [line.line_no for line in booked],
                    },
                )
            invoice.not_purchase_at = utcnow()
            archived_item_ids = self._archive_intake_items(session, invoice, archived=True)
            session.flush()
            logger.info(
                "invoice %s archived as not-a-purchase (intake items: %s)",
                invoice_id,
                archived_item_ids,
            )
            return self._view(session, invoice, with_candidates=True)

    def clear_not_purchase(self, invoice_id: int) -> InvoiceView:
        """撤销「这不是进货单」。单据与整理页上的那几页一起回到原来的样子。"""
        with self._database.unit_of_work() as session:
            invoice = self._load_invoice(session, invoice_id)
            self._require_not_voided(invoice)
            if invoice.not_purchase_at is None:
                raise ConflictError(
                    f"单据 {invoice_id} 没有归档过，不需要撤销。",
                    details={"invoice_id": invoice_id},
                )
            invoice.not_purchase_at = None
            self._archive_intake_items(session, invoice, archived=False)
            session.flush()
            return self._view(session, invoice, with_candidates=True)

    @staticmethod
    def _archive_intake_items(
        session: Session, invoice: Invoice, *, archived: bool
    ) -> list[int]:
        """把这张草稿来源的整理页内容一起归档 / 撤销归档，返回受影响的 id。

        ⚠️ 版本号**不动**：这些内容正在填表中（`handed_off_at` 不为 null），整理页
        本来就不接受对它们的整理命令，动版本号只会让别的标签页上那张卡片无端 409。
        """
        links = IntakeReviewRepository(session).links_for_invoice(invoice.id)
        touched: list[int] = []
        for link in links:
            item = link.item
            if item is None:  # pragma: no cover - 链接的外键保证它在
                continue
            if (item.not_purchase_at is not None) == archived:
                continue
            item.not_purchase_at = invoice.not_purchase_at if archived else None
            touched.append(item.id)
        return touched

    def complete_invoice(self, invoice_id: int) -> InvoiceView:
        """收口确认：老板审完所有行，确认这张单据处理完了。

        这一下是**漏行唯一会被拦住的时刻**，所以它刻意是个动作而不是自动推断：接口
        把「已确认 N 行、跳过 M 行、几个文件、对账差多少」摆出来，老板对一眼原件再点。
        还有待确认的行时不许完成——那不是"做完了"。

        对账差额超过容差**不阻止完成**，只在响应里带着提示：单据总额本身可能识别错，
        拿它卡住录入是本末倒置。
        """
        with self._database.unit_of_work() as session:
            invoice = self._load_invoice(session, invoice_id)
            self._require_not_voided(invoice)
            self._require_not_archived(invoice)
            if not invoice.lines:
                raise ConflictError(
                    "这张单据上还没有任何行，没法标成完成。"
                    "先识别或手工加行，再逐行确认。",
                    details={"invoice_id": invoice_id},
                )
            pending = [
                line.line_no
                for line in invoice.lines
                if line.status == LINE_STATUS_PENDING
            ]
            if pending:
                raise ConflictError(
                    f"还有 {len(pending)} 行没处理（第 "
                    f"{', '.join(str(number) for number in pending)} 行）。"
                    "每一行都要么确认、要么标成跳过，才能完成这张单据。",
                    details={"invoice_id": invoice_id, "pending_line_nos": pending},
                )
            if invoice.invoice_date is None:
                raise ConflictError(
                    "请先填写单据日期，再完成入库。",
                    details={"invoice_id": invoice_id, "field": "invoice_date"},
                )
            invoice.completed_at = utcnow()
            session.flush()
            return self._view(session, invoice, with_candidates=False)

    def void_invoice(
        self, invoice_id: int, *, confirmed_line_ids: Sequence[int] | None = None
    ) -> InvoiceView:
        """作废整张单据（传错了、重复了）。

        已确认行需要调用方明确提交当前行 ID；在同一事务内作废对应采购记录，
        保留修改日志，并让这些行退回待确认，避免价格历史继续计入废单。

        **原件跟着一起删。** 这条规则改过一次，原因是实跑踩到的死胡同：作废掉一张
        单据之后再传同一张照片，会撞上 `invoice_files.sha256` 的唯一索引，接口回
        409 并指回那张**界面上已经看不见**的单据——图传不进来，单据也打不开。

        原件删除后可以重新上传相同文件；已作废采购记录仍可追溯，但原图不再可查看。

        **批次来的单据：它在整理页上的那几页内容一并真删**（2026-11-24 反馈，
        第 17 节 ④）。用户的话是「清空数据，并彻底移除本张单据」，而一张删掉的单据
        在整理页上留几张「草稿已作废」的卡片，正是那种**界面上看得见、却什么也不
        回答**的残留。删的顺序与移除文件那条路一样（第 16 节）：撤销日志里指向这些
        内容的条目 → 送审链接 → 内容本身（候选随 ORM 级联）。`intake_files` 里的
        字节与磁盘上的原件**不删**——那份 PDF 的其它页可能还在整理页上。
        """
        with self._database.unit_of_work() as session:
            invoice = self._load_invoice(session, invoice_id)
            if invoice.voided_at is not None:
                raise ConflictError(
                    f"单据 {invoice_id} 已经作废过了。",
                    details={"voided_at": invoice.voided_at.isoformat()},
                )
            confirmed = [line for line in invoice.lines if line.status == LINE_STATUS_CONFIRMED]
            actual_ids = {line.id for line in confirmed}
            if confirmed and confirmed_line_ids is None:
                raise ConflictError(
                    f"这张单据有 {len(confirmed)} 行已经确认入账（第 "
                    f"{', '.join(str(line.line_no) for line in confirmed)} 行）；"
                    "请核对最新状态后再确认删除。",
                    details={
                        "invoice_id": invoice_id,
                        "confirmed_line_nos": [line.line_no for line in confirmed],
                        "confirmed_line_ids": sorted(actual_ids),
                    },
                )
            if confirmed_line_ids is not None and set(confirmed_line_ids) != actual_ids:
                raise ConflictError(
                    "单据的入账行已经变化，请刷新后重新确认删除。",
                    details={"invoice_id": invoice_id, "confirmed_line_ids": sorted(actual_ids)},
                )
            # 先处理指着这些文件的提取任务：还在排队或正在跑的会被拦下来（和删单个
            # 文件同一条规矩——worker 正要去读那份字节）。
            repository = InvoiceFileRepository(session)
            storage_keys = []
            for target in list(invoice.files):
                self._release_extraction_jobs(session, target)
                storage_keys.append(target.storage_key)
                repository.delete(target)
            for line in confirmed:
                active = _active_purchase(line)
                if active is not None:
                    self._purchases.void_purchase(
                        active.id,
                        reason=f"删除单据 #{invoice.id}，撤销第 {line.line_no} 行入账",
                        session=session,
                    )
                line.status = LINE_STATUS_PENDING
                line.confirmed_at = None
                line.version += 1
            invoice.completed_at = None
            invoice.voided_at = utcnow()
            # 整理页上的那几页：链接、撤销日志条目、内容本身，一起真删。
            links = IntakeReviewRepository(session).links_for_invoice(invoice.id)
            intake_items = [link.item for link in links]
            if intake_items:
                IntakeMoveRepository(session).forget_items([item.id for item in intake_items])
                for link in links:
                    session.delete(link)
                session.flush()
                for item in intake_items:
                    session.delete(item)
                logger.info(
                    "invoice voided with intake contents invoice=%s items=%s",
                    invoice.id,
                    len(intake_items),
                )
            try:
                session.flush()
            except IntegrityError as exc:
                raise ConflictError(
                    "这张单据的原件刚刚被另一次操作占用了（很可能是同时发起的重新"
                    "提取），没有删除。请刷新页面再试一次。",
                    details={"invoice_id": invoice_id},
                ) from exc
            _expire_collections(session, invoice)
            view = self._view(session, invoice, with_candidates=False)
        # 字节在事务提交之后再删：先删字节后回滚会留下指向空文件的记录。
        for key in storage_keys:
            self._storage.delete(key)
        return view

    # --- 内部实现 ---

    def _confirm_one(self, invoice_id: int, option: ConfirmOption) -> ConfirmResult:
        """确认一行。自己一个事务，自己捕获自己的错误。"""
        try:
            with self._database.unit_of_work() as session:
                invoice = self._load_invoice(session, invoice_id)
                self._require_not_voided(invoice)
                self._require_not_archived(invoice)
                line = self._load_line(session, invoice, option.line_id)
                self._check_version(line, option.version)

                if line.status == LINE_STATUS_CONFIRMED:
                    active = _active_purchase(line)
                    raise ConflictError(
                        f"第 {line.line_no} 行已经确认过了，不会重复记价。",
                        details={
                            "line_id": line.id,
                            "purchase_id": active.id if active is not None else None,
                        },
                    )
                if line.status == LINE_STATUS_SKIPPED:
                    raise ValidationError(
                        f"第 {line.line_no} 行标成了跳过。要入账请先把它改回待确认。",
                        details={"line_id": line.id, "status": line.status},
                    )

                issues = _review_metadata(line).get("issues", [])
                if issues:
                    raise ValidationError("这一行还有表格字段需要核对，请在程序里修改或确认保存相应字段。",
                                          details={"line_id": line.id, "issues": issues})
                food_item_id = self._resolve_food_item(session, line, option)
                missing = _missing_fields(line, food_item_id=food_item_id)
                if missing:
                    raise ValidationError(
                        f"第 {line.line_no} 行还缺 {', '.join(missing)}，不能确认。"
                        "认不出来的数字不会自动补 0，请先填上。",
                        details={"line_id": line.id, "missing_fields": list(missing)},
                    )

                # 重复确认的第一道防线：给出能看懂的 409。第二道是数据库上的
                # 局部唯一索引（挡并发），撞上了会是 IntegrityError。
                existing = PurchaseRepository(session).find_active_by_invoice_line(
                    line.id
                )
                if existing is not None:
                    raise ConflictError(
                        f"第 {line.line_no} 行已经有一条采购记录（#{existing.id}），"
                        "不会重复记价。",
                        details={"line_id": line.id, "purchase_id": existing.id},
                    )

                # 填表时挑的是这笔采购的单位。若它本身能用于价格比较，沿用用户
                # 刚挑的单位作为这条已有食材的长期计价单位；袋、箱等包装单位
                # 则保留原计价单位，继续走包装规格换算。
                chosen_unit = normalize_purchase_unit(line.purchase_unit or "")
                if option.new_food_item is None and food_item_id is not None:
                    food_item = FoodItemRepository(session).get(food_item_id)
                    if food_item is not None:
                        if chosen_unit in FOOD_ITEM_BASE_UNITS:
                            food_item.base_unit = chosen_unit
                        elif (food_item.base_unit in COUNTABLE_PACKAGE_UNITS
                              and chosen_unit in COUNTABLE_PACKAGE_UNITS):
                            # U21 遗留的「按袋计价」食材：这次确认了袋里装多少，
                            # 就以链子最终落到的计量单位修正它的计价口径。
                            decision = option.pack_spec
                            target = None
                            if decision and decision.get("mode") == "confirmed":
                                levels = decision.get("levels")
                                inner = (levels[-1].get("pack_unit") if isinstance(levels, list)
                                         and levels and isinstance(levels[-1], dict)
                                         else decision.get("pack_unit"))
                                target = normalize_purchase_unit(inner or "")
                            elif not decision or decision.get("mode") == "existing":
                                from src.services.catalog.units import MAX_PACK_CHAIN_LEVELS
                                source_name = _inherited(line, invoice, "source_name")
                                chain = PackSpecRepository(session).chain_for_purchase(
                                    food_item_id=food_item_id,
                                    source_name_normalized=(normalize_name(source_name)
                                                            if source_name else None),
                                    purchase_unit_normalized=chosen_unit,
                                    max_levels=MAX_PACK_CHAIN_LEVELS,
                                )
                                target = chain[-1].pack_unit if chain else None
                            if target in FOOD_ITEM_BASE_UNITS:
                                food_item.base_unit = target

                purchase = self._purchases.create_purchase(
                    session=session,
                    line_kind=line.line_kind,
                    food_item_id=food_item_id,
                    quantity=line.quantity,
                    purchase_unit=line.purchase_unit,
                    unit_price=line.unit_price,
                    line_amount=line.line_amount,
                    # 继承就发生在这一刻：行上有覆盖值用它，否则用单据头。
                    purchase_date=_inherited(line, invoice, "purchase_date"),
                    source_name=_inherited(line, invoice, "source_name"),
                    original_description=line.description,
                    currency=_inherited(line, invoice, "currency") or DEFAULT_CURRENCY,
                    entry_source=invoice.entry_source,
                    invoice_line_id=line.id,
                    accept_amount_mismatch=option.accept_amount_mismatch,
                    pack_spec=option.pack_spec,
                )
                if option.pack_spec and option.pack_spec.get("mode") == "confirmed" and option.pack_spec.get("remember", True):
                    # The template and this purchase commit or roll back together.
                    from src.services.purchasing.prices import PriceService
                    prices = PriceService(self._database)
                    if option.pack_spec.get("levels") is not None:
                        # 多级写法（2026-12-17，第 7 次）：每一级各存一条可复用的规格，
                        # 下一张单据只要确认最外面那一级。采购记录上冻结的仍然是
                        # `_purchase_pack_snapshot()` 折出来的那个乘积，和这里存的
                        # 几条规格各走各的——以后谁改规格都不会改动这一笔。
                        saved_specs = prices.save_pack_chain(
                            session=session, food_item_id=food_item_id,
                            source_name=_inherited(line, invoice, "source_name"),
                            purchase_unit=line.purchase_unit,
                            levels=option.pack_spec.get("levels"),
                            spec_text=option.pack_spec.get("spec_text"),
                            change_kind=option.pack_spec.get("change_kind", "product_change"),
                            reason=option.pack_spec.get("reason"),
                        )
                        saved_spec = saved_specs[0]
                    else:
                        saved_spec, _, _ = prices.save_pack_spec(
                            session=session, food_item_id=food_item_id,
                            source_name=_inherited(line, invoice, "source_name"),
                            purchase_unit=line.purchase_unit,
                            pack_size=option.pack_spec.get("pack_size"),
                            pack_unit=option.pack_spec.get("pack_unit"),
                            spec_text=option.pack_spec.get("spec_text"),
                            change_kind=option.pack_spec.get("change_kind", "product_change"),
                            reason=option.pack_spec.get("reason"),
                        )
                    saved_purchase = PurchaseRepository(session).get(purchase.id)
                    assert saved_purchase is not None
                    saved_purchase.pack_spec_reference_id = saved_spec.id
                    saved_purchase.pack_spec_match = (
                        "exact_source" if saved_spec.source_name_normalized else "any_source")

                line.food_item_id = food_item_id
                line.status = LINE_STATUS_CONFIRMED
                line.confirmed_at = utcnow()
                line.version += 1
                # 步骤 10.13：老板**用这条食材确认过一行**，「待确认」就结束了。
                # 他是在看着裁剪图、数量与单价的情况下按下确认的——这正是这个标记
                # 要等的那一下。清不掉的话，一条已经被他认可的食材会一直在食材页
                # 上挂着「待确认」，那个标记很快就会被当成噪声忽略掉，于是真正
                # 需要看一眼的那些也跟着被忽略。
                self._clear_needs_review(session, food_item_id)
                # 行状态变了，收口确认要重做：否则「完成」会停留在一个过期的判断上。
                invoice.completed_at = None
                session.flush()
                logger.info(
                    "invoice line confirmed invoice=%s line=%s purchase=%s",
                    invoice_id,
                    line.id,
                    purchase.id,
                )
                return ConfirmResult(
                    line_id=option.line_id, ok=True, purchase_id=purchase.id
                )
        except AppError as exc:
            return ConfirmResult(
                line_id=option.line_id,
                ok=False,
                error_code=exc.code,
                error_message=exc.message,
                error_details=exc.details or None,
            )
        except IntegrityError:
            # 并发确认同一行：局部唯一索引挡住了第二个。事务已经回滚，没有写进去
            # 半条记录，所以这里可以明确说"已经确认过了"。
            logger.info(
                "concurrent confirm blocked by unique index invoice=%s line=%s",
                invoice_id,
                option.line_id,
            )
            return ConfirmResult(
                line_id=option.line_id,
                ok=False,
                error_code="conflict",
                error_message="这一行刚刚已经被确认过了（并发提交），不会重复记价。",
                error_details={"line_id": option.line_id},
            )

    def _resolve_food_item(
        self, session: Session, line: InvoiceLine, option: ConfirmOption
    ) -> int | None:
        """确定这一行入账用哪个食材：当场新建 > 请求指定 > 行上已有。"""
        if option.new_food_item is not None and option.food_item_id is not UNSET:
            raise ValidationError(
                "food_item_id 与 new_food_item 只能给一个：无法判断该用哪个食材。",
                details={"field": "new_food_item"},
            )
        if option.new_food_item is not None:
            payload = dict(option.new_food_item)
            unknown = sorted(
                set(payload)
                - {"name", "name_zh", "specification", "category_id", "base_unit", "use_purchase_unit_as_base"}
            )
            if unknown:
                raise ValidationError(
                    f"new_food_item 里有不认识的字段：{', '.join(unknown)}。",
                    details={"unknown_fields": unknown},
                )
            use_line_unit = payload.pop("use_purchase_unit_as_base", False)
            if type(use_line_unit) is not bool:
                raise ValidationError("use_purchase_unit_as_base 必须是布尔值。")
            if use_line_unit:
                # The invoice description stays intact on the purchase record.
                # A first-time food item has separate English/Chinese name slots.
                # Reuse the same conservative script/packaging splitter as OCR
                # auto-creation when a client sends the raw bilingual description.
                raw_name = payload.get("name")
                if isinstance(raw_name, str) and not payload.get("name_zh"):
                    keywords = matching.extract_keywords(raw_name)
                    if keywords.name and keywords.name_zh:
                        payload["name"] = keywords.name
                        payload["name_zh"] = keywords.name_zh
                name = payload.get("name")
                if isinstance(name, str) and name.strip():
                    normalized = normalize_name(name)
                    repository = FoodItemRepository(session)
                    existing = (repository.find_by_normalized_name(normalized)
                                or repository.find_by_normalized_name_zh(normalized))
                    if existing is not None:
                        return existing.id
                if "base_unit" in payload:
                    raise ValidationError("自动使用采购单位时无需再填写基础单位。")
                unit = normalize_purchase_unit(line.purchase_unit or "")
                if unit is None:
                    raise ValidationError(
                        "这行的采购单位无法识别；请先在本行填写实际单位后再确认入账。",
                        details={"field": "purchase_unit"},
                    )
                # ⚠️ **采购单位是计件单位时这条捷径不成立**（U24，2026-12-17）。
                # 「照着这一行的单位建」原本是为了省事：单据写 lbs，食材就按 lb 记。
                # 但单据写「箱」时照抄过去，建出来的就是一条按箱计价的食材——
                # 供应商把一箱装少一点，$/箱 一动不动，涨价就此看不见。
                #
                # 这里**不替他挑**一个计量单位：一箱装的是毫升还是克、装多少，
                # 单据上没有，猜出来的数会被一直拿去算价格。所以挡在这里，让他回到
                # 表单上挑一个单位、再填那条「1 箱 = 多少」的换算。
                #
                # `details` 带 `unit` 与 `unit_label`，界面据此说「填表的时候，
                # 写的是按「箱」记」——他要填的是那条换算，不是从头猜一个单位。
                if unit in COUNTABLE_PACKAGE_UNITS:
                    label = unit_label(unit)
                    raise ValidationError(
                        f"这行写的是按「{label}」买，而价格不能按{label}算："
                        f"{label}有大有小，供应商装少一点就看不出涨价。"
                        f"请挑一个能比较的单位，再填一条「1 {label} = 多少」的换算。",
                        details={
                            "field": "base_unit",
                            "reason": "countable_package_unit",
                            "unit": unit,
                            "unit_label": label,
                        },
                    )
                payload["base_unit"] = unit
            missing = sorted({"name", "category_id", "base_unit"} - set(payload))
            if missing:
                raise ValidationError(
                    f"当场新建食材至少要给 {', '.join(missing)}。",
                    details={"missing_fields": missing},
                )
            # 复用步骤 03 的快速新增，并加入**同一个事务**：确认失败就不会留下
            # 一条谁也没要的食材。
            created = self._ingredients.create_food_item(session=session, **payload)
            return created.id
        if option.food_item_id is not UNSET:
            return option.food_item_id
        return line.food_item_id

    @staticmethod
    def _clear_needs_review(session: Session, food_item_id: int | None) -> None:
        """这条食材已经被人用着确认过一行了，清掉「待确认」（步骤 10.13）。

        在同一个事务里改：确认那一行失败回滚时，这个标记也要跟着回去——否则会
        出现「行没入账，食材却算确认过了」。
        """
        if food_item_id is None:
            return
        food_item = FoodItemRepository(session).get(food_item_id)
        if food_item is not None and food_item.needs_review:
            food_item.needs_review = False

    def _store_files(
        self,
        session: Session,
        invoice: Invoice,
        uploads: Sequence[UploadedFile],
        *,
        start_order: int,
        allowed_extensions: tuple[str, ...] = ALLOWED_UPLOAD_EXTENSIONS,
    ) -> list[tuple[InvoiceFile, UploadedFile]]:
        """校验并保存一批文件，返回（文件记录, 原始上传）配对。

        判重在**存盘之前**：摘要一样就直接拒绝，不留下一份没人用的字节。同一次请求
        里传了两份相同的文件也算重复——否则一次误操作就能把同一张照片挂两遍。
        """
        repository = InvoiceFileRepository(session)
        seen: dict[str, str] = {}
        stored: list[tuple[InvoiceFile, UploadedFile]] = []
        for offset, upload in enumerate(uploads):
            extension = self._check_upload(upload, allowed_extensions=allowed_extensions)
            digest = hashlib.sha256(upload.content).hexdigest()
            if digest in seen:
                raise ValidationError(
                    f"这一批里有两个完全相同的文件（{seen[digest]} 与 "
                    f"{upload.original_name}），只保留一个即可。",
                    details={"sha256": digest},
                )
            seen[digest] = upload.original_name
            duplicate = repository.find_by_sha256(digest)
            if duplicate is not None:
                raise ConflictError(
                    f"这个文件已经上传过了，在单据 #{duplicate.invoice_id} 上"
                    f"（{duplicate.original_name}）。请去那张单据上接着审，"
                    "不用重新建一张。",
                    details={
                        "sha256": digest,
                        "invoice_id": duplicate.invoice_id,
                        "invoice_file_id": duplicate.id,
                    },
                )
            saved = self._storage.save(
                upload.content,
                original_name=upload.original_name,
                content_type=upload.content_type,
            )
            record = repository.add(
                InvoiceFile(
                    invoice_id=invoice.id,
                    storage_key=saved.key,
                    original_name=saved.original_name,
                    size=saved.size,
                    sha256=saved.sha256,
                    content_type=saved.content_type,
                    page_order=start_order + offset,
                )
            )
            stored.append((record, upload))
            logger.info(
                "invoice file stored invoice=%s file=%s ext=%s size=%s",
                invoice.id,
                record.id,
                extension,
                record.size,
            )
        return stored

    def _check_upload(self, upload: UploadedFile, *, allowed_extensions=ALLOWED_UPLOAD_EXTENSIONS) -> str:
        """类型与大小白名单。返回小写扩展名。"""
        if not upload.original_name or not upload.original_name.strip():
            raise ValidationError("上传文件缺少文件名。", details={"field": "files"})
        extension = upload_extension(upload.original_name)
        if extension not in allowed_extensions:
            raise ValidationError(
                f"不支持的文件类型 {extension or upload.original_name!r}。"
                f"可以上传：{', '.join(allowed_extensions)}。",
                details={
                    "field": "files",
                    "allowed_extensions": list(allowed_extensions),
                },
            )
        if not upload.content:
            raise ValidationError(
                f"文件 {upload.original_name} 是空的。", details={"field": "files"}
            )
        if len(upload.content) > self._upload_max_bytes:
            raise ValidationError(
                f"文件 {upload.original_name} 有 {len(upload.content)} 字节，"
                f"超过了单个文件 {self._upload_max_bytes} 字节的上限。",
                details={
                    "field": "files",
                    "max_bytes": self._upload_max_bytes,
                    "size": len(upload.content),
                },
            )
        return extension

    def _check_file_count(self, existing: int, incoming: int) -> None:
        if existing + incoming > MAX_FILES_PER_INVOICE:
            raise ValidationError(
                f"一张单据最多挂 {MAX_FILES_PER_INVOICE} 个文件"
                f"（已有 {existing} 个，这次要加 {incoming} 个）。",
                details={"field": "files", "max_files": MAX_FILES_PER_INVOICE},
            )

    def _recognize_into(
        self,
        session: Session,
        invoice: Invoice,
        stored: Sequence[tuple[InvoiceFile, UploadedFile]],
    ) -> None:
        """对第一个可识别的文件调一次识别器，把结果变成草稿。

        只识别一个文件、不做多页归并：归并、分流与预处理都要真实厂商的行为做依据，
        属于步骤 08。HEIC 跳过（只存不识别）。识别不出任何行也不报错——老板可以手工
        加行，这比"传不进来"有用得多。
        """
        target: tuple[InvoiceFile, UploadedFile] | None = None
        for record, upload in stored:
            if upload_extension(upload.original_name) in RECOGNIZABLE_EXTENSIONS:
                target = (record, upload)
                break
        if target is None:
            logger.info("no recognizable file on invoice=%s; draft stays empty", invoice.id)
            return

        record, upload = target
        result = self._recognizer.recognize(
            RecognitionRequest(
                content=upload.content,
                content_type=upload.content_type,
                original_name=upload.original_name,
                source_key=record.storage_key,
            )
        )
        self._apply_document_fields(invoice, result)
        repository = InvoiceLineRepository(session)
        for offset, recognized in enumerate(result.lines, start=1):
            repository.add(self._draft_line(invoice, recognized, line_no=offset))
        logger.info(
            "invoice draft built invoice=%s provider=%s is_fake=%s lines=%s",
            invoice.id,
            result.provider,
            result.is_fake,
            len(result.lines),
        )

    # --- 步骤 08 的提取写入口 ---

    def apply_extraction(
        self, session: Session, invoice_id: int, plan: Any, *, invoice_file_id: int | None
    ) -> int:
        """把一次提取的产出写进草稿，返回新建了几行。

        由 `services/extraction.ExtractionService` 在**它自己的事务里**调用，
        所以这里接收 Session 而不自己开事务——与步骤 04 的
        `create_purchase(session=...)` 同一个套路：要么和任务状态一起提交，
        要么一起回滚，不会留下半张草稿配一条"成功"的任务记录。

        三条口径：

        1. **不覆盖人填过的东西。** 单据头只填**当前为空**的字段；老板手打的
           供应商名不会被一次重新提取冲掉。
        2. **重新提取替换掉上一次的自动行。** 判据是 `version == 1`（没被人改过）
           且 `confirmed_at IS NULL`（没入账）且带着识别证据。改过的行
           （`version > 1`）**保留并跳过替换**——那是人的劳动，不能被一次重试抹掉。
        3. **提取永远不写采购记录。** 采购记录的唯一入口是老板点确认，
           所以「提取重试不导致采购重复入账」在结构上就成立。
        """
        invoice = self._load_invoice(session, invoice_id)
        self._require_not_voided(invoice)

        replaced = self._drop_previous_extraction(session, invoice)
        self._apply_extracted_header(invoice, plan)

        repository = InvoiceLineRepository(session)
        next_no = max((line.line_no for line in invoice.lines), default=0) + 1
        created = 0
        for offset, draft in enumerate(plan.lines):
            evidence = dict(draft.evidence)
            if invoice_file_id is not None:
                evidence.setdefault("file_id", invoice_file_id)
            repository.add(
                InvoiceLine(
                    invoice_id=invoice.id,
                    line_no=next_no + offset,
                    status=LINE_STATUS_PENDING,
                    line_kind=LINE_KIND_PURCHASE,
                    raw_fields=json.dumps(evidence, ensure_ascii=False),
                    review_metadata=json.dumps(draft.review, ensure_ascii=False),
                    page=draft.review.get("page"),
                    **draft.values,
                )
            )
            created += 1
        session.flush()
        logger.info(
            "extraction applied invoice=%s created=%s replaced=%s doc_class=%s",
            invoice.id,
            created,
            replaced,
            getattr(plan, "doc_class", None),
        )
        if replaced:
            plan.warnings.append(
                f"重新提取替换掉了上一次自动产生的 {replaced} 条草稿行"
                "（都没有被人改过、也没有入账）。"
            )
        return created

    def _drop_previous_extraction(self, session: Session, invoice: Invoice) -> int:
        """删掉上一次提取自动产生、而且没人碰过的草稿行。

        **人改过的行不删**。判据是 `version > 1`：修改与确认都会把 version 加一
        （见 `_check_version` 旁边那几处 `line.version += 1`），所以 `version == 1`
        等于「从识别出来到现在没人动过」。
        """
        kept_edited = 0
        removed = 0
        for line in list(invoice.lines):
            if line.confirmed_at is not None:
                continue
            if not line.raw_fields:
                continue  # 手工加的行没有识别证据，不属于提取产出
            evidence = _maybe_json(line.raw_fields)
            if "fields" not in evidence or "provider" not in evidence:
                continue  # 步骤 06 的表格批次行：形状不同，不碰
            if line.version > 1:
                kept_edited += 1
                continue
            session.delete(line)
            removed += 1
        if kept_edited:
            logger.info(
                "extraction kept %s edited draft lines on invoice=%s",
                kept_edited,
                invoice.id,
            )
        _expire_collections(session, invoice)
        return removed

    def _apply_extracted_header(self, invoice: Invoice, plan: Any) -> None:
        """只填当前为空的单据头字段，并记下这次提取的来源与原始证据。"""
        invoice.recognition_provider = plan.provider
        invoice.recognition_is_fake = plan.provider == FAKE_PROVIDER
        invoice.recognized_at = utcnow()
        if plan.raw_document_fields:
            invoice.raw_document_fields = plan.raw_document_fields
            invoice.header_reviewed_fields = "[]"

        header = plan.header or {}
        if invoice.source_name is None and header.get("source_name"):
            invoice.source_name = str(header["source_name"])[:SOURCE_NAME_MAX_LENGTH]
            invoice.source_name_normalized = normalize_name(invoice.source_name)
        if invoice.invoice_number is None and header.get("invoice_number"):
            invoice.invoice_number = str(header["invoice_number"])[
                :INVOICE_NUMBER_MAX_LENGTH
            ]
            invoice.invoice_number_normalized = normalize_name(invoice.invoice_number)
        if invoice.invoice_date is None and header.get("invoice_date"):
            invoice.invoice_date = _try_date(str(header["invoice_date"]))
        if invoice.invoice_total is None and header.get("invoice_total") is not None:
            invoice.invoice_total = header["invoice_total"]
        if invoice.currency is None and header.get("currency"):
            candidate = str(header["currency"]).strip().upper()
            # 明确识别到不支持的币种时留空，避免把它错记成默认美元。
            invoice.currency = candidate if candidate in CURRENCIES else None

    def _apply_document_fields(self, invoice: Invoice, result: RecognitionResult) -> None:
        """把单据头的识别结果落到字段上，解析不了的留空、原文另存。

        注意顺序：**先存原文，再试解析**。解析不出来是常事（`11/08/26`、`FAKE 286.00`
        这类写法），那时字段留空而原文还在，老板看得见单据上到底写了什么。
        """
        invoice.recognition_provider = result.provider
        invoice.recognition_is_fake = result.is_fake
        invoice.recognized_at = result.recognized_at
        invoice.raw_document_fields = _raw_document_fields_json(result)
        invoice.header_reviewed_fields = "[]"

        supplier = _recognized_text(result.document_field(FIELD_SUPPLIER))
        if supplier:
            try:
                invoice.source_name = optional_text(
                    supplier, field="source_name", max_length=SOURCE_NAME_MAX_LENGTH
                )
            except ValidationError:
                invoice.source_name = supplier[:SOURCE_NAME_MAX_LENGTH]
            invoice.source_name_normalized = (
                normalize_name(invoice.source_name) if invoice.source_name else None
            )

        number = _recognized_text(result.document_field(FIELD_INVOICE_NUMBER))
        if number:
            invoice.invoice_number = number.strip()[:INVOICE_NUMBER_MAX_LENGTH]
            invoice.invoice_number_normalized = normalize_name(invoice.invoice_number)

        invoice.invoice_date = _try_date(
            _recognized_text(result.document_field(FIELD_INVOICE_DATE))
        )
        invoice.invoice_total = _try_decimal(
            _recognized_text(result.document_field(FIELD_INVOICE_TOTAL)),
            scale=AMOUNT_SCALE,
        )

        currency = _recognized_text(result.document_field(FIELD_CURRENCY))
        if currency:
            candidate = currency.strip().upper()
            # 明确识别到不支持的币种时留空，避免把它错记成默认美元。
            invoice.currency = candidate if candidate in CURRENCIES else None

    def _draft_line(
        self, invoice: Invoice, recognized: RecognizedLine, *, line_no: int
    ) -> InvoiceLine:
        """把一条识别出来的行变成待确认的草稿行。

        数值能解析就预填，不能解析就留空——`unit_price` 认不出来绝不会变成 0。
        描述与单位按**原文**保留（不清洗、不猜），原始证据全部存进 `raw_fields`。
        """
        description = _recognized_text(recognized.get(FIELD_ITEM_DESCRIPTION))
        unit = _recognized_text(recognized.get(FIELD_UNIT))
        return InvoiceLine(
            invoice_id=invoice.id,
            line_no=line_no,
            status=LINE_STATUS_PENDING,
            line_kind=LINE_KIND_PURCHASE,
            description=(description.strip()[:DESCRIPTION_MAX_LENGTH] if description else None),
            quantity=_try_decimal(
                _recognized_text(recognized.get(FIELD_QUANTITY)), scale=QUANTITY_SCALE
            ),
            purchase_unit=(unit.strip()[:PURCHASE_UNIT_MAX_LENGTH] if unit else None),
            unit_price=_try_decimal(
                _recognized_text(recognized.get(FIELD_UNIT_PRICE)), scale=UNIT_PRICE_SCALE
            ),
            line_amount=_try_decimal(
                _recognized_text(recognized.get(FIELD_LINE_AMOUNT)), scale=AMOUNT_SCALE
            ),
            raw_fields=_raw_fields_json(recognized),
            page=recognized.page,
        )

    def _clean_line_values(
        self, session: Session, *, kind: str, **given: Any
    ) -> dict[str, Any]:
        """校验行上的业务字段。只处理传进来的那些键。

        数值允许为 null（草稿本来就可以留空），但给了值就按步骤 04 的规则解析——
        不接受 JSON 小数、不接受千分位、超出小数位数直接拒绝而不是四舍五入。
        调整行允许负数与 0 金额（退货 / 折让）。
        """
        allow_negative = kind == LINE_KIND_ADJUSTMENT
        values: dict[str, Any] = {}

        if "description" in given:
            values["description"] = optional_text(
                given["description"],
                field="description",
                max_length=DESCRIPTION_MAX_LENGTH,
            )
        if "purchase_unit" in given:
            values["purchase_unit"] = optional_text(
                given["purchase_unit"],
                field="purchase_unit",
                max_length=PURCHASE_UNIT_MAX_LENGTH,
            )
        if "source_name" in given:
            values["source_name"] = optional_text(
                given["source_name"],
                field="source_name",
                max_length=SOURCE_NAME_MAX_LENGTH,
            )
        if "quantity" in given:
            values["quantity"] = self._optional_decimal(
                given["quantity"],
                field="quantity",
                scale=QUANTITY_SCALE,
                allow_zero=False,
                allow_negative=allow_negative,
            )
        if "unit_price" in given:
            values["unit_price"] = self._optional_decimal(
                given["unit_price"],
                field="unit_price",
                scale=UNIT_PRICE_SCALE,
                allow_zero=True,
                allow_negative=allow_negative,
            )
        if "line_amount" in given:
            values["line_amount"] = self._optional_decimal(
                given["line_amount"],
                field="line_amount",
                scale=AMOUNT_SCALE,
                allow_zero=True,
                allow_negative=allow_negative,
            )
        if "purchase_date" in given:
            values["purchase_date"] = parse_purchase_date(given["purchase_date"])
        if "currency" in given:
            currency = given["currency"]
            values["currency"] = (
                None
                if currency is None
                else require_choice(
                    currency, field="currency", allowed=CURRENCIES, case="upper"
                )
            )
        if "food_item_id" in given:
            food_item_id = given["food_item_id"]
            if food_item_id is not None:
                self._require_food_item(session, food_item_id)
            values["food_item_id"] = food_item_id
        return values

    @staticmethod
    def _optional_decimal(
        value: Any,
        *,
        field: str,
        scale: int,
        allow_zero: bool,
        allow_negative: bool,
    ) -> Decimal | None:
        if value is None:
            return None
        return parse_decimal(
            value,
            field=field,
            scale=scale,
            allow_zero=allow_zero,
            allow_negative=allow_negative,
        )

    def _match_candidates(
        self,
        session: Session,
        *,
        description: str | None,
        source_name: str | None,
    ) -> tuple[MatchCandidateView, ...]:
        """「这句描述以前确认到哪个食材」。**两层**：先精确命中，不够再模糊找。

        第 1 层（05.6）：规范化后完全相同。走
        `original_description_normalized` 上的索引，全表有效、不受条数上限影响。

        第 2 层（10.4）：精确层**一条都没命中**时，把已确认的「描述 → 食材」映射
        取回内存按相似度比一遍。它吃的是三类真实写法：
        标点不同（`CHIX-BRST` 对 `CHIX BRST`）、抽掉元音的缩写（`CNTRY` 对
        `COUNTRY`，来自 Target 小票）、以及尾部粘着包装规格
        （`Beef Stomach - 牛肚6X44.10` 对 `beef stomach 牛肚`，来自 NewMoys
        的真实单据——同一个商品，一次写了箱规一次没写）。

        ⚠️ **第 2 层只在第 1 层空手时才跑。** 精确命中过的描述已经是确定答案，
        再掺几条"像的"进去只会让老板在确定答案旁边多读几条噪声。

        排序规则：**精确层整体优先，层内同来源优先、然后最近优先**。同一家供应商
        的同一句描述几乎一定是同一样东西；跨来源的也给出来，但排后面。一句描述
        历史上指向过多个食材时只排序、**不猜**——确认请求必须显式带上选中的那个。
        """
        if not description or not description.strip():
            return ()
        normalized = normalize_name(description)
        if not normalized:
            return ()
        source_normalized = normalize_name(source_name) if source_name else None
        repository = PurchaseRepository(session)

        rows = repository.description_history(normalized, limit=MATCH_HISTORY_LIMIT)
        if rows:
            grouped: dict[int, dict[str, Any]] = {}
            for row in rows:
                bucket = grouped.setdefault(
                    row.food_item_id,
                    {
                        "count": 0,
                        "last_purchase_id": row.purchase_id,
                        "last_purchase_date": row.purchase_date,
                        "same_source": False,
                    },
                )
                bucket["count"] += 1
                if (
                    source_normalized is not None
                    and row.source_name_normalized == source_normalized
                ):
                    bucket["same_source"] = True
            candidates = self._candidates_from(
                session,
                grouped,
                match_reason=matching.REASON_DESCRIPTION_EXACT,
                score=1.0,
            )
            candidates.sort(
                key=lambda item: (item.same_source, item.last_purchase_id), reverse=True
            )
            return tuple(candidates[:MATCH_CANDIDATE_LIMIT])

        return self._fuzzy_description_candidates(
            session,
            normalized=normalized,
            source_normalized=source_normalized,
            repository=repository,
        )

    def _fuzzy_description_candidates(
        self,
        session: Session,
        *,
        normalized: str,
        source_normalized: str | None,
        repository: PurchaseRepository,
    ) -> tuple[MatchCandidateView, ...]:
        """按相似度在已确认的「描述 → 食材」映射里找候选（步骤 10.4）。

        用**双向**相似度（`matching.similarity`）而不是单向覆盖：两边都是完整的
        商品描述，单向分会把短描述判成"完全被涵盖"——`pork` 对
        `pork spare rib(cube) 靓排粒` 单向是 1.0，而 NewMoys 的单据上它们是两样
        不同的东西（`Pork - CT` 与 `Pork Spare Rib(Cube)` 各有自己的价格）。
        """
        prepared = matching.prepare(normalized)
        if prepared.is_empty:
            # 描述里只有数字、单位与版式字（真实小票上有 `LCC SYSTEM USE ONLY`
            # 这种），比什么都不像。此时不给候选，而不是给一条分数最高的凑数。
            return ()
        mappings = repository.description_mappings(limit=MATCH_MAPPING_LIMIT)
        grouped: dict[int, dict[str, Any]] = {}
        for row in mappings:
            score = matching.similarity(prepared, matching.prepare(row.description_normalized))
            if score < matching.SUGGEST_MIN_SCORE:
                continue
            bucket = grouped.get(row.food_item_id)
            same_source = (
                source_normalized is not None
                and row.source_name_normalized == source_normalized
            )
            if bucket is None:
                grouped[row.food_item_id] = {
                    "count": row.purchase_count,
                    "last_purchase_id": row.last_purchase_id,
                    "last_purchase_date": row.last_purchase_date,
                    "same_source": same_source,
                    "score": score,
                    "matched_description": row.description_normalized,
                }
                continue
            bucket["count"] += row.purchase_count
            bucket["same_source"] = bucket["same_source"] or same_source
            if row.last_purchase_id > bucket["last_purchase_id"]:
                bucket["last_purchase_id"] = row.last_purchase_id
                bucket["last_purchase_date"] = row.last_purchase_date
            if score > bucket["score"]:
                # 同一条食材可能有好几句相似的历史描述：记下**最像的那一句**，
                # 界面要把它显示出来，否则老板不知道这个候选是怎么来的。
                bucket["score"] = score
                bucket["matched_description"] = row.description_normalized
        if not grouped:
            return ()
        candidates = self._candidates_from(
            session, grouped, match_reason=matching.REASON_DESCRIPTION_FUZZY
        )
        # 模糊层按**相似度**优先，同分再看同来源与最近：这一层里"有多像"才是
        # 主要依据，而精确层里所有候选一样像（都是 1.0），那时才轮到来源与时间。
        candidates.sort(
            key=lambda item: (
                item.score or 0.0,
                item.same_source,
                item.last_purchase_id,
            ),
            reverse=True,
        )
        return tuple(candidates[:MATCH_CANDIDATE_LIMIT])

    @staticmethod
    def _candidates_from(
        session: Session,
        grouped: dict[int, dict[str, Any]],
        *,
        match_reason: str,
        score: float | None = None,
    ) -> list[MatchCandidateView]:
        """把「食材 id → 聚合依据」变成候选视图。两层共用，排序由调用方决定。"""
        repository = FoodItemRepository(session)
        candidates: list[MatchCandidateView] = []
        for food_item_id, bucket in grouped.items():
            food_item = repository.get(food_item_id)
            if food_item is None:  # pragma: no cover - 外键保证它在
                continue
            raw_score = score if score is not None else bucket.get("score")
            candidates.append(
                MatchCandidateView(
                    food_item=FoodItemView.of(food_item),
                    purchase_count=bucket["count"],
                    last_purchase_id=bucket["last_purchase_id"],
                    last_purchase_date=bucket["last_purchase_date"],
                    same_source=bucket["same_source"],
                    match_reason=match_reason,
                    score=(
                        round(raw_score, 4) if isinstance(raw_score, float) else raw_score
                    ),
                    matched_description=bucket.get("matched_description"),
                )
            )
        return candidates

    def supplier_candidates(
        self, source_name: str, *, limit: int = MATCH_CANDIDATE_LIMIT
    ) -> tuple[MatchCandidateView, ...]:
        """**这家供应商历史上买过的食材**，最近使用优先（步骤 08.3i）。

        这是手写件的候选来源。05.6 那条「按原始描述精确命中」在手写件上**用不了**
        ——步骤 07 实测中文商品名跨模型分歧率 96.0%，模型给的名字几乎一定是错的，
        而给老板一个错名字比给他一张裁剪图更慢：他得先删掉错的再重填。

        所以手写件上商品名这一格的正确做法是「**裁图给他看 + 让他从食材库里选**」，
        OCR 在这里的职责降为零。本方法提供那张清单。

        ⚠️ 返回的 `purchase_count` 是「这家买过多少次」，不是「这句描述命中多少次」
        ——同一个视图字段在两种候选里含义不同，前端要按来源区分显示。
        """
        normalized = normalize_name(source_name) if source_name else None
        if not normalized:
            return ()
        with self._database.unit_of_work() as session:
            rows = PurchaseRepository(session).supplier_history(
                normalized, limit=MATCH_HISTORY_LIMIT
            )
            if not rows:
                return ()
            grouped: dict[int, dict[str, Any]] = {}
            for row in rows:
                bucket = grouped.setdefault(
                    row.food_item_id,
                    {
                        "count": 0,
                        "last_purchase_id": row.purchase_id,
                        "last_purchase_date": row.purchase_date,
                    },
                )
                bucket["count"] += 1
            repository = FoodItemRepository(session)
            candidates: list[MatchCandidateView] = []
            for food_item_id, bucket in grouped.items():
                food_item = repository.get(food_item_id)
                if food_item is None:  # pragma: no cover - 外键保证它在
                    continue
                candidates.append(
                    MatchCandidateView(
                        food_item=FoodItemView.of(food_item),
                        purchase_count=bucket["count"],
                        last_purchase_id=bucket["last_purchase_id"],
                        last_purchase_date=bucket["last_purchase_date"],
                        same_source=True,
                        match_reason=matching.REASON_SUPPLIER_HISTORY,
                        # ⚠️ **刻意没有分数**：这条候选不是按文本像不像比出来的，
                        # 而是「这家供应商买过它」。给个分数会让界面把它和模糊命中
                        # 摆在同一把尺子上比，而它们量的根本不是同一件事。
                        score=None,
                    )
                )
            # 最近用过的排前面：老板这次要选的，多半就是上次选过的那几样。
            candidates.sort(key=lambda item: item.last_purchase_id, reverse=True)
            return tuple(candidates[: max(1, limit)])

    def _view(
        self, session: Session, invoice: Invoice, *, with_candidates: bool
    ) -> InvoiceView:
        lines: list[InvoiceLineView] = []
        for line in invoice.lines:
            candidates: tuple[MatchCandidateView, ...] = ()
            # 只给**待确认**的行算候选：已确认的行食材已经定了，跳过的行不入账，
            # 给它们算候选只是白查数据库。
            if with_candidates and line.status == LINE_STATUS_PENDING:
                candidates = self._match_candidates(
                    session,
                    description=line.description,
                    source_name=line.source_name or invoice.source_name,
                )
            lines.append(InvoiceLineView.of(line, candidates=candidates))

        duplicates: tuple[int, ...] = ()
        if invoice.source_name_normalized and invoice.invoice_total is not None:
            if invoice.invoice_number_normalized:
                duplicates = tuple(
                    InvoiceRepository(session).find_possible_duplicates(
                        exclude_invoice_id=invoice.id,
                        source_normalized=invoice.source_name_normalized,
                        number_normalized=invoice.invoice_number_normalized,
                        total=invoice.invoice_total,
                    )
                )
            elif invoice.invoice_date is not None:
                # 没有单号时用采购日期补它的位置，见仓储层那条方法的说明。
                duplicates = tuple(
                    InvoiceRepository(session).find_possible_duplicates_unnumbered(
                        exclude_invoice_id=invoice.id,
                        source_normalized=invoice.source_name_normalized,
                        invoice_date=invoice.invoice_date,
                        total=invoice.invoice_total,
                    )
                )

        intake_sources = tuple({
            "batch_id": link.item.batch_file.batch_id,
            "item_id": link.item_id,
            "kind": link.item.kind,
            "page_no": link.item.page_no,
            "row_no": link.item.row_no,
            "original_name": link.item.batch_file.original_name,
            "content_type": link.item.batch_file.file.content_type,
            "batch_file_id": link.item.batch_file_id,
            "version": link.item.version,
        } for link in IntakeReviewRepository(session).links_for_invoice(invoice.id))

        return InvoiceView(
            id=invoice.id,
            status=_invoice_status(invoice),
            source_name=invoice.source_name,
            source_key=invoice.source_name_normalized or UNSOURCED_KEY,
            invoice_number=invoice.invoice_number,
            invoice_date=invoice.invoice_date,
            currency=invoice.currency,
            invoice_total=invoice.invoice_total,
            recognition_provider=invoice.recognition_provider,
            recognition_is_fake=invoice.recognition_is_fake,
            recognized_at=invoice.recognized_at,
            raw_document_fields=(
                json.loads(invoice.raw_document_fields)
                if invoice.raw_document_fields
                else None
            ),
            header_reviewed_fields=tuple(json.loads(invoice.header_reviewed_fields or "[]")),
            completed_at=invoice.completed_at,
            voided_at=invoice.voided_at,
            not_purchase_at=invoice.not_purchase_at,
            uploaded_at=invoice.created_at,
            updated_at=invoice.updated_at,
            files=tuple(InvoiceFileView.of(item) for item in invoice.files),
            lines=tuple(lines),
            reconciliation=_reconciliation(invoice),
            page_check=(page_check := _page_check(invoice)),
            purchase_doc_hint=_purchase_doc_hint(invoice, page_check),
            possible_duplicate_invoice_ids=duplicates,
            entry_source=invoice.entry_source,
            import_metadata=json.loads(invoice.import_metadata) if invoice.import_metadata else None,
            intake_sources=intake_sources,
        )

    # --- 加载与校验 ---

    @staticmethod
    def _load_invoice(session: Session, invoice_id: int) -> Invoice:
        invoice = InvoiceRepository(session).get(invoice_id)
        if invoice is None:
            raise NotFoundError(
                f"单据 {invoice_id} 不存在。", details={"invoice_id": invoice_id}
            )
        return invoice

    @staticmethod
    def _load_line(session: Session, invoice: Invoice, line_id: int) -> InvoiceLine:
        """按 id 取行，并确认它**属于这张单据**。

        不属于时报 404 而不是 403：对调用方而言「这张单据上没有这一行」就是不存在，
        没必要透露别的单据上有没有这个 id。
        """
        for line in invoice.lines:
            if line.id == line_id:
                return line
        raise NotFoundError(
            f"单据 {invoice.id} 上没有第 {line_id} 号行。",
            details={"invoice_id": invoice.id, "line_id": line_id},
        )

    @staticmethod
    def _load_file(session: Session, invoice: Invoice, file_id: int) -> InvoiceFile:
        for item in invoice.files:
            if item.id == file_id:
                return item
        raise NotFoundError(
            f"单据 {invoice.id} 上没有 {file_id} 号文件。",
            details={"invoice_id": invoice.id, "file_id": file_id},
        )

    @staticmethod
    def _require_not_archived(invoice: Invoice) -> None:
        """归档成「不是进货单」之后不许再入账（U01a）。

        挡的是**会产生事实的那两下**（逐行确认与收口确认），不是编辑：草稿值怎么改
        都不会进价格历史，而拦住编辑只会让人以为自己把单据弄坏了。
        """
        if invoice.not_purchase_at is not None:
            raise ConflictError(
                f"单据 {invoice.id} 已归档为「不是进货单」，不能入账。"
                "确实是进货单的话，请先撤销归档。",
                details={
                    "invoice_id": invoice.id,
                    "not_purchase_at": invoice.not_purchase_at.isoformat(),
                },
            )

    @staticmethod
    def _require_not_voided(invoice: Invoice) -> None:
        if invoice.voided_at is not None:
            raise ConflictError(
                f"单据 {invoice.id} 已作废，不能再修改。",
                details={
                    "invoice_id": invoice.id,
                    "voided_at": invoice.voided_at.isoformat(),
                },
            )

    @staticmethod
    def _check_version(line: InvoiceLine, version: int | None) -> None:
        """乐观锁。`version` 没给就不检查（命令行与脚本不必关心并发）。"""
        if version is None:
            return
        if not isinstance(version, int) or isinstance(version, bool):
            raise ValidationError(
                "version 必须是整数。", details={"field": "version"}
            )
        if version != line.version:
            raise ConflictError(
                f"第 {line.line_no} 行在你打开之后被改过了"
                f"（你拿到的是第 {version} 版，现在是第 {line.version} 版）。"
                "请刷新后再操作，免得覆盖掉别人刚改的内容。",
                details={
                    "line_id": line.id,
                    "expected_version": version,
                    "current_version": line.version,
                },
            )

    @staticmethod
    def _require_food_item(session: Session, food_item_id: Any) -> None:
        """校验 food_item_id 的类型与存在性。

        与步骤 04 一致报 400 而不是 404：被操作的资源是发票行，食材只是请求数据里的
        一个引用，写错了属于请求不合法。
        """
        if not isinstance(food_item_id, int) or isinstance(food_item_id, bool):
            raise ValidationError(
                "food_item_id 必须是整数。", details={"field": "food_item_id"}
            )
        if FoodItemRepository(session).get(food_item_id) is None:
            raise ValidationError(
                f"食材 {food_item_id} 不存在。",
                details={"field": "food_item_id", "food_item_id": food_item_id},
            )


__all__ = [
    "ALLOWED_UPLOAD_EXTENSIONS",
    "INVOICE_STATUS_COMPLETED",
    "INVOICE_STATUS_DRAFT",
    "INVOICE_STATUS_IN_REVIEW",
    "INVOICE_STATUS_NOT_PURCHASE",
    "INVOICE_STATUS_READY",
    "INVOICE_STATUS_VOIDED",
    "MAX_FILES_PER_INVOICE",
    "RECOGNIZABLE_EXTENSIONS",
    "RECONCILIATION_BALANCED",
    "RECONCILIATION_MISMATCH",
    "RECONCILIATION_NOT_CHECKED",
    "RECONCILIATION_NO_TOTAL",
    "ConfirmOption",
    "ConfirmOutcome",
    "ConfirmResult",
    "InvoiceFileView",
    "InvoiceLineView",
    "InvoicePage",
    "InvoiceService",
    "InvoiceView",
    "MatchCandidateView",
    "ReconciliationView",
    "UploadedFile",
    "upload_extension",
]
