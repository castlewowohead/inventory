"""Archive a page or a draft as "not a purchase document" (U01a).

Revision ID: d6fa4b38c721
Revises: c5e93a27b614

两列，都是可空时刻，都是**人点下那个按钮的时刻**：

- `intake_items.not_purchase_at`：整理页上的一张卡片（一页 / 一行）被归档。
- `invoices.not_purchase_at`：填表页上的一张单据被归档。

**为什么必须落列，不能派生。** 「这张纸不是进货单」是人的判断，纸面上没有任何
东西能算出它——与 M07「三样记忆只有一样落表」同一条：别名是人的决定所以落表，
另两样是派生值所以不落。

**为什么不复用已有的状态。** 三条都试过：

- `invoices.voided_at`（作废）会**连原件和整理页上的那几页一起删**（第 17 节 ④），
  而 U01a 明确要求「归档的东西仍然留在批次里可回看、可撤销」。
- 「把所有行标成 skipped + 写一句固定的跳过原因」把一个**整份文件级别**的事实
  编码成 N 个行级字段，而且**在零行的单据上根本表达不了**——样本 R06（废油回收单）
  恰好就是 0 行 0 金额的那一张，也正是这一步要接住的纸。
- `intake_items.pile_excluded` 说的是「别把它算进相似堆」，不是「它不该变成采购」。

`downgrade()` 直接删列：归档过的那几张纸会回到「待处理」，不会丢别的数据。
"""

from alembic import op
import sqlalchemy as sa


revision = "d6fa4b38c721"
down_revision = "c5e93a27b614"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("intake_items") as batch_op:
        batch_op.add_column(sa.Column("not_purchase_at", sa.DateTime(), nullable=True))
    with op.batch_alter_table("invoices") as batch_op:
        batch_op.add_column(sa.Column("not_purchase_at", sa.DateTime(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("invoices") as batch_op:
        batch_op.drop_column("not_purchase_at")
    with op.batch_alter_table("intake_items") as batch_op:
        batch_op.drop_column("not_purchase_at")
