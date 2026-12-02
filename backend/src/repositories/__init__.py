"""数据访问层：封装数据库读写，不包含业务判断。

约定：仓储接收 Service 传入的 Session，只做查询与持久化；提交与回滚由 Service 的
事务边界决定（见 src/db.py 与 src/services/__init__.py）。

**子包与 `src/services/` 的子包一一对应**（catalog / purchasing / invoicing /
intake），所以「这个 feature 的仓储在哪」不需要换一套规则去找。没有仓储的
service 包（shared、spreadsheets）这里就没有对应目录——建一个空的只会让人以为
漏写了。

查询一律写在本层：Service 里出现 `select(` / `update(` / `session.query(`，
就意味着预加载策略、排序口径或乐观锁条件被写在了两层里，改一处漏一处不会报错。
"""
