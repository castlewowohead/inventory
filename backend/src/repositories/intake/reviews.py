"""Persistence queries for M08 intake-to-review links."""

from datetime import date, datetime

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session, joinedload, selectinload

from src.models import (
    INTAKE_FILE_STATUS_READY,
    IntakeBatchFile,
    IntakeItem,
    IntakeReviewLink,
)


class IntakeReviewRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def links_for_items(self, item_ids: list[int]) -> list[IntakeReviewLink]:
        return list(self.session.scalars(
            select(IntakeReviewLink).where(IntakeReviewLink.item_id.in_(item_ids))
        ))

    def links_for_invoice(self, invoice_id: int) -> list[IntakeReviewLink]:
        return list(self.session.scalars(
            select(IntakeReviewLink)
            .where(IntakeReviewLink.invoice_id == invoice_id)
            .options(joinedload(IntakeReviewLink.item)
                     .joinedload(IntakeItem.batch_file))
            .order_by(IntakeReviewLink.item_id)
        ))

    def invoice_ids_in_batch(self, batch_id: int) -> list[int]:
        """这个批次送审出去的那些草稿的 id，按 id 升序（U03 的食材页要整批一页）。

        ⚠️ 走的是 `intake_review_links`，而不是「这个批次的内容上记着哪张单据」——
        链接表才是 M08 定下的那条指针，内容上的 `review_link` 关系只是它的读法。
        """
        rows = self.session.scalars(
            select(IntakeReviewLink.invoice_id)
            .join(IntakeItem, IntakeItem.id == IntakeReviewLink.item_id)
            .join(IntakeBatchFile, IntakeBatchFile.id == IntakeItem.batch_file_id)
            .where(IntakeBatchFile.batch_id == batch_id)
            .distinct()
        ).all()
        return sorted(int(value) for value in rows)

    def add(self, link: IntakeReviewLink) -> None:
        self.session.add(link)

    def remove(self, link: IntakeReviewLink) -> None:
        self.session.delete(link)

    def ready_items(self, batch_id: int) -> list[IntakeItem]:
        """批次里所有就绪文件的内容，带候选。

        送审与开始填表都要先按**当前**内容重算一次建议分组，再和人选中的那几条核对——
        否则有人在别的标签页里改了分组，这一次送审就会把两家的单据合成一张。两处用
        同一个查询：各写一份，核对口径就会在某次改动之后悄悄分叉。
        """
        return list(self.session.scalars(
            select(IntakeItem)
            .join(IntakeBatchFile)
            .where(IntakeBatchFile.batch_id == batch_id,
                   IntakeBatchFile.status == INTAKE_FILE_STATUS_READY)
            .options(selectinload(IntakeItem.candidates))
        ).unique().all())

    def hand_off(self, item_id: int, *, expected_version: int, handed_off_at: datetime,
                 purchase_date: date | None = None, source_name: str | None = None,
                 source_name_normalized: str | None = None,
                 decided_at: datetime | None = None) -> int:
        """按版本号占用一条内容（写 `handed_off_at`），返回命中行数。

        接受建议分组送审时，顺带把那一组的日期与商家写成这条内容的决定——人点下
        「就按这个分」的那一下**就是**确认，所以决定与占用必须在同一条 UPDATE 里：
        分两条写，中间崩一次就会留下「已送审、但没有决定值」的内容。
        """
        values: dict[str, object] = {
            "handed_off_at": handed_off_at,
            "version": expected_version + 1,
        }
        if decided_at is not None:
            values.update(
                decided_purchase_date=purchase_date,
                decided_source_name=source_name,
                decided_source_name_normalized=source_name_normalized,
                decided_at=decided_at,
            )
        return self.session.execute(
            update(IntakeItem).where(
                IntakeItem.id == item_id,
                IntakeItem.version == expected_version,
                IntakeItem.handed_off_at.is_(None),
            ).values(**values)
        ).rowcount

    def release(self, item_id: int, *, expected_version: int) -> int:
        """把一条已送审的内容放回整理页（清 `handed_off_at`），返回命中行数。

        撤回填表与重新填写走同一个写法。`handed_off_at.is_not(None)` 不是多余的：
        它保证「放回」只会发生在确实被占用过的内容上，否则并发下会把一条刚被别人
        占用的内容悄悄放回去。
        """
        return self.session.execute(
            update(IntakeItem).where(
                IntakeItem.id == item_id,
                IntakeItem.version == expected_version,
                IntakeItem.handed_off_at.is_not(None),
            ).values(handed_off_at=None, version=expected_version + 1)
        ).rowcount

    def revise_classification(self, item_id: int, *, expected_version: int,
                              purchase_date: date, source_name: str,
                              source_name_normalized: str, decided_at: datetime) -> int:
        """改一条**已经送审**内容的日期/来源决定，返回命中行数。

        与 `hand_off` / `release` 的差别是 where 里**刻意没有** `handed_off_at` 这一条：
        入账之后发现日期写错了，要改的正是那些已经占用掉的内容。加上那个条件，纠错
        就会静悄悄地一行都改不到。版本号仍然要对上，并发还是拦得住。
        """
        return self.session.execute(
            update(IntakeItem).where(
                IntakeItem.id == item_id,
                IntakeItem.version == expected_version,
            ).values(
                decided_purchase_date=purchase_date,
                decided_source_name=source_name,
                decided_source_name_normalized=source_name_normalized,
                decided_at=decided_at,
                version=expected_version + 1,
            )
        ).rowcount

    def bump_version(self, item_id: int, *, expected_version: int) -> int:
        """只推进版本号，不改任何决定值，返回命中行数。

        拆并草稿时用：内容本身的日期与来源没变，变的是它挂在哪张草稿上（那是
        `intake_review_links.invoice_id`）。但版本号必须动——否则另一个标签页手里的
        旧版本号仍然可用，它会以为自己看到的归属还是对的。
        """
        return self.session.execute(
            update(IntakeItem).where(
                IntakeItem.id == item_id,
                IntakeItem.version == expected_version,
            ).values(version=expected_version + 1)
        ).rowcount

    def forget_items(self, item_ids: list[int]) -> int:
        """把指向这些内容的审核关联删掉，返回删除行数。

        移除整份文件时用，与 `IntakeMoveRepository.forget_items` 成对：内容都没了，
        关联留着就会指向一行不存在的内容。只有**未送审**的内容走得到这里——已经
        开始填表或已入库的，`services/intake/batches.py` 会先拦住整次移除。
        """
        if not item_ids:
            return 0
        return self.session.execute(
            delete(IntakeReviewLink).where(IntakeReviewLink.item_id.in_(item_ids))
        ).rowcount or 0

    def is_handed_off(self, item_id: int) -> bool:
        """这条内容有没有审核关联。

        与 `intake_items.handed_off_at` 一起查：那一列是占用标记，本表才是「送到
        哪张草稿上」。删单条内容时两者都要为空才放行——只看一个，另一个就会留下
        指向不存在内容的悬空关联。
        """
        return self.session.scalars(
            select(IntakeReviewLink.item_id).where(IntakeReviewLink.item_id == item_id)
        ).first() is not None
