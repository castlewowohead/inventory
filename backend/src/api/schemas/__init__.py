"""请求与响应的数据格式处理，**按 feature 分模块**。

分工（与 `src/services/` 的校验不重复）：

- **本包只管「形状」**：请求体是不是 JSON 对象、有没有不认识的字段、必填字段在不在、
  查询参数能不能解析成整数，以及把 Service 返回的只读视图转成 JSON 可序列化的字典。
- **业务口径在 Service**：名称去空白后是否为空、长度上限、基础单位白名单、分类是否存在、
  名称是否重复，都由 `src/services/catalog/ingredients.py` 判断；数值的解析与精度、行金额与
  数量 × 单价 的一致性、采购日期的合理范围由 `src/services/purchasing/purchases.py` 判断。
- **数值的字符串化在本包**：采购记录的三个数值列以 `Decimal` 留在 Service 的视图里
  （步骤 09 的统计要直接拿它们做精确运算），只在转成 JSON 时才用 `format_quantity` /
  `format_money` 变成字符串。

两层都只抛 `src/errors.py` 的异常，因此错误响应结构始终是
`{"error": {"code", "message", "details"}}`，由应用工厂注册的处理器统一转成 HTTP。

未知字段**直接拒绝**而不是忽略：前端把 `name_zh` 写成 `nameZh` 时，忽略意味着用户填的
中文名被静默丢弃，录入的人要到很久以后才发现。

## 为什么分成模块（2026-12-02）

分之前这里是一个 1364 行的 `schemas.py`，import 了 10 个 service 模块的类型，是 API 层
**唯一一个跨 feature 的文件**：改一个采购记录的输出字段，要打开一个同时装着发票审核、
价格统计和整理批次的文件，而那三摊东西之间没有任何关系。它早就用 `# ---` 横幅按 feature
分好了段——横幅是「这里该是两个文件」拖久了之后留下的痕迹。

**模块名直接取自 `src/services/` 的那条依赖链**，所以「这个 feature 的序列化在哪」
不需要换一套规则去找：

    request                                        # 与 feature 无关的请求形状
    catalog → purchasing → invoicing → intake      # 响应序列化，方向同 services

⚠️ 模块之间只许单向依赖，方向与 services 的链相同（`shared → catalog → purchasing →
invoicing → spreadsheets → intake`）。现在实际只有两条边，两条都指向 `catalog`：
采购记录与价格统计、发票行各自内嵌一份食材摘要。`tests/test_layering.py` 的
`test_schema_modules_are_named_after_service_layers` 与
`test_schema_modules_depend_in_one_direction` 守着这两条规则。

⚠️ **本文件刻意不做 re-export**，与 `src/services/__init__.py` 同一个理由：一旦可以写
`from src.api.schemas import invoice_payload`，「哪个接口用了哪个 feature 的序列化」
就再也看不出来，而那正是分模块唯一想换来的东西。调用方写全路径
（`from src.api.schemas.invoicing import invoice_payload`），代价是 import 行变长、
搬一个函数要改调用方——那个代价是**故意留着**的，它就是「这条边存在」的提醒。
"""
