---
name: Inventory 采购单据工作台
description: 餐厅员工用的进货单据核对与入库工具
colors:
  canvas: "#f7f4ec"
  surface: "#ffffff"
  ink: "#173b2e"
  muted: "#52645a"
  ledger-green: "#176b4d"
  ledger-green-dark: "#115239"
  line: "#d8e0d9"
  input-border: "#aebeb3"
  warning: "#b45309"
  warning-ink: "#704007"
  warning-surface: "#fff5e9"
  error: "#9a3b2f"
  draft-blue: "#1f3b63"
  draft-blue-surface: "#e7eef7"
  focus: "#b45309"
  type-table: "#25805d"
  type-pdf: "#ba4f42"
  type-photo: "#7650a4"
  type-folder: "#b6811f"
typography:
  body:
    fontFamily: "-apple-system, BlinkMacSystemFont, 'Segoe UI', 'Microsoft YaHei', sans-serif"
    fontSize: "16px"
    fontWeight: 400
    lineHeight: 1.5
  button:
    fontFamily: "inherit"
    fontSize: "15px"
    fontWeight: 600
    lineHeight: 1.25
  dialog-title:
    fontFamily: "inherit"
    fontSize: "18px"
    fontWeight: 700
    lineHeight: 1.4
  secondary:
    fontFamily: "inherit"
    fontSize: "14px"
    fontWeight: 400
    lineHeight: 1.6
rounded:
  control: "8px"
  input: "7px"
  card: "10px"
  dialog: "12px"
spacing:
  page-desktop: "24px 32px 48px"
  page-narrow: "12px 16px"
  control-min: "44px"
components:
  button-primary:
    backgroundColor: "{colors.ledger-green}"
    textColor: "{colors.surface}"
    rounded: "{rounded.control}"
    padding: "10px 18px"
    height: "44px"
  button-primary-active:
    backgroundColor: "{colors.ledger-green-dark}"
  button-secondary:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink}"
    rounded: "{rounded.control}"
    padding: "10px 18px"
    height: "44px"
  button-ghost:
    textColor: "{colors.ledger-green}"
    rounded: "{rounded.control}"
    height: "44px"
  button-danger:
    backgroundColor: "{colors.error}"
    textColor: "{colors.surface}"
    rounded: "{rounded.control}"
    height: "44px"
  input:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink}"
    rounded: "{rounded.input}"
    padding: "10px 12px"
    height: "44px"
  card:
    backgroundColor: "{colors.surface}"
    rounded: "{rounded.card}"
  chip-confirmed:
    backgroundColor: "{colors.ledger-green}"
    textColor: "{colors.surface}"
  chip-missing:
    backgroundColor: "{colors.warning-surface}"
    textColor: "{colors.warning-ink}"
  chip-draft:
    backgroundColor: "{colors.draft-blue-surface}"
    textColor: "{colors.draft-blue}"
---

# Design System: Inventory 采购单据工作台

## Overview

**Creative North Star: "后厨的进货夹板"**

后厨墙上通常挂着一块夹板，送货单一张张夹在上面，谁收的货就在单子上打勾。这个工具在屏幕上做的是同一件事：暖白的纸面，深绿色的字和勾，哪张核过、哪张还缺什么，一眼就能看出来。界面不需要比这块夹板更花哨。员工应该把注意力放在单据本身，不用去研究界面怎么用。

这是一个工具，不是展示页。视觉上的力度体现在克制和一致：同一个动作在每一页都长得一样，颜色只用来表示状态。用户已经明确不要的视觉见下文 Don't。

**Key Characteristics:**
- 暖白底色加深绿色墨水，一种强调色。
- 基本是平面：靠细边框和浅色底区分层次，阴影只给浮在页面上方的东西。
- 颜色有固定含义：绿色表示确认或主操作，黄色表示缺东西、要人看，蓝色表示正在填表，红色表示会删掉东西。
- 每种文件类型有自己的外形和颜色（表格、PDF、照片、上传任务文件夹）。

## Colors

一种强调色（账本绿），其余是状态色。状态色只用来表示状态，不做装饰。

### Primary
- **账本绿** (#176b4d)：主操作按钮、人工已确认的标记、侧栏底色、当前选中的项。按下时用深账本绿 (#115239)。

### Neutral
- **纸面暖白** (#f7f4ec)：页面底色。
- **白纸** (#ffffff)：卡片、输入框、对话框。
- **墨绿字** (#173b2e)：正文和标题。
- **淡墨** (#52645a)：次要说明。在白底上对比度约 6:1，可以放心用于 14px 及以上的字。
- **细线** (#d8e0d9)：卡片和分隔线；输入框边框用更深的 #aebeb3。

### 状态色
- **待核黄**：底 #fff5e9，字 #704007。用于缺日期、缺供应商、演示识别结果、需要人确认的提示。焦点框也是这一族的颜色 (#b45309)。
- **填表蓝**：底 #e7eef7，字 #1f3b63。表示这张单据已有填表草稿，也用于「重新填写」按钮。
- **删除红** (#9a3b2f)：只用于真的会删掉或清空数据的按钮和错误信息。

### 文件类型色
表格 #25805d，PDF #ba4f42，照片 #7650a4，上传任务文件夹 #b6811f。只用在单据库卡片的外框和类型标记上。

### Named Rules
**The 红色只给删除 Rule.** 红色**只给真的会删掉或清空数据的操作**：点下去有东西消失，才用红色。什么都不丢的操作（归档成「不是进货单」、移回待整理）不用红色。

**The 轻重跟着邻居走 Rule.**（2026-12-15 用户拍板）一个红色按钮用**红底实心**还是**红字**，不由它自己决定，看它周围：

- **同一排里有实心的主按钮时，它也实心。** 例：整理页卡片上的「撤回填表」挨着实心的「继续填表」，所以它是红底实心。对话框里的确认按钮同理——那一排的主操作就是它。
- **同一排都是文字按钮时，它用红字。**
- **一份清单里每一行都有同一个按钮时，它用红字**，不管旁边是什么。例：上传页每份文件行上的「删除」，八份文件八个红块会让整页最重的东西变成「删」，而该喊话的是按下去之后那个对话框（2026-12-15 `ac415f1`）。

⚠️ **不要把全产品统一成其中一种写法。** 两种都对；错的是同一排里轻重打架，或者一整列红块盖过真正的主操作。红色表达的是「会丢东西」，轻重表达的是「这是不是这一排的主角」，两件事分开。

**The 颜色加文字 Rule.** 任何状态都要同时有文字标签，不能只靠颜色表达（见 PRODUCT.md 无障碍要求）。

## Typography

**Body Font:** 系统字体栈（-apple-system、Segoe UI、Microsoft YaHei），不加载网络字体。整个界面只用这一种字体，标题、按钮、数字都一样。

### Hierarchy
- **Page title**（700，约 22–26px）：每个视图只有一个页面标题。
- **Dialog title**（700，18px，行高 1.4）：对话框标题。
- **Body**（400，16px，行高 1.5）：正文、表单值、卡片主要信息。
- **Button**（600，15px）：按钮文字。
- **Secondary**（400，14px，行高 1.6）：说明、提示、次要信息。**这是下限。**

### Named Rules
**The 不小于 14px Rule.** 正文不小于 16px，任何可见文字不小于 14px。这是 PRODUCT.md 里的硬性要求。

2026-12-19 第 8 次通查**清零了**：主线各页实测 0 处小于 14px（1440 下逐节点量 `getComputedStyle`）。
起点是 2026-12-14 的 13px 94 处、12px 52 处、11px 8 处。最后收尾的两处是全产品共用的规则，各页够不着，所以拖到了通查：

- `tokens.css` 的 `.eyebrow` 原来是 12px，被 7 个组件继承。第 1、2、3 次声称「本页 14px 以下清零」时都漏了它——那几轮量的是组件自己的 `font-size` 声明，**没有量继承来的那一层**。量字号要量算出来的值，不要量源码里写了几条。
- 食材库、食材挑选、分类管理、价格页还剩 24 处 13px / 12px，一次提到 14px。

⚠️ 唯一还留着 13px 的是 `IntakeLedger.vue`（财务表格，2026-12-13 下架，代码留着但没有任何地方挂载它）。它不在屏幕上，所以没改——哪天重新挂上去，先把它的字号提上来。

## Layout

- 桌面：左边是固定的深绿侧栏（216px），右边内容最宽 1440px，内边距 24px 32px 48px。填表页取消宽度上限，内边距收紧为 12px 20px，好让原件和表单并排放。
- 窄屏（宽度 < 900px，或宽度 < 1200px 的竖屏或触屏设备）：侧栏变成底部固定栏，内容内边距 12px 16px，底部为底栏留出空间。
- 间距没有统一的刻度，常见值是 8、12、16、24px。

## Elevation & Depth

基本是平面，层次靠细边框和浅色底来区分。阴影只用于浮在页面上方的东西：

- **对话框**：`0 18px 50px rgb(23 59 46 / 18%)`
- **浮动面板 / 拖拽中的卡片**：`0 8px 22px #173b2e26`
- **底栏**：`0 -4px 18px #153b2b24`

遮罩统一用深绿半透明 (rgb(23 59 46 / 45%))。

## Shapes

圆角不大：按钮 8px，输入框 7px，卡片 10px，对话框 12px。例外是单据库的文件类型卡片：它们特意用不同的圆角来区分类型，PDF 有折角、文件夹有凸起的页签、照片的圆角最大。

## Components

### Buttons
朴素、可靠，最小 44×44px。
- **主按钮**：账本绿底、白字，按下时变深。一个区域只放一个主按钮。
- **次按钮**：白底、墨绿字、细线边框。
- **文字按钮**：没有边框，绿字，用于次要操作。
- **删除按钮**：红底白字，只用于会删除或清空数据的操作。
- **不可用**：底 #eef1ec、字 #5c6b61、边框 #c6d2c8（约 4.9:1），**不用透明度**。
  ⚠️ 2026-12-19 改：原来写的是「透明度降到 0.54」，当初假设的是绿底白字。实际底下还压着 uni-app 自己那套 disabled 灰化（`#f7f7f7` 底、`rgb(0 0 0 / 30%)` 字），两层相乘合成出 `#d3d3d3` 压 `#fafafa`——**实测 1.45:1**，受害的全是各页最重要的那个按钮（「开始填表」「确认完成所有填写」「保存并看下一张」「下载所选（0）」），看上去像空框。规则在 `tokens.css` 的 `.ui-button[disabled]`。
  ⚠️ **不可用的删除按钮也是这个灰**，不再是红的：红色说的是「按下去会丢东西」，而它按不下去。
  如果是因为条件不满足才不能点，要在按钮旁边写出原因，因为手机上没有悬停提示。
- **焦点**：3px 黄色描边，向外偏 2px。

### Inputs
白底，边框 #aebeb3，圆角 7px，最小高度 44px。不可用时底色变成 #f4f6f2。日期统一用「年 - 月 - 日」三个固定格子的控件。

### Chips（状态标记）
- **已确认**：账本绿实心底、白字。
- **系统建议**：白底、虚线边框、淡墨字，并写出依据。
- **缺日期 / 缺供应商**：待核黄。
- **填表中**：填表蓝。

### Cards
白底、细线边框、圆角 10px，不嵌套卡片。单据库的单据卡片按文件类型使用不同的外形和颜色（见 Colors）。

### Navigation
桌面是深绿侧栏，选中项为浅底深绿字；窄屏是底栏，只有「单据库」和「食材」两项。

### Dialogs
H5 上的 `uni.showModal` 统一改成工作台的样式：白色卡片、左对齐标题、按钮在右侧，主操作按钮用浅绿底。

## Do's and Don'ts

### Do:
- **Do** 每个区域只放一个账本绿的主按钮，其余用次按钮或文字按钮。
- **Do** 写明状态的依据（例如「纸面读出」「与历史写法相近」），不要只说「未知」。
- **Do** 新增颜色前先看 `frontend/src/shared/styles/tokens.css`。待核黄 (#fff5e9 / #704007) 现在还是写死在各组件里的值，改到哪一页时就把这一页的换成变量。
- **Do** 每次改完，在 1440px 和 1280px 宽度下截图核对。

### Don't:
- **Don't** 用 14px 以下的字（见 The 不小于 14px Rule）。
- **Don't** 给什么都不丢的操作用红色（归档、移回待整理）。
- **Don't** 把红色按钮的轻重定死成一种写法（见 The 轻重跟着邻居走 Rule）。
- **Don't** 只靠颜色或悬停提示传达信息。
- **Don't** 加装饰性的渐变、动画或卡片阴影；阴影只给浮层。
- **Don't** 把内部用语写进界面：OCR、批次、收口、映射、坐标（见 PRODUCT.md 的界面术语）。
- **Don't** 用 frontend-design 那种追求辨识度的视觉方向重做这个工具。这里要的是熟悉、可靠。
