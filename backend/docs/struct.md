# Inventory 架构说明

## 整体架构

采用简化三层架构，后端各模块运行在同一个应用中。以下用 Python 表示后端目录，具体框架尚未确定。

```mermaid
flowchart TD
    UI["网页前端"] --> API

    subgraph Backend["同一个后端应用"]
        API["API：请求校验、身份检查"] --> Services["业务服务：食材、发票、价格"]
        Services --> Repositories["数据访问：查询与保存"]
        Services --> Integrations["外部集成：OCR、文件存储"]
    end

    Repositories --> DB[("关系型数据库")]
    Integrations --> Files["原始图片与 PDF 存储"]
    Integrations --> OCR["OCR / Vision API"]
```

数据库保存食材、发票审核状态和采购价格记录；文件存储保留原始单据，数据库保存对应文件引用。

## 目录结构

```text
inventory/
├── frontend/                      # 网页界面、表单、审核与价格展示
│
├── backend/
│   ├── app.py                     # 应用启动入口
│   ├── src/
│   │   ├── factory.py             # 创建应用、组装依赖、注册路由
│   │   ├── config.py              # 配置与环境变量
│   │   ├── errors.py              # 业务异常与统一错误处理
│   │   ├── db.py                  # 数据库连接、会话与 Service 使用的事务边界
│   │   │
│   │   ├── api/                   # 表示层：处理 HTTP 输入与输出
│   │   │   ├── health.py          # 存活探针与版本号
│   │   │   ├── ingredients.py     # 食材、分类、建议搜索与合并接口
│   │   │   ├── invoices.py        # 上传、提取、审核与确认接口
│   │   │   ├── purchases.py       # 采购记录录入、查询与纠错接口
│   │   │   ├── intake.py          # 整理批次：建/恢复、逐文件上传、状态、回看原件（M03）；
│   │   │   │                      #   商家建议与相似堆、跨批次的商家记忆（M07）；
│   │   │   │                      #   手工归组与撤销（M06）、送审与闭环（M08）
│   │   │   ├── prices.py          # 价格历史统计、比较与提醒设置接口
│   │   │   ├── spreadsheets.py    # 表格导入预览/建草稿与 E01/E03/E04 导出
│   │   │   └── schemas/           # 请求与响应的数据格式：**模块名取自下面那条依赖链**
│   │   │       ├── request.py     # 与 feature 无关的请求形状：请求体、必填、查询参数
│   │   │       ├── catalog.py     # 分类与食材的响应 + 各处内嵌的食材摘要
│   │   │       ├── purchasing.py  # 采购记录（步骤 04）与标准化价格统计（步骤 09）的响应
│   │   │       ├── invoicing.py   # 发票、审核草稿与逐行确认的响应（步骤 05）
│   │   │       └── intake.py      # 整理批次的响应（M02—M08）
│   │   │
│   │   ├── services/              # 业务层：**按 feature 分包**，见下节的依赖链
│   │   │   ├── shared/
│   │   │   │   └── validation.py  # 各 feature 共用的文本/取值/分页校验
│   │   │   ├── catalog/           # 食材库；**单位与名称词表的 owner**
│   │   │   │   ├── ingredients.py # 食材与分类维护 + 词表（BASE_UNITS、
│   │   │   │   │                  #   PACKAGING_UNIT_SYNONYMS、normalize_name…）
│   │   │   │   ├── units.py       # 单位与包装规格换算
│   │   │   │   ├── matching.py    # 文本相似度原语 + 缩写/噪声/分类词表（步骤 10）
│   │   │   │   ├── merging.py     # 重复食材合并：预览、拦路冲突、一次事务（步骤 10）
│   │   │   │   └── suggestions.py # 候选食材：模糊匹配、最近 / 常用（步骤 10）
│   │   │   ├── purchasing/
│   │   │   │   ├── purchases.py   # 采购记录的校验、保存、纠错与修改日志；
│   │   │   │   │                  #   E03/E04 两张报表共用的聚合
│   │   │   │   └── prices.py      # 标准化价格、加权均价、涨价判断
│   │   │   ├── invoicing/
│   │   │   │   ├── invoices.py    # 识别流程、逐行确认（调用 purchasing 保存）
│   │   │   │   └── extraction.py  # 真实 OCR 的分流、分层校验、上限与草稿写入
│   │   │   ├── spreadsheets/
│   │   │   │   ├── service.py     # 表格导入建草稿 + E01/E03/E04 导出成形
│   │   │   │   └── parsing.py     # 字段映射与保守的精确规范化（步骤 06）
│   │   │   └── intake/            # 多文件整理批次（M02—M08）
│   │   │       ├── batches.py     # 按采购日 + 商家归组的读写原语与事务边界（M02）
│   │   │       ├── ingest.py      # 图片/PDF 摄入：存字节、按页切成可归类内容（M03）
│   │   │       ├── spreadsheets.py# 表格行入批次（M04）
│   │   │       ├── recognition.py # 日期/商家候选与日期重解析（M05）
│   │   │       ├── suggestions.py # 商家记忆与相似堆：同文件 / 历史别名 / 版式（M07）
│   │   │       ├── moves.py       # 手工归组、批量改派与撤销（M06）
│   │   │       ├── projection.py  # 把内容派生成「日期 × 商家」的组
│   │   │       └── reviews.py     # 送审、撤回、拆并与已入账纠错（M08）
│   │   │
│   │   ├── repositories/          # 数据访问层：**子包与 services 一一对应**
│   │   │   ├── catalog/
│   │   │   │   └── ingredients.py # 食材、分类与合并日志的数据访问
│   │   │   ├── purchasing/
│   │   │   │   ├── purchases.py   # 已确认采购价格记录的数据访问
│   │   │   │   └── prices.py      # 箱规与涨价提醒设置的数据访问
│   │   │   ├── invoicing/
│   │   │   │   ├── invoices.py    # 发票、行项目与审核状态的数据访问
│   │   │   │   └── extraction.py  # 提取任务与供应商提取路径的数据访问
│   │   │   └── intake/
│   │   │       ├── batches.py     # 整理批次、原件引用、可归类内容与候选（M02）
│   │   │       ├── moves.py       # 分组查询、日期标题与移动日志（M06）
│   │   │       ├── reviews.py     # 审核关联、送审占用与放回（M08）
│   │   │       ├── spreadsheets.py# 表格行与文件就绪状态的整事务写入（M04）
│   │   │       └── suggestions.py # 确认过的来源、别名映射与版式记忆（M07）
│   │   │
│   │   ├── integrations/          # 封装外部服务与厂商差异
│   │   │   ├── ocr.py             # 识别器接口、Fake 实现与真实适配器的装配
│   │   │   ├── dashscope.py       # 某一家厂商的调用、重试与输出解析
│   │   │   ├── crosscheck.py      # 多模型逐字段裁决：一致才预填，分歧必须人填
│   │   │   ├── spreadsheets.py    # xlsx / csv 的字节级读写
│   │   │   └── file_storage.py    # 原始文件保存与读取
│   │   │
│   │   ├── documents/             # 本地文档处理：**一行代码都不访问外部服务**
│   │   │   ├── files.py           # 格式嗅探、HEIC 解码、EXIF 方向、媒体类型
│   │   │   ├── pdf.py             # 文字层 / 扫描页的区分与取用
│   │   │   ├── textlayer.py       # 文字层还原成行列结构
│   │   │   ├── grid.py            # 去斜、格线、行带列带
│   │   │   ├── anchor.py          # 行带↔商品行、列带↔字段的对应与本地校验
│   │   │   ├── ink.py             # 第 0 层墨迹闸门：页内逐像素配准判空
│   │   │   ├── classify.py        # 印刷 / 手写的本地判别
│   │   │   └── layout.py          # 版式指纹：可解释的本地版式特征（M07）
│   │   │
│   │   ├── contracts.py           # 与厂商无关的识别结果等内部类型
│   │   ├── normalization.py       # 数值与日期规范化：一份口径，多条通路共用
│   │   ├── worker.py              # 提取任务的后台 worker
│   │   └── models.py              # 数据库表与关联关系的代码定义
│   │
│   ├── migrations/                # 数据库结构变更记录
│   ├── tests/                     # 业务、数据访问及接口测试
│   └── docs/
│       ├── struct.md              # 本架构说明
│       ├── stru_dev.md            # 开发总纲与各步骤契约
│       ├── impl_record.md         # 已完成步骤的实施细则与验证记录
│       ├── multifiles.md          # 多文件计划的需求
│       ├── imp_notes.md           # 产品需求与研究笔记
│       └── deploy.md              # 服务器部署
```

## services 的分包与依赖方向

业务层**按 feature 分包**，不按技术角色分。包与包之间只许单向依赖：

```text
shared → catalog → purchasing → invoicing → spreadsheets → intake
```

右边的包可以 import 左边的，反过来不行。⚠️ 这个顺序**不是规划出来的，是量出来
的**：分包之前这些模块之间的依赖本来就构成这条链，分包只是把它写明，所以没有一个
模块因为分包而需要改动结构。

唯一一条当时逆行的边在分包时修掉了：`units.py` 要用包装单位同义词表，而那张表住在
`purchases.py` 里，于是函数体里写着一行 `# 局部导入避免环`——底层换算模块反过来
import 服务层。它是**词表**，而词表的 owner 是 `catalog/ingredients.py`，搬回去之后
环自然就没有了。⚠️ 这条修正不是顺手整理：局部导入能跑，所以它会一直留着，直到某天
有人在 `purchases.py` 里 import `units.py`，那时才在启动期炸出一个与真正原因差着
两层的报错。

分包也顺手去掉了 `intake_` 前缀——那个前缀存在的唯一理由是「没有文件夹，只能用文件名
当命名空间」。代价是 `catalog/suggestions.py` 与 `intake/suggestions.py`、
`spreadsheets/service.py` 与 `intake/spreadsheets.py` 看起来撞名，全限定 import 下
不会歧义。

### `api/schemas/` 跟着同一条链（2026-12-02）

表示层只有一个文件跨 feature：原先那个 1364 行的 `api/schemas.py`，它 import 了 10 个
service 模块的类型。改一个采购记录的输出字段要打开一个同时装着发票审核、价格统计与整理
批次的文件，而那三摊东西之间没有任何关系。它早就用 `# ---` 横幅按 feature 分好了段——
横幅就是「这里该是几个文件」拖久了留下的痕迹。

现在它是一个包，**模块名直接取自上面那条链**：`catalog → purchasing → invoicing →
intake`，再加一个不属于任何 feature 的 `request.py`（请求体、必填字段、查询参数，
除 `health.py` 之外的 6 个 api 模块全都在用）。模块之间只许单向依赖，方向与 services
相同。实际只剩两条边，都指向 `catalog`：采购记录与价格统计、发票行各自内嵌一份食材摘要。

两处原先放错了地方，拆分时归了位：

- `food_item_ref_payload` 格式化的是 `FoodItemView`（catalog 的类型），却住在「采购记录」
  那一段里，于是 invoicing 与价格统计都要反过来从采购记录那边取一个 catalog 的东西。
  搬进 `catalog.py` 之后，三条跨段的边里有两条**自然消失**。
- `query_bool` / `query_kind` 是请求 helper，也住在「采购记录」段里，而 `query_bool`
  被 4 个 api 模块用。按横幅摆文件的年代它们看起来像采购记录的东西。

⚠️ `schemas/purchasing.py` 一个模块装了采购记录与价格统计两段（是 schemas 里最长的
一个），因为**模块名取自 service 包名**：`services/purchasing/` 下就是 `purchases.py`
与 `prices.py`。单独切一个 `schemas/prices.py` 会让 schemas 多一个在那条链上找不到的
名字，于是「这个 feature 的序列化在哪」要换一套规则去找，方向断言也就无从下手。

⚠️ `schemas/__init__.py` **刻意不 re-export**，与 `services/__init__.py` 同一个理由：
一旦可以写 `from src.api.schemas import invoice_payload`，「哪个接口用了哪个 feature 的
序列化」就再也看不出来，而那正是分模块唯一想换来的东西。代价是调用方的 import 行变长、
搬一个函数要改调用方——那个代价是故意留着的，它就是「这条边存在」的提醒。

## 分层约定与文档检查

- API 调用 Service；Service 组织业务并调用 Repository 和外部适配器，API 不直接操作数据库。
- **查询只写在 Repository 里。** Service 里出现 `select(` / `update(` / `delete(` /
  `session.query(`，就意味着预加载策略、排序口径或乐观锁条件被写进了两层，改一处漏
  一处**不会报错**——只会少预加载一个关系然后多打几十条 SQL，或者漏掉一个
  `handed_off_at` 条件然后改掉一行已经进了审核的内容。Service 保留的是事务边界本身
  （`unit_of_work`、`session.add` / `flush` / `delete` 作用在仓储交回来的对象上）。
  ⚠️ 仓储的**私有符号**（下划线开头，例如预加载选项）不许跨层 import：Service 拿到
  它就等于知道了「这张表要 joinedload 哪几个关系」。需要共用就把它在本层公开，
  并写明为什么。
- **Service 按 feature 分包，单向依赖**（见上节）：`shared → catalog → purchasing →
  invoicing → spreadsheets → intake`。新增模块放进哪个包，看它属于哪个业务上下文；
  如果它看起来谁都不属于，先问是不是把两件事混在一个模块里了。
- **`api/schemas/` 的模块名取自同一条链，方向也相同**（见上节）：允许的名字是
  `SERVICE_LAYERS` 里的那几个，外加一个与 feature 无关的 `request`。新增一个在链上
  找不到的名字（例如按技术角色切出一个 `prices.py` 或 `helpers.py`），「这个 feature 的
  序列化在哪」就要换一套规则去找。⚠️ `__init__.py` 不 re-export：能从包名直接 import
  到具体函数，分模块想换来的那件事（看一眼 import 就知道这个接口依赖哪个 feature）
  就白做了。
- OCR 输出作为待审核数据；业务层决定是否允许确认，已确认行才进入采购价格历史。
- 业务层确定事务范围，相关数据库写入共同提交或回滚。
- 初期直接组装依赖，不引入独立 DI 容器或通用 Repository 框架。
- 发票提取状态与审核草稿持久化。**后台 worker 已于步骤 08 加入**：手写件一页约 15 秒，挂在 HTTP 请求里会让人对着转圈等，而浏览器一关这次提取就白花了钱。worker 是应用内线程 + 一张落库的任务表，不引入 Redis 或 Celery。
- **`documents/` 与 `integrations/` 的分界**：`integrations/` 封装**外部服务与厂商差异**，`documents/` 只用 Pillow 与 pypdf 做**本地计算**，一行代码都不访问网络。把本地图像处理放进 `integrations/` 会让「哪些模块会发网络请求」变得说不清；换 OCR 厂商时 `documents/` 不用改。
- **识别层不做业务判断**：某个值能不能预填、某一行能不能确认，属于 Service；识别层多猜一步，错误就会被当成事实存下来。
- 单据的整体状态由各行状态**派生**，不单独存一列：行状态是唯一的事实来源，再存一列就会出现两份互相打架的真相。老板审完所有行要做一次**收口确认**，那一下是漏行唯一会被拦住的时刻。
- **标准化价格同样是派生值，不落列**（步骤 09）：`$/lb` 由 `services/purchasing/prices.py` 在查询时算，`purchases` 上没有 `normalized_unit_price`。箱规改一下、采购记录改一下，价格立刻跟着对；落一列回填就会出现「列里存着旧值，而它看起来仍然像个可信的数字」。代价是统计要把窗口内的记录取回内存算——一家餐厅一个月几百条，这个量级够用，而触顶时**报错而不是少算**。
- **词表在最下面，上层能力依赖它，它对上层一无所知**（步骤 10 定下）：
  `services/catalog/ingredients.py` 是单位与名称**词表的 owner**（`BASE_UNITS`、
  `BASE_UNIT_SYNONYMS`、`PACKAGING_UNITS`、`PACKAGING_UNIT_SYNONYMS`、
  `normalize_name`），`units.py`、`matching.py`、`prices.py`、`suggestions.py`、
  `merging.py` 都 import 它，**它一个都不 import 回来**。所以步骤 10 的模糊匹配写不进
  `ingredients.py`——那会是循环 import，不是风格问题。代价是看 `ingredients.py` 会
  以为搜索还是步骤 03 的样子，两边的模块文档各写了一段互相指路。
  ⚠️ `PACKAGING_UNIT_SYNONYMS`（`箱` / `件` / `cs` → `case`）原先住在
  `purchasing/purchases.py`，`units.py` 要用它只能在函数体里写一行「局部导入避免
  环」。**那是这条约定被破过的唯一一处**，分包时搬了回来：词表没有第二个家，
  否则「哪些写法算一个单位」就会有两份定义。
- **`services/catalog/matching.py` 只回答「这两段文本有多像」，不回答「要不要用它」**：
  谁算命中、命中之后预填还是直接选中、分数多少才够，全部属于调用方——
  与 `units.py` 不做业务判断是同一条。⚠️ 它的噪声词表**从 `ingredients.py` 的
  三张单位表推导，不另抄一份**；另抄一份就会出现「录入认得、匹配不认得」。
- **「食材还是杂货」挂在分类上，不挂在食材或采购行上**（采购清单导出 / E01）：
  `categories.kind`（`food` / `supplies`）是 E01「类别」那一列，「小类」就是分类名本身。
  ⚠️ 挂在分类上的理由与「分类挂在食材上而不是采购记录行上」同源：**改一次，这个类下
  全部历史采购的归类立刻跟着对**。挂在食材上就会出现同一个分类下一半算食材、一半算
  杂货——而那种不一致在导出的小计里看起来完全正常。分类表仍然是**一层**，没有
  `parent_id`：E01 只需要两级，而顶层只有两个值。
  ⚠️ **食材库那一页因此装两种东西**（餐盒、清洁用品与青菜并列），页面名字没改。代价是
  老板会在食材库里看到垃圾袋；换成两张表则要把 `purchases.food_item_id` 拆成两条外键，
  价格统计与合并逻辑全部要分叉，而那些代码一个字都不关心这一行是不是能吃。
- **两张汇总报表共用一套聚合，只换分桶键**（按类别费用 / E04 与每周成本 / E03）：
  取数是同一个 `PurchaseRepository.for_expense_report`，分桶是同一个
  `_summarize_by_category`，差别只有传进去的 `period_of`（按月 / 按 ISO 周）与
  摊开的方向（E04 分类作行、E03 分类作列）。⚠️ 复制一份聚合出来改两行，两张表的
  总额就会在某次口径调整之后**慢慢对不上**——而「两张报表差 94 块」是最难查的那类问题。
  ⚠️ 两张表都**不出系统里没有的数**：E04 不出科目号，E03 不出营业额与两列占比。
- **`services/catalog/units.py` 只做换算，不做业务判断**：它回答「这两个单位能不能换、换过去是多少」；哪条箱规适用于哪一行、换不出来的行怎么呈现属于 `services/purchasing/prices.py`。包装单位（case / pack / can / cup…）**不在**换算表里——「一箱等于多少」是人确认过一次的事实（`pack_specs` 表），不是单位体系能回答的问题。
- **本节的规则有测试守着**（`tests/test_layering.py`，2026-12-02 加入）：子包依赖方向、
  `api/schemas/` 的模块名与方向、「查询只写在 Repository 里」、API 不碰数据库、
  `documents/` 不联网、以及**上面那棵目录树与磁盘一致**，都是断言。⚠️ 加入它的理由是代价：破掉这些约定**不会让任何
  业务用例失败**——只会少预加载一个关系然后多打几十条 SQL，或者漏掉一个
  `handed_off_at` 条件然后改掉一行已经进了审核的内容。分包之前就积了 12 处 `select(`、
  7 处 `update(`、2 处旧式 `session.query(`，而那棵树漏了 6 个已存在的模块，测试全绿。
  新增 service 子包时要同时改 `SERVICE_LAYERS`，否则它的依赖方向只是不再被守，不会报错。
- 文档采用 UTF-8，检查 Mermaid 语法、目录与注解一致性，并保持现有源码不变。

## 多文件整理批次（多文件计划 M02 / M03 / M05 / M07）

混合上传的整理阶段另有一套表（`intake_batches`、`intake_files`、
`intake_batch_files`、`intake_items`、`intake_item_candidates`，M07 再加一张
`intake_source_aliases`），分层照旧：
`services/intake/batches.py` 定事务边界，`repositories/intake/batches.py` 只做读写。五条约定与上面
那几条同源：

- **日期/商家组的成员名单不落表**，它是 `(实际采购日, 规范化来源)` 的分组结果
  （`services/intake/projection.py`）。与「单据状态由行状态派生」、「标准化价格
  不落列」同一条：另存一份就会出现两份能互相矛盾的真相——移动一张卡片之后，
  组表的成员名单和内容上的决定值谁对？
  ⚠️ **例外：空的日期标题落在 `intake_date_groups` 上**（batch_id + 采购日）。
  它只记「这个批次里有过/人建过这一天」，成员名单仍然是算出来的，所以上面那个
  灾难不会发生；但整理页的组列表因此是「派生的组 ∪ 表里的日期标题」两个来源拼起来
  的，而且每一次移动都会把来源日与目标日 pin 进这张表
  （`repositories/intake/moves.py::pin_dates`），正常用一阵之后出现过的日期基本都在
  表里。**这张表要不要留着是一个未定的决定**：它是整套 intake 表里唯一一张没写
  「为什么这样、代价是什么」的，加进来时也没走这一节的论证。
- **系统建议与人工确认分成两张表**：候选在 `intake_item_candidates`（谁建议的、
  依据是什么），人确认过的值在 `intake_items.decided_*`。「识别层不做业务判断」
  那一条在这里的样子是：再有把握的候选也不会自己变成决定。
- **摄入与落库分成两层**（M03）：`services/intake/ingest.py` 负责字节与页——存
  原件、按内容嗅探格式、数出确定性页数，落库一律经 `batches.py` 的原语，自己不开
  Session；`batches.py` 因此保持「不读磁盘、不认识 PDF」。页数由 `documents/` 本地
  算出，整条摄入通路一行代码都不访问网络。⚠️ 收不收一个文件按**扩展名**白名单
  （步骤 05 的入口口径），怎么切按**字节**嗅探出的真实格式——两者分工不同，不是
  重复。
- **切页的待办状态就是 `intake_batch_files.status`，没有第二张任务表**（M03）。
  `pending` 的含义就是「字节存好了、还没切」。另立一张任务表会出现「任务表说跑完
  了、文件还是 pending」两份能互相矛盾的真相——与上面几条同源。⚠️ 与
  `extraction_jobs` 的差别是**代价**：那边有 `running` 中间态、重跑要再花一次钱，
  所以需要独立任务表与「卡住任务退回排队」；本地切页两者都没有，进程被 kill 之后
  那一条仍是 `pending`，再驱动一次队列就接着切。
- **`invoices` / `invoice_files` 一个字都没改。** `invoice_files.sha256` 全局唯一、
  一份文件只属一张单据，是步骤 05 的既有规则；整理阶段要的是「一份文件的不同页
  属于不同组」，方向相反，所以并存而不是放宽旧约束。代价是原件有两处入口，
  跨路径的同摘要文件只提示不阻断。
- **识别状态是内容上的一列，不是一张任务表**（M05）：`intake_items.recognition_status`
  （NULL / `pending` / `done` / `failed`）就是识别队列，与上一条的切页队列同源。
  ⚠️ **「跑完了」与「有候选」必须分得开**：读完发现纸面上没有商家时是 `done` + 0 条
  候选，没跑过时两者都空；只看候选数就分不开，于是重新打开批次只能把所有没候选的页
  再送一遍模型——那就是对同一页重复收费。⚠️ 这一列**刻意不加 CHECK**：SQLite 改
  CHECK 要批处理重建整张表，而这张表上有两条带 `WHERE` 的局部唯一索引，重建时丢掉
  `WHERE` 的代价远大于一条 CHECK（与 `IntakeItemCandidate.basis` 同一条）。
- **识别的原文整份落在 `intake_items.recognition_payload`**（M05）：读出来的原文、
  出处、provider / 模型 / 提示词版本、歧义日期的两种读法，**以及行项目**。两个理由：
  ①商家确认后要用**保存的日期原文**重新解析（解析不出来的日期不会产生候选，原文只活
  在候选里就丢了）；②整理阶段的结果进入审核时不得重复收费，M08 读它建草稿。
  ⚠️ payload 自报 `purpose` / `rounds`——它是**候选那一轮**的产出，没跑步骤 08 的结构
  提问与行容量，M08 不能当成已过那几层校验。
- **分流按文件结构，不按商家**（M05）：`services/intake/recognition.py` 对有文字层的
  PDF 页抽文字层（**零调用**）、对扫描页与图片送识别器、对表格行读 M04 已存的单元格。
  ⚠️ `ocr_routes` 的 `date_order` **只认人工确认过的商家**（`decided_source_name_normalized`）：
  拿候选里的商家去套它的日/月顺序，等于用相似度定了一个日历日，而那种错误不报错。
  所以商家未确认时 `6/11/2026` **两种读法都留着**，确认之后再用保存的原文重解析。
- **M04 表格行证据**：`intake_batch_files.table_metadata` 保存工作表、列映射与导入选项，
  `intake_items.row_data` 保存该行解析值、原单元格与逐行问题；二者可空，图片/PDF 内容
  不填。`services/intake/spreadsheets.py` 复用旧表格解析器并负责原件和批次写入，
  `repositories/intake/spreadsheets.py` 在一个事务中保存全部行与文件就绪状态。
  表格行初入批次是待分类内容，M05 生成候选，M08 才接入正式审核。
- **M08 审核关联只存内容到草稿的指针**：`intake_review_links.item_id` 是主键，
  一页/行只能送审一次；原件仍在 `intake_files`，不复制字节到具有全局摘要唯一约束的
  `invoice_files`。一次明确选择可组成一张草稿，组本身不变成发票。送审事务同时写关联、
  草稿行、`handed_off_at` 和版本；拆并仅移动待审核行。已入账后的日期/来源修正一次
  同步内容决定、草稿头与沿用头值的采购，并留下采购修订日志。
- **M07 的三样「记忆」只有一样落表**：`intake_source_aliases` 存「纸面上这种写法 =
  人确认过的哪一家」——那是人的决定，推不出来，而且 `docs/multifiles.md` 第 5 节
  明确要求它**可更正**（改指向、删掉）。另两样都是派生值：「这一家现在叫什么」取
  **最近一次人工确认的写法**（`intake_items.decided_source_name` / `purchases`
  聚合），「这个版式属于哪一家」由 `intake_items.layout_fingerprint` 加那一页上的
  确认算出来。所以没有「供应商表」，也没有「版式→商家」表——要更正版式记忆，
  改那一页的确认即可，不会出现两份能互相矛盾的真相。
  ⚠️ 这一组**不是应付账款的供应商模块**（M07 原话）：没有联系人、地址、账期、
  商品目录，与 `ocr_routes`「只有来源名 → 走哪条路」同一条。
- **版式指纹是本地测量的缓存，不是业务判断**（M07）：`documents/layout.py` 用
  pypdf 与 Pillow 量这一页——有文字层的 PDF 取页面尺寸 + **字号集合**，扫描页与
  图片取笔迹风格 + 格线行数 + 有无竖线 + 长宽比，结果落在
  `intake_items.layout_fingerprint` / `layout_features`。落列的理由是**代价**
  （一页 0.3—0.6 秒，而「历史上有哪些版式」要跨批次查几百页），而输入是按 sha256
  寻址、**永不改变**的字节，所以这份测量不会过期——与「标准化价格不落列」不冲突：
  那一列会随箱规变化悄悄过期。⚠️ 量不出格线时 `template_evidence` 为 false，
  那样的堆**不给商家候选**：两张都量不出格线的歪照片「指纹相同」不是证据。
- **建议层结构上花不起钱**（M07）：`services/intake/suggestions.py` 没有识别器这个
  依赖，三层线索（同文件已确认页、历史来源与别名、版式指纹）全是本地计算与数据库
  查询，所以 `/suggest-sources` 的 `model_calls` 恒为 0。⚠️ 纸面读出的来源与同文件
  或外观建议冲突时**单页证据优先**，被压住的那条进响应的 `conflicts` 让人看得见；
  相似度只用于**排序**，代码里没有任何一处拿它与阈值比较后自动确认。
