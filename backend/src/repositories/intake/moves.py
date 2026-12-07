"""M06 classification queries and move journal. Sessions belong to the service."""

from __future__ import annotations

from datetime import date

from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session, selectinload

from src.models import (
    IntakeBatchFile,
    IntakeDateGroup,
    IntakeItem,
    IntakeMove,
    IntakeMoveEntry,
    INTAKE_FILE_STATUS_DISCARDED,
)
from src.repositories.intake.batches import item_options


class IntakeMoveRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def by_key(self, batch_id: int, request_key: str) -> IntakeMove | None:
        return self.session.scalars(
            select(IntakeMove).options(selectinload(IntakeMove.entries)).where(
                IntakeMove.batch_id == batch_id, IntakeMove.request_key == request_key
            )
        ).one_or_none()

    def latest(self, batch_id: int) -> IntakeMove | None:
        return self.session.scalars(
            select(IntakeMove).options(selectinload(IntakeMove.entries)).where(
                IntakeMove.batch_id == batch_id, IntakeMove.undone_at.is_(None),
                IntakeMove.entries.any(),
            ).order_by(IntakeMove.id.desc()).limit(1)
        ).one_or_none()

    def forget_items(self, item_ids: list[int]) -> int:
        """把撤销日志里指向这些内容的条目删掉，空掉的那几次移动一并删。

        移除文件时用（第 16 节）：内容都没了，留着一条**什么都恢复不了**的「撤销
        最近一次移动」是个陷阱——点下去不报错，也什么都不会变。只影响这些内容的
        条目，同一次移动里别的内容照常可撤。
        """
        if not item_ids:
            return 0
        touched = set(self.session.scalars(
            select(IntakeMoveEntry.move_id).where(IntakeMoveEntry.item_id.in_(item_ids))
        ).all())
        removed = self.session.execute(
            delete(IntakeMoveEntry).where(IntakeMoveEntry.item_id.in_(item_ids))
        ).rowcount or 0
        self.session.flush()
        for move_id in touched:
            left = self.session.scalar(
                select(func.count()).select_from(IntakeMoveEntry)
                .where(IntakeMoveEntry.move_id == move_id)
            ) or 0
            if left == 0:
                self.session.execute(delete(IntakeMove).where(IntakeMove.id == move_id))
        self.session.flush()
        return int(removed)

    def get(self, move_id: int) -> IntakeMove | None:
        return self.session.scalars(
            select(IntakeMove).options(selectinload(IntakeMove.entries)).where(IntakeMove.id == move_id)
        ).one_or_none()

    def list_groups(self, batch_id: int, *, limit: int, offset: int):
        grouped = (
            select(
                IntakeItem.decided_purchase_date.label("purchase_date"),
                IntakeItem.decided_source_name_normalized.label("source_key"),
                func.max(IntakeItem.decided_source_name).label("source_name"),
                func.count(IntakeItem.id).label("item_count"),
            )
            .join(IntakeBatchFile, IntakeBatchFile.id == IntakeItem.batch_file_id)
            .where(IntakeBatchFile.batch_id == batch_id,
                   IntakeBatchFile.status != INTAKE_FILE_STATUS_DISCARDED,
                   # U01a：归档成「不是进货单」的内容不进组，与 `list_items`、
                   # `items_in_batch` 和 `IntakeItemRepository.group_rows` 同一条。
                   IntakeItem.not_purchase_at.is_(None))
            .group_by(IntakeItem.decided_purchase_date, IntakeItem.decided_source_name_normalized)
            .subquery()
        )
        total = self.session.scalar(select(func.count()).select_from(grouped)) or 0
        rows = self.session.execute(
            select(grouped).order_by(
                grouped.c.purchase_date.is_(None), grouped.c.purchase_date,
                grouped.c.source_key.is_(None), grouped.c.source_key,
            ).limit(limit).offset(offset)
        ).all()
        return rows, int(total)

    def list_items(self, batch_id: int, *, purchase_date: date | None,
                   source_key: str | None, limit: int, offset: int):
        conditions = [
            IntakeBatchFile.batch_id == batch_id,
            IntakeBatchFile.status != INTAKE_FILE_STATUS_DISCARDED,
            # U01a：归档成「不是进货单」的内容不出现在任何一组里，与 `group_rows`
            # 和 `items_in_batch` 同一条——三处都在回答「还要整理什么」。
            IntakeItem.not_purchase_at.is_(None),
            IntakeItem.decided_purchase_date == purchase_date if purchase_date is not None
            else IntakeItem.decided_purchase_date.is_(None),
            IntakeItem.decided_source_name_normalized == source_key if source_key is not None
            else IntakeItem.decided_source_name_normalized.is_(None),
        ]
        base = select(IntakeItem).join(IntakeBatchFile, IntakeBatchFile.id == IntakeItem.batch_file_id).where(*conditions)
        total = self.session.scalar(select(func.count()).select_from(base.subquery())) or 0
        rows = self.session.scalars(
            base.options(*item_options()).order_by(
                IntakeBatchFile.upload_order, IntakeItem.page_no, IntakeItem.row_no, IntakeItem.id
            ).limit(limit).offset(offset)
        ).unique().all()
        return rows, int(total)

    def items_in_batch(self, batch_id: int) -> list[IntakeItem]:
        """批次里所有未移出的内容，按上传顺序 -> 页 -> 行。

        给 `services/intake/projection.py` 的派生用：组是算出来的，所以算之前要把
        这一批内容整个取回来。排序与 `list_items` 保持一致，否则同一批内容在「建议
        分组」和「某一组的内容」两处会以不同顺序出现。

        ⚠️ 归档成「不是进货单」的内容**不在其中**（U01a）：它们不该出现在建议
        分组里，也不该把一个日期标题撑着不让删。
        """
        return list(self.session.scalars(
            select(IntakeItem)
            .join(IntakeBatchFile, IntakeBatchFile.id == IntakeItem.batch_file_id)
            .where(IntakeBatchFile.batch_id == batch_id,
                   IntakeBatchFile.status != INTAKE_FILE_STATUS_DISCARDED,
                   IntakeItem.not_purchase_at.is_(None))
            .options(*item_options())
            .order_by(IntakeBatchFile.upload_order, IntakeItem.page_no,
                      IntakeItem.row_no, IntakeItem.id)
        ).unique().all())

    def pinned_dates(self, batch_id: int, *, among: set[date] | None = None) -> set[date]:
        """这个批次里留着的日期标题。`among` 只问其中几天在不在。"""
        query = select(IntakeDateGroup.purchase_date).where(
            IntakeDateGroup.batch_id == batch_id
        )
        if among is not None:
            if not among:
                return set()
            query = query.where(IntakeDateGroup.purchase_date.in_(among))
        return set(self.session.scalars(query).all())

    def date_group(self, batch_id: int, purchase_date: date) -> IntakeDateGroup | None:
        return self.session.scalar(select(IntakeDateGroup).where(
            IntakeDateGroup.batch_id == batch_id,
            IntakeDateGroup.purchase_date == purchase_date,
        ))

    def pin_dates(self, batch_id: int, dates: set[date]) -> None:
        """把还没有标题的那几天建出来。已经有的不动，所以可以重复调用。"""
        missing = dates - self.pinned_dates(batch_id, among=dates)
        self.session.add_all(
            IntakeDateGroup(batch_id=batch_id, purchase_date=value) for value in missing
        )

    def remove_date_group(self, group: IntakeDateGroup) -> None:
        self.session.delete(group)

    def write_decision(self, item_id: int, *, expected_version: int,
                       purchase_date: date | None, source_name: str | None,
                       source_name_normalized: str | None, decided_at,
                       pile_excluded: bool) -> int:
        """按版本号写一条内容的人工决定，返回命中行数（0 = 版本已变或已送审）。

        移动与撤销走的是**同一个**写法：撤销就是把 `before_*` 当成新决定写回去。
        复制一份出来改两行，两条路径的乐观锁条件就会在某次改动之后悄悄分叉——
        而「撤销时漏判 handed_off_at」不会报错，只会改掉一行已经进了审核的内容。

        `source_name_normalized` 由调用方算好传进来：规范化口径属于
        `services/catalog/ingredients.py`，仓储不认识词表。
        """
        return self.session.execute(
            update(IntakeItem).where(
                IntakeItem.id == item_id,
                IntakeItem.version == expected_version,
                IntakeItem.handed_off_at.is_(None),
            ).values(
                decided_purchase_date=purchase_date,
                decided_source_name=source_name,
                decided_source_name_normalized=source_name_normalized,
                decided_at=decided_at,
                pile_excluded=pile_excluded,
                version=expected_version + 1,
            )
        ).rowcount
