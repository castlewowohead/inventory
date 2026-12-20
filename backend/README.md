# Inventory 后端

餐厅食材与采购价格管理的后端。Flask + SQLAlchemy + Alembic，数据库是 SQLite 文件库
（`var/inventory.db`）。本目录是一个独立工程：依赖声明、配置示例、迁移、测试与启动说明
全部随本目录交付。

主干流程是 **混合上传 → 整理（按采购日 + 商家归组）→ 送审 → 填模型没读准的那几格 →
整页确认入账 → 收口 → 价格历史**。⚠️ **系统从不自己把数据写进采购历史**：两个内容
模型读法一致的格子会进**草稿**，但写 `purchases` 必须有人点下那一下——2026-12-06 起
那一下是**整页一个动作**（`/food-item-intake/book`，一次入账所有「数据定稿 + 食材已知」
的行）。⚠️ **2026-12-06 起入账只有这一个入口**：逐行那个按钮改名「确认此行」，
只存下这一行并跳到下一条，**一分钱都不入账**。首次入库的食材在**入库前那一页**一次建完，
同一句描述整批只问一次；行内「数量 × 单价 ≠ 金额」在**填的时候**就提示
（`amount_check`，派生值），人点过「原件上就是这个数」整页那一下才带
`accept_amount_mismatch` 重发。

**本文只写「怎么装、怎么跑、怎么改」。** 其余各管一摊，不要在本文里找它们的内容：

| 想知道 | 看哪份 |
| --- | --- |
| 分层约定、为什么这样分、每个决定的代价 | [docs/struct.md](docs/struct.md) ——**加功能前必读，见第 1 节** |
| 多文件整理（M02—M12）的需求 | [docs/multifiles.md](docs/multifiles.md) |
| 服务器部署、识别服务配置与更换 | [docs/deploy.md](docs/deploy.md) |
| 产品范围与需求 | `docs/imp_notes.md` ——内部开发档案，未随仓库交付 |
| 开发总纲与各步骤契约 | `docs/stru_dev.md` ——内部开发档案，未随仓库交付 |
| 当时怎么做到的、实测数据、历史实施细则 | `docs/impl_record.md` ——内部开发档案，**含真实客户单据信息**，未随仓库交付 |

> 带「未随仓库交付」的三份只存在于开发机上：它们引用了真实客户的单据、供应商与金额，
> 不适合进入交付的仓库。识别准确率那部分结论已脱敏摘录进
> [docs/deploy.md 第 3 节](docs/deploy.md)。

⚠️ **目录树只有一棵，在 `docs/struct.md` 里**，而且有测试守着它与磁盘一致
（`tests/test_layering.py::test_struct_md_tree_matches_disk`）。本文原先另抄了一棵，没人守，
于是它一直落后在步骤 09 的样子——**一棵会悄悄过期的树比没有树更坏**，读的人会以为自己
已经知道有哪些模块了。

> 2026-12-02 本文从 1800 行瘦身重排，只留下还要用的信息。历史进度叙述、逐步骤的实测
> 记录、逐测试文件的覆盖清单、另抄的那棵目录树都删了（内容在 `docs/impl_record.md` 与
> git 历史里）。⚠️ `impl_record.md` / `frontend_plan.md` 里引用的「README 第 N 节」是
> 瘦身前的编号。

## 1. 加新功能：分层按 docs/struct.md 来，没有例外

**以后在后端加任何新功能，先读 [docs/struct.md](docs/struct.md) 的「分层约定与文档检查」
那一节，再动手。** 那不是风格建议，是这个仓库的硬约定：

```text
api/（HTTP 输入输出）
  └─ services/<feature>/（业务规则 + 事务边界）
       ├─ repositories/<feature>/（查询与持久化）→ models.py
       ├─ integrations/（外部服务与厂商差异）
       └─ documents/（本地计算，一行代码都不联网）
```

- **API 只管 HTTP 输入输出**：调用 Service，不 import `repositories`、不开 `unit_of_work`、
  不自己写查询。把 Database 句柄传进 Service 的构造函数是依赖组装，不算违规。
- **查询只写在 Repository 里。** Service 里出现 `select(` / `update(` / `delete(` /
  `session.query(` 就是违规；Service 保留的是事务边界本身（`unit_of_work`，以及作用在仓储
  交回来的对象上的 `session.add` / `flush` / `delete`）。仓储的**私有符号**（下划线开头，
  例如预加载选项）不许跨层 import。
- **按 feature 分包，依赖严格单向**：
  `shared → catalog → purchasing → invoicing → spreadsheets → intake`。右边的包可以 import
  左边的，反过来不行。新模块放进哪个包，看它属于哪个业务上下文；**如果它看起来谁都不属于，
  先问是不是把两件事混在一个模块里了**。
- **`api/schemas/` 的模块名取自同一条链、方向相同**，外加一个与 feature 无关的 `request`。
  `schemas/__init__.py` 不做 re-export，调用方写全路径。
- **`documents/` 不访问网络**（只用 Pillow 与 pypdf 做本地计算），外部服务一律在
  `integrations/`。混在一起，「哪些代码会往外打请求」就再也说不清了——而那是换 OCR 厂商和
  排查费用时唯一的抓手。
- **识别层不做业务判断**：某个值能不能预填、某一行能不能确认，属于 Service。识别层多猜一
  步，错误就会被当成事实存下来。
- **派生值不落列**：单据状态由行状态派生、标准化价格在查询时算、日期/商家组的成员名单不落
  表。另存一份就会出现两份能互相矛盾的真相。

加一个新模块时，三件事一起做：

1. 放进对应的 feature 子包（没有合适的包，先确认是不是不该新建这个模块）；
2. **同步 `docs/struct.md` 的目录树**——那棵树有断言守着，漏改会红；
3. 新增 service 子包时**同时改 `tests/test_layering.py` 的 `SERVICE_LAYERS`**，并想清楚它在
   依赖链上的位置。漏改不会报错，只会让它的依赖方向**静悄悄地不再被守**。

⚠️ **为什么卡这么死**：破掉这些约定**不会让任何业务用例失败**——只会少预加载一个关系然后
多打几十条 SQL，或者漏掉一个 `handed_off_at` 条件然后改掉一行已经进了审核的内容。所以它们
在 [tests/test_layering.py](tests/test_layering.py) 里是**断言**（12 条），会把结构改动当场
判对错。代价是它拦得住「就这一次，先直接在 api 里查一下」这种改法——那正是它存在的理由。
真的有一条约定不该再守了，那就去改 struct.md 里的论证，而不是在断言里悄悄挪一个名字。

## 2. 边界：刻意不做的事

这几条是**决定**，不是待办。写在这里是为了不被反复重新提出：

| 不做 | 为什么 |
| --- | --- |
| 营业额 / 食材占比 / 杂货占比（客户台账 E03 右三列） | 分母是营业额，而系统里一条销售数据都没有 |
| 科目号 / 科目路径 / `Split` 应付账款列（E04） | 那是记账员自己那套账的编码，系统造一套只会多一层对不齐的映射 |
| 库存、菜谱消耗、退款与完整退货流程 | 不在本轮范围。负数的 `line_kind="adjustment"` 行只为对账留着，**默认不进查询结果、不进价格统计** |
| 汇率换算 / 按生效日期分段的箱规 / 按食材的提醒阈值 | 不在本轮范围。多币种统计**按币种分开**，混币种报错而不是相加 |
| 独立的别名表与供应商表 | 一条食材只有英文名 + 中文名 + 可选规格；采购来源是采购行上的可选字段。M07 的 `intake_source_aliases` **不是供应商表**，它只有「纸面上这种写法 → 人确认过的哪一家」一个映射 |
| 登录、权限与多用户隔离 | 本地单工作区，**不适合公开访问**；默认只监听 `127.0.0.1` |
| 向量库 / Embedding API | 模糊匹配只用 `unicodedata` + `difflib` |

**未实现的能力不注册路由**：访问这类路径得到 404，而不是空结果或假成功。

**与同级两个旧项目的关系**：不依赖、不导入、不读取、不软链接 `kitchen-ledger/` 与
`restaurant-erp/`，也不依赖它们的站点、凭据与 Node 环境。实际转写过的代码与样本登记在
最后一节。

## 3. 环境与安装

- Python ≥ 3.12（验证过的组合见第 13 节）。
- 可以安装 PyPI 依赖的网络环境。
- **不需要任何外部 API、云账号或 API Key**：默认用明确标识的假识别器，缺凭据不影响安装、
  启动与测试。

全部命令在 `backend/` 下执行。

```bash
# Windows PowerShell：py -3.13 -m venv .venv && .\.venv\Scripts\Activate.ps1
# Windows Git Bash：  py -3.13 -m venv .venv && source .venv/Scripts/activate
# macOS / Linux：     python3.13 -m venv .venv && source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements-dev.txt     # 只部署运行环境则装 requirements.txt
cp .env.example .env                              # PowerShell: Copy-Item .env.example .env
```

`.env` 不是必需的：缺失时按第 4 节的默认值以 development 启动。**已存在的进程环境变量
优先，`.env` 不覆盖它们。**

| 用途 | 命令 |
| --- | --- |
| 启动应用 | `python app.py`（默认 http://127.0.0.1:5000） |
| 运行测试 | `python -m pytest` |
| 执行迁移 | `python -m alembic upgrade head` |
| 单独跑后台 worker | `python -m src.worker` |

development 下开 Flask 调试与自动重载，testing / production 不开。`pytest.ini` 里设了
`pythonpath = .`，所以测试直接 `import src.<模块>`，不用把项目装成包。

## 4. 配置变量

`.env.example` 是唯一交付的配置示例。配置在启动时一次性解析并校验，**不合法就不启动**，
不会带着错误配置运行。值为空或只有空白按默认值处理。

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `APP_ENV` | `development` | 只接受 development / testing / production |
| `LOG_LEVEL` | `INFO` | DEBUG / INFO / WARNING / ERROR / CRITICAL |
| `SECRET_KEY` | `change-me` | production 下仍是占位值会直接启动失败 |
| `DATABASE_URL` | `sqlite:///var/inventory.db` | 相对的 SQLite 路径按 `backend/` 解析（见第 6 节）；应用与迁移共用 |
| `FILE_STORAGE_DIR` | `var/uploads` | 相对路径按 `backend/` 解析；目录在首次保存文件时创建 |
| `UPLOAD_MAX_BYTES` | `20971520`（20 MB） | 单个上传文件上限；一次请求总上限是它的 4 倍（超出由 Flask 返回 413）。小于 1024 直接启动失败 |
| `OCR_PROVIDER` | `fake` | `fake`（明确标识的假数据）或 `dashscope`。选了 `dashscope` 却没凭据会**启动失败**，不会静默退回假数据 |
| `OCR_API_KEY` | 空 | 真实适配器的 Key。兼容别名 `DASHSCOPE_API_KEY` |
| `OCR_BASE_URL` | 空 | 工作空间专属域名。**故意没有默认值**：老域名自 2026-09-30 起不再支持新功能，猜一个的代价是「连上了但走的是将被弃用的那条路」，而且不报错 |
| `OCR_MODELS` | `qwen3.5-ocr,qwen3-vl-plus` | 并行跑哪几个，第一个是主模型。⚠️ **改名单等于换一个被测配置**，原有准确率结论不再适用 |
| `OCR_TIMEOUT_SECONDS` | `240` | 单次调用超时。实测单页 5—7 秒、最慢 19.6 秒；整理页的识别队列**并发读 4 页**（`RECOGNITION_WORKERS`，不是配置项），所以在途的模型调用是 4 × `OCR_MODELS` 条 |
| `OCR_MAX_ATTEMPTS` | `3` | 只对限流与服务端故障重试；凭据无效不重试 |
| `OCR_WORKER_MODE` | `thread` | `thread`（应用内后台线程，提取**不挂在 HTTP 请求里**）或 `inline`（当前请求里跑完，测试与脚本用）。两者跑同一份提取代码 |
| `OCR_WORKER_THREADS` | `2` | worker 线程数 |
| `HOST` / `PORT` | `127.0.0.1` / `5000` | `python app.py` 的监听地址与端口（1—65535） |

⚠️ **密钥不进日志**：启动摘要里 `ocr_api_key_present` 只报「有没有」，连前几位都不给——
日志会被复制进工单与聊天记录，而前缀足以泄露 Key 所属账号。endpoint 照原样打出来，
因为「连到了哪个域名」是排查时第一个要看的东西。

## 5. 接口

### 5.1 全局口径（前端最容易踩的几条）

- **错误结构永远一样**，由应用工厂统一转换，业务代码只抛 `src/errors.py` 的异常：

  ```json
  {"error": {"code": "validation_error", "message": "数量必须大于 0", "details": {"field": "quantity"}}}
  ```

  `details` 只在确实有字段级信息时出现；响应不含堆栈、内部细节与请求 URL 回显。

  | 异常 | 状态码 | `code` |
  | --- | --- | --- |
  | `ValidationError` | 400 | `validation_error` |
  | `NotFoundError` | 404 | `not_found` |
  | `ConflictError` | 409 | `conflict` |
  | `FeatureNotImplementedError` | 501 | `not_implemented` |
  | 框架错误（werkzeug） | 原状态码 | 由异常名生成，如 `method_not_allowed` |
  | 未预期异常 | 500 | `internal_error`（堆栈只进日志） |

- **数值一律是字符串**：JSON 的数字是双精度浮点，`JSON.parse` 会把 `1234567.89` 变成
  double，再显示出来可能多出或少掉一分钱。
- **算不出来是 `null`，不是 0**：0 是一个具体的价格（赠品行就是 0 元）。
- **未知字段直接 400**，不静默忽略：把 `name_zh` 写成 `nameZh` 时，忽略意味着用户填的
  中文名被悄悄丢掉。
- **时间戳一律带 `+00:00`**：没有偏移量的时间串会被浏览器按本地时区解释。
- **作废是软删，返回 200 而不是 204**；已作废记录不进价格统计。
- **批量操作逐行独立**：一行失败不回滚其它行，HTTP 仍是 200，每行各自带结果。
- **乐观锁**：整理与审核里的改动要带 `version`，版本变了返回 409。
- 分页一律 `{"items": [...], "total", "limit", "offset"}`，`limit` 上限按接口标注。
- 统计类响应都带 `excluded`（几条没算进来、为什么）与 `notes`（必须跟着数字一起读的话）。

### 5.2 健康检查

```text
GET /health  ->  200   {"status": "ok", "app_env": "development", "version": "0.1.0"}
```

只回答「进程起来了、配置解析成功了」。**不检查**数据库与识别服务连通性——没做的检查不会
出现在响应里。

### 5.3 食材与分类

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET / POST | `/api/categories` | 列出（按名称排序）/ 新增，`name` 必填 |
| PATCH / DELETE | `/api/categories/<id>` | 改名、改中文名（`null` 清空）/ 删除（仍被食材引用时 409） |
| GET | `/api/food-items` | 搜索与分页列表，见下 |
| GET | `/api/food-items/suggest` | **候选建议**：四档匹配，或不带 `q` 时的「最近 + 常用」 |
| POST | `/api/food-items` | 快速新增，**只要三个字段**：`name`、`category_id`、`base_unit`（只收能比较的单位，见 [U24](#u24计件单位不能当食材的-base_unit2026-12-17)） |
| GET / PATCH / DELETE | `/api/food-items/<id>` | 详情 / 局部修改（未出现的字段保持原值，`null` 清空）/ 删除（有单据入库关联时 409）。⚠️ **只有详情这一条路由**回 `display_unit`（列表和 `food_item_ref` 都不回，那是一次按食材的价格查询，不能挂在列表的每一行上） |
| POST | `/api/food-items/<id>/merge-preview` | 合并预览：会搬动什么、什么拦着（只读） |
| POST | `/api/food-items/<id>/merge` | 执行合并，一次事务。⚠️ **不可逆** |

- 列表：`?q=&category_id=&limit=&offset=&never_purchased=`。`q` 同时匹配英文名、中文名与
  规格；大小写、全角半角、多余空格不影响命中；`%`、`_` 按字面处理。排序为精确 → 前缀 →
  其余。⚠️ **这个接口刻意不做模糊匹配**：它是食材库那一页，「这条到底在不在库里」必须有
  确定答案，所以搜 `CNTRY CROCK` 返回 0 条是正确行为。
- 建议：`?q=&category_id=&limit=`。`match_reason` 六种——`exact` / `prefix` / `contains` /
  `fuzzy` / `merged_from`（搜的是被合并掉的旧叫法）/ 不带 `q` 时的 `recent`、`frequent`。
  **排序先按档位、再按分数**，精确命中永远在模糊命中之前（模糊分能到 0.96）。
  ⚠️ `recent` 按**最近一次入账**排而不是纸面日期，`frequent` 统计最近 90 天，**未填日期的
  记录进不了常用榜**——这件事由 `notes` 说出来。分数再高也不会替人选中。
- `needs_review`：为真表示**这条是系统按关键词自动建出来的、还没人确认过**，名字从供应商
  描述里剥、分类是本地词表猜的，两样都可能不对。界面要和老板自己建的食材区分开；他改过
  它、或用它确认过任意一行之后自动清掉。

### 5.4 采购记录

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET / POST | `/api/purchases` | 查询 / 手工录入（必填 `food_item_id`、`quantity`、`purchase_unit`、`unit_price`、`line_amount`） |
| GET / PATCH / DELETE | `/api/purchases/<id>` | 详情 / 直接修改（含数值，自动记日志）/ **作废** |
| GET | `/api/purchases/<id>/revisions` | 修改历史：每次改动前后的值 |
| POST | `/api/purchases/expense-export` | **按类别费用导出**（E04）：`{format:"xlsx", month_from:"2026-09", month_to:"2026-11", currency?}`，两页工作簿，只有 XLSX |
| POST | `/api/purchases/weekly-cost-export` | **每周食材 vs 杂货成本导出**（E03）：`{format:"xlsx", date_from, date_to, currency?}`，一页，只有 XLSX |

四条口径：**行金额是权威**（与 数量 × 单价 差额超 $0.05 要显式确认，错误码
`amount_mismatch`）；**采购日期可空**（识别不出允许留空，代价是进不了月度统计，靠
`undated=true` 筛出待补清单）；**纠错是直接修改 + 修改日志**，不强制作废重录；
**「食材还是杂货」挂在分类上**（`categories.kind`），不挂在食材或采购行上。

### 5.5 发票审核

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/api/invoices` | 上传并建草稿（**multipart**，字段 `files` 可重复；`recognize=false` 只存不识别） |
| GET | `/api/invoices` | 列表。`completed=false` 就是待办清单；另有 `source` / `date_from` / `date_to` / `order`（`created_at` 默认 / `invoice_date` / `source_name`）/ `include_voided` / `limit` / `offset` |
| GET | `/api/invoices/months` | 时间轴索引：接受 `completed` / `source` / `date_from` / `date_to` / `order`；`source` 与单据列表同样规范化匹配。响应的 `months` 每组含 `key` / `offset` / `count` / `label`，与同筛选、同排序的列表分页一致；`sources` 是当前日期范围内的供应商标签（规范化 `key` 和显示 `name`），不受当前 `source` 限制。不读原件与明细 |
| GET | `/api/invoices/<id>` | 详情：文件、行、每个待确认行的匹配候选、对账结果、可能重复的单据、`intake_sources` |
| PATCH | `/api/invoices/<id>` | 改单据头（来源、单号、日期、币种、总额，全部可空）。⚠️ 整理批次来的草稿改日期/商家会 409，要走 5.6 的 `classification` |
| DELETE | `/api/invoices/<id>` | **删整单**：有已确认行时必须带 `{"confirmed_line_ids":[...]}` 且与服务端当前集合完全一致，否则 409。成功时同一事务作废这些采购记录（保留修改日志）、作废单据、删除原件 |
| POST | `/api/invoices/<id>/complete` | **收口确认**：审完所有行并填了单据日期后点一次，响应给出行数、文件数与差额；缺日期 409。这是**漏行唯一会被拦住的时刻** |
| POST | `/api/invoices/<id>/reopen` | 重新打开已完成单据；保留已入库记录。未完成或已作废时 409 |
| POST | `/api/invoices/<id>/not-purchase` | **U01a「这不是进货单」**：一下归档整张单据，不建草稿、不写采购记录、不要求逐行写跳过原因。⚠️ **不是作废**——原件、草稿行与整理页上那几页都留着。有已入账行时 409，消息里说得出先撤销哪几行。**零模型调用** |
| DELETE | `/api/invoices/<id>/not-purchase` | 撤销归档，单据与整理页上那几页一起回到原样 |
| POST | `/api/invoices/<id>/page-numbers/accept` | **U02 整页放行**：把整页对账验过的数字一次写进草稿（一页一下，不再逐格点「此数据正确」）。只在 `page_check.status == "balanced"` 时可用，否则 409 |
| GET | `/api/invoices/<id>/food-item-intake` | **U03 入库前的食材页**（单张版）：这张单据里**初次入库**的商品描述，按规范化描述去重 |
| POST | `/api/invoices/<id>/food-item-intake/assign` | 把一句描述挂到一个食材上——所有写着这句话的待入库行一起挂。只改草稿，不写 `purchases` |
| POST | `/api/invoices/<id>/food-item-intake/unassign` | 撤销食材页上对一句描述的选择；只清除尚未入账行的指派，不删除食材 |
| POST | `/api/invoices/<id>/food-item-intake/book` | 把「数据定稿、食材已知」的行入库。⚠️ **不阻断**：还在等食材的行原样留着，不进价格历史 |
| POST | `/api/invoices/<id>/files` | 补传文件（漏拍一页、重拍一张） |
| DELETE | `/api/invoices/<id>/files/<file_id>` | 删掉拍坏的文件。**不能删到一个不剩**；正在排队或正在识别时 409 |
| GET | `/api/invoices/<id>/files/<file_id>/content` | 回看原件，原样返回存下来的字节 |
| POST | `/api/invoices/<id>/lines` | 手工加一行（所有字段都可以先留空） |
| PATCH | `/api/invoices/<id>/lines/<line_id>` | 改值、改食材、改类别，或标 `skipped` / 改回 `pending` |
| DELETE | `/api/invoices/<id>/lines/<line_id>` | 只删**手工加的**行；识别出来的行用 `skipped` |
| POST | `/api/invoices/<id>/confirm` | 确认选定行（`lines`）或全部待确认行（`all: true`）→ **这一下才产生采购记录** |
| POST | `/api/invoices/<id>/lines/<line_id>/unconfirm` | 撤销一行的确认 |
| GET | `/api/invoices/match` | 「这句原始描述以前确认到哪个食材」。`description` 必填，可带 `source` |
| GET | `/api/invoices/<id>/supplier-candidates` | 这家供应商历史上买过的食材，最近使用优先。`?source=` 可覆盖单据头 |

- **认不出来不等于 0**：行上的数值可空、输出 `null`；缺必填值的行不能确认，报错里列出缺
  哪几个字段。
- **原始识别值永不改动**：`raw_fields`（一列 JSON，含原文、状态、页码与区域）原样给前端，
  人改过的值另存在行上的业务列。
- **匹配只给候选**，同来源优先，最多 5 个，**不自动确认**。
- **单据整体状态由各行状态派生**，不单独存一列。
- **`order=source_name` 是分组排序，不是按店名的字母序**：组与组按「这家最近一次采购」
  从近到远，组内也是日期从近到远。`Costco` 与 `COSTCO` 是同一组（按
  `source_name_normalized` 分组），单据上的 `source_key` 就是这个组键，显示仍用
  `source_name`。这时 `/months` 给的是商家分段，`label` 是这一组的显示名（没填来源的
  那一组是 `key="unsourced"`、`label=null`），其余排法 `label` 恒为 `null`。
- ⚠️ **草稿可能一行都没有**：页上没有可解析的明细行时就是 0 行，这是诚实而不是失败，
  填写从「手工加一行」开始。系统不会为了让草稿看起来完整而编出几行。

### 5.6 整理批次（M02—M12）

一次上传十几份混合文件时，先建一个**整理批次**，再逐个把文件传进去。**批次不是一张
发票**：一份 PDF 的不同页可以落到不同的日期/商家组，所以摄入只产生「可归类内容」
（图片一张算一页、PDF 按页、CSV/XLSX 按行），**不在上传时建任何单据**。

下表路径前缀统一是 `/api/intake-batches`，`<id>` 是批次 ID。

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/` | 新建批次 |
| GET | `/current` | **恢复**最近一个仍开放且有未移除文件的批次；空批次不构成待办，返回 404 |
| GET | `/unfinished` | **单据库「待处理」里那排文件夹卡片的来源**（U06 定形，U10 把落点从侧栏清单搬进单据库）：还没整理完的批次，最新在前，每项就是一个批次详情（`?limit=` `?offset=`）。判据三条取并集——①开放且有未移除文件（与 `/current` 同谓词，所以「全填完还没收口」的那一批留在上面）②还有没走完的项（含已收口的批次）③有等待处理或处理失败的文件；作废的排除。⚠️ **按批次汇总，不逐项铺开**：单据库是「一行一张发票」的账目表，待处理的纸是另一张表。⚠️ 响应里的 `item_total` 是「**还没变成单据的页**」（排除任何未作废草稿），与各批次的 `unfinished_item_count`（**含填表中**）**不是同一个口径**，相加对不上是对的。⚠️ **U10 之后界面只用后者**（文件夹卡片上的「还剩 N 项」），`item_total` / `file_total` 仍然算、仍然返回：它们是那两个口径唯一的定义处，留着不会分叉 |
| POST | `/<id>/reopen` | 收口过的批次放回进行中，清单上的「继续整理」先调它。已作废的不能复活（409） |
| GET | `/<id>` | 批次与逐文件处理状态（**轮询这个**），带 `item_count` / `unfinished_item_count`。⚠️ 状态里**没有百分比** |
| DELETE | `/<id>` | **U07「删除整批」**：删掉还没开始填表的内容与一页不剩的文件引用，**留下已经开始填表的那几项**并在 `kept_items` 里带出它们的 `invoice_id`（界面据此点名「它的草稿是单据 #46」）。⚠️ **一项不剩时才给批次打上 `discarded_at`**；还剩已填表的项就留着，它继续出现在 `/unfinished` 上写着「还剩 N 项」。⚠️ **已收口的批次也能删**（收口是「不再收新文件」，不是「不许动」）；已经删过的 409。⚠️ **绝不撤销任何已入账的采购记录**，也不进 `moves` 的撤销日志——删除不可撤销 |
| POST | `/<id>/close` | 这一批填完了，收口；`/current` 不再返回它。重复收口 409 |
| POST | `/<id>/files` | **一次一个文件**（multipart，字段 `file`） |
| POST | `/<id>/process` | 驱动切页队列；`{"retry_failed": true}` 连失败的一起重试 |
| DELETE | `/<id>/files/<file_id>` | 把文件移出批次，**连同它的页与分类一起删**（不可反悔；有内容已送审时 409） |
| GET | `/<id>/files/<file_id>/original` | 回看整份原件 |
| GET | `/<id>/items` | 分页读可归类内容，最多 200 条；可按 `purchase_date` / `source_name` / `missing` 筛选。⚠️ **默认不含归档成「不是进货单」的内容**；`not_purchase=true` 只要那一批（整理页的「已归档」区），`not_purchase=all` 两边都要，别的取值 400 |
| GET | `/<id>/items/<item_id>/original` | 回看某一页的原件 |
| DELETE | `/<id>/items/<item_id>` | 删一页/一行，请求带 `{"version":N}`；版本变化或已送入草稿时 409 |
| DELETE | `/<id>/items` | **U07「删除选中的 N 项」**：请求体与 `/<id>/moves` 同一个形状 `{"request_key","items":[{"id","version"}]}`，1—200 条、键恰好是 id+version、不得重复 id。**先全量校验再写、409 整批回滚**——一次点击要么全删要么一项不动。有已开始填表的项是 409（界面上那个按钮本来就暗着），批次已收口或作废是 409。⚠️ `request_key` **不去重**：删除不记进 `moves` 的撤销日志，而那张表才是存幂等键的地方，重发同一个键得到 404 |
| POST | `/<id>/recognize` | 驱动识别队列（M05）；`{"retry_failed": true}` 一起重试。⚠️ 一次请求里**并发读 4 页**（`RECOGNITION_WORKERS`），所以 `?limit=1` 等于把并发关掉 |
| POST | `/<id>/items/<item_id>/not-purchase` | **U01a「这不是进货单」**：把这一页/这一行归档，请求带 `{"version":N}`。⚠️ 归档**不是删除**——原件、候选与人确认过的日期/商家都留着，只是这一页不再进分组、识别队列与送审。已开始填表时 409（那时按钮在填表页上）。**零模型调用** |
| DELETE | `/<id>/items/<item_id>/not-purchase` | 撤销归档，这一页原样回到整理页上 |
| GET | `/<id>/food-item-intake` | **U03 入库前的食材页**（整批一页）：这一批里**初次入库**的商品描述，按规范化描述去重。还没有草稿时返回空页（不是 404） |
| POST | `/<id>/food-item-intake/assign` | 把一句描述挂到一个食材上——**这一批里所有写着这句话的待入库行一起挂**。只改草稿，不写 `purchases` |
| POST | `/<id>/food-item-intake/unassign` | 撤销这一批里一句描述的食材选择；已入账行不受影响 |
| POST | `/<id>/food-item-intake/book` | 把这一批「数据定稿、食材已知」的行入库。⚠️ **不阻断** |
| POST | `/<id>/items/<item_id>/reparse-date` | 用保存的日期原文按**已确认商家**的 `date_order` 重新解析，**不重新识别** |
| GET | `/<id>/groups` | 分页读派生组与各组内容数，最多 200 组 |
| GET | `/<id>/groups/items` | 读指定组：`?purchase_date=&source_name=`；两项都省略为待归类 |
| POST | `/<id>/moves` | 一次提交多张卡片的分类决定（M06），见下 |
| POST | `/<id>/moves/<move_id>/undo` | 撤销最近一次未撤销的移动 |
| POST | `/<id>/date-groups` | 新建一个**空的日期标题** |
| DELETE | `/<id>/date-groups/<YYYY-MM-DD>` | 删一个空日期类别 |
| POST | `/<id>/suggest-sources` | 重算商家建议（M07）。⚠️ `model_calls` 恒为 0 |
| GET | `/<id>/piles` | 相似外观的待办堆（**只读**，不量新版式） |
| POST | `/<id>/reviews` | 把**明确选中的**内容送成一张草稿（M08）；`target_invoice_id` 可并入现有草稿。重复送审返回 200 和原草稿 ID，一次最多 20 项 |
| POST | `/<id>/reviews/selection` | 同一天同一商家的所选内容一次开始填表：**按纸面单号**拆成独立草稿，返回 `invoice_ids` |
| GET | `/<id>/review-suggestions` | 组内次级建议：`?purchase_date=&source_name=`。纸面单号相同**仅是建议**，绝不自动合成一张单据 |
| POST | `/<id>/reviews/<invoice_id>/reassign` | 审核期间拆页 / 并页。拆并后单据总额清空，要逐张对照原件重填 |
| POST | `/<id>/reviews/withdraw` | **撤回填表**：删掉草稿与填过的行，`handed_off_at` 清空而 `decided_*` 保留。⚠️ 单位是整张草稿，所以返回的 `item_ids` 可能比传进去的多；有已确认行 / 已完成 / 还挂着识别任务时 409 |
| POST | `/<id>/reviews/refill` | **重新填写**：清掉这张单据填过的数据并立刻建一张新空草稿。与 `withdraw` 的差别——已完成的单据走这条路，已入账的行在同一事务里按软删 + 修改日志作废。一次只能一张；补传过原件的单据 409 |
| PATCH | `/<id>/reviews/<invoice_id>/classification` | 审核中改日期/商家：`{"scope":"invoice","items":[...],"purchase_date","source_name"}`，`items` 必须列出这张草稿的全部内容。一次事务同步卡片、草稿头与未单独修正过的已入账采购 |

表格入口（M04）另有一组，前缀 `/api/intake-batches/<id>/spreadsheets`：

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/api/intake-batches/<id>/spreadsheets/preview` | 只读预览，接 `limit` / `offset`，返回 `total` 与当前页的行 |
| POST | `/api/intake-batches/<id>/spreadsheets` | 上传（multipart 的 `file` + JSON 字符串 `options`，选项与 `/api/imports` 一致）。CSV/XLSX 的每条非空原始行建成独立内容，**此时不生成发票或采购记录** |
| GET | `/api/intake-batches/<id>/spreadsheets/rows` | 分页读行，最多 200 条 |
| GET | `/api/intake-batches/<id>/spreadsheets/rows/<item_id>` | 一行的原行号、解析值、单元格原文与逐行问题 |
| GET | `/api/intake-batches/<id>/spreadsheets/groups` | 按人工决定的日期与规范化商家名汇总行数 |
| GET | `/api/intake-batches/<id>/spreadsheets/<batch_file_id>` | 文件状态、行数、列映射与导入选项 |
| GET | `/api/intake-batches/<id>/spreadsheets/<batch_file_id>/original` | 下载原表格字节 |

- **移动请求**：`{"request_key":"唯一重试键","action":"group","items":[{"id":1,"version":1}],
  "purchase_date":"2026-11-08","source_name":"Costco"}`。`action` 有 `date`（只改日期）/
  `group`（日期 + 来源）/ `clear`（清空两者）/ `exclude`、`include`（建议堆例外）。一次最多
  200 张；同键同参数重发返回原操作，同键不同参数或旧版本冲突 409；整批一个事务。
- **候选与人工决定永远是两处**：`candidates` 是系统建议与依据，`decided_*` 是人确认过的，
  候选**永远不会自己变成决定**。界面要把两者显著区分开。
- **`handed_off_at`** 不是 null 就表示这一项已送审：`/moves` 与撤销会拒成 409，改日期/商家
  要走 `classification`。透出它的唯一理由是**界面否则只能等 409 才知道这件事**。
  另有 `review_invoice_id`（在填哪一张草稿），整理页据此给「继续填表」的入口。
- ⚠️ **一个日期/商家组可能装着几张真正的发票**，所以送审送的是明确选中的那几项，不是
  「整组」。**单据边界只认纸面单号**，读不出单号的页一页一张——同一个文件里挨着并不能
  证明是同一张发票。合错了两张发票的金额会相加，而「各行之和对不上总额」这个检查正好
  因此失效。表格行不走这条规则：一张 `entry_source="import"` 草稿是整份表格的审核容器，
  按行拆开会把一份 CSV 变成几十张假发票。
- **日期/商家组的成员名单不落表**，是 `(实际采购日, 规范化来源)` 的派生结果。
  ⚠️ 空的日期标题是例外，落在 `intake_date_groups` 上（见 `docs/struct.md`，**未定**）。
- `Costco` 与 `COSTCO` 不分成两组；别名可更正，见 `/api/source-memory`。

### 5.7 商家记忆（跨批次）

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/source-memory` | 人确认过的来源 + 各自的别名 |
| GET / POST | `/api/source-memory/aliases` | 别名列表 / 记下或**更正**一条：`{"alias_text":"COSTCO WHOLESALE #1162","source_name":"Costco"}` |
| DELETE | `/api/source-memory/aliases/<alias_id>` | 撤销一条别名 |

人工别名不被自动重算覆盖；规范化后同名的别名是 400。

### 5.8 表格导入与采购清单导出

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/api/imports/preview` | **只读预览**：看列映射对不对、哪几行有问题，不写数据 |
| POST | `/api/imports` | 建一个待审核批次（multipart 的 `file` + JSON 字符串 `options`） |
| GET | `/api/imports/template` | 中文表头模板（`format=csv` / `xlsx`） |
| POST | `/api/invoices/export` | **采购清单导出**（E01）：`{format:"xlsx"或"csv", invoice_ids:[...]}`，1—200 张已完成且未作废的单据，导出当前有效采购行（不含调整行），最多 10000 行 |

表格走的是**同一套审核流程**：导入建出 `entry_source="import"` 的草稿批次，修改、匹配、
逐行确认、撤销、收口全部用 5.5 的同一组接口。几条口径：

- **不猜**：`1,234.5` 的逗号含义不明、`03/04/2026` 的日月顺序不明时**直接报错并定位到
  单元格**，要人显式选 `number_format` / `date_order`。猜错一次就是一个错价格永久留在历史里。
- **不经 float**：XLSX 直接读 OOXML 的 `<v>` 文本，不走 openpyxl 的常规 reader（那条路会先
  把十进制单元格转成 `float`）。
- **Excel 是输入格式，不是编辑器**：改完文件重传会建**新批次**而不是更新旧记录，这一点在
  导入响应的 `notice` 里明说。
- **重传不重复入账**：同一文件的 `sha256` 撞唯一约束 → 409 并指回原批次。跨批次或跨路径的
  同字节只**提示**，提交 `confirm_duplicate=true` 后才加入。
- **导出是明细不是总额**，一行一个品项，待确认的草稿行不会混进去。

### 5.9 真实 OCR 提取

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/invoices/<id>/extraction` | 这张单据的提取任务（最近的在前）：状态、分流结果、用了哪几个模型、`prompt_sha12`、产出几行、失败原因与全部 `warnings` |
| POST | `/api/invoices/<id>/extraction` | 重新提取，202 返回新任务。已有确认行时 409 |
| GET / PUT | `/api/ocr-routes` | 供应商 → 提取路径（`digital_pdf` / `printed_scan` / `handwritten_scan`）与这家的 `date_order` |

### 5.10 标准化价格与价格统计

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/prices/units` | 支持的单位、量纲与拒绝规则（静态数据，不查库）。每个单位带 `symbol`（只有重量/体积有，`千克 (kg)` 那个 `kg`）、`display_label`、以及 **`can_be_base_unit`** —— 计件包装单位这一项是 `false` |
| GET | `/api/prices/food-items/<id>/history` | 采购历史，每行带标准化价格**或算不出来的原因**；分页 |
| GET | `/api/prices/food-items/<id>/monthly` | 月度加权均价 + 本期/基期比较。`?months=6`（1—36）、`?currency=` |
| GET | `/api/prices/food-items/<id>/weekly` | 周度加权均价 + 本周与上周同期比较。`?weeks=6`（1—104） |
| GET | `/api/prices/food-items/<id>/sources` | 来源比价，默认近 3 个月；`?period=week` 看近 12 周，`?date_from=` / `?date_to=` 可改 |
| GET | `/api/prices/alerts` | 涨幅超阈值的食材。`?period=week` 按周比，`?threshold=15` 临时覆盖（**不写库**） |
| GET / PUT | `/api/prices/alert-settings` | 提醒阈值与开关 |
| GET / POST | `/api/prices/pack-specs` | 箱规列表 / 新增或更新（同一个键是**更新**）。POST 收 `pack_size` + `pack_unit`（一级），**或** `levels`（多级，一级一条地存），两种不能一起送 |
| DELETE | `/api/prices/pack-specs/<id>` | 删一条箱规 |
| GET | `/api/prices/pack-specs/pending` | **待补箱规清单**，按涉及金额从大到小，可能带候选 |
| POST | `/api/prices/pack-chain/preview` | 把一条填到一半的包装链折一次，只回那句写给人看的话（**不写任何东西**） |

- **标准化价格是派生值，不落列**：`$/lb` 在查询时算，`purchases` 上没有
  `normalized_unit_price`。箱规或采购记录改一下，价格立刻跟着对。代价是统计要把窗口内的
  记录取回内存算，而**触顶时报错而不是少算**。
- 调整行与已作废记录**永不进均价**；未填日期的记录被数出来放进 `excluded`。
- 多币种**不猜**：报 400 并给出可选币种。
- 箱规的「1 箱等于多少」是**人确认过一次的事实**（`pack_specs`），不是单位体系能回答的
  问题，所以包装单位（case / pack / can / cup…）不在换算表里。
- **价格接口只读，不写采购记录。**

#### 多级包装链（2026-12-17）

「1 箱 = 24 瓶」「1 瓶 = 355 毫升」这种两级写法，以前**写得进库、算不出价**：
`pack_specs.pack_unit` 本来就允许是另一个计件单位，但算价格那一步只做一次换算
（`_resolve_conversion` 里的 `convert(pack_size, pack_unit, base_unit)`），瓶 → 毫升
那一级没人走，整行判成「换不出来」。现在：

- `services/catalog/units.py::collapse_pack_chain()` 把一条链折成一个乘积，最多
  `MAX_PACK_CHAIN_LEVELS = 4` 级。拒绝四种情况，每种都带人话：一级都没有 / 超过上限；
  链上出现重复单位（相邻的 `1 箱 = 6 箱`**和**隔一级绕回来的 `1 箱 = 4 盒` + `1 盒 = 2 箱`
  都拦得住，`save_pack_spec()` 原来只拦前者）；中间某级的内部单位已经是计量单位却还往下接；
  最后一级和目标单位不同量纲。全程 `Decimal`，拒绝 `float`。
- **折出来的乘积冻结到那一笔采购上**（`purchases.pack_size` / `pack_unit`）。
  用户 2026-12-17 拍板的就是这一条：以后谁改「1 瓶 = 355 毫升」，都不会改动已入库的旧账
  ——这正是「每笔采购保存当时确认的规格快照」的原意。
- **每一级另外各存一条可复用的规格**（`PriceService.save_pack_chain()`）：**最外层带供应商，
  里面几级不限来源**。「这家的一箱装 24 瓶」是这家的包装方式，「一瓶 355 毫升」是商品本身的
  属性，换一家供应商也一样；查找顺序本来就是先精确来源、再不限来源。中间那几级的内部单位
  和基础单位不同量纲是正常的，所以 `save_pack_spec(allow_chain_link=True)` 跳过那道兼容检查
  ——整条链能不能走到基础单位已经由 `collapse_pack_chain()` 验过了。**单独**存一条
  「1 箱 = 24 瓶」而不接下一级，照旧被拦。
- `GET /api/prices/pack-specs/context` 多回一个 `existing_levels`：顺着已经记过的规格把整条链
  拼出来，供界面预填。**只是预填**，算价格用的仍然是冻结在采购上的那个乘积。
- `POST /api/prices/pack-chain/preview` 给界面用：换不出来时回 **200 + `ok:false` + 人话原因 +
  `needs_more_levels`**，不是 400——人正一级一级地填，填到一半当然还换不出来。预览和入库冻结
  走的是**同一个函数**，界面因此不做任何乘除。
- **不用迁移，不加表不加列。** 测试在 `tests/test_pack_chain.py`。
- `PackSpecRepository.chain_for_purchase()` 顺着 `pack_unit` 把整条链走出来（最外层带供应商、
  往里不限来源，和存的时候同一套规矩）。放在**仓储层**是因为两处都要走：入库冻结
  （`_purchase_pack_snapshot` 的「按常用规格推定」分支）和界面回填。两边各写一份走法，
  迟早会变成「界面显示的链」和「算钱用的链」不是同一条。
- ⚠️ 乘积要过一遍 `trim_scale()`：`24.0000 × 355.0000` 出来是 8 位小数，而 `purchases.pack_size`
  只有 4 位、且这一列刻意**拒绝**四舍五入（宁可报错也不默默少算）。

#### U24：计件单位不能当食材的 `base_unit`（2026-12-17）

**推翻 2026-12-07 的 U21。** U21 当时放开了 case / pack / box / carton / bag / can / cup /
jar / bottle 这九个做 `food_items.base_unit`，理由是「`$0.0021/ml` 没人看得懂」。现在收回：

> **按箱存抓不到换包装的涨价。** 供应商把一箱从 24 瓶改成 12 瓶、箱价一分不动，
> `$/箱` 在报表上是一条平线——而那恰恰是这个应用唯一要抓的东西。

U21 换来的三条好处没有丢，是各自找了别的办法接住：

| U21 的理由 | U24 怎么接住 |
| --- | --- |
| 数字看得懂 | `display_unit`：库里存毫升，界面主显 `$0.79/瓶`，毫升降成括号里的小字 |
| 不用自己算 24×355 | 多级包装链（上一节），人只填「1 箱 = 24 瓶」「1 瓶 = 355 毫升」 |
| 填完立刻算得出价 | 还是立刻算得出，只是链子要填到计量单位为止 |

实现上分成两张白名单，**别混用**：

| 常量 | 含在里面 | 管什么 |
| --- | --- | --- |
| `BASE_UNITS` | 计量单位 + `each`/`dozen` + 九个计件单位 | 采购单位、`pack_specs` 的内部单位——单据上怎么写都认 |
| `FOOD_ITEM_BASE_UNITS` | 只有计量单位 + `each`/`dozen` | `food_items.base_unit` 这一格 |

- `normalize_base_unit()` 用 `FOOD_ITEM_BASE_UNITS`，撞上计件单位时给**专门的那句人话**
  （`details.reason = "countable_package_unit"`），不和「这个单位没听说过」混成一条。
- ⚠️ **`each` 和 `dozen` 留在里面**（用户同一天确认）。一个「个」永远是一个，而一「箱」有大有小。
- `UNIT_LABELS` / `UNIT_SYMBOLS` / `unit_label()` 住在 `services/catalog/ingredients.py`
  （词表 owner）。搬过去是因为 `normalize_base_unit()` 的报错要说「价格不能按「袋」算」而不是
  「bag」，而 `units.py` 反过来 import `ingredients.py` 会成环。`units.py` 里 re-export 一份。
- `services/invoicing/extraction.py` 自动建食材的判据跟着改成 `FOOD_ITEM_BASE_UNITS`：单据上
  写「箱」的行**不再自动建食材**，挂 `needs_base_unit` 的 review（带上 `unit_token`，界面好提示）。
- `use_purchase_unit_as_base`（入库时「就用单据上这个单位」那条捷径）遇到计件单位直接
  `ValidationError`，不替人猜。
- 已有食材确认采购行时，若这行的采购单位属于 `FOOD_ITEM_BASE_UNITS`，同一笔入库事务会将
  `food_items.base_unit` 更新为这次所选单位；若是袋、箱等包装单位，则保留原计价单位并使用
  已存的包装换算规格，缺规格时价格保持待补。旧采购的原始单位和价格不改，价格历史会按当前
  `base_unit` 重新计算。新建食材仍用创建时明确选定的 `base_unit`。若旧数据本身把袋等
  包装单位存为 `base_unit`，缺少完整换算链时重新提示规格；确认链条后以最内层可比价单位
  修正 `base_unit`，已有完整链条则直接沿用并在入库时修正。
- **旧数据不自动改。** U21 期间建的食材照旧带着 `base_unit = 'case'`，价格照出，但
  `notes` 里印一句「这个口径已经作废」。清单跑 `scripts/audit_countable_base_units.py`
  （**只读，一个字都不改**；它故意不 import 应用代码，白名单自己写死一份）。
  置空不是选项：`base_unit` 是 NOT NULL 列。

##### `display_unit`：存毫升、显瓶

`PriceService.display_unit_for()`，派生值，**不落列**：

- 从这条食材记过的 `pack_specs` 里挑 `pack_unit == base_unit` **且**采购单位是计件单位的那些，
  取 `id` 最大（最近记下）的一条。
- 只认**最内层**那一级（「瓶」而非「箱」）：一箱装几瓶是供应商的包装方式（会变），
  一瓶 355 毫升是商品本身（不变）。
- ⚠️ **显示价必须从行金额重算**：`amount × per_base / base_quantity`。拿已经量化到 4 位的
  `$0.0034/ml` 去乘 355，舍入误差跟着放大 355 倍，得 `$1.207`，真值是 `$1.20`。
  `change_amount` / `spread_amount` 同理——两个显示价相减，不是把差额乘一遍。
- 挂在 5 个报表上（monthly / weekly / history / sources / alerts）+ `GET /api/food-items/<id>`。
  payload 里成对出现：`normalized_unit_price` 旁边是 `normalized_unit_price_in_display_unit`，
  `weighted_average_unit_price` 旁边是 `..._in_display_unit`。

## 6. 数据库、事务与迁移

事务边界由 Service 决定（详见 [docs/struct.md](docs/struct.md) 与 [src/db.py](src/db.py)）：

```python
class PurchaseService:
    def confirm_line(self, ...):
        with self._database.unit_of_work() as session:   # 事务边界在这里
            repository = PurchaseRepository(session)
            ...                      # 本次操作的多次写入共同提交或共同回滚
```

Repository 只接收已有 Session，不提交、不回滚、不创建 Session；API 层不碰 Session。
Service 之间互相调用时把 Session 传给 `unit_of_work(session)`，内层只加入外层事务，
因此不会出现「半个业务操作已入库」。提交失败时会尝试回滚，若回滚也失败，日志记录
「结果未知」后抛出原始异常——**不对外声称已经回滚干净**。

五件非显然的事：

- **启动不连数据库**：Engine 懒创建，创建应用只解析连接串，启动日志如实记 `db_connected=False`。
- **相对的 SQLite 路径按 `backend/` 解析**（`resolve_database_url()`）。SQLAlchemy 原本按
  当前工作目录解析，于是从不同目录跑 `app.py` 和 `alembic` 会操作两个不同的文件。
- **SQLite 的两处显式设置**：每条连接执行 `PRAGMA foreign_keys=ON`（默认不校验外键，不打开
  等于外键只是注释）；`check_same_thread=False`（Flask 开发服务器多线程，连接池跨线程复用）。
- **金额与数量按整数最小单位存**（`DecimalAsInteger`，数量与单价 4 位小数、行金额 2 位），
  进出都是精确整数运算，**全程不经 `float`**。超出 scale 的输入**拒绝而不是四舍五入**。
  直接用 `Numeric` 被实测否决：超出 scale 的位数会被**静默**改掉、有效位数超 double 范围时
  回读就变了、SQL 侧 `sum()` 是浮点运算而读取时的量化又会**掩盖**误差。
- **模型与迁移是否一致有测试守着**（`test_models_match_migrations`，用 Alembic 的
  `compare_metadata`），改了模型忘记写迁移会直接失败。

```bash
python -m alembic upgrade head          # 升到最新
python -m alembic current               # 当前版本
python -m alembic history               # 修订链
python -m alembic downgrade -1          # 回退一个
python -m alembic revision -m "说明"
python -m alembic -x db_url=sqlite:///tmp.db upgrade head   # 临时数据库
```

写迁移时的四个坑：

- **连接串不写在 `alembic.ini`**：由 [migrations/env.py](migrations/env.py) 从 `DATABASE_URL`
  读取（优先级 `-x db_url=` > `alembic.ini` 的 `sqlalchemy.url`（本项目留空）> `DATABASE_URL`）。
  写进 ini 会连带密码进入源码交付。
- ⚠️ **`alembic.ini` 必须是纯 ASCII**：Alembic 用 `encoding="locale"` 读它，非 ASCII 内容在
  非 UTF-8 的本地环境（开发机是 GBK）会直接 `UnicodeDecodeError`，**所有 alembic 命令都无法
  执行**。中文说明放 `migrations/README`、`env.py` 与本文；`test_migrations.py` 会在该文件
  混入非 ASCII 时失败。
- ⚠️ **迁移脚本不 import `src/models.py`**：它是结构的历史快照，模型以后改名搬家时旧修订仍要
  能原样执行。所以时间列写 `sa.DateTime()`、数值列写 `sa.Integer()`（生成的 DDL 完全相同）。
  **`--autogenerate` 会写出 `src.models.*`，而且丢掉 `DecimalAsInteger` 的 `scale`，必须手工
  改回**——照抄自动生成的结果会得到一个 import 不到模型就崩掉的修订。
- **`render_as_batch=True`**：SQLite 不支持大多数 `ALTER`，改约束要靠批处理重建表。
  重建期间外键是关掉的（「建新表—搬数据—DROP 旧表—改名」，而 DROP 一张被引用的表在外键
  打开时必然失败），`env.py` 在迁移结束后重新打开并用 `PRAGMA foreign_key_check` 实际核对，
  有违规就让 `upgrade` 失败。给既有行回填的 `server_default` **用完要在第二个批处理块里撤掉**
  （本项目开了 `compare_server_default=True`，留着会让一致性测试失败）。结构与初始数据
  **分成两条修订**，数据修订要可重复执行。

## 7. 原始文件存储

[src/integrations/file_storage.py](src/integrations/file_storage.py) 把原始图片与 PDF 存到
`FILE_STORAGE_DIR`，返回 `StoredFile`：`key`（存储内相对引用，形如 `2026/11/09/3f6c….jpg`，
业务表保存它而不是绝对路径）、`original_name`（含中文，原样保留，**不参与路径拼接**）、
`size` / `sha256`（摘要是重复上传判定的依据，`invoice_files.sha256` 上有唯一约束）、
`content_type`（调用方声明的，没声明就是 `None`，本模块不猜）、`stored_at`（UTC）。

1. **原始文件只写不改**：不覆盖、不压缩、不转格式，读回的字节与写入完全一致——它是人工
   复核的证据。同名文件各自拿到不同的 `key`。
2. **存储键由适配器生成**：日期分目录 + 随机文件名 + 净化过的扩展名。用户传的文件名影响不到
   落盘位置（传 `../../etc/passwd.pdf` 也一样）。
3. **路径边界强制校验**：每次按键定位都确认 `Path.resolve()` 之后仍在存储根之内，越界抛
   `ValidationError`；`..`、绝对路径、盘符、UNC 与链接逃逸都被拦住。`exists()` 同样拒绝越界键
   而不是静默返回 `False`。

换成对象存储时实现同一组方法即可，上层拿到的仍是 `key`。

## 8. 识别契约与识别器

[src/contracts.py](src/contracts.py) 定义与厂商无关的识别请求与结果；
[src/integrations/ocr.py](src/integrations/ocr.py) 定义 `Recognizer` 接口、Fake 实现与真实
适配器。**业务层只认契约，不认厂商。** 契约守住五件事：保留原文（每个字段都带 `raw_text`，
不清洗不格式化）、保留页码（从 1 开始）、**厂商没给坐标就是 `None`，不编造**、
**未识别不是 0**（`RECOGNIZED` / `UNREADABLE` / `MISSING` 三态，且拒绝「标为已识别却没有
原文」这类会被当成空值用的组合）、**假数据必须自报**（`provider="fake"` 必须 `is_fake=True`）。

- **Fake 识别器**（默认）：不访问网络、不读凭据，所以没有 API Key 也能启动和跑测试。每条
  文本带 `FAKE` 标记。它刻意留下一行「单价认不出来」、一个「有文字没坐标」的字段和一个缺失
  字段——审核流程因此从一开始就面对这几种真实情况。
- **真实适配器**（`OCR_PROVIDER=dashscope`）：`CrossCheckRecognizer` **并行**跑 `OCR_MODELS`
  里的模型，逐字段裁决——**一致才预填并标注，分歧一律 `UNREADABLE` 必须人填**。总耗时等于
  最慢那个，不是相加。
- **三条路径按耗时分流**，依据与识别出的内容无关（按供应商路由为主，本地笔画判别兜底）：
  数字 PDF 直接抽文字层（**根本不调 OCR**，零成本）；印刷体扫描件 1 轮；手写件 2 轮
  （先问结构、再读内容）。
- **扫描件按两模型一致预填**：手写件也适用；分歧、单模型独有字段留空，
  一致值仍标为待核对。格线行容量和墨迹结果提供警告，不凭它们删掉模型报出的商品行。
  食材映射和入账仍需人确认。
- ⚠️ **提示词是被测配置的一部分**：当前 `CONTENT_PROMPT` 的 SHA 是 `67fb7df1217b`，每条提取
  任务都记录实际 SHA。换提示词等于换一个被测配置，原有准确率结论不再适用。
- ⚠️ **采购单位只留单位本身，数字在解析层剥掉**（2026-12-07）：单位格里出现数字一定是错的
  （`112.6 lbs.` 是模型把数量塞了进来）。这条规则落在
  [src/normalization.py](src/normalization.py) 的 `normalize_unit_text()`，由 dashscope 适配器
  与文字层通路共用，**剥在交叉裁决之前**——两个模型一个读 `lbs.`、一个读 `112.6 lbs.` 本来
  会被判成分歧然后留给人填，剥干净之后判成一致，那一格自己就填上了。剥完没有任何字母或
  汉字（`2`、`4X30`）时置 `UNREADABLE` 要人填，**不当成「纸上没有单位」**。
  ⚠️ 它**刻意不写进 `CONTENT_PROMPT`**：同一招在同一个字段上试过一次实测失败（08 号小票的
  税码 `T/FN/N`，加了「税码不是单位」那句之后主模型照样报 14 处，变体已撤回），而改那个
  提示词要换掉整套被测配置的身份证。代价是模型仍然会读出数字，只是被挡在了入口；
  **已经建好的草稿不会被追溯修正**，要重读那一页才生效（与 U09b 的旧日期同一条）。
- ⚠️ **空缺一律是空字符串，不是 JSON `null`**：实测 234 份结果里三个模型一次都没输出过
  `null`，按 `null` 判空会漏掉全部空缺。所以适配器把空字符串归成 `UNREADABLE`（要人填）
  而不是 `MISSING`（纸上没有）——两者分不开时选保守的那个。
- ⚠️ **媒体类型按真实格式给，绝不写死 `image/jpeg`**：写死会让 PNG 被按错格式解码，而那种
  错误的表现是「识别结果变差」，不是报错。HEIC 必须先经 `documents.files.decode_image`
  转成 JPEG 才允许送出去。
- **提取流程**（[src/services/invoicing/extraction.py](src/services/invoicing/extraction.py)）：
  分流 → 格线检测 →（手写件先问结构）→ 内容识别 → 行容量上限 → 规范化 → 草稿行。
  它**从不写采购记录**，所以「提取重试不导致采购重复入账」在结构上就成立。
- **后台 worker**（[src/worker.py](src/worker.py)）：提取状态落在 `extraction_jobs` 表里，
  进程重启、浏览器关掉之后仍然查得到；卡在 `running` 的任务在 worker 启动时退回排队。

## 9. 日志

- 格式 `2026-11-09 22:26:56,207 INFO [src.factory] GET /health -> 200`，按 UTF-8 写 stderr
  （Windows 控制台默认编码不是 UTF-8，中文路径直接写出会乱码，所以日志流由本项目显式包装）。
- 内容：启动摘要（环境、日志级别、数据库、存储目录、OCR 适配器、监听地址）、访问日志、
  错误日志。**不记录** `SECRET_KEY`、连接串里的密码（替换成 `***`）、查询串与请求体。
- 输出位置由启动入口决定（`configure_log_output()`），应用工厂只决定级别——这样测试进程
  不会在全局 logger 上累积处理器。

## 10. 测试

`python -m pytest` 跑全部测试，**不需要网络、数据库与任何 API Key**，整套 0 skipped。
测试一律注入独立配置（[tests/conftest.py](tests/conftest.py)），不读本机 `.env`、不依赖进程
环境变量。

- **业务测试跑在真实迁移建出来的数据库上**，不用 `Base.metadata.create_all()`：
  `migrated_template` 夹具在会话开始时执行一次 `alembic upgrade head`，各用例复制那个文件。
  于是唯一约束、外键与初始分类都是真的在起作用，而「迁移能不能跑」也不会被绕过。
- **分层约定有可执行守卫**：[tests/test_layering.py](tests/test_layering.py) 断言子包依赖
  方向、`api/schemas/` 的模块名与方向、「查询只写在 Repository 里」、API 不碰数据库、
  `documents/` 不联网，以及 `docs/struct.md` 的目录树与磁盘一致。⚠️ 新增 service 子包要同时
  改那边的 `SERVICE_LAYERS`，新增/移动模块要同步 struct.md 的目录树。
- ⚠️ `pytest.ini` 的 `addopts` 里已有 `-q`，命令行再传一个会变成 `-qq`，把「N passed」那行
  汇总**吞掉**，看起来像没跑完。
- 没装任何乱序插件（`requirements-dev.txt` 里只有 `pytest`），所以执行顺序是固定的。
  ⚠️ `-p no:randomly` 这类开关在插件不存在时**静默无效**，不要拿它当「换了一种顺序跑过」的
  证据。
- **会花钱的脚本不进 `pytest`**：`tools/` 下的评测与端到端脚本（`eval_adapter.py`、
  `e2e_extraction.py`、`e2e_prices.py`、`e2e_keywords.py`、`eval_multifiles_*.py`）要真调
  模型，结论记在 `docs/impl_record.md` 与 `docs/multifiles.md`。其中 `e2e_prices.py` 默认
  一次调用也不发，只有 `--with-ocr` 才真调；`e2e_keywords.py` 一定会真调。
- 单元测试一律不访问网络：传输层用假响应注入、识别器用桩件、图像是程序生成的（真实单据
  含客户数据，不进源码交付）。

## 11. 数据与密钥边界

- 本机 `.env`、`.venv/`、SQLite 数据库与上传文件（`var/`）、真实单据与人工标注
  （`samples/real/`，含评测产物 `ocr/` `ground_truth/` `ink/` `eval/`）都在忽略规则内，
  **不进入源码交付**。合成回归样本随项目交付，放 `samples/synthetic/`。
- **密钥只从环境变量读**，不写入源码、测试样本、日志与文档。`tools/` 下的脚本不接受命令行
  传 Key（命令行参数会进 `ps` 与 shell 历史）。
- 当前是本地单工作区：**没有登录、权限与多用户隔离，不适合公开访问。** 共享部署时的托管、
  数据库/文件持久化与访问控制见 [docs/deploy.md](docs/deploy.md)。

## 12. 依赖与验证过的版本组合

`requirements.txt` 只固定直接依赖；`test_baseline.py` 会在声明与实际安装不一致时直接失败，
所以升级依赖时要同步本节与 `requirements*.txt`，并重新做一次干净环境安装。

- Python 3.13.1（本机另有 3.12 可用）、pip 26.3
- 直接依赖：Flask 3.1.3、SQLAlchemy 2.1.8、alembic 1.20.1、python-dotenv 1.2.4、
  openpyxl 3.1.5、defusedxml 0.7.1、Pillow 13.0.0、pypdf 7.0.1、pillow-heif 1.1.0、
  pytest 9.2.0
- 完整解析结果（`pip freeze`）：`blinker 1.9.0`、`click 8.5.1`、`colorama 0.4.6`、
  `et_xmlfile 2.0.0`、`iniconfig 2.3.1`、`itsdangerous 2.2.0`、`Jinja2 3.1.6`、`Mako 1.4.3`、
  `MarkupSafe 3.0.4`、`packaging 26.3`、`pluggy 1.7.0`、`Pygments 2.21.0`、
  `typing_extensions 4.16.0`、`Werkzeug 3.1.9`
- `requirements-tools.txt` 只有一行 `-r requirements.txt`：`tools/` 下的评测脚本用的就是运行
  时那一套，不另装一份（Pillow 与 pypdf 在接入真实 OCR 时就已经成为运行依赖）。
- 表格依赖的分工：`openpyxl` 提供列/样式工具与 XLSX 写出，`defusedxml` 解析工作簿 XML
  （挡 XXE 与实体炸弹）。**读入不走 openpyxl 的常规 reader**，理由见 5.8。
- ⚠️ **缺 `pillow-heif` 不会崩**：iPhone 原图默认是 HEIC，而识别服务的 data URL 只吃
  jpeg / png。缺它时上传照样成功、原件照样保存，只是那一份提取会明确报「本机没有 HEIC
  解码器」并说明怎么办。

## 13. 转写来源记录

从旧项目**实际转写**的代码与样本登记在此；来源记录不构成运行依赖。

| 本项目文件 | 参考来源 | 修改点 | 对应测试 |
| --- | --- | --- | --- |
| `src/services/catalog/units.py` | `kitchen-ledger/web/recipes.js` 的 `canonical` / `units` / `convert`（约 4 行压缩代码） | ① 浮点改 `Decimal` 并**拒绝 `float` 入参**；② 去掉 `from === to` 短路——两边都必须是认识的计量单位；③ 单位从 7 个补到 12 个并写明**美制体积**；④ 包装单位**不进换算表**，改走箱规 | `tests/test_units.py` |
| `tests/test_units.py::test_transcribed_*` | `kitchen-ledger/tests/recipes.test.mjs` | 四条断言里三条照搬，**第四条刻意改成相反方向**：旧测试断言 `convert(2,'case','case') === 2`，那是短路的副产品，它会把拼错的单位也放过去（`convert(2,'lbb','lbb')` 同样返回 2）。本项目要求同单位也校验输入 | `test_same_packaging_unit_is_refused_unlike_the_legacy_test` |
| `samples/synthetic/text_layouts/*` | `kitchen-ledger/tests/fixtures/invoice-layouts.json` 与 `freshfields-ocr.txt` | 字段名换成 `src/contracts.py` 的标准名；数值按 GT 口径存成字符串；丢弃换算后的派生值 | 作为数字 PDF 文字层那条路径的回归输入 |

生成脚本 `tools/gt_from_legacy_fixtures.py` 只在开发时读过一次旧目录，运行时与测试时都不碰；旧目录与该脚本现已删除，上表的样本文件是本项目自己的副本，不再可重新生成。
⚠️ 这批样本是**英文、合成、文本而非图像**，**不作为中文手写 OCR 的性能证据**。

**审阅后否决**的旧实现（只是阅读与否决记录，没有复制任何代码，也不构成运行依赖）：

| 旧实现 | 不采用的原因 |
| --- | --- |
| `kitchen-ledger` 的 `ledger_products` 表 | 只有单个 `name`（没有中文名）、`category` 是自由文本（无法维护分类）、还带 `storage_area` / `track_stock` / `reorder_level` 等库存字段 |
| `kitchen-ledger/web/domain.js:7` 的 `Choose a supplier.` | 强制「必须先选供应商」。老板直接去超市采购时没有供应商可选，这条规则会让数据根本录不进来 |
| `kitchen-ledger/web/document-parser.js:69` 的 `matchProduct()` | 用商品名拼正则匹配发票描述，只在恰好命中一条时才算匹配，且完全不处理中文与别名 |
| `kitchen-ledger/web/app.js` 的 `reports()` | 只按**原始计价单位**汇总，不换算也不区分包装规格，于是「一箱」和「一磅」会被加在一起；统计口径还与库存、菜谱消耗耦合 |
| 旧项目的库存图表与菜谱消耗统计 | 库存与菜谱不在本轮范围 |
| 旧项目按 USD 写死的金额口径 | 老板也会在国内采购（真实样本里就有 RMB 小票），所以币种是采购记录上的列，统计按币种分开 |
| `restaurant-erp` 的 SQL 角色、存储过程、公开视图、Pooler、RLS | 只借鉴了「事务的成功与失败要分清，失败不留下半条记录」这条**原则**，实现是 `Database.unit_of_work()`，没有移植任何 PostgreSQL 设施 |
