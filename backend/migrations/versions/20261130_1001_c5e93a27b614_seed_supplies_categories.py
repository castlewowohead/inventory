"""seed supplies categories

Revision ID: c5e93a27b614
Revises: b4d82f1ac905
Create Date: 2026-11-30 10:01:00.000000

（首行刻意用 ASCII，原因见基线修订。）

seed 两条 `kind='supplies'` 的分类：`Packaging / 餐盒包装` 与
`Cleaning / 清洁用品`。

**为什么是这两条。** 它们直接来自客户实际在用的采购台账（E01）：47 行杂货全部落在
这两类里（32 行餐盒包装 + 15 行清洁用品）。不多 seed 一条——`imp_notes.md`
Feature 1 明确「不强制所有餐厅采用同一套分类体系」，餐厅自己要加「办公用品」
照样能在界面上加。

⚠️ **结构与初始数据分成两条修订**（`script.py.mako` 的约定）：加列在
b4d82f1ac905，本修订只插数据。

**可重复执行**：与 c6f14af1ab06 / d9b4c70e52af 一样，先读出已存在的
`name_normalized`，只插缺的那几条。所以老板已经手工建过一条叫 Packaging 的分类
时，本修订不会撞唯一约束，也不会把他那条的 `kind` 改掉——他自己的决定优先。

`downgrade()` 按 `name_normalized` 删回去。⚠️ 若已经有食材挂在这两条分类下，外键
会让删除失败——这是刻意的，与 d9b4c70e52af 同一条：宁可回退报错，也不悄悄把一批
食材的分类指向打断。
"""

from datetime import datetime, timezone
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "c5e93a27b614"
down_revision: Union[str, Sequence[str], None] = "b4d82f1ac905"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

CATEGORY_KIND_SUPPLIES = "supplies"

# 迁移不 import 应用代码，所以这里不调用 normalize_name()（迁移是结构的历史快照）。
# 这两个名字都是单个 ASCII 单词，规范化后就是小写形式，两种实现的结果一定相同；
# 一致性由 tests/test_migrations.py 断言。
SUPPLIES_CATEGORIES: tuple[tuple[str, str, str], ...] = (
    ("Packaging", "packaging", "餐盒包装"),
    ("Cleaning", "cleaning", "清洁用品"),
)

categories = sa.table(
    "categories",
    sa.column("name", sa.String),
    sa.column("name_normalized", sa.String),
    sa.column("name_zh", sa.String),
    sa.column("kind", sa.String),
    sa.column("created_at", sa.DateTime),
    sa.column("updated_at", sa.DateTime),
)


def upgrade() -> None:
    connection = op.get_bind()
    existing = set(
        connection.scalars(
            sa.select(categories.c.name_normalized).where(
                categories.c.name_normalized.in_(
                    [normalized for _, normalized, _ in SUPPLIES_CATEGORIES]
                )
            )
        )
    )
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    rows = [
        {
            "name": name,
            "name_normalized": normalized,
            "name_zh": name_zh,
            "kind": CATEGORY_KIND_SUPPLIES,
            "created_at": now,
            "updated_at": now,
        }
        for name, normalized, name_zh in SUPPLIES_CATEGORIES
        if normalized not in existing
    ]
    if rows:
        connection.execute(sa.insert(categories), rows)


def downgrade() -> None:
    connection = op.get_bind()
    connection.execute(
        sa.delete(categories).where(
            categories.c.name_normalized.in_(
                [normalized for _, normalized, _ in SUPPLIES_CATEGORIES]
            )
        )
    )
