# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

uni-app（Vue 3 + TypeScript）H5，单页 `frontend/src/pages/workspace/index.vue`，用 `?view=` 切视图。App 端未做真机验收。

## Users

- **主要使用者**：餐厅后厨或前台员工，以及老板、阿姨，大约 45 岁上下，电脑水平相当于初中或高中。每一步只想弄清一件事：「我现在要不要点这个」。
- **导出的人**：老板或店长。他们比员工更懂账，但也不是会计。
- 手机和电脑都常用。手机主要用来拍照，核对、入库在两种设备上都会做。

## Product Purpose

餐厅进货单据工具：拍照或上传单据 → AI 识别 → 人工核对 → 入库 → 导出。目标是让员工「拍一下，单子就进系统」，入库的数据准确，之后可以看各食材的价格变化。成功的标准是员工愿意用：哪里需要人看，才让人看；其余地方不用操心。

## Positioning

AI 只填它有把握的内容：多个模型读出的结果一致才自动填入；模型之间不一致、读不出来或缺失的字段，一张单据一张单据地交给人确认。目标是不出错账，不追求全自动。

## Operating Context

- 单据类型：超市手写小票（字迹潦草、有涂改）；打印的供应商发票（上面有手写的支票号、paid 字样，可能压着刷卡小票）；废油回收单（没有金额）；外卖平台订单（这是销售，不是进货）。照片是手拿着拍的，会有倾斜、阴影、手指。
- 一次上传可能有十几张，分属不同日期和不同供应商。
- 主线流程：单据库 → 拍照或选文件 → 上传页 → 整理页（按日期和供应商归组）→ 填表页（核对每一行，确认食材和包装规格）→ 入库 → 单据库「已完成」→ 导出。
- 需求来源：导师 Brown 的邮件和会议记录（本地文件 `.orca/bots/bridge/`）。项目约束见 `frontend/docs/ux-rules.md`。

## Capabilities and Constraints

- AI 识别出的值只是建议，不等于人工决定。读不出来或不确定的字段要标出来，让人对照原件确认；不猜，也不能拿 0 冒充一个值（详见 `frontend/docs/ux-rules.md`）。
- 暂缓范围：财务表格视图、多页发票合并。不要因为 UX 优化把它们重新加回来。
- 很多已有的界面行为，是根据用户和导师的反馈专门定下的。这些决定记录在 `frontend/README.md` 和 `backend/docs/multifiles.md` 里，都带有日期。**要推翻这类决定，先问用户。**
- 手机连续拍照已在 2026-12-14 通过真机验收。

### 界面术语

同一个概念在界面上只用一个词。

**`English` 列是硬约束**（2026-12-26 由用户逐条拍板，英文版开发计划第 0 次对话）：英文界面上
只许用这些表给的那个词，一个字都不许自由发挥。**表里没有的新说法，先改 `PRODUCT.md`、经用户确认，
再改代码**——不许在代码里先造一个词、回头再补进表。「不再使用」那一列现在同时列中文和英文的
禁用词（`` `反引号` `` 包着的是英文）。计划见 `frontend/docs/ux-en.md`。

本节往下一共十一张表都有了 `English` 列：四张词表、单据状态、上传任务状态、价格页与全站外框那张、
单据库与整理页那张、填表页与食材库那张、导出与拍照那张，以及最后那张**「尚未确认」表——它的中英两边都只是暂定**，那一条单独写在该表下面。

2026-12-14 由用户拍板的：

| 用这个词 | English | 不再使用 | 指什么 |
|---|---|---|---|
| **整理** | **Organize** | 分类、归类（指这一页时）；`Sort`、`Group` | 按日期和供应商归组的那一页及这个动作。「分类」只用于食材分类（蔬菜、肉类等）。英文躲开 `Sort`，因为「已完成」页签的排序菜单（「按单据日期排序」「按创建时间排序」，见 `InvoiceList.vue`）译过去必然用到它，一个叫 Sort 的页旁边挂着 Sort by… 会撞。 |
| **入库** | **Record** | 入账、收口、完成单据；`Book`、`Post` | 把一张单据记入采购历史的那一下；对应的状态叫「已入库」（**Recorded**）。英文躲开 `Book` / `Post`，它们正是中文特意避开的「入账」那层会计腔。「已有单据入库记录」写成 `recorded purchases`。 |
| **供应商** | **Vendor** | 商家、来源、采购来源；`Supplier` | 卖货给餐厅的一方。用 `Vendor` 不是自由发挥：已交给会计的导出表头就印着「供应商 Vendor」，客户自己的 E01/E02 模板也通篇 vendor，界面改口会和已交付的文件对不上。 |
| **上传任务** | **Upload**（当名词） | 批次、这一批、整理批次；`Upload batch`、`Upload task` | 一次拍照或选文件传上来的那一整组，也就是单据库里的文件夹卡片。`Start an upload` / `No uploads yet` / `This upload is done`。`batch` 是中文已经否掉的「批次」，`task` 是系统腔，两个都不用。 |

2026-12-14 第 1 次网页端 UX 对话拍板，从「尚未确认」升上来的：

| 用这个词 | English | 不再使用 | 指什么 |
|---|---|---|---|
| **单据** | **Invoice** | 发票、收据、草稿；`Document`、`Receipt` | 一张纸面单据，以及它在系统里的记录。没填完的那一堆叫「没填完的单据」（**invoices that aren't filled in yet**）。中文躲「发票」是因为它特指税务发票；英文 `invoice` 本来就是餐厅对供应商一切纸面单据的统称，这条理由不迁移，而且导出表头已印「单号 Invoice #」、表名就是 `invoices`。 |
| **填表** | **Fill in** | 审核、送审；`Review`、`Enter` | 打开一张单据，逐行填好、核对的整个过程。按钮是「**开始填表**」（**Start filling in**，还没动过）和「**继续填表**」（**Keep filling in**，动过了）。⚠️ `Review` 是中文明确否掉的「审核」，英文不许译回去。 |
| **原件** | **Original**（当名词） | 原图、原始文件；`Photo` | 拍的照片，或上传的 PDF、表格。当名词用，和中文一一对应：`Check it against the original`、`The original says…`，照片 / PDF / 表格三种都罩得住。 |
| **删除** | **Delete** | 移除、作废；`Remove` | 永久去掉，不能恢复。按钮上要写清删的是什么（「删除整个任务」`Delete this whole upload`、「删除这张单据」`Delete this invoice`）。⚠️ 英文要躲开 `Remove`——界面另有「移回待整理」「从整理页撤下」这类可恢复的动作要用它，两件事不能同词。 |

2026-12-17 第 6 次网页端 UX 对话补的一个词：

| 用这个词 | English | 不再使用 | 指什么 |
|---|---|---|---|
| **表** | **Spreadsheet** | 清单格式、报表、样表（当成通称时）；`Report`、`Sheet` | 导出来的那个 Excel / CSV 文件，当面对员工泛指「哪一种导出」时用。对话框的标题是「**要导出哪一种表？**」（**Which spreadsheet do you want?**），预览按钮是「**看看这种表长什么样**」（**See what this spreadsheet looks like**）。⚠️ 三种具体版式仍然各叫各的名字（**采购清单 Purchase Ledger** / **按类别费用报表 Expenses by Category** / **每周食材 vs 杂货成本 Weekly Food vs. Supplies Cost**），「表」只做它们的上位词，不拿来替换其中任何一个。⚠️ 英文躲开 `Report`（会和 Expenses by Category 撞，而且 Purchase Ledger 是台账不是报表）和 `Sheet`（在代码里已经是工作表那一层，见导出的 `sheet=` 参数和导入时让人挑工作表的那个报错）。 |

2026-12-17 第 7 次网页端 UX 对话补的一个词：

| 用这个词 | English | 不再使用 | 指什么 |
|---|---|---|---|
| **价格按什么单位算** | **What unit is the price counted by?** | 基础单位、比价单位；`Price unit`、`Base unit` | 一条食材的价格按哪个单位比（`food_items.base_unit`）。选「磅」，这条食材的价格就是每磅多少钱。⚠️ 这是**描述，不是新名词**：界面上就写这一整句，不要缩写成「价格单位」。三处同步：食材库的新增/编辑表单、入库前新建食材、食材库列表那一列（原来那一列直接印 `lb` / `case`，现在印中文名）。⚠️ **这一格只能选能互相比较的单位**（克 / 千克 / 毫升 / 升 / 磅 / 盎司 / 加仑 / 夸脱 / 品脱 / 液量盎司 / 个 / 打），箱 / 袋 / 瓶 / 罐那一组不在里面（U24，见下）。⚠️ **英文也必须是这一整句问句**，和中文同一个道理：缩写成 `Price unit` 就是把第 5 次网页端 UX 改掉的那个毛病用英文重犯一遍。 |
| **平时怎么数** | **How you usually count it** | 显示单位、计数单位；`Display unit`、`Count unit` | 界面上主显的那个单位：可乐存的是毫升，印出来是「$0.79/瓶」，毫升降成后面括号里的小字。⚠️ 它是从包装规格**派生**的（取链子最内层那一级，「1 瓶 = 355 毫升」），不是另存的一列，所以不会出现「列里写着罐、链子里写着瓶」。没有包装规格的食材（按磅买的肉）不显示这一行——`$6.00/磅` 本来就是人话。⚠️ **英文同样保持成句**，说的是人的习惯而不是字段名；`Display unit` 是数据库视角，员工读不出它在问什么。 |

> 为什么换：「基础单位」是数据库里那一列的名字，员工读不出它在问什么（第 5 次网页端 UX 已经点出来过）。确认包装规格那一块早就在用「价格按什么单位算」做标题，两处说同一件事却用两个说法。

> 为什么要「平时怎么数」：U24 要求价格必须按能比较的单位存，而那个数（`$0.0022/毫升`）**没有人看得懂**——这恰恰是 U21 当初放开计件单位的头号理由。把「存什么」和「给人看什么」拆开，两边的理由就都成立了。口径的出处：WebstaurantStore 把 `$42.99/Case` 和 `$0.15/Fluid Ounce` 并排印；GS1 把「件」当 canonical 单位、把净含量挂成一个独立属性。

**计件单位不能当「价格按什么单位算」**（U24，2026-12-17 拍板，推翻 2026-12-07 的 U21）。
箱 / 包 / 盒 / 纸盒 / 袋 / 罐 / 杯 / 罐子 / 瓶这九个，单据上随便写，但食材的价格不能按它们算。

> 用户原话：「填表允许填[袋]这种单位，但是食材的计算必须填基本单位，把[袋]作为食材的基本单位是有问题的，如果填了[袋]那必须填袋跟基本单位的换算(e.g. 1袋=60g)」「如果填表填了箱（e.g. 可乐），这里必须让用户填 1 箱 = 多少[用户自选另一个单位，比如罐]，但是罐仍然不是可计算的单位，于是又要用户填 1 罐 = 多少 ml」。

> 为什么：按箱存**抓不到换包装的涨价**。供应商把一箱从 24 瓶改成 12 瓶、箱价一分不动，`$/箱` 在报表上是一条平线——而那是这个应用唯一要抓的东西。U21 当初放开它换来的三条好处（看得懂的数字、不用自己乘 24×355、立刻算得出价格）没有被丢掉，是各自找了别的办法接住：多级包装链接住后两条，「平时怎么数」接住第一条。

> ⚠️ 「个」和「打」**留在里面**（用户同一天确认：「个、打是可计算」）。它们和那九个的差别是真的：一个「个」永远是一个，而一「箱」有大有小。

> ⚠️ 旧数据不会自己消失：U21 期间建的食材照旧带着 `base_unit = 'case'`，要人重新设一遍。在那之前价格照出，但价格**旁边**和响应的 `notes` 里都印一句「这个口径已经作废」——不能让它看起来和别的食材一样可信。清单跑 `backend/scripts/audit_countable_base_units.py`。

> 为什么要这个词：三种版式里只有一种叫「清单」，另外两种是报表，再用「选择清单格式」当标题会把两件事说成一件。「表」是餐厅里本来就在用的说法（「这张表给记账员」），不需要解释。

> 三种版式的英文名**不是这次起的，是照既有出处抄的**，改它们之前先看出处：**Expenses by Category**
> 和 **Weekly Food vs. Supplies Cost** 已经印在导出的文件里
> （`backend/src/services/spreadsheets/service.py` 的报表标题行），那些文件可能已经交给过会计；
> **Purchase Ledger** 取自客户自己的模板（`backend/samples/second_batch/receipt-excel-samples/`
> 的 E01 自称 monthly purchase ledger）。同一处还坐实了 `供应商 Vendor`、`单号 Invoice #`、
> `类别 Category`、`食材 Food` / `杂货 Supplies`。**导出文件本身这次不动**（见 `ux-en.md` 的「不做」），
> 所以界面用词必须迁就它们，不是反过来。

**单据状态**（卡片右上角那个标签，2026-12-14 拍板）。每个标签同时给颜色和文字，不靠颜色单独表意：

| 写什么 | English | 对应 `invoices.status` | 员工读到的意思 |
|---|---|---|---|
| **还没填** | **Not filled in** | `draft` | 系统读过了，还没人动过。英文是旁边「Start filling in」按钮的否定式。 |
| **填表中** | **Filling in** | `in_review` | 有人填了一部分，没填完。⚠️ 英文躲开 `In progress`——中文正因为「进行中」会被读成「电脑在忙、等着就行」才否掉它，英文同理。 |
| **填完没入库** | **Ready to record** | `ready_to_complete` | 都填好了，差最后那一下入库。英文取「下一步该干什么」这个角度（ux-rules 第 3 条），「已经填完了」由它排在 `Filling in` 之后隐含；字面不译成 `Filled in, not recorded` 是因为那 22 个字符会把 1280 下的状态片撑成两行。 |
| **已完成** | **Recorded** | `completed` | 已经进采购历史。⚠️ 中文这里本来有个小不一致：术语表「入库」那行说状态叫「已入库」，本表写的是「已完成」，两个说法指同一件事。**英文把它拉直了：两者都是 `Recorded`**，和 `Record` 按钮同一个词根，员工读得出「刚才那一下做成了」。所以英文这一档不叫 `Completed`——术语表一贯的取向是给员工看的词不跟数据库走。单据库的页签同样写 `Recorded`。 |
| **已作废** | **Voided** | `voided` | — |
| **不是进货单** | **Not a purchase** | `not_purchase` | 它仍然是一张单据，只是不算进货（外卖平台订单其实是销售）。 |

**上传任务状态**（文件夹卡片，2026-12-14 拍板）：

| 写什么 | English | 不再使用 | 指什么 |
|---|---|---|---|
| **还没整理完** | **Not organized yet** | 进行中；`In progress` | 还能往里加文件，也还有没填完的。「进行中」会被读成「电脑在忙，等着就行」，`In progress` 一模一样，两个都不用。 |
| **已传完** | **Done uploading** | 已收口；`Closed` | 不再收新文件了；还没整理完的内容仍然能接着做。英文躲开 `Closed`，那正是中文否掉的「已收口」。 |

其余由第 1 次拍板的界面写法：卡片上空的供应商写「**供应商待填**」；文件类型写「**照片**」「**PDF**」「**表格**」，不写 JPG / HEIC / EXCEL 这类扩展名；文件夹卡片的主按钮写「**接着整理这 N 张**」。

2026-12-26 英文版开发计划第 1 次对话拍板的（价格页与全站外框）。这一批中文全是现成的，
**定的只是英文**：

| 用这个词 | English | 不再使用 | 指什么 |
|---|---|---|---|
| **食材** | **Ingredient**（单数）／ **Ingredients**（那一页、那个库） | `Food item`、`Food`（指这一项时） | 库里的一条货品，以及它所在的那一页。侧栏第二项印 **Ingredients**，按钮写 `Pick an ingredient` / `Switch ingredient` / `← Back to ingredients`。⚠️ 英文**不用** `Food item`（`food_items` 表和 `/api/food-items` 是数据库那一层的说法，术语表一贯的取向是给员工看的词不跟数据库走），也**不用** `Food`——导出表头里的「食材 Food」是分类的**食材 / 杂货**之分，而侧栏这一项连杂货也装在里面，两件事不能同词。 |
| **价格历史** | **Price history** | — | 价格那一页整体（`?view=ingredients&tab=prices`）。页首那行小字就是它。 |
| **均价** | **Average price** | `Avg.`、`Mean` | 按采购总金额除以总数量算出来的那个价。两档分别是 **Weekly average**（周均价）和 **Monthly average**（月均价），周期选择器写 `By week` / `By month`。 |
| **采购历史** | **Purchase history** | `Transactions`、`Records` | 逐笔列出买了多少、花了多少的那个页签。 |
| **采购** | **purchase**（当名词，一笔） | `transaction`、`order` | 一条采购记录。计数一律写成不依赖单复数的形状：`Purchases: 4`，不写 `4 purchase(s)`。 |
| **供应商比价** | **Compare vendors** | 来源比价、采购来源比价；`Sources`、`Source comparison` | 把同一条食材在各家的均价摆在一起比的那个页签，版块标题同词。⚠️ **中文这一页原来写的是「来源比价 / 采购来源比价」，2026-12-26 一并拉直成「供应商比价」**：术语表 2026-12-14 就把「来源 / 采购来源」划进了「不再使用」，而同一页上另外两句本来就写着「供应商」，一页两个说法。空供应商那一档写「**供应商待填**」（**Vendor not filled in**），沿用卡片上既有的写法，不另造一个「来源未填」。「平均价格最低」写 `Lowest average price`，角标「最低均价」写 `Lowest average`。 |
| **涨价提醒** | **Price increases**（页签、面板标题）；设置那几行说 **alert** | `Price alerts`（当页签时）、`Warnings` | 哪些食材涨价了。⚠️ **页签和设置用的不是同一个词，这是知情后选的**：`Price increase alerts` 那 20 个字符会在 1280 的四格页签里换两到三行，比别的页签高一截。设置那几行照旧说 alert：`Turn on alerts`、`Alert me when a price goes up by (%)`、`Alert settings saved.`。 |
| **连上了没有**（右上角那一行） | **Connecting…** / **Connected** / **Connection lost** | `Online`、`Offline`、`Disconnected` | 三档原样对应「正在连接… / 已连接 / 连接中断」。这一行上没有重试按钮（见 `frontend/README.md`「跨页的几条规矩」）。 |
| **单据库**（页名、侧栏第一项） | **Invoices** | `Invoice library`、`Documents` | 单据那一页。词根就是已拍板的「单据 Invoice」，不另造一个「库」字。 |

> 中英开关放**侧栏底部**，两档写「中文 / English」——`中文` 这两个字在英文界面上照样印中文，那是给中文用户认的，不算 CJK 泄漏。
> ⚠️ **窄屏（底栏模式）下这个开关不渲染**（2026-12-26 用户拍板）：底栏只有两格是 U10 带日期的版面决定，
> 这一轮不动它。代价写明——**只用手机的人切不了语言**，留给移动端那一轮。

2026-12-26 英文版开发计划第 2 次对话拍板的（单据库、上传页、整理页）。这一批中文全是现成的，
**定的只是英文**：

| 用这个词 | English | 不再使用 | 指什么 |
|---|---|---|---|
| **待处理** | **To do** | `Pending`、`In progress` | 单据库左边那个页签，以及它里面的东西（「待处理单据不能导出」）。它就是一张待办清单——刚录进来的排最前，不分类、不筛。⚠️ 英文躲开 `Pending`（会计和系统里的常用词，偏系统腔，和术语表「说大白话」的取向相反）和 `In progress`（中文已经否掉「进行中」，理由同）。另一个页签按第 0 次已定的写 **Recorded**。 |
| **待整理** | **To organize** | `Pending`、`Unsorted`、`Inbox` | 整理页左边那一栏，还没归到任何日期 / 供应商下面的内容（「待整理 · 12 项」「移回待整理」「展开待整理」）。词根就是已拍板的「整理 Organize」，一眼看得出是整理页那件事。⚠️ **必须和「待处理 To do」分得开**：两个中文词只差一个字，英文要是都写 `Pending`，单据库和整理页就成了同一个概念。也躲开 `Unsorted`——`Sort` 这个词根已经让给「已完成」页签的排序菜单了。 |
| **已确认** / **系统建议** | **Confirmed** / **Suggested**（后面跟 **not confirmed yet**） | `You confirmed`、`The app suggests`、`Set`、`Guess` | 整理卡片上那两个标签：人工定过的写 `Confirmed · Dec 3`，系统读出来还没人点过的写 `Suggested · not confirmed yet`。⚠️ `not confirmed yet` 那半句**不许删**——`ux-rules.md` 第 2 条要求识别值必须标明「这是建议，不等同于人工决定」。躲开 `Guess`：那会让员工觉得识别结果是瞎猜的。 |
| **补填** | **Fill in what's missing** | `Fix`、`Add the missing dates and vendors` | 整理页顶上那个按钮（`Fill in what's missing (3)`）和它点开的那个一张一张补的面板。词根就是已拍板的「填表 Fill in」。⚠️ 英文**不提识别失败**：员工不关心是谁没读出来，只关心缺什么要补。躲开 `Fix`——读起来像「这里出错了要修」，而实际上多半只是纸上没印清楚。 |
| **撤销归档** | **Put it back** | `Undo`、`Mark as a purchase again` | 卡片标成「不是进货单 Not a purchase」之后，归档区里那个把它放回整理板的按钮。⚠️ 英文躲开 `Undo`：整理页顶上「撤销这一步」已经占了 `Undo`（术语表里 **撤销 = Undo**），一页两个 `Undo` 员工分不出撤的是哪一下。 |

2026-12-26 英文版开发计划第 3 次对话拍板的（填表页、入库前确认食材、食材库）。这一批中文
同样全是现成的，**定的只是英文**；只有最后一行连中文一起改了（见那一行的说明）：

| 用这个词 | English | 不再使用 | 指什么 |
|---|---|---|---|
| **此数据正确** / **修改** | **That's right** / **Change it** | `Confirm`、`Looks right`、`Edit`、`Accept` | AI 识别值旁边那一对按钮（填表页的商品名、数量、单价、金额，和单据信息卡上的五格，一共 5 处）。⚠️ 英文躲开 `Confirm`——`Confirmed` 已经是整理卡片上那个标签（第 2 次拍板），一个词两处用员工分不出「我点的这一下」和「别人早定过」。`Looks right` 比中文含糊（读成「看起来像是对的」），`Edit` 是系统腔。 |
| **一箱里有多少**（包装规格） | **What's in one {单位}?**（整句，不是名词） | `Pack size`、`Case size`、`Packaging spec` | 确认包装规格那一块的标题与正文（`PackSpecConfirm`、`PackSpecEditor`、入库前确认食材三处）。⚠️ 这是**描述，不是新名词**，和「价格按什么单位算 What unit is the price counted by?」同一条取向（2026-12-17 第 7 次网页端 UX 定下的取向）：标题就写 `What's in one case?` / `What's in one bag?`，正文说 `what's in one {unit}`，**不缩写成 `Pack size`**——那正是中文版第 5 次改掉的毛病用英文重犯一遍。导出表头里的「规格 Pack」是**导出文件的列名**，不是界面术语，两者不冲突。 |
| **待核对** / **已入库** / **已跳过**（行级） | **To check** / **Recorded** / **Skipped** | `Pending`、`Booked`、`Removed`、`Needs a look` | 填表页上每一行右边那个状态标签（`invoice_lines.status` 的 `pending` / `confirmed` / `skipped`）。⚠️ 和**整张单据**那六档是两套，不要混：单据那边是 `Not filled in … Recorded`。三个词根都是已拍板的——核对 `Check`、入库 `Record`、跳过这一行 `Skip this line`，所以行状态和单据状态同词根，员工不用学第二套。躲开 `Pending`（指待处理时已禁用）、`Booked`（被否掉的会计腔）、`Removed`（`Remove` 留给可恢复的动作）。 |
| **纸面上印的名字（英文）** / **（中文）** / **纸面上的名字线索** | **Name printed in English** / **Name printed in Chinese** / **Name clue on the paper** | 纸面英文商家名、纸面中文商家名、纸面上的商家线索；`Vendor`（指这三格时）、`Merchant` | 原件证据面板上的三个字段名（`evidence.ts` 的 `supplier_english` / `supplier_chinese` / `supplier_evidence`）。⚠️ **这三格和字段名「供应商 Vendor」不是同一回事**（用户 2026-12-26 拍板）：它们说的是「纸上印着什么」，供应商说的是「这一单算谁家的」——同一张纸上印着 `KUN KEE` 而这单记在「坤记」名下是常事。所以英文里**不出现 `Vendor`**。⚠️ **这一行连中文一起改了**：原来的三条都带「商家」，而「商家」2026-12-14 就被划进了「不再使用」。 |

2026-12-26 英文版开发计划第 4 次对话拍板的（导出对话框、表格导入、拍照页）。这一批中文全是现成的，
**定的只是英文**：

| 用这个词 | English | 不再使用 | 指什么 |
|---|---|---|---|
| **读**（读表格那条路） | **Read** | `Scan`、`Parse`、`Import preview` | 导入面板整套文案的词根：`Read it once` / `Read it again`（按钮）、`Here's what it read`（预览区标题）、`Could not read it`（失败）、`Reading settings`（那排收起来的设置）。⚠️ 躲开 `Scan`——这个产品里 scan 会被读成「扫描识别」，而导入表格这条路**完全不过 AI**，说 scan 等于许一个不存在的承诺。词根和已有的 `The date on the paper could not be read` 一致。 |
| **哪一列是什么** / **表格对应** | **Which column is which** / **Match up the columns** | 列映射、字段映射；`mapping`、`Column mapping`、`Field mapping` | 前者是列对应那个区块的标题，后者是上传任务页里这个面板自己的标题（`SpreadsheetImport.vue` 的 `batchId !== null` 那一档）。⚠️ **`mapping` 在禁用词表里**（中文「映射」同），英文不许绕回去。⚠️ 两句都是**描述不是名词**，和「价格按什么单位算 What unit is the price counted by?」同一条取向：不缩写成 `Column setup`。 |
| **应用内相机** / **系统相机** | **the in-app camera** / **the device camera** | `built-in camera`、`system camera`、`phone camera` | 拍照页上两条路：前者是网页里直接开摄像头（`getUserMedia`），后者是走系统选择器那条路（`pickPhotos('camera')`）。按钮写 `Retry the in-app camera` / `Use the device camera`。⚠️ 不用 `phone camera`：U08 的判据是**设备能力**不是屏宽，带摄像头的笔记本上照样出现这个按钮。也不用 `built-in`——它会被读成「手机自带的那台」，正好和要说的反过来。 |
| **保留并继续拍** | **Keep it, take another** | `Save and take another`、`Keep and continue` | 拍完一张之后那个保留键。⚠️ 躲开 `Save`：照片这时**只在本机**，要点「结束」才一起上传，说 save 会让人以为已经传上去了。计数一律写成不依赖单复数的形状：`Photos kept: 3`。 |

> 三种导出版式的英文名、导出对话框的标题（`Which spreadsheet do you want?`）和预览按钮
> （`See what this spreadsheet looks like`）在上面「表 Spreadsheet」那一行已经定过，第 4 次照抄。
> 样表里的列头同样照抄导出文件自己印的那半边英文（`backend/src/services/spreadsheets/service.py`：
> `日期 Date`、`供应商 Vendor`、`单号 Invoice #`、`数量 Qty`、`金额 Amount`、`类别 Category`、
> `小类 Sub-category`、`合计 TOTAL`、`周 Week`、`起 From` / `止 To`、`食材小计 Food Total`、
> `杂货小计 Supplies Total`、`进货合计 Total`、`调整 Adjustment`、`Bill` / `Vendor Credit`）——
> **样表的职责是说清「导出来长什么样」，所以它必须跟文件走，不跟界面走**。起止月 / 起止日那四个
> 输入框同理写 `From month` / `To month`、`From day` / `To day`。

下面这些按现有界面的多数用法提出，**尚未经用户确认**。改各页时如果需要调整，先问用户，再更新本表：

| 用这个词 | English | 不再使用 | 指什么 |
|---|---|---|---|
| 核对 | Check | `Verify`、`Review` | 对照原件检查一个值（`Check it against the original`）。`Verify` 是系统腔，`Review` 是已被否掉的「审核」。 |
| 撤回填表 | Clear and send back | `Undo fill-in` | 清空已经填写的内容，单据回到整理页。按钮上这几个字同时说出「会清空」和「会退回去」；去哪一页由旁边原有的后果说明补齐（那句不许删，见 `ux-rules.md` 第 1、3 条）。不用 `Undo fill-in`：undo 会被读成「退回上一步」，读不出它会清空整张单据。 |
| 跳过这一行 | Skip this line | 移除多余行；`Remove` | 这一行不入库，但保留记录。中英都躲开「移除 / Remove」。 |
| 撤销 | Undo | — | 退回刚才那一步操作。 |

⚠️ **这张表的中英都是暂定**：上面那四个中文词本身就还没经用户确认，英文是 2026-12-26 跟着中文一起暂定的。
**中文哪天定了，英文要跟着改**；改之前两边都按「先改 `PRODUCT.md` 再改代码」那条规则走。
其余已拍板的表不受这一条影响。

界面上不出现以下词：OCR、批次、收口、映射、坐标、行级覆盖、送审。
英文界面上同样不出现：`OCR`、`batch`、`task`（指上传任务时）、`Review`（指填表时）、`Remove`（指删除时）、
`mapping`、`coordinates`、`row-level override`、`Price unit`、`Display unit`、`Base unit`、
`Food item`（指食材时）、`Source`（指供应商时）、`Pending`（指待处理 / 待整理、或指待核对行时）、
`Unsorted`、`Guess`（指系统建议时）、`Confirm`（指「此数据正确」那一下时）、
`Pack size` / `Case size`（指一箱里有多少时）、`Booked`（指已入库时）、
`Merchant`（指纸面上印的名字时）、`Scan`（指读表格时）、`Column mapping` / `Field mapping`、
`built-in camera` / `system camera` / `phone camera`（指系统相机时）。

## Evidence on Hand

- 8 张真实单据：`backend/samples/second_batch/invoice_test/R01–R08`，是合作餐厅后厨用手机拍的。**这是客户数据，只能内部使用**，已加入 gitignore，不能上传到 GitHub，也不能外传。
- UX 测试数据快照：`backend/var/ux-fixture/`（同样被 gitignore）。是在隔离库里用真实识别跑出来的，用法见该目录下的 README。
- 导师要求「一张单据从打开到入库点几下」，这是判断能不能交给客户用的主要依据。

## Product Principles

1. **不出错账，优先于少点几下。** 不确定的值宁可留给人确认，也不自动填进去。
2. **每一步只问一件事。** 只把需要人决定的地方摆到人面前；能藏起来的选项先藏起来。
3. **说大白话。** 用员工自己的说法，不出现系统内部用语。
4. **没做完的东西都能找回来。** 中途离开不丢已经填好的内容，回来知道从哪里接着做。
5. **先让人开工，慢的事情放到后台。** 先给一部分结果让人能动手，剩下的在后台继续跑。

## Accessibility & Inclusion

使用者年龄偏大，下面是**硬性要求**（2026-12-14 用户确认）：

- 正文不小于 16px，次要说明不小于 14px，不用 12–13px 的小字。
- 所有可点击区域不小于 44×44px。
- 状态不能只靠颜色表达，必须同时有文字。
