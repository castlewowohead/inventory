"""业务层：组织流程、执行业务规则、确定事务边界。

事务边界约定（步骤 02 建立，自步骤 03 起的 Feature 遵循）：

    class PurchaseService:
        def __init__(self, database: Database) -> None:
            self._database = database

        def confirm_line(self, ...) -> ...:
            with self._database.unit_of_work() as session:
                repository = PurchaseRepository(session)
                ...                      # 本次操作的多次写入共同提交或共同回滚

Repository 只接收已有 Session，自己不提交、不回滚、不创建 Session；
Service 之间互相调用时，把 Session 传给 `unit_of_work(session)` 加入外层事务，
不提前提交半个业务操作。详见 src/db.py。

**按 feature 分包，不按技术角色分。** 每个子包一个业务上下文，包的
`__init__.py` 写明它装什么、以及它依赖谁：

    shared -> catalog -> purchasing -> invoicing -> spreadsheets -> intake

这个顺序是**单向**的：右边的包可以 import 左边的，反过来不行。它不是规划出来的，
而是量出来的——分包之前这些模块之间的依赖本来就构成这个链，分包只是把它写明。
唯一一条当时逆行的边（`units.py` 用 `purchases.py` 的包装单位同义词表，靠一行
「局部导入避免环」兜着）在分包时修掉了：那张表是**词表**，词表的 owner 是
`catalog/ingredients.py`。

旧版本的模块都在 `src/services/*.py` 平铺，`intake_` 前缀当命名空间用；
历史对应关系见 `docs/impl_record.md`，当前结构见 `docs/struct.md`。
"""
