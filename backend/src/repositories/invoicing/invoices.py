"""原始单据、单据文件与行项目的数据访问（步骤 05）。

约定与 `repositories/purchasing/purchases.py` 相同：只接收已有 Session，自己不提交、不回滚、
不做业务校验；返回 ORM 对象，由 Service 在事务内转成只读视图。

两处需要说明的地方：

1. **列表筛选用 `completed`，不用派生出来的 `status`。** 单据的整体状态
   （draft / in_review / ready_to_complete / completed）是由各行状态**算出来**的，
   数据库里没有这一列，拿它做 SQL 筛选就得在每次查询里重算一遍。老板实际需要的
   那个清单是「还没做完的单据」，而它等价于 `completed_at IS NULL`——一列、一个
   索引都不用、而且分页是准的。派生状态仍然照常返回给界面显示。
2. **一次把文件、行、行上的食材与采购记录都取出来。** 审核界面本来就要同时显示
   这些；分开查会在十几行的单据上变成几十次查询（N+1）。
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from typing import Final

from sqlalchemy import Select, func, select, update
from sqlalchemy.orm import Session, joinedload, selectinload

from src.models import Invoice, InvoiceFile, InvoiceLine


ORDER_BY_INVOICE_DATE: Final[str] = "invoice_date"
ORDER_BY_CREATED_AT: Final[str] = "created_at"
ORDER_BY_SOURCE: Final[str] = "source_name"
LIST_ORDERS: Final[frozenset[str]] = frozenset(
    {ORDER_BY_INVOICE_DATE, ORDER_BY_CREATED_AT, ORDER_BY_SOURCE}
)
#: 没填来源的单据的组键。空字符串当键在界面上分不出「没填来源」和「填了空白」。
UNSOURCED_KEY: Final[str] = "unsourced"


def _source_group_key() -> object:
    """分组用的来源键：规范化后的来源名，没填来源时是空串。

    用 `source_name_normalized` 而不是 `source_name`：`Costco` 与 `COSTCO` 是同
    一家，分成两组会让同一个商家在页面上出现两次。显示名仍取原值。
    """
    return func.coalesce(Invoice.source_name_normalized, "")


def _source_ordering() -> tuple[object, ...]:
    """按采购商家分组的排序键（界面上的「按采购商家排序」）。

    三层，顺序有意义：

    1. **商家之间按这家最近一次采购排**——`max(invoice_date) OVER (PARTITION BY
       来源)`。一家店排在前面意味着「最近才在这家买过」，而不是店名的字母顺序。
       这里要的是窗口函数而不是 `GROUP BY`：列表仍然一行一张单据，只是组与组之间
       按组内最大日期排。
    2. **一张有日期的单据都没有的商家排在最后**，否则「最近买过」这句话对它们不
       成立——它们是待补日期的那一类，不该冒充最近。
    3. **组内按采购日期从近到远**，日期为空的排在这一组的末尾（SQLite 的
       `DESC` 本来就把 NULL 放最后），末尾再跟 `id` 倒序保证分页稳定。

    ⚠️ 组内这一条与 `invoice_date` 排法**故意不同**：那一排是待办口径，空日期最
    需要处理所以排最前；这一排回答的是「这家最近买了什么」，空日期在这里只是没
    有位置的记录，顶到最前会把真正的最近一次挤下去。
    """
    recency = func.max(Invoice.invoice_date).over(
        partition_by=_source_group_key()
    )
    return (
        recency.is_(None),
        recency.desc(),
        _source_group_key(),
        Invoice.invoice_date.desc(),
        Invoice.id.desc(),
    )


def _list_ordering(order: str) -> tuple[object, ...]:
    """列表排序键。见 `InvoiceRepository.search` 的说明。

    两种排法回答的是两个不同的问题：`invoice_date` 是「这批货是哪天进的」，
    `created_at` 是「这条记录是哪天录进系统的」。六月一日补录一张五月二十二日的
    单子，两者差着十天，所以不能用一个键冒充另一个。

    `is_(None).desc()` 是「空值排前面」的可移植写法：SQLite 没有 `NULLS FIRST`，
    而 `invoice_date DESC` 在 SQLite 下把 NULL 排到最后。日期待填的排最前是因为
    它们最需要处理——没有日期就进不了价格历史。

    末尾一律跟 `id` 倒序：同一天、同一秒的多张单据必须有稳定次序，否则同一个
    offset 两次请求可能漏行或重行。
    """
    if order == ORDER_BY_CREATED_AT:
        return (Invoice.created_at.desc(), Invoice.id.desc())
    if order == ORDER_BY_SOURCE:
        return _source_ordering()
    return (
        Invoice.invoice_date.is_(None).desc(),
        Invoice.invoice_date.desc(),
        Invoice.id.desc(),
    )


def _detail_options() -> tuple[object, ...]:
    """详情与列表共用的预加载选项。见模块文档第 2 条。"""
    return (
        selectinload(Invoice.files),
        selectinload(Invoice.lines).joinedload(InvoiceLine.food_item),
        selectinload(Invoice.lines).selectinload(InvoiceLine.purchases),
    )


class InvoiceRepository:
    """单据的数据访问。"""

    def __init__(self, session: Session) -> None:
        self._session = session

    def get(self, invoice_id: int) -> Invoice | None:
        statement = (
            select(Invoice).options(*_detail_options()).where(Invoice.id == invoice_id)
        )
        return self._session.scalars(statement).unique().one_or_none()

    def export_statuses(self, invoice_ids: list[int]) -> dict[int, bool]:
        """Whether each requested invoice is completed and still active."""
        rows = self._session.execute(
            select(Invoice.id, Invoice.completed_at, Invoice.voided_at)
            .where(Invoice.id.in_(invoice_ids))
        )
        return {id_: completed_at is not None and voided_at is None
                for id_, completed_at, voided_at in rows}

    def search(
        self,
        *,
        completed: bool | None = None,
        source_normalized: str | None = None,
        date_from: date | None = None,
        date_to: date | None = None,
        order: str = ORDER_BY_CREATED_AT,
        include_voided: bool = False,
        limit: int,
        offset: int,
    ) -> tuple[list[Invoice], int]:
        """返回（当页单据, 符合条件的总条数）。

        `completed` 三态：`True` 只要已完成的，`False` 只要还没完成的（老板的待办
        清单），`None` 不筛。

        `date_from` / `date_to` 按**单据上的采购日期**筛（闭区间），不是上传时间：
        老板问的是「六月那批货」，不是「六月传进来的文件」。补录三个月前的单子两者
        会差出一个季度。⚠️ 日期区间**排除**没有日期的单据——`NULL >= '2026-06-01'`
        在 SQL 里不成立——所以筛了区间就看不见它们，这是期望行为而不是漏行。

        `order` 见 `_list_ordering()`：默认 `created_at`（刚录进来的在最前，这是
        待办清单要的次序），`invoice_date` 按单据上的采购日期排。
        """
        conditions = []
        if completed is True:
            conditions.append(Invoice.completed_at.is_not(None))
        elif completed is False:
            conditions.append(Invoice.completed_at.is_(None))
        if source_normalized is not None:
            conditions.append(Invoice.source_name_normalized == source_normalized)
        if date_from is not None:
            conditions.append(Invoice.invoice_date >= date_from)
        if date_to is not None:
            conditions.append(Invoice.invoice_date <= date_to)
        if not include_voided:
            conditions.append(Invoice.voided_at.is_(None))

        total_statement = select(func.count()).select_from(Invoice).where(*conditions)
        total = int(self._session.scalars(total_statement).one())

        statement: Select[tuple[Invoice]] = (
            select(Invoice)
            .options(*_detail_options())
            .where(*conditions)
            .order_by(*_list_ordering(order))
            .limit(limit)
            .offset(offset)
        )
        return list(self._session.scalars(statement).unique()), total

    def month_index(
        self, *, completed: bool | None, date_from: date | None,
        date_to: date | None, order: str, source_normalized: str | None = None,
    ) -> list[dict[str, int | str | None]]:
        """Group boundaries in the same order and filter as the paged list.

        Read only the columns the grouping needs, not files or lines. Offsets
        let the UI jump to a group without loading every invoice.

        ⚠️ `order=source_name` 时这里给的是**商家**分组，不是月份：时间轴上那一
        列标签换成商家名，而 `key` / `offset` / `count` 的含义不变。方法名与接口
        路径留着原样，是因为两种排法共用同一条索引，再开一条只会让「列表和索引
        必须同序」这件事有两个地方可能对不上。`label` 只在商家分组时有值——月份
        标签由界面自己按 `key` 排版，后端不写界面文案。
        """
        conditions = [Invoice.voided_at.is_(None)]
        if completed is True:
            conditions.append(Invoice.completed_at.is_not(None))
        elif completed is False:
            conditions.append(Invoice.completed_at.is_(None))
        if date_from is not None:
            conditions.append(Invoice.invoice_date >= date_from)
        if date_to is not None:
            conditions.append(Invoice.invoice_date <= date_to)
        if source_normalized is not None:
            conditions.append(Invoice.source_name_normalized == source_normalized)
        rows = self._session.execute(
            select(
                Invoice.invoice_date, Invoice.created_at,
                Invoice.source_name, _source_group_key(),
            )
            .where(*conditions).order_by(*_list_ordering(order))
        )
        groups: list[dict[str, int | str | None]] = []
        for offset, (invoice_date, created_at, source_name, source_key) in enumerate(
            rows
        ):
            if order == ORDER_BY_SOURCE:
                key = source_key or UNSOURCED_KEY
                label: str | None = source_name
            else:
                value = invoice_date if order == ORDER_BY_INVOICE_DATE else created_at
                key = value.strftime("%Y-%m") if value is not None else "undated"
                label = None
            if groups and groups[-1]["key"] == key:
                groups[-1]["count"] = int(groups[-1]["count"] or 0) + 1
            else:
                groups.append(
                    {"key": key, "offset": offset, "count": 1, "label": label}
                )
        return groups

    def source_index(
        self, *, completed: bool | None, date_from: date | None,
        date_to: date | None,
    ) -> list[dict[str, str | int]]:
        """Supplier tags for the current date range, independent of the active tag.

        每一项带 `count`（这家在当前筛选条件下有几张单据）。它是**数出来的**，
        不是库里的列：同一条命令本来就把每一行都读了一遍，顺手数一下而已。
        前端的供应商面板用它排「按张数」那一档（2026-12-19 用户要求）。
        """
        conditions = [Invoice.voided_at.is_(None)]
        if completed is True:
            conditions.append(Invoice.completed_at.is_not(None))
        elif completed is False:
            conditions.append(Invoice.completed_at.is_(None))
        if date_from is not None:
            conditions.append(Invoice.invoice_date >= date_from)
        if date_to is not None:
            conditions.append(Invoice.invoice_date <= date_to)
        rows = self._session.execute(
            select(Invoice.source_name_normalized, Invoice.source_name)
            .where(*conditions, Invoice.source_name_normalized.is_not(None))
            .order_by(Invoice.source_name_normalized, Invoice.id)
        )
        # 顺序仍然是 `source_name_normalized` 的字母序（`normalize_name` 会小写化，
        # 所以是不分大小写的字母序）。要按张数排的那一档在前端排，不另发一次请求。
        names: dict[str, str] = {}
        counts: dict[str, int] = {}
        for key, name in rows:
            if not key:
                continue
            counts[key] = counts.get(key, 0) + 1
            if name and key not in names:
                names[key] = name
        return [
            {"key": key, "name": name, "count": counts[key]}
            for key, name in names.items()
        ]

    def add(self, invoice: Invoice) -> Invoice:
        self._session.add(invoice)
        self._session.flush()
        return invoice

    def find_possible_duplicates(
        self,
        *,
        exclude_invoice_id: int,
        source_normalized: str,
        number_normalized: str,
        total: Decimal,
    ) -> list[int]:
        """返回「来源 + 单号 + 总额」三者都相同的其它单据的 id。

        这是**软提示**用的：同一张单补拍的照片字节不同，摘要判重抓不到它，而三个
        字段都一样就很可能是同一张单。调用方只提示、不阻止——真有两张同号同额的单
        也是可能的（供应商自己开重了），拦住反而让人没法录入。

        三个值必须都有：缺一个就不判重。没有单号的单据走
        `find_possible_duplicates_unnumbered()`，它用日期补上单号的位置。
        """
        statement = select(Invoice.id).where(
            Invoice.id != exclude_invoice_id,
            Invoice.voided_at.is_(None),
            Invoice.source_name_normalized == source_normalized,
            Invoice.invoice_number_normalized == number_normalized,
            Invoice.invoice_total == total,
        )
        return [int(value) for value in self._session.scalars(statement)]

    def find_possible_duplicates_unnumbered(
        self,
        *,
        exclude_invoice_id: int,
        source_normalized: str,
        invoice_date: date,
        total: Decimal,
    ) -> list[int]:
        """返回「来源 + 采购日期 + 总额」都相同、且**双方都没有单号**的其它单据。

        没有单号的发票不止来自手写单：纸面印着单号但模型漏读也会得到空单号，而
        docs/multifiles.md 第 12 节的新边界规则规定读不出单号就一页一张，于是同一
        张单被重复上传时不再有单号这条线索可用。

        日期是这里的关键一笔。上面那条注释说的「凭来源 + 总额相同就报重复会天天
        误报」仍然成立——同一家供应商按同一份订货单下单，不同日子的总额确实会一样。
        加上**同一天**之后，剩下的是「同一家、同一天、分毫不差的同一个总额」，那更
        可能是同一张单传了两次。仍然只提示、不阻止。

        两边都必须没有单号：这张没读出单号、另一张读出来了，说明它们在纸面上就是
        能区分的两张单，不该因为金额巧合而互相提示。
        """
        statement = select(Invoice.id).where(
            Invoice.id != exclude_invoice_id,
            Invoice.voided_at.is_(None),
            Invoice.invoice_number_normalized.is_(None),
            Invoice.source_name_normalized == source_normalized,
            Invoice.invoice_date == invoice_date,
            Invoice.invoice_total == total,
        )
        return [int(value) for value in self._session.scalars(statement)]

    def next_line_no(self, invoice_id: int) -> int:
        """下一个行号。手工加行时用，保证同一张单内不撞 `(invoice_id, line_no)`。"""
        statement = select(func.max(InvoiceLine.line_no)).where(
            InvoiceLine.invoice_id == invoice_id
        )
        current = self._session.scalars(statement).one()
        return int(current or 0) + 1


class InvoiceFileRepository:
    """单据文件的数据访问。"""

    def __init__(self, session: Session) -> None:
        self._session = session

    def get(self, file_id: int) -> InvoiceFile | None:
        statement = (
            select(InvoiceFile)
            .options(joinedload(InvoiceFile.invoice))
            .where(InvoiceFile.id == file_id)
        )
        return self._session.scalars(statement).one_or_none()

    def find_by_sha256(self, digest: str) -> InvoiceFile | None:
        """按内容摘要找已有文件：完全相同的文件不许重复上传，就靠这一查。"""
        statement = select(InvoiceFile).where(InvoiceFile.sha256 == digest)
        return self._session.scalars(statement).one_or_none()

    def has_storage_key(self, key: str) -> bool:
        return self._session.scalar(select(InvoiceFile.id).where(InvoiceFile.storage_key == key)) is not None

    def add(self, invoice_file: InvoiceFile) -> InvoiceFile:
        self._session.add(invoice_file)
        self._session.flush()
        return invoice_file

    def delete(self, invoice_file: InvoiceFile) -> None:
        """删掉文件记录。磁盘上那份字节由 Service 决定是否一并删除。"""
        self._session.delete(invoice_file)
        self._session.flush()


class InvoiceLineRepository:
    """行项目的数据访问。"""

    def __init__(self, session: Session) -> None:
        self._session = session

    def get(self, line_id: int) -> InvoiceLine | None:
        statement = (
            select(InvoiceLine)
            .options(
                joinedload(InvoiceLine.invoice),
                joinedload(InvoiceLine.food_item),
                selectinload(InvoiceLine.purchases),
            )
            .where(InvoiceLine.id == line_id)
        )
        return self._session.scalars(statement).unique().one_or_none()

    def add(self, line: InvoiceLine) -> InvoiceLine:
        self._session.add(line)
        self._session.flush()
        return line

    def delete(self, line: InvoiceLine) -> None:
        self._session.delete(line)
        self._session.flush()

    # --- 步骤 10.3：重复食材合并 ---

    def count_for_food_item(self, food_item_id: int) -> int:
        """有多少行草稿指向这条食材（含已确认与已跳过的行）。"""
        statement = (
            select(func.count())
            .select_from(InvoiceLine)
            .where(InvoiceLine.food_item_id == food_item_id)
        )
        return int(self._session.scalars(statement).one())

    def repoint_food_item(self, *, from_food_item_id: int, to_food_item_id: int) -> int:
        """把指向这条食材的草稿行改指向另一条，返回搬了几行（步骤 10.3）。

        ⚠️ **不碰 `version`，也不碰 `raw_fields`**。`version` 是步骤 05 的乐观锁，
        用来拦住并发重复确认；合并不是"人改了这一行"，把它加一会让老板正在审的
        那一页凭空收到 409。`raw_fields` 里的原始识别值**入账后永不改动**
        （步骤 05 的口径），合并同样不是改它的理由。

        已确认的行也跟着改指向：它那条采购记录在同一个事务里一起搬走，两边必须
        指向同一条食材，否则「从采购记录追溯到原始单据」会得到两个不同的食材。
        """
        statement = (
            update(InvoiceLine)
            .where(InvoiceLine.food_item_id == from_food_item_id)
            .values(food_item_id=to_food_item_id)
        )
        return int(self._session.execute(statement).rowcount or 0)
