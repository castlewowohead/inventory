<script setup lang="ts">
/**
 * 单据库：一张发票一张卡片。
 *
 * 两条口径（docs/multifiles.md 第 12 节）：
 *
 * 1. **一张发票是一条记录**，不是「一次录入是一条记录」。一次传进来二十张单据就
 *    是二十条。整理批次只是上传时的容器，整理完就没有分组意义了——同一批里混着
 *    好几天、好几家。
 * 2. **两个页签回答两个不同的问题，所以排序和筛选都不一样。**「待处理」是待办
 *    清单：刚录进来的在最前，不分类、不筛，因为还没做完的东西本来就该按「什么时候
 *    进来的」排队。「已完成」是翻历史：那时才需要按采购日期排、按时间范围找。
 */
import { computed, nextTick, onMounted, onUnmounted, ref } from 'vue'
import { deleteIntakeBatch, errorMessage, exportSelectedInvoices, getIntakeItems, getInvoiceMonths, getInvoices, getUnfinishedIntake, updateInvoice, voidInvoice, type Invoice, type InvoiceMonth, type InvoiceSource, type IntakeBatch, type IntakeBatchFile } from '../../shared/api'
import { formatLocalClock } from '../../shared/format'
import { createDialogFocus } from '../../shared/platform/dialogFocus'
import { confirmLeave } from '../../shared/platform/leaveGuard'
import { hasSeparateCameraEntry } from '../../shared/platform/filePicker'
import { downloadAttachment } from '../../shared/platform/download'
import DateFieldInput from './DateFieldInput.vue'
import InvoiceIconPreview from './InvoiceIconPreview.vue'
import { invoiceIconKind } from './invoiceIcon'
import SpreadsheetImport from './SpreadsheetImport.vue'
import { isCalendarDay, rangeLabel, rangeQuery } from './invoiceRange'
import { t, type DictKey } from '../../shared/i18n'

const emit = defineEmits<{
  open: [id: number]; openBatch: [id: number]; openOrganize: [id: number]; upload: []; shoot: []
}>()
/**
 * U08：能拍照的设备上，顶部的上传入口是「拍照」+「选择文件」两个并排的按钮。
 * 判据与首页、批次页共用 `hasSeparateCameraEntry()`——那几处必须长得一样。
 */
const cameraEntry = ref(false)
function syncCameraEntry() { cameraEntry.value = hasSeparateCameraEntry() }
const selected = ref<'pending' | 'completed'>('pending')
const items = ref<Invoice[]>([])
/**
 * U10：没做完的上传任务在「待处理」里是**文件夹卡片**，一次上传一张。
 *
 * U05 把 73 张纸换成一条横幅、U06 把清单搬去侧栏「接着整理」，两步都成立，但它们
 * 把「没做完的东西」放在了两个地方：横幅在单据库，清单在另一个栏目。现在只有一个
 * 地方——待处理里，纸和单据并排，但**粒度不同**：一张纸不单独出现，整整一次上传
 * 任务才是一张卡。
 *
 * ⚠️ **文件夹是最小单位，不能在这一页往下拆。** 删一份文件要去它的上传页，删一页
 * 要去整理页。这一页只给「整个任务都不要了」那一下——`docs/multifiles.md` 第 12 节
 * 否掉的是「把 73 张纸铺进账目表」，不是「让它们找得回来」。
 *
 * ⚠️ 卡上的数是**这一批还没走完的项**（`unfinished_item_count`，含填表中），与
 * 「还没开始填表」（`item_total`）不是同一个口径。横幅没了之后只剩前者，两个数
 * 对不上的问题也就跟着没了。
 */
const batches = ref<IntakeBatch[]>([])
const batchTotal = ref(0)
const batchLimit = ref(20)
/** 「加载更多任务」自己的忙与错，不把整个单据库换成一个错误页。 */
const moreBusy = ref(false)
const moreError = ref('')
/** 「删除整个任务」：问一次，删完把结果留在卡片上方。 */
const deleteAsk = ref<IntakeBatch | null>(null)
const batchDeleting = ref(false)
const batchDeleteError = ref('')
const batchNotice = ref('')
const months = ref<InvoiceMonth[]>([])
const sources = ref<InvoiceSource[]>([])
const activeMonth = ref('')
const total = ref(0)
const offset = ref(0)
const limit = 20
const state = ref<'loading' | 'ready' | 'error'>('loading')
/** 已经画出来之后的那几次重取：卡片留在原地，只在上面标一句「正在更新…」。 */
const refreshing = ref(false)
const importing = ref(false)
/** 正在删的那张单据，用来禁掉它自己的按钮。 */
const deletingId = ref<number | null>(null)
/** 删除失败的原因，按单据 id 放，这样只显示在那一张卡上。 */
const deleteError = ref<Record<number, string>>({})
const renamingId = ref<number | null>(null)
const renameText = ref('')
const renamingBusy = ref(false)
const renameError = ref('')
const exportMode = ref(false)
/** 「导出单据」只开格式对话框，不展开导入面板（2026-12-14 用户拍板拆按钮；2026-12-17 按用户反馈由「导出清单」改名）。 */
const exportPicker = ref(false)
const exportFormat = ref<'csv' | 'xlsx'>('xlsx')
const selectedInvoiceIds = ref<number[]>([])
const exporting = ref(false)
const exportError = ref('')
/**
 * 下载成功之后留在栏上的那句话。
 *
 * ⚠️ 原来 `downloadSelected` 一成功就调 `cancelExport()`：导出栏、「已选 N 张」和
 * 17 个勾选框在同一帧消失，页面上没有任何东西说刚才发生过什么——没有文件名，没有
 * 张数。对一个月来一次、浏览器又自动存下载的人，这和「它取消了」没有区别。
 */
const exportDone = ref('')
/** 服务端一次最多导出这么多张（`export_selected_invoices`），不是界面自己定的。 */
const EXPORT_MAX = 200
/** 列表接口单页上限 100（`MAX_LIMIT`），整段超过这个数就分几次取。 */
const PICK_CHUNK = 100
/**
 * 「全选」拿回来的那一段的 id，按分段 key 存。
 *
 * ⚠️ 不能只勾当前这一页：一个月经常跨好几页，勾完页面上看得见的那几张就下载，
 * 导出的是「这个月的一部分」而它看起来像整个月——账上这种错最难发现。所以全选
 * 按时间轴那一段的 `offset` / `count` 去服务端把整段取回来。
 */
const groupIds = ref<Record<string, number[]>>({})
/** 正在取哪一段（按钮上显示「正在选…」）。 */
const groupBusy = ref('')
/**
 * 见过的每一张单据的「身份证」，按 id 存（2026-12-17 加）。
 *
 * ⚠️ 勾选是**跨页、跨筛选**活着的（`selectedInvoiceIds` 从不因为换一页就清空，
 * 「全选本月」更是直接去服务端取别的页），而 `items` 只有当前这一页。于是任何
 * 「对勾选了的东西说句话」的功能，只要去 `items` 里找，就会在换一页或换一个筛选
 * 之后找不到自己刚才勾的那些——重复提示因此会凭空消失，「看看选了哪些」更是
 * 一行都列不出来。
 *
 * 所以每次拿到单据就把这几个字段记下来，**只记导出这件事要用的那几项**，不留整个
 * `Invoice`（里面还挂着 lines，勾 200 张就是 200 份行明细）。
 */
type RowStub = Pick<Invoice, 'id' | 'invoice_date' | 'invoice_total' | 'currency' | 'source_name'>
const knownRows = ref<Record<number, RowStub>>({})
function rememberRows(rows: RowStub[]) {
  const next = { ...knownRows.value }
  for (const row of rows) {
    next[row.id] = {
      id: row.id, invoice_date: row.invoice_date, invoice_total: row.invoice_total,
      currency: row.currency, source_name: row.source_name,
    }
  }
  knownRows.value = next
}
/** 勾选清单是否展开（F5）。 */
const pickedOpen = ref(false)
/** 这份缓存是按哪一套筛选/排序取的；换了就作废。 */
let groupQueryKey = ''

// --- 「已完成」页签的排序与筛选 ----------------------------------------------
type SortKey = 'invoice_date' | 'created_at'
const SORT_KEYS = ['invoice_date', 'created_at'] as const
/**
 * ⚠️ 2026-12-16：「按**收据**日期排序」改成「按**单据**日期排序」（用户拍板）。
 * PRODUCT.md 术语表 2026-12-14 已经用 **单据** 取代 发票 / 收据 / 草稿，而同一屏
 * 三行之下的筛选说明写的就是「按单据上的采购日期筛」——一个东西两个名字，相距
 * 200px。这一条推翻了 `frontend/README.md`「已完成是翻历史」里记的旧标签，README
 * 已同步。
 */
const SORT_KEY_LABEL: Record<SortKey, DictKey> = {
  invoice_date: 'invoices.list.sortByInvoiceDate',
  created_at: 'invoices.list.sortByCreatedAt',
}
const sortKey = ref<SortKey>('invoice_date')
const selectedSource = ref('')
const selectedSourceName = ref('')
const sortMenuOpen = ref(false)
/** 时间范围面板是否展开。范围本身存在 rangeFrom / rangeTo 里。 */
const rangeOpen = ref(false)
const rangeFrom = ref('')
const rangeTo = ref('')
let requestSequence = 0
let monthJumpLockUntil = 0

/**
 * **现在画在页面上的这批卡片是按哪套口径取回来的**，跟着 `items` 一起换
 * （2026-12-15 修）。
 *
 * ⚠️ 分段口径必须跟着**数据**走，不能跟着页签走。`selected` 是点下去那一刻就翻的，
 * 而 `items` 要等请求回来才换，中间这一段时间里页面上还是上一批卡片——拿「已完成」
 * 的口径（按采购日期分月）去分「待处理」那批（按录入时间排序）的卡片，同一个月份
 * 会在列表里出现好几段，`pageMonths` 只跟**相邻**的那一段合并，于是 `v-for` 拿到
 * 重复的 `key`。Vue 带着重复 key 打补丁会留下再也回收不掉的旧节点：实测点一次
 * 「已完成」，17 张单据画成 29 张（6 月那一段出现三次），来回切几次变成 41 张，
 * 控制台一路 `Duplicate keys found during update`。一个记账工具把 17 张显示成 29 张，
 * 比任何排版问题都严重。
 *
 * 所以渲染侧（分段、时间轴、全选按钮上的字）一律读这里，**查询侧**（`buildQuery` /
 * `buildMonthQuery` / 工具栏显不显示）仍读 `selected` 和 `sortKey`——那是「下一次要
 * 取什么」，本来就该当场就变。
 */
const shown = ref<{ tab: 'pending' | 'completed'; sort: SortKey; source: string }>({ tab: 'pending', sort: 'invoice_date', source: '' })

/** 筛选和排序只在「已完成」里出现，见组件顶部第 2 条。 */
const showFilters = computed(() => selected.value === 'completed')
/** 连不上后端：上传入口要暗下去，不能让人拍完照才撞上失败。 */
const offline = computed(() => state.value === 'error')
const rangeActive = computed(() => isCalendarDay(rangeFrom.value) || isCalendarDay(rangeTo.value))
const rangeText = computed(() => rangeLabel(
  isCalendarDay(rangeFrom.value) ? rangeFrom.value : '',
  isCalendarDay(rangeTo.value) ? rangeTo.value : '',
))
/**
 * 筛完一张都没有时说的那句话。
 *
 * ⚠️ 原来是 `{{ rangeText }}{{ sourceName }}没有已完成单据。` 两段直接相连，时间
 * 范围和供应商之间一个标点都没有：「2026年12月1日 起GRAND ADVANCE TRADING INC.
 * 没有已完成单据。」
 */
const emptyFilterText = computed(() => {
  const when = rangeActive.value ? rangeText.value : ''
  const who = selectedSource.value ? (selectedSourceName.value || t('invoices.list.sourceThisOne')) : ''
  if (when && who) return t('invoices.list.emptyFilteredWhenWho', { when, who })
  if (who) return t('invoices.list.emptyFilteredWho', { who })
  if (when) return t('invoices.list.emptyFilteredWhen', { when })
  return t('invoices.list.emptyFilteredNone')
})
const pageLabel = computed(() => total.value === 0
  ? t('invoices.list.pageRangeEmpty')
  : t('invoices.list.pageRange', {
    from: offset.value + 1,
    to: Math.min(offset.value + items.value.length, total.value),
    total: total.value
  }))
/**
 * 状态标记上的字（2026-12-14 用户拍板）。
 *
 * 原来写的是「草稿 / 审核中 / 待完成」——术语表里 单据 取代了 草稿、填表 取代了
 * 审核，而「待完成」看不出差在哪一步。后三个状态在待处理页签不出现，按原样留着。
 */
const STATUS_KEY: Record<Invoice['status'], DictKey> = {
  draft: 'invoices.list.statusDraft', in_review: 'invoices.list.statusInReview',
  ready_to_complete: 'invoices.list.statusReadyToComplete',
  completed: 'invoices.list.statusCompleted',
  voided: 'invoices.list.statusVoided', not_purchase: 'invoices.list.statusNotPurchase'
}
/**
 * 标记的颜色按 DESIGN.md 的那套走：黄 = 缺东西要人看，蓝 = 正在填表，绿 = 填完了。
 * 原来六种状态共用一个黄，一张动过的单据和一张没碰过的长得一模一样。
 */
const statusKind: Record<Invoice['status'], string> = {
  draft: 'todo', in_review: 'filling', ready_to_complete: 'done', completed: 'done',
  voided: 'muted', not_purchase: 'muted'
}
/**
 * 卡片上那个绿色主按钮的字。建好还没动过的写「开始填表」，动过的写「继续填表」
 * （2026-12-14 用户拍板）。原来这里写的是「查看详情」——点下去进的是填表页，
 * 「详情」让人以为只是去看一眼。
 *
 * ⚠️ **已入库的那张写「查看单据」**（2026-12-15 用户点名的缺陷）。这里原来只分
 * 「草稿」和「不是草稿」两种，于是「已完成」页签上每张卡都写着「继续填表」——
 * 而点下去 `InvoiceDetail` 对 `completed` 渲染的是**采购回执**（`CompletedInvoiceView`，
 * 只读的入库结果），根本没有表可填。按钮说的事和落地的页对不上，是这一页最容易
 * 让人以为「入库没成」的一处。`aria-label` 用的是同一个函数，读屏也跟着一起改。
 *
 * 「查看单据」不是新词：整理页的已完成卡片（`IntakeCard.vue`）、整理页卡片菜单
 * （`IntakeOrganizer.vue`）、回执上的重复单据链接用的都是这四个字。
 */
function primaryLabel(invoice: Invoice): string {
  // ⚠️ 「不是进货单」那张也写「查看单据」（2026-12-16 用户拍板，第 6 次卡片里
  // 留着的两处边角之一）。它确实落在填表页，所以按钮不算指错路，但 `InvoiceDetail`
  // 对 `not_purchase` 渲染的是归档横幅、`canManage` 为 false——表是锁住的，没有
  // 「继续填」这回事。卡片右上角的标记写着「不是进货单」，按钮却叫人接着填，
  // 读起来是两件事。
  if (invoice.status === 'completed' || invoice.status === 'not_purchase') return t('invoices.list.openInvoice')
  return t(invoice.status === 'draft' ? 'invoices.list.startFilling' : 'invoices.list.keepFilling')
}

/** 这张单据落在时间轴的哪一段。 */
function groupOf(invoice: Invoice): string {
  const value = shown.value.tab === 'completed' && shown.value.sort === 'invoice_date'
    ? invoice.invoice_date : invoice.uploaded_at
  return value?.slice(0, 7) || 'undated'
}
/** 分段标题上的月份。 */
function groupLabel(key: string): string {
  if (key === 'undated') return t('invoices.list.groupUndated')
  const [year, month] = key.split('-')
  return t('invoices.list.groupMonth', { year, month: Number(month), mm: month })
}
/**
 * 分段标题右边那个数：「2026 年 9 月 · 6 张」。
 *
 * 数字早就在 `months[].count` 里了，原来只出现在时间轴刻度的 `title` 里——触屏上
 * 看不到，读屏也读不到。
 */
function groupCount(key: string): number | null {
  return months.value.find((month) => month.key === key)?.count ?? null
}
/**
 * 时间轴：**一次只摊开一年，别的年份各收成一行**（2026-12-19 用户提的跨年问题）。
 *
 * 问题是这样的：轨道只有 116px，减去刻度线和间距只剩约 70px，而「2026 年 11 月」
 * 要 85px，所以年份只写在每一年**第一个**刻度上，其余只写月份。一年之内这样没问题；
 * 一旦库里跨了年，轨道上就会出现两个「1 月」，要分清哪个是哪年只能顺着轨道往上找
 * 最近的那个带年份的刻度——而轨道本身是会滚的，往上找的那一行可能已经滚出去了。
 *
 * 现在：**摊开的那一年就是你正看着的那一年**（`activeMonth` 所在的年），它的月份
 * 一条条列出来；其余年份每年只占一行，写着年份。点那一行就跳到那一年最近的一个月，
 * `activeMonth` 跟着变，于是那一年摊开、原来那年收起。滚动看到另一年时也会自己换，
 * 因为 `activeMonth` 本来就跟着滚动走。
 *
 * ⚠️ 只有一年时一条收起来的行都不会出现，和原来一模一样。
 * ⚠️ 摊开那一年的第一个刻度仍然带年份（「2027 年 3 月」），否则底下那串光秃秃的
 * 「2 月」「1 月」还是不知道是哪一年——收起来的行只说明「还有别的年份」，没说
 * 摊开的是哪一年。
 */
const activeRailYear = computed(() => {
  const active = activeMonth.value
  if (active && active !== 'undated') return active.slice(0, 4)
  // 还没滚过（或停在「日期待填」那一段）时，摊开最近的那一年。
  return months.value.find((month) => month.key !== 'undated')?.key.slice(0, 4) ?? ''
})

interface RailRow {
  /** `month` 是某一个月的刻度，`year` 是收起来的一整年。 */
  kind: 'month' | 'year'
  /** `v-for` 的 key，也是判「当前在不在这一行上」的依据。 */
  id: string
  label: string
  /** 点下去跳到哪个月；收起来的那一行跳到那一年最近的一个月。 */
  target: InvoiceMonth
  /** 这一行代表几张单据：月份行就是它自己，年份行是那一年的合计。 */
  count: number
  spoken: string
}

const railRows = computed<RailRow[]>(() => {
  const rows: RailRow[] = []
  const year = activeRailYear.value
  let openedYear = false
  for (const month of months.value) {
    if (month.key === 'undated') {
      rows.push({ kind: 'month', id: 'undated', label: t('invoices.list.railUndated'), target: month, count: month.count,
        spoken: t('invoices.list.railSpokenUndated', { n: month.count }) })
      continue
    }
    const rowYear = month.key.slice(0, 4)
    if (rowYear === year) {
      // 摊开的这一年：第一条带年份，其余只写月份。
      rows.push({
        kind: 'month', id: month.key,
        label: t(openedYear ? 'invoices.list.railMonth' : 'invoices.list.railYearMonth', {
          year: rowYear, month: Number(month.key.slice(5)), mm: month.key.slice(5)
        }),
        target: month, count: month.count,
        spoken: t('invoices.list.railSpokenMonth', { label: groupLabel(month.key), n: month.count }),
      })
      openedYear = true
      continue
    }
    // 收起来的年份：`months` 是按月份倒序来的，所以同一年必然连在一起，
    // 碰到第一条时建行，后面同年的并进去。
    const last = rows[rows.length - 1]
    if (last?.kind === 'year' && last.id === rowYear) {
      last.count += month.count
      last.spoken = t('invoices.list.railSpokenYear', { year: rowYear, n: last.count })
      continue
    }
    rows.push({
      kind: 'year', id: rowYear, label: t('invoices.list.railYear', { year: rowYear }), target: month, count: month.count,
      spoken: t('invoices.list.railSpokenYear', { year: rowYear, n: month.count }),
    })
  }
  return rows
})
/**
 * 按月份分段只留给「已完成」（2026-12-14 用户拍板，推翻 F04 里「待处理按录入月份
 * 分段」那一条，README 已同步）。
 *
 * ⚠️ 待处理分的是**录入月份**，而卡片右上角那个大字是**单据上的采购日期**，于是
 * 页面上出现「2026 年 12 月」底下三张卡写着 9 月、10 月。一个记账的工具，自己的
 * 分组和自己显示的日期对不上，员工只会以为系统算错了。待处理是待办清单，本来也
 * 不需要按月翻——它改成一个区，标题直接报还剩多少。
 */
const showMonthGroups = computed(() => shown.value.tab === 'completed')
/**
 * 右侧时间轴跟着分段走：待处理只有一段，一根孤零零的刻度白占一条版面。
 *
 * ⚠️ **一段也不画**（2026-12-16 补，第 1 次 critique 的 F34 当时只在待处理那边
 * 用「整个删掉」绕过去了）。已完成这边筛到单一供应商或单一月份时照样会剩一根刻度
 * ——实测筛 MEAT CENTER 之后，116px 的一整列就为一条灰杠留着，而它按下去什么都
 * 不会变，正是第 1 次否掉的那种控件。
 */
const showMonthRail = computed(() => showMonthGroups.value && months.value.length > 1)
const pageMonths = computed(() => {
  if (!showMonthGroups.value) {
    return items.value.length ? [{ key: 'pending', label: null, items: items.value }] : []
  }
  const groups: { key: string; items: Invoice[] }[] = []
  for (const invoice of items.value) {
    const key = groupOf(invoice)
    const last = groups[groups.length - 1]
    if (last?.key === key) last.items.push(invoice)
    else groups.push({ key, items: [invoice] })
  }
  return groups
})

// 参数收成 `RowStub`：勾选清单和重复提示读的是 `knownRows` 里的摘要，不是整张
// `Invoice`（`Invoice` 本来就满足这个形状，调用处一个都不用改）。
function totalLabel(invoice: Pick<Invoice, 'invoice_total' | 'currency'>): string {
  if (invoice.invoice_total === null) return ''
  const negative = invoice.invoice_total.startsWith('-')
  const amount = (negative ? invoice.invoice_total.slice(1) : invoice.invoice_total)
    .replace(/\B(?=(\d{3})+(?!\d))/g, ',')
  const sign = negative ? '−' : ''
  if (invoice.currency === 'USD') return `${sign}$${amount}`
  if (invoice.currency === 'CNY') return `${sign}¥${amount}`
  return `${sign}${invoice.currency ? `${invoice.currency} ` : ''}${amount}`
}
/**
 * 没填币种的那张要说出来。
 *
 * ⚠️ `totalLabel` 在 `currency` 为 null 时落到一个**裸数字**。实测库里就有一张：
 * 一列 `$` 开头的金额中间夹着「总金额 2,483.41」，字重字号完全一样，看上去只是
 * 一个更大的数——而它已经入库了，接下来要进导出给记账员的那张表。产品第一原则
 * 是不出错账，缺的东西就得看起来是缺的（PRODUCT.md：不猜，也不伪装）。
 */
function missingCurrency(invoice: Invoice): boolean {
  return invoice.invoice_total !== null && !invoice.currency
}

/**
 * 「同一天、同一个金额」的那几组（2026-12-16 用户拍板加的提示）。
 *
 * ⚠️ **只提示，不拦截，也不合并任何记录。** 实测用户库里 17 张已完成单据有五对
 * 同日期同金额（2026-11-03 $787.60、2026-10-13 $480.00、2026-09-21 $118.99、
 * 2026-09-05 $554.00、2026-06-03 $885.00），九月的「全选本月」会把两对一起勾上，
 * 而这块屏幕的活就是把数字交给记账员——产品第一原则是不出错账，一张纸记两遍是
 * 账上最难发现的那种错。
 *
 * ⚠️ 判据是 **日期 + 金额 + 币种**，不带供应商：那五对里有三对的供应商名写法本来
 * 就不一样（`galaxy global` / `Galaxy Global international`），按名字配反而漏掉。
 * 代价是两家真不同的供应商同一天开出同样金额时也会被点一下——所以话只说「同一天、
 * 同一个金额」这个事实，不替人断定它们是同一张。
 *
 * ⚠️ **卡片上那枚标签只看现在这一页**（`duplicateKeys` 读的是 `items`）：它说的是
 * 「你眼前这批里有两张长得一样」，换一页就该重算。导出栏上那条提示不一样，它算的是
 * **勾选集合本身**（`knownRows`），跨页、换筛选都不会丢——见 `duplicateNotice`。
 */
function duplicateKey(invoice: Pick<Invoice, 'invoice_date' | 'invoice_total' | 'currency'>): string | null {
  if (!invoice.invoice_date || invoice.invoice_total === null) return null
  return `${invoice.invoice_date}|${invoice.invoice_total}|${invoice.currency ?? ''}`
}
const duplicateKeys = computed(() => {
  const seen = new Map<string, number>()
  for (const invoice of items.value) {
    const key = duplicateKey(invoice)
    if (key) seen.set(key, (seen.get(key) ?? 0) + 1)
  }
  return new Set([...seen].filter(([, count]) => count > 1).map(([key]) => key))
})
function looksDuplicated(invoice: Invoice): boolean {
  const key = duplicateKey(invoice)
  return key !== null && duplicateKeys.value.has(key)
}
/**
 * 这次勾了哪些（按单据日期倒序）。F5：导出栏原来只报一个数字，勾了 23 张之后
 * 没有任何办法知道是哪 23 张——尤其是「全选本月」勾进来的那些根本不在这一页上。
 */
const pickedRows = computed<RowStub[]>(() => selectedInvoiceIds.value
  .map((id) => knownRows.value[id])
  .filter((row): row is RowStub => row !== undefined)
  .sort((a, b) => (b.invoice_date ?? '').localeCompare(a.invoice_date ?? '')))

/**
 * 勾选里撞上这种组合时，在导出栏上说出来，并把那几组点名。
 *
 * ⚠️ **算的是勾选集合本身，不是当前这一页**（2026-12-17 修）。原来它从 `items`
 * 里挑出「既被勾上、又在本页有重复」的那些——两个前提都绑在当前这一页上，于是：
 * 勾完九月那两对（提示出现），翻到下一页或者换个供应商筛一下，提示整条消失，
 * 而那几张**还在勾选里，还会被导出去**。一个说「先确认不是同一张纸记了两遍」的
 * 提示，在人去确认的过程中自己不见了。
 *
 * 换成 `knownRows` 之后还顺带修好了跨页的情况：九月第 1 页一张、第 2 页一张的
 * 同额单据，以前永远凑不成一组，现在凑得成。
 */
const duplicateNotice = computed(() => {
  if (!exportMode.value || !selectedInvoiceIds.value.length) return ''
  const groups = new Map<string, RowStub[]>()
  for (const row of pickedRows.value) {
    const key = duplicateKey(row)
    if (!key) continue
    groups.set(key, [...(groups.get(key) ?? []), row])
  }
  const hits = [...groups.values()].filter((group) => group.length > 1)
  if (!hits.length) return ''
  const named = hits.map((group) => `${group[0]!.invoice_date} ${totalLabel(group[0]!)}`)
    .join(t('invoices.board.readingJoin'))
  return t('invoices.list.duplicateWarning', { n: hits.length, named })
})

/**
 * 列表查询。`offset` / `limit` 单拿出来，是因为「全选这一段」要用**同一套筛选和
 * 排序**去取别的一页——时间轴给的 `offset` / `count` 只有在同序同筛时才对得上。
 */
function buildSliceQuery(sliceOffset: number, sliceLimit: number): string {
  const base = `?completed=${selected.value === 'completed'}&limit=${sliceLimit}&offset=${sliceOffset}`
  if (!showFilters.value) return `${base}&order=created_at`
  return `${base}&order=${sortKey.value}` + rangeQuery(rangeFrom.value, rangeTo.value)
    + (selectedSource.value ? `&source=${encodeURIComponent(selectedSource.value)}` : '')
}

function buildQuery(): string {
  return buildSliceQuery(offset.value, limit)
}

function buildMonthQuery(): string {
  const base = `?completed=${selected.value === 'completed'}&order=${showFilters.value ? sortKey.value : 'created_at'}`
  return showFilters.value ? base + rangeQuery(rangeFrom.value, rangeTo.value)
    + (selectedSource.value ? `&source=${encodeURIComponent(selectedSource.value)}` : '') : base
}

/**
 * 重新取一遍。
 *
 * ⚠️ **只有第一次才把整页变空**（2026-12-14）。原来每次 `load()` 都把 `state`
 * 推回 `loading`，于是切页签、翻页、删完、改完名字都会让已经画出来的卡片整片消失，
 * 只剩一句「正在加载单据…」——在慢一点的网络上这看起来就是卡死了，也和
 * 「先让人开工，慢的事情放到后台」那条原则反着来。后面几次改成在原地标一个
 * `refreshing`，卡片留在页面上。
 */
async function load() {
  const sequence = ++requestSequence
  // 这一趟是按哪套口径取的。回来之后和 `items` 一起落到 `shown` 上，渲染侧才不会
  // 拿新口径去分老数据（见 `shown` 上的说明）。
  const asked: { tab: 'pending' | 'completed'; sort: SortKey; source: string } = {
    tab: selected.value, sort: sortKey.value, source: selectedSource.value,
  }
  if (state.value === 'ready') refreshing.value = true
  else state.value = 'loading'
  // 换了页签、排序或时间范围，分段就不是原来那几段了，缓存作废。翻页不作废：
  // 同一套筛选下，一段的 offset / count 不会因为在看第几页而变。
  const queryKey = buildMonthQuery()
  if (queryKey !== groupQueryKey) { groupQueryKey = queryKey; groupIds.value = {} }
  try {
    const [page, index, intake] = await Promise.all([
      getInvoices(buildQuery()), getInvoiceMonths(buildMonthQuery()),
      selected.value === 'pending' ? getUnfinishedIntake() : Promise.resolve(null),
    ])
    if (sequence !== requestSequence) return
    // ⚠️ 口径先于数据落下：`activeMonth` 下面就要用 `groupOf`，它读的是 `shown`。
    shown.value = asked
    items.value = page.items
    // 勾选活得比「这一页」久，所以见过的单据要记下摘要（见 `knownRows`）。
    rememberRows(page.items)
    batches.value = intake ? intake.batches : []
    batchTotal.value = intake ? intake.batch_total : 0
    batchLimit.value = intake ? intake.limit : 20
    moreError.value = ''
    months.value = index.months
    sources.value = index.sources
    activeMonth.value = page.items.length ? groupOf(page.items[0]!) : ''
    total.value = page.total
    state.value = 'ready'
    refreshing.value = false
    loadBatchPreviews()
  } catch (error) {
    if (sequence !== requestSequence) return
    shown.value = asked
    items.value = []
    batches.value = []
    batchTotal.value = 0
    months.value = []
    sources.value = []
    state.value = 'error'
    refreshing.value = false
  }
}

/**
 * 文件夹卡上那两张原件缩略图（2026-12-14 用户拍板）。
 *
 * ⚠️ **一张卡最多两张**。这张卡回答的是「这叠是哪一叠」，不是把纸铺开——
 * `docs/multifiles.md` 第 12 节否掉的是后者，一次上传仍然只有一张卡。两张之外
 * 还有多少，卡片下面那行数字说了。
 *
 * ⚠️ 原件是整份下载再在前端裁剪的（和单据卡一样），所以这里只取每批前两页，
 * 真正的下载由 `InvoiceIconPreview` 滚到可见范围才发起。
 */
const batchPreviews = ref<Record<number, { batchId: number; itemId: number; name: string; pageNo: number | null }[]>>({})
/**
 * 缩略图晚一步再挂。
 *
 * 一份原件 600KB 上下，整份下载完还要在主线程上解码、裁剪（实测本地 fixture 单张
 * ~600KB、一批 4.5MB）。文件夹卡排在单据卡前面，不让它先抢——单据卡上的图是干活
 * 要看的，文件夹卡上的图只是帮人认出「这叠是哪一叠」。PRODUCT.md 原则 5：先让人
 * 开工，慢的事情放到后台。
 */
const previewsReady = ref(false)
function loadBatchPreviews() {
  if (!previewsReady.value) setTimeout(() => { previewsReady.value = true }, 700)
  for (const batch of batches.value) {
    if (batchPreviews.value[batch.id] || !batch.item_count) continue
    batchPreviews.value[batch.id] = []
    void getIntakeItems(batch.id, 2, 0)
      .then((page) => {
        batchPreviews.value[batch.id] = page.items.map((item) => ({
          batchId: batch.id, itemId: item.id, name: item.original_name, pageNo: item.page_no,
        }))
      })
      // 读不到就还是那个数字样式，不在卡上多写一句话：缩略图是锦上添花。
      .catch(() => { batchPreviews.value[batch.id] = [] })
  }
}

// --- U10 文件夹卡片：一次上传任务一张 ----------------------------------------

const failedFiles = (batch: IntakeBatch): IntakeBatchFile[] =>
  batch.files.filter((file) => file.status === 'failed')

/**
 * 卡片的标题：一个文件就写它的名字，多个就写个数。
 *
 * ⚠️ 一份文件的名字比「1 个文件」有用得多——人找的是「那张 TangFa 的单」，不是
 * 「那个有一个文件的任务」。十八个名字挤在一张卡上就谁也读不出来，所以多文件写数，
 * 具体名单在它自己的上传页上。
 */
function batchLabel(batch: IntakeBatch): string {
  if (!batch.files.length) return t('invoices.list.folderNoFiles')
  if (batch.files.length === 1) return batch.files[0]!.original_name
  const clock = formatLocalClock(batch.created_at)
  return clock ? t('invoices.list.folderUploadedAt', { clock })
    : t('invoices.list.folderFileCount', { n: batch.files.length })
}

/**
 * 三种状态，失败压过另外两种：炸了的文件是这张卡最该先被看见的事。
 *
 * ⚠️ 「已收口」是术语表的禁用词，2026-12-14 换成「已传完」；「进行中」换成
 * 「还没整理完」——绿色的「进行中」会被当成「电脑在忙，等着就行」，而它的意思
 * 恰恰是「这堆还得你来做」。
 */
function batchStatusLabel(batch: IntakeBatch): string {
  if (failedFiles(batch).length) return t('invoices.list.folderFileFailed')
  return t(batch.status === 'closed' ? 'invoices.list.folderStatusClosed' : 'invoices.list.folderStatusOpen')
}

/** 文件夹卡的主按钮：说清它要带人去干嘛，不只是「打开」。 */
function batchPrimaryLabel(batch: IntakeBatch): string {
  return batch.unfinished_item_count
    ? t('invoices.list.folderOrganize', { n: batch.unfinished_item_count })
    : t('invoices.list.folderOpen')
}

function batchStatusKind(batch: IntakeBatch): string {
  if (failedFiles(batch).length) return 'failed'
  return batch.status === 'closed' ? 'closed' : 'open'
}

/**
 * 「共 18 张 · 还剩 18 张没做完」
 *
 * ⚠️ 两个数都用「张」：原来写的是「18 项 · 还剩 18 项 · 12-02 10:23 传入」，
 * 单位在同一行里混着「项」和「份文件」，还把传入时刻也塞了进来——传入时刻现在
 * 由卡片标题负责（多文件的任务就以它命名）。
 */
function batchCountLine(batch: IntakeBatch): string {
  return batch.unfinished_item_count
    ? t('invoices.list.folderTotalLeft', {
      total: batch.item_count, left: batch.unfinished_item_count
    })
    : t('invoices.list.folderTotalDone', { total: batch.item_count })
}

/**
 * 这一批里**已经开始填表或已入库**的项数。
 *
 * 取的是每份文件上本来就有的 `handed_off_item_count`（上传页用它把「移除」暗下来），
 * 所以对话框在点之前就知道这一批能不能删，不用再多发一次请求。
 *
 * ⚠️ **不为零就不给删**，只给一条「前往撤销」去整理页（2026-12-06 第四轮反馈）。
 * 服务端那条路仍然是「删其余、留下已填表的」（U07 的 `delete_batch`），但半删出来的
 * 东西要人再去单据那边收尾——与其删一半再写一段话解释剩下什么，不如先把人送到能
 * 撤回填表的那一页。⚠️ 代价：服务端那条半删的分支从这个对话框**到不了了**，它仍由
 * `smoke_update_u07.mjs` 直接打接口守着。
 */
const keptAhead = (batch: IntakeBatch): number =>
  batch.files.reduce((sum, file) => sum + file.handed_off_item_count, 0)

/** 「前往撤销」：去那一批的整理页，「撤回填表」就在那张卡片上。 */
function goUndoBatch() {
  const batch = deleteAsk.value
  if (!batch) return
  deleteAsk.value = null
  batchDeleteError.value = ''
  closeDialogFocus()
  emit('openOrganize', batch.id)
}

/**
 * 删完之后的那句话：「已删 17 项；1 项已经开始填表，它的草稿是单据 #46，要删去那张
 * 单据上删」。
 *
 * ⚠️ 留下来的项**必须点名单据号**。说不出单据号，这一项就变成一个人再也找不回来
 * 的东西——而它恰恰是唯一还连着采购记录的那一项。
 */
function deletedNotice(
  batch: IntakeBatch, result: Awaited<ReturnType<typeof deleteIntakeBatch>>
): string {
  const head = t('invoices.list.deleteBatchDoneHead', {
    what: batchLabel(batch) === t('invoices.list.folderNoFiles')
      ? t('invoices.list.deleteBatchDoneThis')
      : t('invoices.list.deleteBatchDoneNamed', { label: batchLabel(batch) }),
    items: result.removed_item_count
  }) + (result.removed_file_count
    ? t('invoices.list.deleteBatchDoneFiles', { n: result.removed_file_count }) : '')
  if (!result.kept_items.length) return t('invoices.list.deleteBatchDoneEnd', { head })
  const invoiceIds = [...new Set(result.kept_items
    .map((item) => item.invoice_id)
    .filter((invoiceId): invoiceId is number => invoiceId !== null))]
  const one = result.kept_items.length === 1
  const named = invoiceIds.map(invoiceCardName).filter((text) => text !== '')
  const where = named.length
    ? t(named.length === 1 ? 'invoices.list.deleteBatchKeptNamed' : 'invoices.list.deleteBatchKeptNamedMany',
      { named: named.join(t('invoices.card.proposedJoin')) })
    : t(one ? 'invoices.list.deleteBatchKeptOne' : 'invoices.list.deleteBatchKeptMany')
  return t('invoices.list.deleteBatchKeptTail', {
    head, n: result.kept_items.length, where,
    card: t(one ? 'invoices.list.deleteBatchKeptCardOne' : 'invoices.list.deleteBatchKeptCardMany')
  })
}

/**
 * 按卡片上认得出的样子点名一张单据：「WEI MING USA INC（2026-10-13）」。
 *
 * ⚠️ **不印 `invoices.id`**（F04：id 只在 URL、接口和日志里）。原来这句话写的是
 * 「它的草稿是单据 #46」——而 #46 这个号在界面上任何地方都不出现，这一页也没有
 * 搜索框，等于指着一个人永远找不到的东西。
 */
function invoiceCardName(invoiceId: number): string {
  const invoice = items.value.find((row) => row.id === invoiceId)
  if (!invoice) return ''
  const name = invoice.source_name || t('invoices.list.vendorBlank')
  return invoice.invoice_date ? t('invoices.list.keptLabelDated', { name, date: invoice.invoice_date }) : name
}

function askDeleteBatch(batch: IntakeBatch) {
  deleteAsk.value = batch
  batchDeleteError.value = ''
  openDialogFocus()
}

function closeDeleteBatch() {
  if (batchDeleting.value) return
  deleteAsk.value = null
  batchDeleteError.value = ''
  closeDialogFocus()
}

/**
 * 对话框的键盘行为（2026-12-14 用户要求现在就修）。
 *
 * 它本来就写着 `role="dialog" aria-modal="true"`，但焦点从不进去、Esc 关不掉、
 * Tab 会一路走到背后那页上——用键盘的人等于被困在一个看不见的弹层后面。
 *
 * ⚠️ 2026-12-19 第 8 次通查：实现搬进了 `shared/platform/dialogFocus.ts`。这一套
 * 原来在这里和导出对话框里各抄一遍，整理页的 10 张浮层一张都没有；三处现在共用
 * 同一份，行为也就必然一致。
 */
const dialogFocus = createDialogFocus()
function openDialogFocus() {
  dialogFocus.open({ root: '.overlay .sheet', onEscape: closeDeleteBatch })
}
function closeDialogFocus() {
  dialogFocus.close()
}

async function confirmDeleteBatch() {
  const batch = deleteAsk.value
  if (!batch || batchDeleting.value) return
  batchDeleting.value = true
  batchDeleteError.value = ''
  try {
    const result = await deleteIntakeBatch(batch.id)
    // 先取名字再 load()：`invoiceCardName` 要的是删之前那份清单。
    batchNotice.value = deletedNotice(batch, result)
    deleteAsk.value = null
    closeDialogFocus()
    await load()
  } catch (error) {
    batchDeleteError.value = errorMessage(error)
  } finally {
    batchDeleting.value = false
  }
}

/**
 * 一页 20 个任务，剩下的按需取。⚠️ 不能只显示头 20 个就算完——「没做完的找不回来」
 * 正是这一整套要修的那件事。
 */
async function loadMoreBatches() {
  if (moreBusy.value) return
  moreBusy.value = true
  moreError.value = ''
  try {
    const page = await getUnfinishedIntake(batchLimit.value, batches.value.length)
    const seen = new Set(batches.value.map((batch) => batch.id))
    batches.value = [...batches.value, ...page.batches.filter((batch) => !seen.has(batch.id))]
    batchTotal.value = page.batch_total
    loadBatchPreviews()
  } catch (error) { moreError.value = errorMessage(error) }
  finally { moreBusy.value = false }
}

async function jumpToMonth(month: InvoiceMonth) {
  if (refreshing.value) return
  const pageHasMonth = pageMonths.value.some((group) => group.key === month.key)
  if (!pageHasMonth) {
    offset.value = month.offset
    await load()
  }
  await nextTick()
  activeMonth.value = month.key
  monthJumpLockUntil = Date.now() + 450
  // 锚点用本页第几段；月份跨页时先按索引的 offset 取对应页。
  const index = pageMonths.value.findIndex((group) => group.key === month.key)
  if (index < 0) return
  uni.pageScrollTo({ selector: `#invoice-group-${index}`, duration: 240 })
}

function syncActiveMonth() {
  // #ifdef H5
  if (Date.now() < monthJumpLockUntil) return
  const headings = Array.from(document.querySelectorAll<HTMLElement>('.month-section[data-month-key]'))
  let visible = headings[0]
  for (const heading of headings) {
    if (heading.getBoundingClientRect().top <= window.innerHeight * 0.3) visible = heading
  }
  if (visible?.dataset.monthKey) activeMonth.value = visible.dataset.monthKey
  // #endif
}

function selectTab(tab: 'pending' | 'completed') {
  if (selected.value === tab) return
  selected.value = tab
  offset.value = 0
  sortMenuOpen.value = false
  void load()
}

function chooseSort(key: SortKey) {
  sortMenuOpen.value = false
  if (sortKey.value === key) return
  sortKey.value = key
  offset.value = 0
  void load()
}

function chooseSource(key: string) {
  if (selectedSource.value === key) return
  selectedSourceName.value = sources.value.find((source) => source.key === key)?.name || ''
  selectedSource.value = key
  offset.value = 0
  void load()
}

/**
 * 供应商多到一定数量就不再把标签全铺出来（2026-12-17 用户拍板的新界面）。
 *
 * ⚠️ 这一页原来**无条件**把 `sources` 里的每一家都渲染成一枚标签。用户库里是 11 家，
 * 铺开来两行，看着没问题；可这是一家常年合作四五十家供应商的餐厅要用的东西——
 * 40 家铺下来是七八行标签，把下面的单据整个挤出屏幕，而且要找某一家只能拿眼睛
 * 在四十枚形状一样的圆角标签里扫。
 *
 * 所以超过 `SOURCE_TAG_MAX` 家就换一套：只留「全部供应商」和「现在只看：某某」，
 * 具体要挑哪一家，展开一个带搜索框的面板去挑。⚠️ **20 这个数不是技术上限**，是
 * 「两行标签」这个版面上限：再多就不是『扫一眼』而是『找』了，而『找』要的是
 * 搜索框，不是更多标签。
 */
const SOURCE_TAG_MAX = 20
const manySources = computed(() => sources.value.length > SOURCE_TAG_MAX)
const sourcePanelOpen = ref(false)
const sourceQuery = ref('')
/**
 * 面板里的两档排序（2026-12-19 用户要求加的第二档）。
 *
 * - `name`：按名字的字母序，**默认**。后端 `source_index()` 本来就是这个序
 *   （按 `source_name_normalized` 排，`normalize_name` 会小写化，所以不分大小写），
 *   所以这一档直接用原序，前端不再排一遍。
 * - `count`：按张数从多到少。张数一样的还按名字排，不然同为 1 张的那十几家
 *   会跟着后端的返回顺序乱跳，人每次打开看到的次序都不一样。
 *
 * ⚠️ **只管这个面板**。20 家以内那一行裸标签仍然固定按字母序：那一行是「扫一眼
 * 就找到」，次序稳定比次序聪明重要；面板是「找」，才需要换个角度看。
 * ⚠️ 张数印在每一行右边。不印的话，按张数排出来的顺序在人眼里就是没有理由的乱序。
 */
const SOURCE_ORDERS = [
  { key: 'name', label: 'invoices.list.sourceOrderByName' },
  { key: 'count', label: 'invoices.list.sourceOrderByCount' },
] as const satisfies readonly { key: string; label: DictKey }[]
type SourceOrder = typeof SOURCE_ORDERS[number]['key']
const sourceOrder = ref<SourceOrder>('name')
const sourceMatches = computed(() => {
  const query = sourceQuery.value.trim().toLowerCase()
  const rows = query
    ? sources.value.filter((source) => source.name.toLowerCase().includes(query))
    : sources.value
  if (sourceOrder.value === 'name') return rows
  return [...rows].sort((a, b) => b.count - a.count || a.name.localeCompare(b.name))
})
function toggleSourcePanel() {
  sourcePanelOpen.value = !sourcePanelOpen.value
  sortMenuOpen.value = false
  if (!sourcePanelOpen.value) sourceQuery.value = ''
}
/** 面板里挑完就收起来：挑供应商是一下的事，不是一个要一直开着的模式。 */
function pickSourceFromPanel(key: string) {
  sourcePanelOpen.value = false
  sourceQuery.value = ''
  chooseSource(key)
}

function toggleRangePanel() {
  rangeOpen.value = !rangeOpen.value
  sortMenuOpen.value = false
}

/** 日期框三格填满（且是真实日历日）才重新查；清空一端表示那一端不限。 */
function rangeTyped(which: 'from' | 'to', value: string) {
  const box = which === 'from' ? rangeFrom : rangeTo
  if (value === box.value) return
  if (value && !isCalendarDay(value)) { box.value = value; return }
  box.value = value
  offset.value = 0
  void load()
}

function clearRange() {
  if (!rangeFrom.value && !rangeTo.value) return
  rangeFrom.value = ''
  rangeTo.value = ''
  offset.value = 0
  void load()
}

/**
 * 空状态上的退路。
 *
 * ⚠️ 两个筛选都在生效时要能**分开**清（2026-12-16）。原来只有一个「看全部」，
 * 时间范围和供应商一起抹掉——在一个轴上收得太紧的人，连另一个轴上刚挑好的那家
 * 也一起丢了，只能凭记忆重来。而且筛到零张时供应商标签那一行整个不见了
 * （`sources` 为空），页面上连个能点回去的标签都没有。
 */
function clearCompletedFilters(which: 'all' | 'range' | 'source' = 'all') {
  if (which !== 'source') {
    rangeFrom.value = ''
    rangeTo.value = ''
  }
  if (which !== 'range') {
    selectedSource.value = ''
    selectedSourceName.value = ''
  }
  offset.value = 0
  void load()
}

function showCompleted() {
  selected.value = 'completed'
  offset.value = 0
  void load()
}

function openExportPicker() {
  sortMenuOpen.value = false
  exportDone.value = ''
  exportPicker.value = true
}

/**
 * 选好版式之后进勾选模式。
 *
 * ⚠️ **不再清空供应商和时间范围**（2026-12-16）。原来这里把 `rangeFrom` /
 * `rangeTo` / `selectedSource` 一起抹掉——实测：筛到 GRAND ADVANCE（4 张、一个月）
 * 再点「下一步」，回来是全部 17 张、「全部供应商」、范围也没了。人刚做完的那一点
 * 活，正好在叫他「开始勾选」的那一刻被删掉，一个字都不说。而且筛选本来就是**找出
 * 要导出哪些**的办法：`/invoices/months` 和列表带的是同一套 `source` 与日期，
 * 「全选本月」勾的也是筛选后的那一段（README F11 就是这么写的），留着才自洽。
 */
async function beginExport(format: 'csv' | 'xlsx') {
  if (!await confirmLeave()) return
  exportFormat.value = format
  exportMode.value = true
  exportError.value = ''
  exportDone.value = ''
  importing.value = false
  exportPicker.value = false
  const wasCompleted = selected.value === 'completed'
  selected.value = 'completed'
  offset.value = 0
  rangeOpen.value = false
  sortMenuOpen.value = false
  // 从「待处理」过来时没有筛选可言，从「已完成」过来时原样留着。
  if (!wasCompleted) {
    rangeFrom.value = ''
    rangeTo.value = ''
    selectedSource.value = ''
    selectedSourceName.value = ''
  }
  void load()
}

/**
 * 这一段是不是已经整段勾上了。
 *
 * ⚠️ 整段**都在本页**时直接按画出来的卡片算（2026-12-16 补）。原来只认
 * `groupIds` 这份缓存，而缓存只有按过「全选本月」才会有——于是手工把一个月的卡片
 * 一张张勾满，按钮仍然写着「全选本月」：一个管着某件事的控件，在撒谎说那件事没发生。
 */
function groupAllPicked(key: string): boolean {
  const picked = new Set(selectedInvoiceIds.value)
  const ids = groupIds.value[key]
  if (!ids?.length) {
    const group = pageMonths.value.find((section) => section.key === key)
    const whole = months.value.find((month) => month.key === key)
    const rendered = group?.items.filter((invoice) => invoice.status === 'completed') ?? []
    if (!group || !whole || group.items.length !== whole.count || !rendered.length) return false
    return rendered.every((invoice) => picked.has(invoice.id))
  }
  return ids.every((id) => picked.has(id))
}

/** 分段标题旁那个按钮上的字。 */
function groupPickLabel(key: string): string {
  if (groupBusy.value === key) return t('invoices.list.exportPicking')
  if (groupAllPicked(key)) return t('invoices.list.exportUnpickAll')
  return t('invoices.list.exportPickMonth')
}

/**
 * 整段勾选 / 整段取消（2026-12-02 反馈：不想一张张点）。
 *
 * 取的是**整段**，不是这一页：段的边界来自时间轴索引（`/invoices/months` 的
 * `offset` / `count`），它和列表同序同筛，所以照它切片拿回来的就是这一段的全部。
 * 服务端单页上限 100，所以超过就分几次取。
 */
async function toggleGroup(key: string) {
  if (!exportMode.value || selected.value !== 'completed' || groupBusy.value || refreshing.value) return
  exportError.value = ''
  if (groupAllPicked(key)) {
    // 缓存可能还没有（整段都在本页时 `groupAllPicked` 直接按画出来的卡片算），
    // 那就按本页这一段的 id 取消。
    const drop = new Set(groupIds.value[key]
      ?? (pageMonths.value.find((section) => section.key === key)?.items ?? []).map((invoice) => invoice.id))
    selectedInvoiceIds.value = selectedInvoiceIds.value.filter((id) => !drop.has(id))
    return
  }
  let ids = groupIds.value[key]
  if (!ids) {
    const slice = months.value.find((month) => month.key === key)
    if (!slice) { exportError.value = t('invoices.list.exportSliceLost'); return }
    groupBusy.value = key
    try {
      const found: number[] = []
      for (let read = 0; read < slice.count; read += PICK_CHUNK) {
        const page = await getInvoices(
          buildSliceQuery(slice.offset + read, Math.min(PICK_CHUNK, slice.count - read)))
        // ⚠️ 这一段多半**不在当前这一页上**，所以摘要必须在这儿记下来，否则
        // 「看看选了哪些」列不出它们，重复提示也配不成对。
        rememberRows(page.items)
        for (const invoice of page.items) {
          if (invoice.status === 'completed') found.push(invoice.id)
        }
      }
      ids = found
      groupIds.value = { ...groupIds.value, [key]: found }
    } catch (error) {
      exportError.value = errorMessage(error)
      return
    } finally { groupBusy.value = '' }
  }
  if (!ids.length) { exportError.value = t('invoices.list.exportSliceEmpty'); return }
  const union = [...new Set([...selectedInvoiceIds.value, ...ids])]
  // ⚠️ 超了就**一张都不勾**，并把三个数字都说出来。勾一部分会让人以为选的是
  // 整个月，而下载出来的是半个月——这种错在账上最难发现。
  if (union.length > EXPORT_MAX) {
    exportError.value = t('invoices.list.exportSliceTooMany', {
      n: ids.length, union: union.length, max: EXPORT_MAX
    })
    return
  }
  selectedInvoiceIds.value = union
}

/**
 * 「导出这个月（6 张）」：浏览的时候一下进到「这个月全勾上」的状态
 * （2026-12-17 用户拍板加的，「这正是老板每月要做的事」）。
 *
 * 原来走到同一个地方要四步：点「导出单据」→ 在对话框里选版式 → 点「下一步：去勾选
 * 单据」→ 回到列表找到那个月 → 点「全选本月」。而月底要做的事就只有一件：把上个月
 * 全导出去。现在月份标题旁边直接给这一下。
 *
 * ⚠️ **取数完全复用 `toggleGroup`，不新增接口**（用户点名的约束）。段的边界还是
 * 时间轴索引那一套 `offset` / `count`，超过 200 张照样由 `toggleGroup` 里的上限
 * 拦住并报出三个数字。
 *
 * ⚠️ 这条路**不问文件格式**，用的是 `exportFormat` 当前的值（默认 XLSX，和对话框
 * 的默认一致），导出栏上写着「导出成 XLSX」。要 CSV 还是走工具栏那个「导出单据」。
 * 一个为「少按几下」而存在的入口，不该再弹一个对话框。
 */
async function exportMonth(key: string) {
  if (exportMode.value || groupBusy.value || refreshing.value) return
  if (!await confirmLeave()) return
  exportMode.value = true
  exportError.value = ''
  exportDone.value = ''
  importing.value = false
  exportPicker.value = false
  rangeOpen.value = false
  sortMenuOpen.value = false
  selectedInvoiceIds.value = []
  pickedOpen.value = false
  await toggleGroup(key)
}

/** 月份标题旁那个按钮上的字：张数知道就写出来。 */
function exportMonthLabel(key: string): string {
  if (groupBusy.value === key) return t('invoices.list.exportPicking')
  const count = groupCount(key)
  return count === null ? t('invoices.list.exportMonth')
    : t('invoices.list.exportMonthWithCount', { n: count })
}

function toggleExport(invoice: Invoice) {
  if (!exportMode.value || invoice.status !== 'completed') return
  const ids = selectedInvoiceIds.value
  if (!ids.includes(invoice.id) && ids.length >= EXPORT_MAX) {
    exportError.value = t('invoices.list.exportTooMany', { max: EXPORT_MAX })
    return
  }
  selectedInvoiceIds.value = ids.includes(invoice.id)
    ? ids.filter((id) => id !== invoice.id) : [...ids, invoice.id]
  exportError.value = ''
}

/** 从勾选清单里拿掉一张（F5：既然列得出来，就该当场能去掉）。 */
function unpick(id: number) {
  selectedInvoiceIds.value = selectedInvoiceIds.value.filter((pickedId) => pickedId !== id)
  exportError.value = ''
  if (!selectedInvoiceIds.value.length) pickedOpen.value = false
}

/** 勾选清单里一行上的那句话：「2026-11-03 · $787.60」。 */
function pickedMeta(row: RowStub): string {
  const when = row.invoice_date || t('invoices.list.dateBlank')
  const money = row.invoice_total === null ? t('invoices.list.amountBlank') : totalLabel(row)
  return t('invoices.list.exportPickedMeta', { when, money })
}

function cancelExport() {
  exportMode.value = false
  selectedInvoiceIds.value = []
  exportError.value = ''
  pickedOpen.value = false
}

async function downloadSelected() {
  if (exporting.value || selectedInvoiceIds.value.length === 0) return
  exporting.value = true
  exportError.value = ''
  const count = selectedInvoiceIds.value.length
  const name = `purchase-ledger.${exportFormat.value}`
  try {
    const response = await exportSelectedInvoices(exportFormat.value, selectedInvoiceIds.value)
    downloadAttachment(response, name)
    // 先把结果写下来，再退出勾选模式——否则屏幕上不会留下任何痕迹。
    exportDone.value = t('invoices.list.exportDone', { n: count, name })
    cancelExport()
  } catch (error) {
    exportError.value = errorMessage(error)
  } finally { exporting.value = false }
}


function changePage(delta: number) {
  offset.value = Math.max(0, offset.value + delta * limit)
  void load()
}

function startRename(invoice: Invoice) {
  renamingId.value = invoice.id
  renameText.value = invoice.source_name ?? ''
  renameError.value = ''
}

async function saveRename(id: number) {
  if (renamingBusy.value) return
  renamingBusy.value = true
  renameError.value = ''
  try {
    const updated = await updateInvoice(id, { source_name: renameText.value.trim() || null })
    items.value = items.value.map((item) => item.id === id ? updated : item)
    renamingId.value = null
  } catch (error) {
    renameError.value = errorMessage(error)
  } finally { renamingBusy.value = false }
}

/**
 * 删掉一张单据。
 *
 * 已入账时再次确认；服务端核对行 ID，并连同单据作废对应采购记录。
 */
async function removeInvoice(invoice: Invoice) {
  if (deletingId.value !== null) return
  // 按卡片上认得出的样子点名，不印 invoices.id（F04）。
  const name = invoice.source_name
    ? (invoice.invoice_date
      ? t('invoices.list.keptLabelDated', { name: invoice.source_name, date: invoice.invoice_date })
      : invoice.source_name)
    : (invoice.invoice_date
      ? t('invoices.list.deleteInvoiceDated', { date: invoice.invoice_date })
      : t('invoices.list.deleteInvoiceThis'))
  const confirmed = await new Promise<boolean>((resolve) => uni.showModal({
    title: t('invoices.list.deleteInvoiceTitle'),
    content: t('invoices.list.deleteInvoiceText', { name }),
    confirmText: t('invoices.list.deleteInvoiceConfirm'), cancelText: t('invoices.list.deleteInvoiceCancel'),
    confirmColor: '#9a3b2f',
    success: (result) => resolve(Boolean(result.confirm)), fail: () => resolve(false)
  }))
  if (!confirmed) return
  const bookedIds = invoice.lines.filter((line) => line.status === 'confirmed').map((line) => line.id)
  if (bookedIds.length) {
    const confirmedBooked = await new Promise<boolean>((resolve) => uni.showModal({
      title: t('invoices.list.deleteBookedTitle'),
      content: t('invoices.list.deleteBookedText', { n: bookedIds.length }),
      confirmText: t('invoices.list.deleteBookedConfirm'), cancelText: t('invoices.list.deleteBookedCancel'),
      confirmColor: '#9a3b2f',
      success: (result) => resolve(Boolean(result.confirm)), fail: () => resolve(false)
    }))
    if (!confirmedBooked) return
  }
  deletingId.value = invoice.id
  delete deleteError.value[invoice.id]
  try {
    await voidInvoice(invoice.id, bookedIds.length ? bookedIds : undefined)
    selectedInvoiceIds.value = selectedInvoiceIds.value.filter((id) => id !== invoice.id)
    // 少了一张，每一段的边界都往前挪了；缓存的整段 id 不再可信。
    groupIds.value = {}
    // 删完这一页可能空了（比如删的是本页唯一一条），往前退一页再读。
    if (items.value.length === 1 && offset.value > 0) offset.value -= limit
    await load()
  } catch (error) {
    deleteError.value = { ...deleteError.value, [invoice.id]: errorMessage(error) }
  } finally {
    deletingId.value = null
  }
}

/** A finished upload goes straight to the invoice it just created. */
function uploaded(invoiceId: number) {
  importing.value = false
  void load()
  emit('open', invoiceId)
}

async function toggleImport() {
  if (importing.value && !await confirmLeave()) return
  importing.value = !importing.value
}

/**
 * 排序菜单：Esc 和点别处都要能关掉（2026-12-16 补）。
 *
 * 原来它两样都不认——唯一的出路是再点一次那个按钮，或者**选一项**，而选一项会
 * 改掉排序。想「看看有哪些选项」就得付出改变排序的代价。
 */
// #ifdef H5
function sortMenuKeydown(event: KeyboardEvent) {
  if (!sortMenuOpen.value || event.key !== 'Escape') return
  event.preventDefault()
  sortMenuOpen.value = false
  document.querySelector<HTMLElement>('.sort-toggle')?.focus()
}
function sortMenuOutside(event: Event) {
  if (!sortMenuOpen.value) return
  if (!(event.target as HTMLElement | null)?.closest?.('.sort')) sortMenuOpen.value = false
}
// #endif

onMounted(() => {
  syncCameraEntry()
  void load()
  // #ifdef H5
  window.addEventListener('scroll', syncActiveMonth, { passive: true })
  window.addEventListener('resize', syncCameraEntry, { passive: true })
  document.addEventListener('keydown', sortMenuKeydown)
  document.addEventListener('pointerdown', sortMenuOutside, true)
  // #endif
})
onUnmounted(() => {
  // #ifdef H5
  window.removeEventListener('scroll', syncActiveMonth)
  window.removeEventListener('resize', syncCameraEntry)
  document.removeEventListener('keydown', sortMenuKeydown)
  document.removeEventListener('pointerdown', sortMenuOutside, true)
  // #endif
  dialogFocus.dispose()
})
defineExpose({ refresh: load, showCompleted })
</script>

<template>
  <view class="list-layout">
    <view class="page-heading">
      <!-- 原来标题上头还有一行 12px 的英文「WORKSPACE / 单据库」：左边侧栏的高亮项
           已经说了人在哪儿，底下 30px 的大字又说了一遍，删掉（2026-12-14）。 -->
      <view><text class="page-title" role="heading" aria-level="1">{{ t('invoices.list.title') }}</text><text class="muted">{{ t('invoices.list.caption') }}</text></view>
      <!-- U08：能拍照的设备上，「上传单据」拆成两个**并排**的按钮——大的「拍照」一下
           直达相机，「选择文件」还是今天那条路（系统选择器）。点哪个都是**一次**点击，
           都进同一个批次、同一张整理页；⚠️ 这不是恢复第 38 节撤掉的那个弹层。
           桌面只显示一个「上传单据」，不多摆一个按不动的相机。
           .upload-pair 在 540px 以下也保持一行，「并排」在手机上才算成立。 -->
      <!-- 连不上后端时整个上传入口暗下来，并在旁边写出原因：手机上没有悬停提示，
           不能只靠按钮变灰表达（DESIGN.md）。原来它在断线时照样最醒目，员工拍完
           照、选完文件才会撞上失败。 -->
      <view class="heading-actions"><button class="ui-button secondary" :aria-expanded="importing" :disabled="offline" @click="toggleImport">{{ t(importing ? 'invoices.list.importToggleOpen' : 'invoices.list.importToggleClosed') }}</button><view v-if="cameraEntry" class="upload-pair"><button class="upload-primary" :disabled="offline" @click="emit('shoot')"><text class="upload-primary-title">{{ t('invoices.list.shootTitle') }}</text><text class="upload-primary-hint">{{ t('invoices.list.shootHint') }}</text></button><button class="ui-button secondary upload-files" :disabled="offline" @click="emit('upload')">{{ t('invoices.list.chooseFiles') }}</button></view><button v-else class="upload-primary" :disabled="offline" @click="emit('upload')"><text class="upload-primary-title">{{ t('invoices.list.uploadTitle') }}</text><text class="upload-primary-hint">{{ t('invoices.list.uploadHint') }}</text></button><text v-if="offline" class="upload-blocked">{{ t('invoices.list.uploadBlocked') }}</text></view>
    </view>

    <SpreadsheetImport v-if="importing" @created="uploaded" @open-existing="uploaded" @select-export="beginExport" @close="importing = false" />
    <!-- 「导出清单」走的是另一条路：它挂在「已完成」的工具栏上，点下去只开格式
         对话框，不展开导入面板（2026-12-14 用户拍板拆按钮，2026-12-16 实施）。 -->
    <SpreadsheetImport v-if="exportPicker" export-only @select-export="beginExport" @exported="exportDone = $event" @close="exportPicker = false" />

    <!-- 重取时不再把整页换掉，只在这儿说一声；卡片留在原地，人可以接着看。 -->
    <text v-if="refreshing" class="refreshing-note" role="status" aria-live="polite">{{ t('invoices.list.refreshing') }}</text>

    <view class="tabs" :aria-label="t('invoices.list.tablist')">
      <button :class="{ active: selected === 'pending' }" :aria-current="selected === 'pending' ? 'page' : undefined" @click="selectTab('pending')">{{ t('invoices.list.tabPending') }}</button>
      <button :class="{ active: selected === 'completed' }" :aria-current="selected === 'completed' ? 'page' : undefined" @click="selectTab('completed')">{{ t('invoices.list.tabCompleted') }}</button>
    </view>

    <!-- ⚠️ 这条栏是 sticky 的：已完成有 4000px 长，栏在页顶，而人要勾的六月那几张
         在页底——实测滚到 3461px 时栏顶在 −3184px，页面上既没有「已选几张」，也
         够不到「下载所选」。 -->
    <view v-if="exportMode" class="export-bar" role="group" :aria-label="t('invoices.list.exportBar')">
      <text>{{ t(selected === 'completed' ? 'invoices.list.exportHintCompleted' : 'invoices.list.exportHintPending') }} {{ t('invoices.list.exportChosen', { n: selectedInvoiceIds.length, format: exportFormat.toUpperCase() }) }}</text>
      <button class="ui-button" :disabled="selectedInvoiceIds.length === 0 || exporting" @click="downloadSelected">{{ exporting ? t('invoices.list.exportDownloading') : t('invoices.list.exportDownload', { n: selectedInvoiceIds.length }) }}</button>
      <button class="ui-button secondary" :disabled="exporting" @click="cancelExport">{{ t('invoices.list.exportCancel') }}</button>
      <text v-if="duplicateNotice" class="export-dupe" role="status" aria-live="polite">{{ duplicateNotice }}</text>
      <text v-if="exportError" class="card-error" role="alert">{{ exportError }}</text>
      <!-- F5：栏上原来只有一个数字。「全选本月」一下勾进来 6 张、翻两页再勾 3 张，
           然后呢？23 这个数字不说是哪 23 张，而其中多半根本不在眼前这一页上——
           想核对就只能退出勾选、一页页翻回去看哪些打了勾，退出那一下勾选还全没了。 -->
      <button v-if="selectedInvoiceIds.length" class="ui-button secondary small picked-toggle"
        :aria-expanded="pickedOpen" @click="pickedOpen = !pickedOpen">{{ pickedOpen ? t('invoices.list.exportPickedClose') : t('invoices.list.exportPickedOpen', { n: selectedInvoiceIds.length }) }}</button>
      <view v-if="pickedOpen && pickedRows.length" class="picked-list" role="group" :aria-label="t('invoices.list.exportPickedList')">
        <view v-for="row in pickedRows" :key="`picked-${row.id}`" class="picked-row">
          <view class="picked-text">
            <text class="picked-name">{{ row.source_name || t('invoices.list.vendorBlank') }}</text>
            <text class="picked-meta">{{ pickedMeta(row) }}</text>
          </view>
          <button class="card-link picked-drop" :aria-label="t('invoices.list.exportPickedDropLabel', { name: row.source_name || t('invoices.list.vendorBlank'), meta: pickedMeta(row) })" @click="unpick(row.id)">{{ t('invoices.list.exportPickedDrop') }}</button>
        </view>
      </view>
    </view>

    <!-- 下载成功之后留下的那句话。原来成功和取消在屏幕上长得一模一样：什么都不剩。

         ⚠️ **这张卡必须和导出栏一样是 sticky 的**（2026-12-17 修；它正是我 12-16
         声称已经修好、还写进 README 的那一条）。它长在页面顶部的流里，而人按下
         「下载所选」的地方通常在页底——实测在 scrollY 3372 处勾完六月再下载，卡片
         渲染在 `top = -2802`、`inView = false`，屏幕上**什么都没变**：导出栏连同
         17 个勾选框一起消失，回执在三千像素之外。这和「它取消了」仍然没有区别，
         F3 等于没修。导出栏和这张卡从不同时出现（`downloadSelected` 先写 `exportDone`
         再 `cancelExport`），所以两个都占 `top: 0` 不会打架。 -->
    <view v-if="exportDone" class="ui-card export-done" role="status" aria-live="polite">
      <text>{{ exportDone }}</text>
      <button class="ui-button secondary small" @click="exportDone = ''">{{ t('invoices.list.exportDoneClose') }}</button>
    </view>

    <!-- 已完成页签保留排序和日期筛选，导出入口也在这里。 -->
    <view v-if="showFilters" class="list-toolbar" role="group" :aria-label="t('invoices.list.toolbar')">
      <view class="sort">
        <button class="sort-toggle" :aria-expanded="sortMenuOpen" @click="sortMenuOpen = !sortMenuOpen">
          {{ t(SORT_KEY_LABEL[sortKey]) }}<text class="caret" aria-hidden="true">▾</text>
        </button>
        <!-- ⚠️ 这里**不写 `role="menu"` / `menuitemradio`**（2026-12-19 第 8 次通查，
             用户拍板）。原来写了，而那张标签等于向用键盘的人承诺「上下方向键能在
             两项之间走」——方向键在这里什么都不做，只有 Tab 能走，承诺是空的。
             两条路里选了「把标签改成实话」：它本来就是两个并排的按钮，就说它是
             一组按钮。兑现承诺那条要为**两个**选项写一套上下键逻辑，还得绕开
             uni-app 对 `role` 和 `tabindex` 的改写（`role="radio"` 会被改成
             `button`、`tabindex="-1"` 会被改回 `0`，所以漫游焦点在这里做不出来，
             得换成原生元素）——Tab 按一下就到了的东西，不值一处特例代码。
             导出对话框里那三个版式选项早就是 `group` + `aria-pressed`，两处统一。 -->
        <view v-if="sortMenuOpen" class="sort-menu" role="group" :aria-label="t('invoices.list.sortMenu')">
          <button v-for="key in SORT_KEYS" :key="key" class="sort-item"
            :aria-pressed="sortKey === key" @click="chooseSort(key)">
            {{ t(SORT_KEY_LABEL[key]) }}
          </button>
        </view>
      </view>

      <button class="chip" :class="{ active: rangeActive }" :aria-expanded="rangeOpen" @click="toggleRangePanel">
        {{ rangeActive ? rangeText : t('invoices.list.rangePick') }}
      </button>

      <!-- 这一页从不说自己有多少张：`pageLabel` 只长在分页块里，而分页块
           `v-if="total > limit"`——恰好在一页装得下的时候，数字就没了。月底收口
           的人问的第一句话就是「是不是都在这儿了」。 -->
      <text v-if="state === 'ready'" class="list-count" role="status" aria-live="polite">{{ t('invoices.list.countAll', { n: total }) }}</text>

      <!-- 导出入口（2026-12-16 拆出来的那一半）。导出模式里不再显示：人已经在里面了。 -->
      <!-- ⚠️ 一张已完成单据都没有时**不渲染这个按钮**（2026-12-17 补）。实测空库：
           页面中间写着「暂无已完成单据」，右上角却摆着一个实心绿的「导出单据」，点下去
           是格式对话框 →「下一步」→ 一条没有东西可勾的导出栏。这和用户当天拍板的
           「挡住空导出」是同一条规则，只是换了个入口。筛到空时按钮要留着——那时空的是
           筛选结果，不是这个页签，空状态卡里自己有「看全部」。 -->
      <button v-if="!exportMode && !(total === 0 && !rangeActive && !selectedSource)" class="ui-button toolbar-export" :disabled="offline" @click="openExportPicker">{{ t('invoices.list.exportOpen') }}</button>
    </view>

    <view v-if="showFilters && rangeOpen" class="range-panel">
      <DateFieldInput :model-value="rangeFrom" :label="t('invoices.list.rangeFrom')" @update:model-value="rangeTyped('from', $event)" />
      <text class="muted" aria-hidden="true">{{ t('invoices.list.rangeBetween') }}</text>
      <DateFieldInput :model-value="rangeTo" :label="t('invoices.list.rangeTo')" @update:model-value="rangeTyped('to', $event)" />
      <button class="ui-button secondary small" :disabled="!rangeFrom && !rangeTo" @click="clearRange">{{ t('invoices.list.rangeClear') }}</button>
      <text class="muted range-note">{{ t('invoices.list.rangeNote') }}</text>
    </view>

    <view v-if="showFilters && shown.tab === 'completed' && (sources.length || selectedSource)" class="source-filter" role="group" :aria-label="t('invoices.list.sourceFilter')">
      <text class="source-filter-title">{{ t('invoices.list.sourceTitle') }}</text>
      <!-- 20 家以内照旧全铺出来：这种数量扫一眼就找得到，多一层展开反而更慢。 -->
      <view v-if="!manySources" class="source-tags">
        <button class="source-tag" :class="{ active: shown.source === '' }" :aria-pressed="shown.source === ''" @click="chooseSource('')">{{ t('invoices.list.sourceAll') }}</button>
        <button v-for="source in sources" :key="source.key" class="source-tag"
          :class="{ active: shown.source === source.key }" :aria-pressed="shown.source === source.key"
          @click="chooseSource(source.key)">{{ source.name }}</button>
        <button v-if="selectedSource && !sources.some((source) => source.key === selectedSource)"
          class="source-tag" :class="{ active: shown.source === selectedSource }"
          :aria-pressed="shown.source === selectedSource" @click="chooseSource(selectedSource)">{{ selectedSourceName }}</button>
      </view>
      <!-- 超过 20 家：标签收起来，改成「全部供应商」+ 一个带搜索框的面板
           （2026-12-17 用户拍板的新界面，见 `SOURCE_TAG_MAX`）。 -->
      <template v-else>
        <view class="source-tags">
          <button class="source-tag" :class="{ active: shown.source === '' }" :aria-pressed="shown.source === ''" @click="chooseSource('')">{{ t('invoices.list.sourceAll') }}</button>
          <!-- 正在筛哪一家，在收起状态下也要写在脸上——否则把面板一关，屏幕上就
               只剩一个没被选中的「全部供应商」，看起来像没在筛。 -->
          <button v-if="selectedSource" class="source-tag active" :aria-pressed="true"
            :aria-label="t('invoices.list.sourceOnlyNowLabel', { name: selectedSourceName || t('invoices.list.sourceThisOne') })"
            @click="toggleSourcePanel">{{ t('invoices.list.sourceOnlyNow', { name: selectedSourceName || t('invoices.list.sourceThisOne') }) }}</button>
          <button class="ui-button secondary source-open" :aria-expanded="sourcePanelOpen"
            @click="toggleSourcePanel">{{ sourcePanelOpen ? t('invoices.list.sourcePanelClose') : t('invoices.list.sourcePanelOpen', { n: sources.length }) }}</button>
        </view>
        <view v-if="sourcePanelOpen" class="source-panel">
          <input v-model="sourceQuery" class="ui-input source-search" :aria-label="t('invoices.list.sourceSearchLabel')" :placeholder="t('invoices.list.sourceSearchPlaceholder')" />
          <view class="source-order">
            <text class="muted source-found" role="status" aria-live="polite">{{ sourceMatches.length ? t('invoices.list.sourceFound', { n: sourceMatches.length }) : t('invoices.list.sourceNoneFound') }}</text>
            <!-- 两个并排的按钮，`aria-pressed` 说明哪一档在用。⚠️ 不写 `role="menu"`
                 那一套：和排序下拉同一个理由（第 8 次通查），这里本来就是两个按钮。 -->
            <view v-if="sourceMatches.length" class="source-order-pick" role="group" :aria-label="t('invoices.list.sourceOrder')">
              <button v-for="option in SOURCE_ORDERS" :key="option.key" class="order-chip"
                :class="{ active: sourceOrder === option.key }" :aria-pressed="sourceOrder === option.key"
                @click="sourceOrder = option.key">{{ t(option.label) }}</button>
            </view>
          </view>
          <view class="source-panel-list">
            <button v-for="source in sourceMatches" :key="`panel-${source.key}`" class="source-row"
              :class="{ active: shown.source === source.key }"
              :aria-pressed="shown.source === source.key"
              :aria-label="t('invoices.list.sourceRowLabel', { name: source.name, n: source.count })"
              @click="pickSourceFromPanel(source.key)">
              <text class="source-row-name">{{ source.name }}</text>
              <text class="source-row-count">{{ t('invoices.list.sourceRowCount', { n: source.count }) }}</text>
            </button>
          </view>
        </view>
      </template>
    </view>

    <view v-if="batchNotice" class="ui-card batch-notice" role="status" aria-live="polite">
      <text>{{ batchNotice }}</text>
      <button class="ui-button secondary small" @click="batchNotice = ''">{{ t('invoices.list.folderNoticeClose') }}</button>
    </view>

    <!-- U10：没做完的上传任务是**文件夹卡片**，一次上传一张，与下面的单据并排在
         「待处理」里。粒度不同是故意的：纸不单独出现，整个任务才出现一次。
         这一页只删整个任务——删一份文件去它的上传页，删一页去整理页。 -->
    <view v-if="state === 'ready' && selected === 'pending' && batches.length" class="intake-folders">
      <view class="folders-heading">
        <text class="folders-title" role="heading" aria-level="2">{{ t('invoices.list.foldersTitle', { n: batchTotal }) }}</text>
      </view>
      <view class="icon-grid" :aria-label="t('invoices.list.foldersTitle', { n: batchTotal })">
        <view v-for="batch in batches" :key="`batch-${batch.id}`" class="ui-card icon-card icon-folder" :data-batch-id="batch.id">
          <!-- ⚠️ 这里原来印着 `#{{ batch.id }}`，而且摆在单据卡放日期的那个大字位上。
               库里的编号不上卡片（F04 对 invoices.id 的规矩，批次同理），它只留在
               `data-batch-id` 上供实跑认卡片（2026-12-14 用户拍板）。 -->
          <view class="icon-heading">
            <text class="card-tag" :class="`folder-${batchStatusKind(batch)}`">{{ batchStatusLabel(batch) }}</text>
          </view>
          <button class="icon-open" :aria-label="t('invoices.list.folderOpenLabel', { name: batchLabel(batch) })" @click="emit('openBatch', batch.id)">
            <view class="document folder-face">
              <view class="document-top"><text>{{ t('invoices.list.folderKind') }}</text></view>
              <!-- 原件缩略图最多两张：这张卡要回答「这叠是哪一叠」。读不到就退回
                   原来那个数字样式，不在卡上多写一句解释。 -->
              <view v-if="previewsReady && batchPreviews[batch.id]?.length" class="document-window folder-window folder-sheet">
                <view v-for="preview in batchPreviews[batch.id]" :key="`p-${preview.itemId}`" class="folder-thumb">
                  <InvoiceIconPreview :item="preview" variant="thumb" />
                </view>
              </view>
              <view v-else class="document-window folder-window">
                <text class="folder-count">{{ batch.item_count }}</text>
                <text class="folder-count-unit">{{ t('invoices.list.folderCountUnit') }}</text>
              </view>
            </view>
          </button>
          <view class="icon-details">
            <text class="icon-title" :title="batchLabel(batch)">{{ batchLabel(batch) }}</text>
            <text class="icon-subtitle" :title="batchCountLine(batch)">{{ batchCountLine(batch) }}</text>
            <text v-for="file in failedFiles(batch)" :key="`failed-${file.id}`" class="card-error" role="alert">
              {{ t('invoices.list.folderFileError', { name: file.original_name, message: file.error ? file.error.message : t('invoices.list.folderFileErrorFallback') }) }}
            </text>
            <!-- ⚠️ 这一批里有已经开始填表的项时，**按钮当场就换成「去撤回填表」**，
                 不再让人点开删除对话框才被拒绝（2026-12-06 第四轮反馈定的是「不给删、
                 只给一条去撤销的路」，这里只是把那条路提到点之前）。 -->
            <view class="icon-actions">
              <button class="card-primary" @click="emit('openBatch', batch.id)">{{ batchPrimaryLabel(batch) }}</button>
              <button v-if="keptAhead(batch)" class="card-link" @click="emit('openOrganize', batch.id)">{{ t('invoices.list.folderGoUndo') }}</button>
              <!-- 「要扔的是一整个任务」那一层只在这里；一份文件在上传页，几页在整理页。 -->
              <button v-else class="card-danger" @click="askDeleteBatch(batch)">{{ t('invoices.list.folderDelete') }}</button>
            </view>
            <text v-if="keptAhead(batch)" class="card-hint">{{ t('invoices.list.folderKeptHint', { n: keptAhead(batch) }) }}</text>
          </view>
        </view>
      </view>
      <view v-if="batches.length < batchTotal" class="folders-more">
        <button class="ui-button secondary small" :disabled="moreBusy" @click="loadMoreBatches">
          {{ moreBusy ? t('invoices.list.folderMoreBusy') : t('invoices.list.folderMore', { n: batchTotal }) }}
        </button>
        <text v-if="moreError" class="card-error" role="alert">{{ moreError }}</text>
      </view>
    </view>

    <!-- 三种状态长得不一样：加载是骨架格子，失败是红框，空是虚线框。原来三者
         都是同一个虚线框加一行字，员工分不出「在转」「空的」还是「坏了」。 -->
    <view v-if="state === 'loading'" class="skeleton-grid" role="status" aria-live="polite" aria-busy="true">
      <text class="skeleton-note">{{ t('invoices.list.skeletonNote') }}</text>
      <view class="icon-grid" aria-hidden="true">
        <view v-for="n in 3" :key="`sk-${n}`" class="ui-card icon-card skeleton-card"><view class="skeleton-face"></view><view class="skeleton-line"></view><view class="skeleton-line short"></view></view>
      </view>
    </view>
    <!-- 一个故障只说一句话、只给一个重试。原来同一件事在三处各写一遍、给了两个重试按钮。

         ⚠️ 2026-12-15 用户拍板的两行，顺序不能倒：红字先给**动作**（去看网络），灰字
         再给**安心**。而且安心那句必须是过去时。曾经想写「已经填好的内容会自动保存」，
         那是错的：自动保存是「光标离开那一格存一次」，存这个动作本身就要连服务器，
         服务器连不上的时候它存不进去。只有「已经保存好了」这个对既成事实的陈述，
         在这一刻是真的。

         具体报错不再显示：这张卡只在读单据库失败时出现，那串话员工拿着没有用。 -->
    <view v-else-if="state === 'error'" class="state-card state-error" role="alert">
      <text class="state-title">{{ t('invoices.list.errorTitle') }}</text>
      <text class="muted state-text">{{ t('invoices.list.errorText') }}</text>
      <button class="ui-button secondary" @click="load">{{ t('invoices.list.errorRetry') }}</button>
    </view>
    <view v-else-if="items.length === 0 && (selected === 'completed' || !batches.length)" class="state-card" role="status">
      <!-- ⚠️ 这里原来是两段插值直接相连，拼出来是「2026年12月1日 起GRAND ADVANCE
           TRADING INC.没有已完成单据。」——一句读不断的话。现在按哪几个筛选在生效
           拼成一句人话。 -->
      <text v-if="showFilters && (rangeActive || selectedSource)" class="state-title">{{ emptyFilterText }}</text>
      <!-- 空状态不再摆第二个绿色大按钮：右上角那个就是同一个动作（DESIGN.md
           「每个区域只放一个账本绿的主按钮」）。这里改成告诉第一次用的人这页是干嘛的。 -->
      <text v-else class="state-title">{{ t(selected === 'pending' ? 'invoices.list.emptyPending' : 'invoices.list.emptyCompleted') }}</text>
      <text v-if="selected === 'pending' && !(showFilters && rangeActive)" class="muted state-text">{{ t('invoices.list.emptyPendingHint') }}</text>
      <!-- 两个筛选都在生效时分开给退路；只有一个时还是一个「看全部」。 -->
      <view v-if="showFilters && rangeActive && selectedSource" class="state-actions">
        <button class="ui-button secondary" @click="clearCompletedFilters('range')">{{ t('invoices.list.emptyClearRange') }}</button>
        <button class="ui-button secondary" @click="clearCompletedFilters('source')">{{ t('invoices.list.emptyClearSource') }}</button>
      </view>
      <button v-else-if="showFilters && (rangeActive || selectedSource)" class="ui-button secondary" @click="clearCompletedFilters()">{{ t('invoices.list.emptyClearAll') }}</button>
      <text v-else-if="selected === 'completed'" class="muted">{{ t('invoices.list.emptyCompletedHint') }}</text>
    </view>
    <view v-else-if="items.length" class="month-layout" :class="{ 'has-month-rail': showMonthRail }" :aria-label="t('invoices.list.gridLabel')">
      <view class="month-stream">
      <!-- ⚠️ key 带上序号：分段的 key 是月份，口径和数据一旦错开就可能
           重复，而重复 key 会让 Vue 留下回收不掉的旧节点（见 `shown`）。根因已经
           在 `shown` 那里修掉，这一层是兜底，让同样的错不再变成「17 张单据画成
           29 张」。 -->
      <view v-for="(group, index) in pageMonths" :id="`invoice-group-${index}`" :key="`${group.key}#${index}`" class="month-section" :data-month-key="group.key">
        <!-- 分段标题旁的「全选」：勾的是**整段**，不只是这一页（2026-12-02 反馈）。
             只在导出勾选中、而且在「已完成」里出现——待处理的单据本来就不能导出。 -->
        <view class="month-heading">
          <!-- 待处理只有一段，标题直接报「还剩多少」——老板想知道的就是这个数，
               而页签上没地方放第二个数（U05 的教训：两个数一旦并排就会对不上）。 -->
          <!-- 月份分组是「已完成」这条长页上唯一的分段，所以它要有标题语义：
               读屏软件按标题跳读时，跳的就是这几个月份（2026-12-19 第 8 次通查）。 -->
          <text role="heading" aria-level="2">{{ showMonthGroups
            ? (groupCount(group.key) === null
              ? groupLabel(group.key)
              : t('invoices.list.groupWithCount', { label: groupLabel(group.key), n: groupCount(group.key) ?? 0 }))
            : t('invoices.list.groupUnfinished', { n: total }) }}</text>
          <button v-if="exportMode && selected === 'completed'" class="ui-button secondary group-pick"
            :disabled="groupBusy !== '' || exporting || refreshing"
            :aria-pressed="groupAllPicked(group.key) ? 'true' : 'false'"
            :aria-label="t('invoices.list.exportPickGroupLabel', { action: t(groupAllPicked(group.key) ? 'invoices.list.exportPickGroupOff' : 'invoices.list.exportPickGroupOn'), label: groupLabel(group.key) })"
            @click="toggleGroup(group.key)">{{ groupPickLabel(group.key) }}</button>
          <!-- 浏览的时候这里是「导出这个月（6 张）」：月底要做的那件事，一下就进到
               「这个月全勾上」（2026-12-17 用户拍板）。取数复用「全选本月」那条路，
               不新增接口；见 `exportMonth`。 -->
          <button v-else-if="showMonthGroups && selected === 'completed' && group.key !== 'undated'"
            class="ui-button secondary group-pick"
            :disabled="groupBusy !== '' || refreshing || offline"
            :aria-label="t('invoices.list.exportMonthLabel', { label: groupLabel(group.key) })"
            @click="exportMonth(group.key)">{{ exportMonthLabel(group.key) }}</button>
          <view aria-hidden="true"></view>
        </view>
        <view class="icon-grid" :aria-label="t('invoices.list.gridLabel')">
      <view v-for="invoice in group.items" :key="invoice.id" class="ui-card icon-card" :class="`icon-${invoiceIconKind(invoice)}`" :data-invoice-id="invoice.id">
        <view class="icon-heading">
          <!-- `role="checkbox"` 在这里是假的：uni-app 的 `<button>` 会把它改写成
               `role="button"`（实测），`aria-checked` 落在 button 上不成立。用
               `aria-pressed` 说渲染出来真实的那套语义。 -->
          <button v-if="exportMode" class="export-check"
            :aria-label="invoice.status === 'completed' ? t('invoices.list.exportBoxLabel', { name: invoice.source_name || t('invoices.list.exportBoxFallback') }) : t('invoices.list.exportBoxBlocked')"
            :aria-pressed="selectedInvoiceIds.includes(invoice.id)" :disabled="invoice.status !== 'completed'"
            @click="toggleExport(invoice)"><text class="export-box" aria-hidden="true">{{ selectedInvoiceIds.includes(invoice.id) ? '✓' : '' }}</text></button>
          <text class="card-tag" :class="`tag-${statusKind[invoice.status]}`">{{ t(STATUS_KEY[invoice.status]) }}</text>
          <text class="icon-date">{{ invoice.invoice_date || t('invoices.list.dateBlank') }}</text>
        </view>
        <!-- 缩略图不是一个 Tab 停留点：它和下面那个主按钮去的是同一个地方，而它
             没有名字、没有可点的样子，键盘走到这儿只会多停一下。
             ⚠️ **必须用 `view`，不能用 `button`**（2026-12-16 实测）：uni-app 的
             `<button>` 组件会覆盖掉 `tabindex="-1"`，渲染出来是 `tabIndex: 0`，
             于是 17 个可聚焦元素蹲在 `aria-hidden="true"` 里面——键盘走到一个
             无障碍树被告知「不存在」的东西上，一页 17 次（WCAG 4.1.2）。 -->
        <view class="icon-open" aria-hidden="true" @click="emit('open', invoice.id)">
          <InvoiceIconPreview :invoice="invoice" />
        </view>
        <view class="icon-details">
          <text class="icon-title" :title="invoice.source_name || t('invoices.list.vendorBlank')">{{ invoice.source_name || t('invoices.list.vendorBlank') }}</text>
          <text v-if="invoice.invoice_total !== null" class="icon-subtitle" :title="t('invoices.list.totalAmountLabel', { amount: totalLabel(invoice) })">{{ t('invoices.list.totalAmount', { amount: totalLabel(invoice) }) }}</text>
          <text v-if="missingCurrency(invoice)" class="icon-review-note">{{ t('invoices.list.currencyMissing') }}</text>
          <!-- 同一天、同一个金额的那几张，在卡片上也点一下——只写在导出栏里的话，
               人知道有重复却不知道是哪几张。
               ⚠️ **平时浏览也显示**（2026-12-17 用户拍板，推翻前一天我自己加的
               `exportMode &&` 限制）。我当时的理由是「他库里 17 张有 5 组命中，
               平时挂 10 枚黄标签像出了事」——理由不成立：**那是因为测试时反复上传
               同一批素材**，真实店里同一家同一天开两张同额单据几乎不存在，所以这个
               标签在实际使用中是稀有事件，而重复录入发现得越早越好，不该等到月底
               导出那一刻才说。 -->
          <text v-if="looksDuplicated(invoice)" class="icon-review-note">{{ t('invoices.list.maybeDuplicate') }}</text>
          <text v-if="invoice.reconciliation.pending_count" class="icon-review-note">{{ t('invoices.list.pendingCheck', { n: invoice.reconciliation.pending_count }) }}</text>
          <view v-if="renamingId === invoice.id" class="icon-rename">
            <input v-model="renameText" class="ui-input" :aria-label="t('invoices.list.renameInputLabel')" :placeholder="t('invoices.list.renameInputPlaceholder')" maxlength="120" @confirm="saveRename(invoice.id)" />
            <button class="ui-button" :disabled="renamingBusy" @click="saveRename(invoice.id)">{{ t('invoices.list.renameSave') }}</button>
            <button class="ui-button secondary" :disabled="renamingBusy" @click="renamingId = null">{{ t('invoices.list.renameCancel') }}</button>
            <text v-if="invoice.status === 'completed'" class="muted rename-note">{{ t('invoices.list.renameNote') }}</text>
            <text v-if="renameError" class="card-error" role="alert">{{ renameError }}</text>
          </view>
          <!-- ⚠️ 一张卡只有一个绿色主按钮（DESIGN.md），而且它说清了点下去要干嘛。
               原来三个按钮一样大一样轻、挨在一起，其中一个还是不可恢复的删除——
               对 45 岁上下、手不一定稳的使用者，这是整页最容易出事的一处。
               现在：主按钮独占一行，重命名和删除退到下一行，删除推到最右边。

               ⚠️ **已入库的那张只剩主按钮**（2026-12-15 用户拍板）：
               · 「重命名」改的是 `source_name`，**不改已入库的采购记录**（原来就得在
                 输入框下面写一句小字说这件事）。改完列表上写着一个供应商、价格历史
                 里是另一个——这正是「不出错账」要防的那种对不上。真要改供应商，
                 回执页上有「修改」那条正路。
               · 「删除」走的是 `voidInvoice`：作废已入库的采购记录、连原件一起删。
                 它不该和「重命名」并排蹲在同一行灰色小字里，读起来像「把这张卡片
                 收掉」。这个动作搬到了回执页的末尾——人先看完采购明细，才看得见
                 自己要作废的是什么（`CompletedInvoiceView.vue`）。
               两个函数都留着，「待处理」那些卡片照旧用。 -->
          <view v-else class="icon-actions">
            <!-- 缩略图退出 Tab 顺序之后，这个按钮就是这张卡唯一的落点，所以它要
                 自己说清是哪一张单据。 -->
            <button class="card-primary" :aria-label="t('invoices.list.primaryLabel', { action: primaryLabel(invoice), name: invoice.source_name || t('invoices.list.vendorBlank'), date: invoice.invoice_date ? ` ${invoice.invoice_date}` : '' })" @click="emit('open', invoice.id)">{{ primaryLabel(invoice) }}</button>
            <view v-if="invoice.status !== 'completed'" class="card-minor">
              <button class="card-link" :aria-label="t('invoices.list.renameLabel', { name: invoice.source_name || t('invoices.list.vendorBlank') })" @click="startRename(invoice)">{{ t('invoices.list.rename') }}</button>
              <button class="card-danger" :aria-label="t('invoices.list.deleteLabel', { name: invoice.source_name || t('invoices.list.vendorBlank') })" :disabled="deletingId === invoice.id" @click="removeInvoice(invoice)">{{ t(deletingId === invoice.id ? 'invoices.list.deleting' : 'invoices.list.delete') }}</button>
            </view>
          </view>
          <text v-if="deleteError[invoice.id]" class="card-error" role="alert">{{ deleteError[invoice.id] }}</text>
        </view>
      </view>
        </view>
      </view>
      </view>
      <view v-if="showMonthRail" class="month-rail" role="navigation" :aria-label="t('invoices.list.railLabel')">
        <!-- 一次只摊开一年，别的年份各收成一行（见 `railRows`）。收起来的那一行
             用虚线刻度和「▾」区分，否则「2026 年」看着就像「2026 年 1 月」被截断了。 -->
        <button v-for="row in railRows" :key="row.id" class="month-tick"
          :class="{ active: activeMonth === row.id, 'year-tick': row.kind === 'year' }"
          :disabled="refreshing" :aria-label="row.spoken"
          :aria-expanded="row.kind === 'year' ? false : undefined"
          :aria-current="activeMonth === row.id ? 'location' : undefined"
          @click="jumpToMonth(row.target)"><text class="tick-line" aria-hidden="true"></text><text class="tick-label">{{ row.label }}<text v-if="row.kind === 'year'" class="tick-caret" aria-hidden="true"> ▾</text></text></button>
      </view>
    </view>
    <!-- 只有一页就不摆那两个永远按不动的按钮（原来 3 张单据也会显示「上一页 /
         下一页」，而且这个数只数单据，和上面文件夹卡里的张数不是一回事）。 -->
    <view v-if="state === 'ready' && total > limit" class="pagination">
      <text>{{ pageLabel }}</text>
      <view class="page-actions"><button class="ui-button secondary" :disabled="offset === 0" @click="changePage(-1)">{{ t('invoices.list.prevPage') }}</button><button class="ui-button secondary" :disabled="offset + items.length >= total" @click="changePage(1)">{{ t('invoices.list.nextPage') }}</button></view>
    </view>

    <!-- 删除不可撤销，所以它问一次；⚠️ 有在填的流程时这里**不给删**，只给一条
         去撤销的路（见 `keptAhead` 上的说明）。现在卡片上就已经换成「去撤回填表」，
         走到这个对话框的只剩真能删的情况，但服务端仍可能在这中间变卦，所以拒绝
         那一支保留着。 -->
    <view v-if="deleteAsk" class="overlay" @click.self="closeDeleteBatch">
      <view class="ui-card sheet" role="dialog" aria-modal="true" :aria-label="t('invoices.list.deleteBatchTitle')">
        <text class="sheet-title">{{ t('invoices.list.deleteBatchTitle') }}</text>
        <text class="muted">{{ t('invoices.list.deleteBatchMeta', { label: batchLabel(deleteAsk), n: deleteAsk.item_count }) }}</text>
        <text class="sheet-text">{{ t('invoices.list.deleteBatchText') }}</text>
        <text v-if="keptAhead(deleteAsk)" class="sheet-text">
          {{ t('invoices.list.deleteBatchKept', { n: keptAhead(deleteAsk) }) }}
        </text>
        <text v-if="batchDeleteError" class="conflict-text" role="alert">{{ batchDeleteError }}</text>
        <!-- 取消排在前面：从左往右看过去，第一个落在眼里的不该是那个不可恢复的。 -->
        <view class="sheet-actions">
          <button class="ui-button secondary" :disabled="batchDeleting" @click="closeDeleteBatch">{{ t('invoices.list.deleteBatchCancel') }}</button>
          <button v-if="keptAhead(deleteAsk)" class="ui-button" @click="goUndoBatch">{{ t('invoices.list.deleteBatchGoUndo') }}</button>
          <button v-else class="ui-button danger" :disabled="batchDeleting" @click="confirmDeleteBatch">
            {{ t(batchDeleting ? 'invoices.list.deleteBatchBusy' : 'invoices.list.deleteBatchConfirm') }}
          </button>
        </view>
      </view>
    </view>
  </view>
</template>

<style scoped>
.list-layout { display: flex; flex-direction: column; gap: 18px; }
.refreshing-note { margin-bottom: -10px; color: var(--muted); font-size: 14px; }
/* U10：文件夹是第四种卡片样式，与 pdf / 表格 / 照片同一套尺寸，只换颜色和缺角。 */
.intake-folders { display: flex; flex-direction: column; gap: 10px; }
.folders-heading { display: flex; flex-wrap: wrap; align-items: baseline; gap: 4px 12px; }
.folders-title { color: var(--ink); font-size: 18px; font-weight: 700; }
.folders-more { display: flex; flex-direction: column; align-items: flex-start; gap: 6px; }

/* F33（第 1 次 critique，2026-12-19 第 8 次通查修）：只有**一个**上传任务时，这张
   卡原来缩在 230px 的格子里，右边空着约 950px（1440 下实测：内容区 1344px，
   `repeat(auto-fill, minmax(230px, 1fr))` 排出 5 列，只填第 1 列）。而它正是这一页
   「接着干什么」的唯一入口——整页最该被看见的东西，缩在左上角像一块剩料。

   一张的时候就让它横着铺满一行：原件缩略图在左（还是 230px，那是认出「这叠是
   哪一叠」要的宽度，再宽也不多认出什么），任务名、张数和按钮在右。两个以上照旧
   并排平铺，那时格子本来就填得满。

   ⚠️ 用 `:only-child` 而不是数 `batches.length`：这是纯排版的事，不该让模板多背
   一个计数。窄屏（底栏模式）那一段把它改回竖排。 */
.intake-folders .icon-card.icon-folder:only-child {
  grid-column: 1 / -1;
  display: grid;
  grid-template-columns: 230px minmax(0, 1fr);
  grid-template-areas: "tag tag" "face details";
  align-items: start;
  column-gap: 20px;
}
.intake-folders .icon-card.icon-folder:only-child .icon-heading { grid-area: tag; }
.intake-folders .icon-card.icon-folder:only-child .icon-open { grid-area: face; }
.intake-folders .icon-card.icon-folder:only-child .icon-details { grid-area: details; }
/* 竖排时按钮沉到卡底（`margin-top: auto`）才好看；横过来之后它该跟在文字后面，
   否则三个按钮被推到 324px 高的缩略图底下，和任务名隔着一大片空白。 */
.intake-folders .icon-card.icon-folder:only-child .icon-actions { flex-direction: row; flex-wrap: wrap; margin-top: 12px; }
.batch-notice { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 10px; padding: 12px 16px; border-color: var(--green); background: #f3f8f3; color: var(--ink); font-size: 16px; line-height: 1.6; }
.batch-notice > text { flex: 1 1 240px; min-width: 0; }
.batch-notice .small { flex: none; min-height: 44px; padding: 10px 16px; font-size: 15px; }
.icon-card.icon-folder { --type-color: #b6811f; border-radius: 4px 11px 11px 11px; background: #fffbf1; }
/* 左上角那个凸起的页签：文件夹之所以一眼看出来不是一张纸。 */
.icon-card.icon-folder::before { content: ''; position: absolute; top: 0; left: 0; width: 92px; height: 9px; background: var(--type-color); border-radius: 0 7px 0 0; }
/* 与 InvoiceIconPreview 的 `.document` 同尺寸：文件夹与纸在一个网格里要齐。 */
.folder-face { height: 324px; overflow: hidden; box-sizing: border-box; }
.folder-face .document-top { height: 30px; display: flex; align-items: center; color: var(--folder-ink); font-size: 14px; font-weight: 700; letter-spacing: .04em; }
.folder-window { height: calc(100% - 30px); display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 2px; overflow: hidden; border: 1px dashed #e0cb97; border-radius: 5px; background: #fffdf7; }
/* 两张缩略图上下叠着放：卡片是竖的，横着放两张谁也看不清。 */
.folder-sheet { flex-direction: column; gap: 6px; padding: 6px; }
.folder-thumb { flex: 1; min-height: 0; width: 100%; overflow: hidden; border-radius: 4px; background: #fff; }
.ui-button.small { min-height: 44px; padding: 10px 16px; font-size: 15px; }
.folder-count { color: var(--folder-ink); font-size: 40px; font-weight: 750; line-height: 1.1; }
.folder-count-unit { color: var(--folder-ink); font-size: 15px; font-weight: 650; }
/* ⚠️ #b6811f 在 #fffdf7 上只有 3.4:1，撑不起正文（2026-12-14 检测器实测）。
   40px 的大数字仍用它，旁边的字换成更深的同色系。 */
.icon-card.icon-folder { --folder-ink: #8a6113; }
/* 待核黄 (#fff5e9 / #704007) 这一轮仍写死在组件里：改成 tokens.css 的变量要动
   共享文件，不在这次的范围内（见 DESIGN.md 的 Do）。 */
.card-tag.folder-open { color: #704007; background: #fff5e9; }
.card-tag.folder-closed { color: var(--muted); background: #eef0ed; }
.card-tag.folder-failed { color: var(--error); background: #fdeeeb; }
.overlay { position: fixed; inset: 0; z-index: 20; display: flex; align-items: center; justify-content: center; padding: 16px; background: var(--dialog-scrim); }
.sheet { width: min(100%, 420px); max-height: 86vh; overflow-y: auto; display: flex; flex-direction: column; gap: 10px; padding: 20px; }
.sheet-title { color: var(--ink); font-size: 18px; font-weight: 700; line-height: 1.4; overflow-wrap: anywhere; }
/* 问句是黑字：它是要人回答的那一句，不是背景说明。 */
.sheet-text { color: var(--ink); font-size: 16px; line-height: 1.6; }
.sheet-actions { display: flex; flex-wrap: wrap; gap: 10px; margin-top: 4px; }
.conflict-text { color: var(--error); font-size: 14px; line-height: 1.6; }
.ui-button.danger { border-color: var(--error); background: var(--error); color: #fff; }
.ui-button.danger:active { background: #812f25; }
.page-heading { display: flex; align-items: end; justify-content: space-between; gap: 16px; }
.heading-actions { display: flex; flex-wrap: wrap; gap: 8px; }
/* 阴影只给浮层（DESIGN.md）：这是页面上的一个按钮，不是飘在页面上方的东西。 */
.upload-primary { display: flex; flex-direction: column; justify-content: center; align-items: flex-start; gap: 3px; min-width: 240px; min-height: 82px; margin: 0; padding: 10px 22px; border: 0; border-radius: 10px; background: var(--green); color: #fff; text-align: left; cursor: pointer; }
.upload-primary:disabled, .heading-actions .ui-button:disabled { opacity: .54; cursor: not-allowed; }
.upload-blocked { flex-basis: 100%; color: var(--error); font-size: 14px; line-height: 1.5; text-align: right; }
.upload-primary::after { border: 0; }
.upload-primary:hover:not(:disabled), .upload-primary:focus-visible { background: var(--green-dark); }
.upload-primary-title { font-size: 22px; font-weight: 750; }
.upload-primary-hint { font-size: 14px; color: #e4f1e9; }
/* U08：相机与文件两个按钮一行并排，相机那个占宽一些——它是「大的」那一个。 */
.upload-pair { display: flex; align-items: stretch; gap: 8px; }
.upload-pair .upload-primary { flex: 1.7 1 0; min-width: 0; }
.upload-pair .upload-files { flex: 1 1 0; min-width: 0; margin: 0; }
.page-title { display: block; margin: 8px 0 6px; font-size: 30px; font-weight: 700; }
.tabs { display: flex; gap: 24px; border-bottom: 1px solid var(--line); }
.tabs button { min-height: 44px; margin: 0; padding: 8px 4px; border: 0; border-bottom: 3px solid transparent; border-radius: 0; background: transparent; color: var(--muted); font-size: 15px; cursor: pointer; }
.tabs button::after { border: 0; }
.tabs button.active { border-color: var(--green); color: var(--ink); font-weight: 700; }
/* 勾选条跟着人走：已完成是一张 4000px 的长页，而要勾的卡片在页底。 */
.export-bar { position: sticky; z-index: 16; top: 0; display: flex; align-items: center; flex-wrap: wrap; gap: 10px; padding: 14px 16px; border: 1px solid var(--line); border-radius: 9px; background: #f7faf7; box-shadow: 0 6px 18px #153b2b1f; }
.export-bar > text:first-child { flex: 1 1 260px; }
.export-bar .card-error { flex-basis: 100%; }
/* 待核黄：这是「要人看一眼」，不是错误，也不拦着谁。 */
.export-dupe { flex-basis: 100%; padding: 8px 12px; border-radius: 6px; color: #704007; background: #fff5e9; font-size: 15px; line-height: 1.55; }
/* 「看看选了哪些」：它开的是一份清单，不是一个动作，所以排在两个动作按钮之后、
   自己占一行。 */
.picked-toggle { flex-basis: 100%; align-self: start; min-height: 44px; margin: 0; padding: 10px 16px; font-size: 15px; }
/* ⚠️ 勾 200 张时这份清单会很长，所以它自己滚，不把导出栏撑成半屏。 */
.picked-list { display: flex; flex-direction: column; flex-basis: 100%; max-height: 268px; overflow-y: auto; border: 1px solid var(--line); border-radius: 7px; background: #fff; }
.picked-row { display: flex; align-items: center; justify-content: space-between; gap: 12px; padding: 8px 12px; border-bottom: 1px solid var(--line); }
.picked-row:last-child { border-bottom: 0; }
.picked-text { display: flex; min-width: 0; flex-direction: column; gap: 2px; }
.picked-name { color: var(--ink); font-size: 15px; font-weight: 650; overflow-wrap: anywhere; }
.picked-meta { color: var(--muted); font-size: 14px; }
.picked-drop { flex: none; min-height: 44px; padding: 10px 12px; }
/* ⚠️ sticky：回执要出现在**人按下按钮的那个位置**，不是页面顶端三千像素之外
   （见模板里那段说明）。和 `.export-bar` 同一个 `top: 0`，两者从不同时出现。 */
.export-done { position: sticky; z-index: 16; top: 0; display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 10px; padding: 12px 16px; border-color: var(--green); background: #f3f8f3; color: var(--ink); font-size: 16px; line-height: 1.6; box-shadow: 0 6px 18px #153b2b1f; }
.export-done > text { flex: 1 1 240px; min-width: 0; }
.export-done .small { flex: none; min-height: 44px; padding: 10px 16px; font-size: 15px; }

.list-toolbar { display: flex; align-items: center; flex-wrap: wrap; gap: 10px; margin-bottom: -6px; }
/* 工具栏统一 gap: 10px，于是「共 17 张」贴在「选定时间范围」右边，读起来像筛选器的一部分。
   它不是筛选器，是筛选的**结果**——多给 8px 把它和前面那一组分开。 */
.list-count { margin-left: 8px; color: var(--muted); font-size: 15px; }
/* 导出推到工具栏最右：它不是一个筛选条件，是看完之后要做的事。 */
/* ⚠️ 2026-12-17 用户反馈：「找得到，但是按钮太小了」。它是这个页签上唯一的主动作
   （其余都是筛选和排序），原来却用的是和「选定时间范围」同一档的次按钮。改成实心主
   按钮并加大，字也从「导出清单」改成「导出单据」——导出的是单据，不是一份清单。 */
.toolbar-export { margin-left: auto; min-height: 52px; padding: 12px 26px; font-size: 17px; }
.sort { position: relative; }
.sort-toggle { min-height: 44px; margin: 0; padding: 9px 14px; display: flex; align-items: center; gap: 8px; border: 1px solid var(--line); border-radius: 8px; background: #fff; color: var(--ink); font-size: 15px; font-weight: 650; cursor: pointer; }
.sort-toggle::after { border: 0; }
.caret { color: var(--muted); font-size: 14px; }
.sort-menu { position: absolute; z-index: 20; top: calc(100% + 6px); left: 0; min-width: 180px; display: flex; flex-direction: column; padding: 4px; border: 1px solid var(--line); border-radius: 9px; background: #fff; box-shadow: 0 8px 24px rgb(0 0 0 / 12%); }
.sort-item { min-height: 44px; margin: 0; padding: 10px 12px; border: 0; border-radius: 6px; background: transparent; color: var(--ink); font-size: 15px; text-align: left; cursor: pointer; }
.sort-item::after { border: 0; }
.sort-item[aria-checked="true"] { color: var(--green); background: #eef5ef; font-weight: 650; }
.chip { min-height: 44px; margin: 0; padding: 9px 16px; border: 1px solid var(--line); border-radius: 999px; background: transparent; color: var(--ink); font-size: 15px; line-height: 1.4; cursor: pointer; }
.chip::after { border: 0; }
.chip.active { border-color: var(--green); color: var(--green); background: #eef5ef; font-weight: 650; }
.range-panel { display: flex; align-items: center; flex-wrap: wrap; gap: 10px; padding: 14px 16px; border: 1px solid var(--line); border-radius: 9px; background: #fafbfa; }
.range-panel .small { min-height: 44px; padding: 10px 16px; font-size: 15px; }
.range-note { flex-basis: 100%; font-size: 14px; }
.source-filter { display: flex; flex-direction: column; gap: 8px; }
.source-filter-title { color: var(--ink); font-size: 16px; font-weight: 700; }
/* 供应商随可用宽度换行；手机上也不产生整页横向滚动。 */
.source-tags { display: flex; flex-wrap: wrap; gap: 8px; min-width: 0; }
.source-tag { max-width: 100%; min-height: 44px; margin: 0; padding: 9px 14px; border: 1px solid var(--line); border-radius: 999px; background: #fff; color: var(--ink); font-size: 14px; line-height: 1.4; overflow-wrap: anywhere; cursor: pointer; }
.source-tag::after { border: 0; }
.source-tag.active { border-color: var(--green); background: #eef5ef; color: var(--green); font-weight: 700; }
.source-tag:focus-visible { outline: 3px solid var(--focus); outline-offset: 2px; }
/* --- 供应商超过 20 家时的那套（2026-12-17）--------------------------------- */
.source-open { min-height: 44px; margin: 0; padding: 9px 16px; font-size: 15px; }
.source-panel { display: flex; flex-direction: column; gap: 8px; max-width: 460px; padding: 12px; border: 1px solid var(--line); border-radius: 9px; background: #fff; }
/* 搜索框 16px：这是要打字的地方，不能用标签那档 14px（PRODUCT.md 的字号底线）。 */
.source-search { min-height: 44px; font-size: 16px; }
.source-found { color: var(--muted); font-size: 14px; }
/* ⚠️ 面板自己滚。40 家供应商铺下来比整屏还高，而它只是个筛选器——下面的单据
   才是这一页的正事。 */
.source-panel-list { display: flex; flex-direction: column; max-height: 288px; overflow-y: auto; }
/* 「这里有 N 家」和排序切换同一行：一句读数加两个按钮，各占一头。 */
.source-order { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 8px; }
.source-order-pick { display: flex; gap: 6px; }
.order-chip { min-height: 44px; margin: 0; padding: 8px 12px; border: 1px solid var(--line); border-radius: 999px; background: #fff; color: var(--ink); font-size: 14px; line-height: 1.4; cursor: pointer; }
.order-chip::after { border: 0; }
.order-chip.active { border-color: var(--green); background: #eef5ef; color: var(--green); font-weight: 700; }
.order-chip:focus-visible { outline: 3px solid var(--focus); outline-offset: 2px; }
/* 名字吃掉剩余宽度，张数永远贴右边——两档排序切来切去时，这一列不动才看得出
   顺序变了什么。 */
.source-row { display: flex; align-items: center; justify-content: space-between; gap: 12px; min-height: 44px; margin: 0; padding: 10px 12px; border: 0; border-bottom: 1px solid var(--line); border-radius: 0; background: #fff; color: var(--ink); font-size: 15px; line-height: 1.45; text-align: left; overflow-wrap: anywhere; cursor: pointer; }
.source-row-name { min-width: 0; flex: 1; }
.source-row-count { flex: none; color: var(--muted); font-size: 14px; white-space: nowrap; }
.source-row.active .source-row-count { color: var(--green); }
.source-row::after { border: 0; }
.source-row:last-child { border-bottom: 0; }
.source-row.active { background: #eef5ef; color: var(--green); font-weight: 700; }
.source-row:focus-visible { outline: 3px solid var(--focus); outline-offset: -3px; }

.state-card { min-height: 140px; display: flex; align-items: center; justify-content: center; flex-direction: column; gap: 12px; padding: 24px; border: 1px dashed var(--line); border-radius: 9px; text-align: center; }
.state-title { color: var(--ink); font-size: 18px; font-weight: 700; line-height: 1.4; }
.state-text { max-width: 480px; font-size: 16px; line-height: 1.6; }
.state-actions { display: flex; flex-wrap: wrap; justify-content: center; gap: 10px; }
/* 失败不再长得像「空的」：实线红框加浅红底，一眼看出是坏了而不是没东西。 */
.state-error { border: 1px solid var(--error); background: #fdeeeb; }
.state-error .state-title { color: var(--error); }
/* 加载画的是骨架格子，不是一句话——它要让人看出「一会儿会出现几张卡」。 */
.skeleton-grid { display: flex; flex-direction: column; gap: 12px; }
.skeleton-note { color: var(--muted); font-size: 16px; }
.skeleton-card { gap: 12px; border-color: var(--line); }
.skeleton-face { height: 324px; border-radius: 6px; background: #eef1ed; }
.skeleton-line { height: 16px; border-radius: 4px; background: #eef1ed; }
.skeleton-line.short { width: 54%; }
.month-layout { display: grid; grid-template-columns: minmax(0, 1fr); }
/* 138px 而不是 116px：标签改成常显之后，每年第一个刻度要写全「2026 年 11 月」
   （88px），116px 的轨道只给得出 69px，又会截掉月份。 */
.month-layout.has-month-rail { grid-template-columns: minmax(0, 1fr) 138px; column-gap: 18px; }
.month-stream { min-width: 0; display: flex; flex-direction: column; gap: 30px; }
.month-section { scroll-margin-top: 24px; }
.month-heading { display: flex; align-items: center; gap: 16px; margin: 0 0 16px; color: var(--ink); font-size: 18px; font-weight: 700; }
.month-heading > view { flex: 1; border-top: 1px solid var(--line); }
/* 标题行是「名字 — 横线」，全选挤在名字和横线之间，所以它不许撑开行高。 */
.group-pick { flex: none; min-height: 44px; margin: 0; padding: 8px 14px; font-size: 15px; font-weight: 600; white-space: nowrap; }
.month-rail { position: sticky; z-index: 10; top: clamp(88px, 20vh, 220px); grid-column: 2; grid-row: 1; align-self: start; min-width: 0; display: flex; flex-direction: column; align-items: flex-end; max-height: 70vh; overflow-y: auto; padding: 8px 2px; border-right: 2px solid var(--line); background: var(--canvas); }
/* `width: 100%` 而不是写死 115px：轨道自己 `overflow` 不是 visible，按钮比它宽
   哪怕只宽 3px，露在外面的那一条就被轨道剪掉——剪的正好是标签的第一个字母。 */
.month-tick { display: flex; align-items: center; justify-content: flex-end; gap: 7px; width: 100%; min-height: 44px; margin: 0; padding: 4px 0; border: 0; background: transparent; color: var(--muted); cursor: pointer; }
.month-tick::after { border: 0; }
.tick-line { flex: none; display: block; width: 18px; height: 3px; border-radius: 3px; background: var(--muted); transition: width .15s ease, background .15s ease; }
/* 月份标签一直显示：藏起来的那一版，四个标签里三个是 `visibility: hidden`，
   第四个被 116px 的轨道截成「2026 年 …」——截掉的正好是月份。现在年份只出现在
   摊开那一年的第一个刻度上（见 `railRows`），短标签装得下，不用加宽这一列。 */
.tick-label { order: -1; min-width: 0; overflow: hidden; white-space: nowrap; text-overflow: ellipsis; text-align: right; font-size: 14px; }
.month-tick.active { color: var(--green); font-weight: 700; }
.month-tick.active .tick-line, .month-tick:hover .tick-line, .month-tick:focus-visible .tick-line { width: 34px; background: var(--green); }
/* 收起来的一整年：虚线刻度加一个「▾」，和摊开的月份刻度分得开——不然「2026 年」
   看着像「2026 年 1 月」被这一列的宽度截掉了后半截。 */
.month-tick.year-tick .tick-line { width: 18px; height: 0; border-top: 2px dashed var(--muted); background: transparent; }
.month-tick.year-tick:hover .tick-line, .month-tick.year-tick:focus-visible .tick-line { border-top-color: var(--green); background: transparent; }
.tick-caret { font-size: 14px; }
.icon-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(230px, 1fr)); gap: 18px; align-items: stretch; }
.icon-card { --type-color: #60726b; position: relative; min-width: 0; padding: 14px; display: flex; flex-direction: column; gap: 9px; overflow: hidden; border: 2px solid var(--type-color); border-radius: 11px; background: #fff; color: var(--type-color); }
.icon-card.icon-pdf { --type-color: #ba4f42; border-radius: 11px 35px 11px 11px; background: #fff9f7; }
.icon-card.icon-pdf::after { content: ''; position: absolute; top: -2px; right: -2px; width: 26px; height: 26px; border-left: 2px solid var(--type-color); border-bottom: 2px solid var(--type-color); border-radius: 0 0 0 6px; background: #fff; pointer-events: none; }
.icon-card.icon-table { --type-color: #25805d; border-radius: 7px; background: #f6fbf7; }
.icon-card.icon-photo { --type-color: #7650a4; border-radius: 14px; background: #faf7ff; }
.icon-card.icon-table::before, .icon-card.icon-photo::before { content: ''; position: absolute; top: 0; left: 0; right: 0; height: 6px; background: var(--type-color); }
.icon-card.icon-photo::before { background: linear-gradient(90deg, #7650a4 35%, #b89bd6 35%); }
/* ⚠️ `flex-wrap` 不只在窄屏：导出模式下 44px 的勾选框挤进来之后，230px 的卡片上
   「已完成」会被压断成「已完 / 成」（1440 下 17 张卡全中）。标签自己 `nowrap`，
   放不下的时候让日期换行，而不是把词拆开。 */
.icon-heading { min-height: 30px; display: flex; align-items: center; flex-wrap: wrap; gap: 7px; }
.icon-pdf .icon-heading { padding-right: 24px; }
/* ⚠️ 这里原来把勾选框压回 30px，而 `.icon-heading` 是它唯一的落点——
   底下那条 44px 的规则等于一处也没生效（2026-12-14 查出）。 */
.icon-heading .export-check { width: 44px; min-width: 44px; height: 44px; min-height: 44px; }
.icon-date { margin-left: auto; color: var(--ink); font-size: 18px; font-weight: 700; font-variant-numeric: tabular-nums; white-space: nowrap; }
.icon-open { display: block; width: 100%; min-height: 0; margin: 0; padding: 0; border: 0; background: transparent; text-align: left; cursor: pointer; }
.icon-open::after { border: 0; }
/* 焦点框用 tokens.css 的琥珀色：绿框画在绿边框的卡片上几乎看不见。 */
.icon-open:focus-visible { outline: 3px solid var(--focus); outline-offset: 3px; border-radius: 11px; }
.icon-details { min-width: 0; display: flex; flex: 1; flex-direction: column; gap: 4px; }
/* 供应商名允许折到第二行：230px 的卡上，两张「GRAND ADVANCE TRADING I…」
   截出来一模一样，谁也分不出是哪张（手机上没有悬停，title 看不到）。 */
.icon-title { display: -webkit-box; -webkit-box-orient: vertical; -webkit-line-clamp: 2; overflow: hidden; color: var(--ink); font-size: 16px; font-weight: 700; line-height: 1.35; }
.icon-subtitle { overflow: hidden; white-space: nowrap; text-overflow: ellipsis; color: var(--muted); font-size: 15px; }
/* 「待核对 N」是这一页最该被看清的数：它说的是还要人看几行。 */
.icon-review-note { align-self: flex-start; padding: 3px 9px; border-radius: 5px; color: #704007; background: #fff5e9; font-size: 15px; font-weight: 650; }
.card-hint { color: var(--muted); font-size: 14px; line-height: 1.5; }
.icon-actions { display: flex; flex-direction: column; gap: 8px; margin-top: auto; padding-top: 10px; }
/* 一张卡一个绿色主按钮，独占一行；次要动作退到下面一行，删除推到最右。 */
.card-primary { width: 100%; min-height: 44px; margin: 0; padding: 10px 14px; border: 0; border-radius: 8px; background: var(--green); color: #fff; font-size: 15px; font-weight: 600; cursor: pointer; }
.card-primary::after { border: 0; }
.card-primary:hover:not(:disabled), .card-primary:focus-visible { background: var(--green-dark); }
.card-minor { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
.card-link, .card-danger { min-height: 44px; margin: 0; padding: 8px 10px; border: 0; background: transparent; font-size: 15px; cursor: pointer; }
.card-link::after, .card-danger::after { border: 0; }
.card-link { color: var(--green); }
.card-danger { color: var(--error); }
.card-danger:disabled { opacity: .54; cursor: not-allowed; }
.icon-rename { display: flex; flex-wrap: wrap; gap: 5px; margin-top: 6px; }
.icon-rename .ui-input { width: 100%; }
.icon-rename .ui-button { min-height: 44px; padding: 10px 14px; font-size: 15px; }
.export-check { flex: none; display: grid; place-items: center; width: 44px; min-width: 44px; height: 44px; min-height: 44px; margin: 0; padding: 0; border: 0; background: transparent; cursor: pointer; }
.export-check::after { border: 0; }
.export-check:disabled { opacity: .45; cursor: not-allowed; }
.export-box { display: grid; place-items: center; width: 22px; height: 22px; border: 2px solid var(--green); border-radius: 4px; background: #fff; color: #fff; font-size: 16px; line-height: 1; }
.export-check[aria-pressed="true"] .export-box { background: var(--green); }
/* 标记按 DESIGN.md 的那套色：黄 = 还缺东西，蓝 = 正在填，绿 = 填完了，灰 = 不在流程里。
   每种都带文字，颜色只是第二层提示（PRODUCT.md 无障碍要求）。 */
.card-tag { padding: 5px 10px; border-radius: 5px; color: #704007; background: #fff5e9; font-size: 14px; font-weight: 700; white-space: nowrap; }
.card-tag.tag-todo { color: #704007; background: #fff5e9; }
.card-tag.tag-filling { color: var(--blue); background: #e7eef7; }
.card-tag.tag-done { color: #fff; background: var(--green); }
.card-tag.tag-muted { color: var(--muted); background: #eef0ed; }
.rename-note { flex-basis: 100%; font-size: 14px; }
.card-error { color: var(--error); font-size: 14px; line-height: 1.5; }
.pagination { display: flex; align-items: center; justify-content: space-between; gap: 12px; color: var(--muted); font-size: 14px; }
.page-actions { display: flex; gap: 8px; }
.page-actions .ui-button { min-width: 84px; }
@media (max-width: 899px) { .page-heading { align-items: start; flex-direction: column; }.heading-actions { width: 100%; }.heading-actions .ui-button { flex: 1; padding: 10px 8px; font-size: 15px; }.upload-primary { flex: 1; }.upload-pair { flex: 1; }.page-title { font-size: 26px; }.upload-blocked { text-align: left; } }
@media (max-width: 540px) { .heading-actions { flex-direction: column-reverse; }.upload-primary { width: 100%; min-height: 76px; }.heading-actions .ui-button { flex: none; }
  /* 窄屏上那一列是 column-reverse，所以「拍照」在最上面；这一对自己仍是一行。 */
  .upload-pair { width: 100%; }.upload-pair .upload-primary { width: auto; }.upload-pair .upload-files { flex: 1 1 0; padding: 10px 8px; font-size: 15px; } }
@media (max-width: 540px) { .month-layout.has-month-rail { grid-template-columns: minmax(0, 1fr) 42px; column-gap: 8px; }.month-rail { top: 72px; }.month-tick { width: 38px; }.tick-label { display: none; }.icon-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px; }.icon-card { padding: 8px; }.icon-heading { flex-wrap: wrap; }.icon-date { font-size: 15px; }.card-primary, .card-link, .card-danger { padding: 8px 6px; }
  /* 窄屏上这一行放不下，让它折行而不是把「还剩 N 张」截掉。 */
  .icon-subtitle { overflow: visible; white-space: normal; }.icon-open :deep(.document) { height: 190px; }.folder-face { height: 190px; }.folder-count { font-size: 30px; }
  /* 窄屏没有那片空白要填，唯一的那张文件夹卡回到竖排（F33 那条只对桌面有意义）。 */
  .intake-folders .icon-card.icon-folder:only-child { display: flex; grid-template-columns: none; grid-template-areas: none; }
  .intake-folders .icon-card.icon-folder:only-child .icon-actions { flex-direction: column; margin-top: auto; } }
</style>
