"""`services/purchasing` 的数据访问：封装数据库读写，不包含业务判断。

与 `services/purchasing` 一一对应。仓储接收 Service 传入的 Session，只做查询与持久化，
自己不提交、不回滚、不创建 Session——提交与回滚由 Service 的事务边界决定。
"""
