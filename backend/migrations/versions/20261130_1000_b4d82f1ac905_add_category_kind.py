"""add category kind

Revision ID: b4d82f1ac905
Revises: a8c92e74d130
Create Date: 2026-11-30 10:00:00.000000

（首行刻意用 ASCII，原因见基线修订。）

给 `categories` 加一列 `kind`（`food` / `supplies`），即 E01 采购清单上的
「类别 Category」那一列。本修订**只改结构**，新增的杂货分类在下一条修订里 seed。

**为什么需要它。** 客户实际在用的采购台账（`samples/second_batch/receipt-excel-samples`
的 E01）把每一行先分成「食材 Food / 杂货 Supplies」，再分到蔬菜 / 肉类 / 餐盒包装 /
清洁用品这一层。147 行样例里有 **47 行是杂货**（餐盒、背心袋、漂白水、垃圾袋），
占三分之一——不是边角情况。现有的 `categories` 只有一层，导不出这两列。

**既有行一律回填成 `food`。** 2026-11-10 seed 的 7 个分类与步骤 10 的
`Uncategorized` 都是食材分类；杂货是本轮才出现的概念，所以回填不需要人工判断。

三处需要说明的写法：

- **`server_default="food"` 用完在第二个批处理块里去掉。** 回填既有行需要它，但留着
  会与模型（只有 Python 侧 `default`）产生漂移，而 `migrations/env.py` 开了
  `compare_server_default=True`，`test_models_match_migrations` 会直接失败
  （与 78a4af6ad755 给 `line_kind` 加列时同一条）。
- **加列也走 `batch_alter_table`**：SQLite 加一个 NOT NULL 列本来可以直接 ALTER，
  但 `categories` 上有唯一约束，统一走批处理模式与本项目其它修订保持一致，
  重建依赖约束有稳定名字（命名约定见 `src/models.py`）。
- **不加 CHECK 约束**：取值由 `services/ingredients.py` 校验。SQLite 改 CHECK 要
  重建整张表，而这张表上有 `name_normalized` 的唯一约束，重建的代价远大于一条
  CHECK（与 `IntakeItemCandidate.basis` 同一条）。

`downgrade()` 直接删列。⚠️ 这是**有损的**：哪些分类曾经是杂货，回退之后无法恢复，
而它们下面的食材仍然留在库里（本修订不碰 `food_items`）。回退会丢这份归类写在
这里，而不是让它在导出时才暴露成「全部变成食材」。
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = "b4d82f1ac905"
down_revision: Union[str, Sequence[str], None] = "a8c92e74d130"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

CATEGORY_KIND_FOOD = "food"


def upgrade() -> None:
    # 第一个批处理块：加列，带 server_default 把既有分类回填成食材。
    with op.batch_alter_table("categories", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column(
                "kind",
                sa.String(length=16),
                nullable=False,
                server_default=CATEGORY_KIND_FOOD,
            )
        )

    # 第二个批处理块：回填已完成，去掉 server_default，与模型保持一致。
    with op.batch_alter_table("categories", schema=None) as batch_op:
        batch_op.alter_column(
            "kind", existing_type=sa.String(length=16), server_default=None
        )


def downgrade() -> None:
    # 有损回退：曾经标成杂货的分类恢复不了，见本文件开头的说明。
    with op.batch_alter_table("categories", schema=None) as batch_op:
        batch_op.drop_column("kind")
