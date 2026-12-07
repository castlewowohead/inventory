"""第二批 8 张真实单据的回归夹具（U04）。

`docs/multifiles_update.md` 第 2 节那张表是**逐张手算核对过**的，这里是它的可执行
形式：每张的**单据类型**（是/不是进货单）、**行数**、**各行金额**、**纸面总额**。
U01 / U02 / U03 的验收都跑这一组，不另造数据。

⚠️ **这里没有原图字节，也没有地址与电话。** 原件在 `backend/samples/second_batch/`，
被 `backend/.gitignore` 挡着（README 写明「仅供内部测试，请勿外传」）。本文件只留
算术事实与一句形状描述——商家名、单号、买方名称一概不收：它们对这几条判据一个都
用不上，而收进来就等于把客户数据搬进了源码交付。

**这组数字是怎么来的**：2026-12-05 逐张看原件抄下来、逐张手算核对。两处值得记：

- **R01 第 2 行的金额肉眼读像 `75`**，但 `60+75+23.99 = 158.99 ≠ 118.99`，而
  `60+35+23.99 = 118.99` ✅；同一行还印着 `價格 3.5x × 數量 10盒 = 35` ✅。
  **两条独立算术同时指向「这一格是 35」**——U02 的差额定位就是照着它写的。
- **R02 有一条被划掉的行**：划掉的总额 `577` 减最终总额 `554` = `23`，正好是那条
  划掉的行的金额。**差额自己说出了多出来的是哪一行。**
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal


def money(*values: str) -> tuple[Decimal, ...]:
    return tuple(Decimal(value) for value in values)


@dataclass(frozen=True)
class SampleInvoice:
    """一张真实单据上**算得出来**的那几件事。"""

    ident: str
    shape: str
    """纸的样子，一句话。用于读测试失败信息时知道说的是哪一张。"""

    is_purchase_document: bool
    """这张纸是不是一张进货单。R06（废油回收单）与 R08（外卖平台出餐单）是 False。"""

    line_amounts: tuple[Decimal, ...] = ()
    """各行金额，纸面顺序。R08 的 12 行商品金额在这张照片上读不全，所以是空的
    ——**不编**，行数另记在 `line_count` 上。"""

    paper_total: Decimal | None = None
    """纸面上印着/写着的那个总额。⚠️ 不是各行相加出来的。"""

    line_count: int | None = None
    """行数。为 None 时就是 `len(line_amounts)`。"""

    crossed_out_amount: Decimal | None = None
    """被划掉那一行的金额（只有 R02 有）。"""

    notes: tuple[str, ...] = field(default_factory=tuple)

    @property
    def rows(self) -> int:
        return self.line_count if self.line_count is not None else len(self.line_amounts)

    @property
    def line_sum(self) -> Decimal:
        return sum(self.line_amounts, Decimal("0.00"))

    @property
    def reconciles(self) -> bool:
        """各行金额之和是不是精确等于纸面总额。"""
        return (
            bool(self.line_amounts)
            and self.paper_total is not None
            and self.line_sum == self.paper_total
        )


SECOND_BATCH: tuple[SampleInvoice, ...] = (
    SampleInvoice(
        ident="R01",
        shape="手写 / 预印红格超市单，体内有格线，没有印行号",
        is_purchase_document=True,
        line_amounts=money("60", "35", "23.99"),
        paper_total=Decimal("118.99"),
        notes=(
            "第 2 行金额肉眼读像 75；行内印着 價格 3.5x × 數量 10盒 = 35，"
            "整页对账也只在 35 时成立。",
        ),
    ),
    SampleInvoice(
        ident="R02",
        shape="手写 / 同 R01 的预印红格单，有一条被划掉的行",
        is_purchase_document=True,
        line_amounts=money("76", "76", "57", "38", "12", "20", "19", "88", "84", "84"),
        paper_total=Decimal("554"),
        crossed_out_amount=Decimal("23"),
        notes=(
            "纸上另有一个被划掉的总额 577 = 554 + 23，而 23 正是那条划掉的行的金额。",
        ),
    ),
    SampleInvoice(
        ident="R03",
        shape="印刷 / 肉类批发点阵单，没有体内格线，没有印行号",
        is_purchase_document=True,
        line_amounts=money("190.00", "46.00"),
        paper_total=Decimal("236.00"),
        notes=(
            "三列价格（PC/LB | CS | AMOUNT）：第 1 行 23.75×8=190 按件、"
            "第 2 行 1.15×40=46 按磅——同一列在同一张单上两种口径。"
            "多价格列消歧本次不做（multifiles_update.md 第 4 节）。",
        ),
    ),
    SampleInvoice(
        ident="R04",
        shape="印刷 / 冻品激光打印单，半格线，没有印行号；纸上有手写的付款备注",
        is_purchase_document=True,
        line_amounts=money("200.00", "140.00", "180.00", "191.60", "76.00"),
        paper_total=Decimal("787.60"),
        notes=(
            "同一行有中英两列描述（Frozen Tofu Puffs 10BAGx908G/CTN 与 "
            "油豆泡 908gx10袋/箱），U03 的食材页按规范化描述去重后只问一次。",
        ),
    ),
    SampleInvoice(
        ident="R05",
        shape="印刷 / 饺子供应商全格线单，没有印行号；纸上有手写的 paid",
        is_purchase_document=True,
        line_amounts=money("168.00", "114.00", "114.00", "84.00"),
        paper_total=Decimal("480.00"),
        notes=(
            "多一道独立的锁：TOTAL PACKAGES 5.00 = 各行 QTY 之和 2+1+1+1。",
        ),
    ),
    SampleInvoice(
        ident="R06",
        shape="废油回收单：手填的取货联，没有商品行，也没有任何金额",
        is_purchase_document=False,
        line_amounts=(),
        paper_total=None,
        line_count=0,
        notes=(
            "U01b 的**硬判据**接住它：零行 + 零金额，一次模型调用都不用。",
            "纸上写着本店名与本店地址——这正是「判据不能是纸上有没有本店名」的例子。",
        ),
    ),
    SampleInvoice(
        ident="R07",
        shape="印刷 / 包装供应商全格线单，没有印行号；拍照时有另一张小票压在上面",
        is_purchase_document=True,
        line_amounts=money("116.00", "48.00", "68.00"),
        paper_total=Decimal("232.00"),
        notes=("买的是杯子、吸管、杯盖——杂货也是采购（categories.kind='supplies'）。",),
    ),
    SampleInvoice(
        ident="R08",
        shape="外卖平台出餐单：12 份个人订单，是销售不是采购",
        is_purchase_document=False,
        line_amounts=(),
        paper_total=Decimal("221.44"),
        line_count=12,
        notes=(
            "F&B Sub-total 203.40 + Tax 18.04 = Total 221.44，**算得平**：整页对账、"
            "行内算术、不可能值、价格历史全部通过，所以 U02 抓不到它。",
            "能把它和真发票分开的只有钱的方向（别人付钱给我们）与商品性质"
            "（纸上印的是做好的菜）——那两条归 U01b。",
            "12 行商品的逐行金额在这张照片上读不全，所以 line_amounts 是空的："
            "夹具只收核对过的数，不收推算的数。",
        ),
    ),
)

BY_IDENT: dict[str, SampleInvoice] = {sample.ident: sample for sample in SECOND_BATCH}

#: 整页对账这道闸门用得上的那几张（有行、有纸面总额）。
RECONCILABLE: tuple[SampleInvoice, ...] = tuple(
    sample for sample in SECOND_BATCH if sample.line_amounts and sample.paper_total
)
