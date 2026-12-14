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
import { deleteIntakeBatch, errorMessage, exportSelectedInvoices, getInvoiceMonths, getInvoices, getUnfinishedIntake, updateInvoice, voidInvoice, type Invoice, type InvoiceMonth, type IntakeBatch, type IntakeBatchFile } from '../../shared/api'
import { formatLocalClock } from '../../shared/format'
import { confirmLeave } from '../../shared/platform/leaveGuard'
import { hasSeparateCameraEntry } from '../../shared/platform/filePicker'
import { downloadAttachment } from '../../shared/platform/download'
import DateFieldInput from './DateFieldInput.vue'
import InvoiceIconPreview from './InvoiceIconPreview.vue'
import { invoiceIconKind } from './invoiceIcon'
import SpreadsheetImport from './SpreadsheetImport.vue'
import { isCalendarDay, rangeLabel, rangeQuery } from './invoiceRange'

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
const activeMonth = ref('')
const total = ref(0)
const offset = ref(0)
const limit = 20
const state = ref<'loading' | 'ready' | 'error'>('loading')
const failure = ref('')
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
const exportFormat = ref<'csv' | 'xlsx'>('xlsx')
const selectedInvoiceIds = ref<number[]>([])
const exporting = ref(false)
const exportError = ref('')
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
/** 这份缓存是按哪一套筛选/排序取的；换了就作废。 */
let groupQueryKey = ''

// --- 「已完成」页签的排序与筛选 ----------------------------------------------
type SortKey = 'invoice_date' | 'created_at' | 'source_name'
const SORT_KEYS = ['invoice_date', 'created_at', 'source_name'] as const
const SORT_LABEL: Record<SortKey, string> = {
  invoice_date: '按收据日期排序',
  created_at: '按创建时间排序',
  source_name: '按采购商家排序',
}
const sortKey = ref<SortKey>('invoice_date')
const sortMenuOpen = ref(false)
/** 时间范围面板是否展开。范围本身存在 rangeFrom / rangeTo 里。 */
const rangeOpen = ref(false)
const rangeFrom = ref('')
const rangeTo = ref('')
let requestSequence = 0
let monthJumpLockUntil = 0

/** 筛选和排序只在「已完成」里出现，见组件顶部第 2 条。 */
const showFilters = computed(() => selected.value === 'completed')
/** 时间轴按商家分段（而不是按月）。只在「已完成」里可能为真，见 showFilters。 */
const bySource = computed(() => showFilters.value && sortKey.value === 'source_name')
const rangeActive = computed(() => isCalendarDay(rangeFrom.value) || isCalendarDay(rangeTo.value))
const rangeText = computed(() => rangeLabel(
  isCalendarDay(rangeFrom.value) ? rangeFrom.value : '',
  isCalendarDay(rangeTo.value) ? rangeTo.value : '',
))
const pageLabel = computed(() => total.value === 0
  ? '0 张'
  : `${offset.value + 1}–${Math.min(offset.value + items.value.length, total.value)} / ${total.value} 张`)
const statusLabel: Record<Invoice['status'], string> = {
  draft: '草稿', in_review: '审核中', ready_to_complete: '待完成', completed: '已完成',
  voided: '已作废', not_purchase: '不是进货单'
}

/**
 * 这张单据落在时间轴的哪一段。
 *
 * 按商家排序时用服务端给的 `source_key`（规范化来源名），不用 `source_name`：
 * `Costco` 与 `COSTCO` 是同一家，照显示名分段会让它在页面上出现两次。
 */
function groupOf(invoice: Invoice): string {
  if (bySource.value) return invoice.source_key
  const value = selected.value === 'completed' && sortKey.value === 'invoice_date'
    ? invoice.invoice_date : invoice.uploaded_at
  return value?.slice(0, 7) || 'undated'
}
/** 分段标题上的那一行字。商家名是数据，月份是排版，所以显示名由调用方给。 */
function groupLabel(key: string, label?: string | null): string {
  if (key === 'unsourced') return '来源待填'
  if (label) return label
  if (key === 'undated') return '日期待填'
  const [year, month] = key.split('-')
  return `${year} 年 ${Number(month)} 月`
}
const pageMonths = computed(() => {
  const groups: { key: string; label: string | null; items: Invoice[] }[] = []
  for (const invoice of items.value) {
    const key = groupOf(invoice)
    const last = groups[groups.length - 1]
    if (last?.key === key) last.items.push(invoice)
    else groups.push({ key, label: bySource.value ? invoice.source_name : null, items: [invoice] })
  }
  return groups
})

function totalLabel(invoice: Invoice): string {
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
 * 列表查询。`offset` / `limit` 单拿出来，是因为「全选这一段」要用**同一套筛选和
 * 排序**去取别的一页——时间轴给的 `offset` / `count` 只有在同序同筛时才对得上。
 */
function buildSliceQuery(sliceOffset: number, sliceLimit: number): string {
  const base = `?completed=${selected.value === 'completed'}&limit=${sliceLimit}&offset=${sliceOffset}`
  if (!showFilters.value) return `${base}&order=created_at`
  return `${base}&order=${sortKey.value}` + rangeQuery(rangeFrom.value, rangeTo.value)
}

function buildQuery(): string {
  return buildSliceQuery(offset.value, limit)
}

function buildMonthQuery(): string {
  const base = `?completed=${selected.value === 'completed'}&order=${showFilters.value ? sortKey.value : 'created_at'}`
  return showFilters.value ? base + rangeQuery(rangeFrom.value, rangeTo.value) : base
}

async function load() {
  const sequence = ++requestSequence
  state.value = 'loading'
  failure.value = ''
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
    items.value = page.items
    batches.value = intake ? intake.batches : []
    batchTotal.value = intake ? intake.batch_total : 0
    batchLimit.value = intake ? intake.limit : 20
    moreError.value = ''
    months.value = index.months
    activeMonth.value = page.items.length ? groupOf(page.items[0]!) : ''
    total.value = page.total
    state.value = 'ready'
  } catch (error) {
    if (sequence !== requestSequence) return
    items.value = []
    batches.value = []
    batchTotal.value = 0
    months.value = []
    state.value = 'error'
    failure.value = errorMessage(error)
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
  if (!batch.files.length) return '还没有文件'
  return batch.files.length === 1 ? batch.files[0]!.original_name : `${batch.files.length} 个文件`
}

/** 三种状态，失败压过另外两种：炸了的文件是这张卡最该先被看见的事。 */
function batchStatusLabel(batch: IntakeBatch): string {
  if (failedFiles(batch).length) return '有文件处理失败'
  return batch.status === 'closed' ? '已收口' : '进行中'
}

function batchStatusKind(batch: IntakeBatch): string {
  if (failedFiles(batch).length) return 'failed'
  return batch.status === 'closed' ? 'closed' : 'open'
}

/** 「18 项 · 还剩 18 项 · 12-02 10:23 传入」 */
function batchCountLine(batch: IntakeBatch): string {
  const parts = [`${batch.item_count} 项`]
  parts.push(batch.unfinished_item_count ? `还剩 ${batch.unfinished_item_count} 项` : '都已填完')
  const clock = formatLocalClock(batch.created_at)
  if (clock) parts.push(`${clock} 传入`)
  return parts.join(' · ')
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
  id: number, result: Awaited<ReturnType<typeof deleteIntakeBatch>>
): string {
  const head = `#${id}：已删 ${result.removed_item_count} 项`
    + (result.removed_file_count ? `、${result.removed_file_count} 份文件` : '')
  if (!result.kept_items.length) return `${head}，这个任务已经删掉。`
  const invoices = [...new Set(result.kept_items
    .map((item) => item.invoice_id)
    .filter((invoiceId): invoiceId is number => invoiceId !== null))]
  const one = result.kept_items.length === 1
  const named = invoices.length
    ? `${one ? '它' : '它们'}的草稿是单据 ${invoices.map((invoiceId) => `#${invoiceId}`).join('、')}`
    : `${one ? '它' : '它们'}还挂在草稿上`
  return `${head}；${result.kept_items.length} 项已经开始填表，${named}，`
    + `要删去${one ? '那' : '各自那'}张单据上删。`
}

function askDeleteBatch(batch: IntakeBatch) {
  deleteAsk.value = batch
  batchDeleteError.value = ''
}

function closeDeleteBatch() {
  if (batchDeleting.value) return
  deleteAsk.value = null
  batchDeleteError.value = ''
}

async function confirmDeleteBatch() {
  const batch = deleteAsk.value
  if (!batch || batchDeleting.value) return
  batchDeleting.value = true
  batchDeleteError.value = ''
  try {
    const result = await deleteIntakeBatch(batch.id)
    batchNotice.value = deletedNotice(batch.id, result)
    deleteAsk.value = null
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
  } catch (error) { moreError.value = errorMessage(error) }
  finally { moreBusy.value = false }
}

async function jumpToMonth(month: InvoiceMonth) {
  const pageHasMonth = pageMonths.value.some((group) => group.key === month.key)
  if (!pageHasMonth) {
    offset.value = month.offset
    await load()
  }
  await nextTick()
  activeMonth.value = month.key
  monthJumpLockUntil = Date.now() + 450
  // ⚠️ 锚点用的是本页第几段，不是组键：商家名里有空格、撇号和句点，拼进
  // `#id` 选择器就不是一个合法选择器了，滚动会整个失效。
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

function showCompleted() {
  selected.value = 'completed'
  offset.value = 0
  void load()
}

async function beginExport(format: 'csv' | 'xlsx') {
  if (!await confirmLeave()) return
  exportFormat.value = format
  exportMode.value = true
  exportError.value = ''
  importing.value = false
  selected.value = 'completed'
  offset.value = 0
  rangeFrom.value = ''
  rangeTo.value = ''
  rangeOpen.value = false
  sortMenuOpen.value = false
  void load()
}

/** 这一段是不是已经整段勾上了。没取过这一段就谈不上「全选过」。 */
function groupAllPicked(key: string): boolean {
  const ids = groupIds.value[key]
  if (!ids?.length) return false
  const picked = new Set(selectedInvoiceIds.value)
  return ids.every((id) => picked.has(id))
}

/** 分段标题旁那个按钮上的字。 */
function groupPickLabel(key: string): string {
  if (groupBusy.value === key) return '正在选…'
  if (groupAllPicked(key)) return '取消全选'
  return bySource.value ? '全选这一家' : '全选本月'
}

/**
 * 整段勾选 / 整段取消（2026-12-02 反馈：不想一张张点）。
 *
 * 取的是**整段**，不是这一页：段的边界来自时间轴索引（`/invoices/months` 的
 * `offset` / `count`），它和列表同序同筛，所以照它切片拿回来的就是这一段的全部。
 * 服务端单页上限 100，所以超过就分几次取。
 */
async function toggleGroup(key: string) {
  if (!exportMode.value || selected.value !== 'completed' || groupBusy.value) return
  exportError.value = ''
  if (groupAllPicked(key)) {
    const drop = new Set(groupIds.value[key])
    selectedInvoiceIds.value = selectedInvoiceIds.value.filter((id) => !drop.has(id))
    return
  }
  let ids = groupIds.value[key]
  if (!ids) {
    const slice = months.value.find((month) => month.key === key)
    if (!slice) { exportError.value = '这一段的位置读不到了，请点一下「刷新」再试。'; return }
    groupBusy.value = key
    try {
      const found: number[] = []
      for (let read = 0; read < slice.count; read += PICK_CHUNK) {
        const page = await getInvoices(
          buildSliceQuery(slice.offset + read, Math.min(PICK_CHUNK, slice.count - read)))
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
  if (!ids.length) { exportError.value = '这一段里没有可以导出的已完成单据。'; return }
  const union = [...new Set([...selectedInvoiceIds.value, ...ids])]
  // ⚠️ 超了就**一张都不勾**，并把三个数字都说出来。勾一部分会让人以为选的是
  // 整个月，而下载出来的是半个月——这种错在账上最难发现。
  if (union.length > EXPORT_MAX) {
    exportError.value = `这一段有 ${ids.length} 张，和已勾选的合起来 ${union.length} 张，`
      + `超过一次最多 ${EXPORT_MAX} 张。请先下载这一批，或分两次选。`
    return
  }
  selectedInvoiceIds.value = union
}

function toggleExport(invoice: Invoice) {
  if (!exportMode.value || invoice.status !== 'completed') return
  const ids = selectedInvoiceIds.value
  if (!ids.includes(invoice.id) && ids.length >= EXPORT_MAX) {
    exportError.value = `一次最多选择 ${EXPORT_MAX} 张单据，请先下载这一批。`
    return
  }
  selectedInvoiceIds.value = ids.includes(invoice.id)
    ? ids.filter((id) => id !== invoice.id) : [...ids, invoice.id]
  exportError.value = ''
}

function cancelExport() {
  exportMode.value = false
  selectedInvoiceIds.value = []
  exportError.value = ''
}

async function downloadSelected() {
  if (exporting.value || selectedInvoiceIds.value.length === 0) return
  exporting.value = true
  exportError.value = ''
  try {
    const response = await exportSelectedInvoices(exportFormat.value, selectedInvoiceIds.value)
    downloadAttachment(response, `purchase-ledger.${exportFormat.value}`)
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
  const name = invoice.source_name ? `${invoice.source_name}（单据 #${invoice.id}）` : `单据 #${invoice.id}`
  const confirmed = await new Promise<boolean>((resolve) => uni.showModal({
    title: '删除这张单据',
    content: `${name}会连同上传的原件一起删掉。同一个文件之后可以重新上传。`,
    confirmText: '删除', cancelText: '取消',
    confirmColor: '#9a3b2f',
    success: (result) => resolve(Boolean(result.confirm)), fail: () => resolve(false)
  }))
  if (!confirmed) return
  const bookedIds = invoice.lines.filter((line) => line.status === 'confirmed').map((line) => line.id)
  if (bookedIds.length) {
    const confirmedBooked = await new Promise<boolean>((resolve) => uni.showModal({
      title: '确认移除已入账数据',
      content: `这张单据有 ${bookedIds.length} 行已经入账。确认删除后，这些采购记录会作废，不再计入价格统计；原件也会删除。是否确认移除？`,
      confirmText: '确认移除', cancelText: '保留单据',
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

onMounted(() => {
  syncCameraEntry()
  void load()
  // #ifdef H5
  window.addEventListener('scroll', syncActiveMonth, { passive: true })
  window.addEventListener('resize', syncCameraEntry, { passive: true })
  // #endif
})
onUnmounted(() => {
  // #ifdef H5
  window.removeEventListener('scroll', syncActiveMonth)
  window.removeEventListener('resize', syncCameraEntry)
  // #endif
})
defineExpose({ refresh: load, showCompleted })
</script>

<template>
  <view class="list-layout">
    <view class="page-heading">
      <view><text class="eyebrow">WORKSPACE / 单据库</text><text class="page-title">单据库</text><text class="muted">查看待处理与已完成的采购单据</text></view>
      <!-- U08：能拍照的设备上，「上传单据」拆成两个**并排**的按钮——大的「拍照」一下
           直达相机，「选择文件」还是今天那条路（系统选择器）。点哪个都是**一次**点击，
           都进同一个批次、同一张整理页；⚠️ 这不是恢复第 38 节撤掉的那个弹层。
           桌面只显示一个「上传单据」，不多摆一个按不动的相机。
           .upload-pair 在 540px 以下也保持一行，「并排」在手机上才算成立。 -->
      <view class="heading-actions"><button class="ui-button secondary" :aria-expanded="importing" @click="toggleImport">{{ importing ? '收起表格' : '导入表格 / 导出清单' }}</button><view v-if="cameraEntry" class="upload-pair"><button class="upload-primary" @click="emit('shoot')"><text class="upload-primary-title">＋ 拍照</text><text class="upload-primary-hint">保留本张，继续拍下一张</text></button><button class="ui-button secondary upload-files" @click="emit('upload')">选择文件</button></view><button v-else class="upload-primary" @click="emit('upload')"><text class="upload-primary-title">＋ 上传单据</text><text class="upload-primary-hint">拍照或选择文件</text></button></view>
    </view>

    <SpreadsheetImport v-if="importing" @created="uploaded" @open-existing="uploaded" @select-export="beginExport" @close="importing = false" />

    <view class="tabs" aria-label="单据状态">
      <button :class="{ active: selected === 'pending' }" :aria-current="selected === 'pending' ? 'page' : undefined" @click="selectTab('pending')">待处理</button>
      <button :class="{ active: selected === 'completed' }" :aria-current="selected === 'completed' ? 'page' : undefined" @click="selectTab('completed')">已完成</button>
    </view>

    <view v-if="exportMode" class="export-bar" role="group" aria-label="采购清单导出">
      <text>{{ selected === 'completed' ? '勾选下面要导出的已完成单据。' : '待处理单据不能勾选导出，请切到「已完成」。' }}已选 {{ selectedInvoiceIds.length }} 张 · {{ exportFormat.toUpperCase() }}</text>
      <button class="ui-button" :disabled="selectedInvoiceIds.length === 0 || exporting" @click="downloadSelected">{{ exporting ? '正在下载…' : `下载所选（${selectedInvoiceIds.length}）` }}</button>
      <button class="ui-button secondary" :disabled="exporting" @click="cancelExport">取消</button>
      <text v-if="exportError" class="card-error" role="alert">{{ exportError }}</text>
    </view>

    <!-- 已完成页签保留排序和日期筛选。 -->
    <view v-if="showFilters" class="list-toolbar" role="group" aria-label="单据筛选工具栏">
      <view class="sort">
        <button class="sort-toggle" :aria-expanded="sortMenuOpen" @click="sortMenuOpen = !sortMenuOpen">
          {{ SORT_LABEL[sortKey] }}<text class="caret" aria-hidden="true">▾</text>
        </button>
        <view v-if="sortMenuOpen" class="sort-menu" role="menu">
          <button v-for="key in SORT_KEYS" :key="key" class="sort-item"
            role="menuitemradio" :aria-checked="sortKey === key" @click="chooseSort(key)">
            {{ SORT_LABEL[key] }}
          </button>
        </view>
      </view>

      <button class="chip" :class="{ active: rangeActive }" :aria-expanded="rangeOpen" @click="toggleRangePanel">
        {{ rangeActive ? rangeText : '选定时间范围' }}
      </button>
    </view>

    <view v-if="showFilters && rangeOpen" class="range-panel">
      <DateFieldInput :model-value="rangeFrom" label="开始" @update:model-value="rangeTyped('from', $event)" />
      <text class="muted" aria-hidden="true">至</text>
      <DateFieldInput :model-value="rangeTo" label="结束" @update:model-value="rangeTyped('to', $event)" />
      <button class="ui-button secondary small" :disabled="!rangeFrom && !rangeTo" @click="clearRange">清除</button>
      <text class="muted range-note">按单据上的采购日期筛，不是录入时间。留空一端表示那一端不限。</text>
    </view>

    <view v-if="batchNotice" class="ui-card batch-notice" role="status" aria-live="polite">
      <text>{{ batchNotice }}</text>
      <button class="ui-button secondary small" @click="batchNotice = ''">知道了</button>
    </view>

    <!-- U10：没做完的上传任务是**文件夹卡片**，一次上传一张，与下面的单据并排在
         「待处理」里。粒度不同是故意的：纸不单独出现，整个任务才出现一次。
         这一页只删整个任务——删一份文件去它的上传页，删一页去整理页。 -->
    <view v-if="state === 'ready' && selected === 'pending' && batches.length" class="intake-folders">
      <view class="folders-heading">
        <text class="folders-title">还没整理完的上传任务 · {{ batchTotal }}</text>
      </view>
      <view class="icon-grid" aria-label="还没整理完的上传任务">
        <view v-for="batch in batches" :key="`batch-${batch.id}`" class="ui-card icon-card icon-folder" :data-batch-id="batch.id">
          <view class="icon-heading">
            <text class="card-tag" :class="`folder-${batchStatusKind(batch)}`">{{ batchStatusLabel(batch) }}</text>
            <text class="icon-date">#{{ batch.id }}</text>
          </view>
          <button class="icon-open" :aria-label="`打开上传任务 ${batchLabel(batch)}`" @click="emit('openBatch', batch.id)">
            <view class="document folder-face">
              <view class="document-top"><text>文件夹</text></view>
              <view class="document-window folder-window">
                <text class="folder-count">{{ batch.item_count }}</text>
                <text class="folder-count-unit">项内容</text>
                <text class="folder-files">{{ batch.files.length }} 份文件</text>
              </view>
            </view>
          </button>
          <view class="icon-details">
            <text class="icon-title" :title="batchLabel(batch)">{{ batchLabel(batch) }}</text>
            <text class="icon-subtitle" :title="batchCountLine(batch)">{{ batchCountLine(batch) }}</text>
            <text v-for="file in failedFiles(batch)" :key="`failed-${file.id}`" class="card-error" role="alert">
              {{ file.original_name }}：{{ file.error ? file.error.message : '处理失败' }}
            </text>
            <view class="icon-actions">
              <button @click="emit('openBatch', batch.id)">打开任务</button>
              <!-- 「要扔的是一整个任务」那一层只在这里；一份文件在上传页，几页在整理页。 -->
              <button class="danger" @click="askDeleteBatch(batch)">删除整个任务</button>
            </view>
          </view>
        </view>
      </view>
      <view v-if="batches.length < batchTotal" class="folders-more">
        <button class="ui-button secondary small" :disabled="moreBusy" @click="loadMoreBatches">
          {{ moreBusy ? '正在加载…' : `加载更多任务（共 ${batchTotal} 个）` }}
        </button>
        <text v-if="moreError" class="card-error" role="alert">{{ moreError }}</text>
      </view>
    </view>

    <view v-if="state === 'loading'" class="state-card" role="status" aria-live="polite">正在加载单据…</view>
    <view v-else-if="state === 'error'" class="state-card" role="alert"><text>单据加载失败：{{ failure }}</text><button class="ui-button secondary" @click="load">重试</button></view>
    <view v-else-if="items.length === 0 && (selected === 'completed' || !batches.length)" class="state-card" role="status">
      <text v-if="showFilters && rangeActive">{{ rangeText }}没有已完成单据。</text>
      <text v-else>{{ selected === 'pending' ? '暂无待处理单据' : '暂无已完成单据' }}</text>
      <button v-if="showFilters && rangeActive" class="ui-button secondary" @click="clearRange">看全部</button>
      <button v-else-if="selected === 'pending'" class="ui-button" @click="emit('upload')">上传单据</button>
      <text v-else-if="selected === 'completed'" class="muted">完成审核的单据会显示在这里。</text>
    </view>
    <view v-else-if="items.length" class="month-layout" :class="{ 'has-month-rail': months.length > 0 }" :aria-label="bySource ? '按采购商家排列的单据' : '按月份排列的单据'">
      <view class="month-stream">
      <view v-for="(group, index) in pageMonths" :id="`invoice-group-${index}`" :key="group.key" class="month-section" :data-month-key="group.key">
        <!-- 分段标题旁的「全选」：勾的是**整段**，不只是这一页（2026-12-02 反馈）。
             只在导出勾选中、而且在「已完成」里出现——待处理的单据本来就不能导出。 -->
        <view class="month-heading">
          <text>{{ groupLabel(group.key, group.label) }}</text>
          <button v-if="exportMode && selected === 'completed'" class="ui-button secondary group-pick"
            :disabled="groupBusy !== '' || exporting"
            :aria-pressed="groupAllPicked(group.key) ? 'true' : 'false'"
            :aria-label="`${groupAllPicked(group.key) ? '取消全选' : '全选'} ${groupLabel(group.key, group.label)} 的全部已完成单据`"
            @click="toggleGroup(group.key)">{{ groupPickLabel(group.key) }}</button>
          <view aria-hidden="true"></view>
        </view>
        <view class="icon-grid" aria-label="单据">
      <view v-for="invoice in group.items" :key="invoice.id" class="ui-card icon-card" :class="`icon-${invoiceIconKind(invoice)}`" :data-invoice-id="invoice.id">
        <view class="icon-heading">
          <button v-if="exportMode" class="export-check" role="checkbox"
            :aria-label="invoice.status === 'completed' ? `导出${invoice.source_name || '单据'}` : '待处理单据不能导出'"
            :aria-checked="selectedInvoiceIds.includes(invoice.id)" :disabled="invoice.status !== 'completed'"
            @click="toggleExport(invoice)"><text class="export-box" aria-hidden="true">{{ selectedInvoiceIds.includes(invoice.id) ? '✓' : '' }}</text></button>
          <text class="card-tag">{{ statusLabel[invoice.status] }}</text>
          <text class="icon-date">{{ invoice.invoice_date || '日期待填' }}</text>
        </view>
        <button class="icon-open" :aria-label="`查看${invoice.source_name || '单据'}的详情`" @click="emit('open', invoice.id)">
          <InvoiceIconPreview :invoice="invoice" />
        </button>
        <view class="icon-details">
          <text class="icon-title" :title="invoice.source_name || '来源待填'">{{ invoice.source_name || '来源待填' }}</text>
          <text v-if="invoice.invoice_total !== null" class="icon-subtitle" :title="`总金额 ${totalLabel(invoice)}`">总金额 {{ totalLabel(invoice) }}</text>
          <text v-if="invoice.reconciliation.pending_count" class="icon-review-note">待核对 {{ invoice.reconciliation.pending_count }}</text>
          <view v-if="renamingId === invoice.id" class="icon-rename">
            <input v-model="renameText" class="ui-input" aria-label="单据来源名称" placeholder="输入单据名称" maxlength="120" @confirm="saveRename(invoice.id)" />
            <button class="ui-button" :disabled="renamingBusy" @click="saveRename(invoice.id)">保存</button>
            <button class="ui-button secondary" :disabled="renamingBusy" @click="renamingId = null">取消</button>
            <text v-if="invoice.status === 'completed'" class="muted rename-note">已入账采购记录的来源名称不会随之改变。</text>
            <text v-if="renameError" class="card-error" role="alert">{{ renameError }}</text>
          </view>
          <view v-else class="icon-actions">
            <button @click="emit('open', invoice.id)">查看详情</button>
            <button @click="startRename(invoice)">重命名</button>
            <button class="danger" :disabled="deletingId === invoice.id" @click="removeInvoice(invoice)">{{ deletingId === invoice.id ? '删除中…' : '删除' }}</button>
          </view>
          <text v-if="deleteError[invoice.id]" class="card-error" role="alert">{{ deleteError[invoice.id] }}</text>
        </view>
      </view>
        </view>
      </view>
      </view>
      <view v-if="months.length" class="month-rail" role="navigation" :aria-label="bySource ? '采购商家时间轴' : '月份时间轴'">
        <button v-for="month in months" :key="month.key" class="month-tick"
          :class="{ active: activeMonth === month.key }" :aria-label="`跳到 ${groupLabel(month.key, month.label)}，${month.count} 张单据`"
          :aria-current="activeMonth === month.key ? 'location' : undefined" :title="`${groupLabel(month.key, month.label)} · ${month.count} 张`"
          @click="jumpToMonth(month)"><text class="tick-line" aria-hidden="true"></text><text class="tick-label">{{ groupLabel(month.key, month.label) }}</text></button>
      </view>
    </view>
    <view v-if="state === 'ready' && total > 0" class="pagination">
      <text>{{ pageLabel }}</text>
      <view class="page-actions"><button class="ui-button secondary" :disabled="offset === 0" @click="changePage(-1)">上一页</button><button class="ui-button secondary" :disabled="offset + items.length >= total" @click="changePage(1)">下一页</button></view>
    </view>

    <!-- 删除不可撤销，所以它问一次；⚠️ 有在填的流程时这里**不给删**，只给一条
         去撤销的路（见 `keptAhead` 上的说明）。 -->
    <view v-if="deleteAsk" class="overlay" @click.self="closeDeleteBatch">
      <view class="ui-card sheet" role="dialog" aria-modal="true" aria-label="删除整个任务">
        <text class="sheet-title">删除整个上传任务 #{{ deleteAsk.id }}？</text>
        <text class="muted">{{ batchLabel(deleteAsk) }} · {{ deleteAsk.item_count }} 项</text>
        <text class="sheet-text">删除任务会清空所有已上传的文件，是否确认删除？</text>
        <text v-if="keptAhead(deleteAsk)" class="conflict-text">
          有在进行中的流程，无法删除，是否前往撤销任务
        </text>
        <text v-if="batchDeleteError" class="conflict-text" role="alert">{{ batchDeleteError }}</text>
        <view class="sheet-actions">
          <button v-if="keptAhead(deleteAsk)" class="ui-button" @click="goUndoBatch">前往撤销</button>
          <button v-else class="ui-button danger" :disabled="batchDeleting" @click="confirmDeleteBatch">
            {{ batchDeleting ? '正在删除…' : '确认删除' }}
          </button>
          <button class="ui-button secondary" :disabled="batchDeleting" @click="closeDeleteBatch">取消</button>
        </view>
      </view>
    </view>
  </view>
</template>

<style scoped>
.list-layout { display: flex; flex-direction: column; gap: 18px; }
/* U10：文件夹是第四种卡片样式，与 pdf / 表格 / 照片同一套尺寸，只换颜色和缺角。 */
.intake-folders { display: flex; flex-direction: column; gap: 10px; }
.folders-heading { display: flex; flex-wrap: wrap; align-items: baseline; gap: 4px 12px; }
.folders-title { color: var(--ink); font-size: 15px; font-weight: 700; }
.folders-more { display: flex; flex-direction: column; align-items: flex-start; gap: 6px; }
.batch-notice { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 10px; padding: 12px 16px; border-color: var(--green); background: #f3f8f3; color: var(--ink); font-size: 14px; line-height: 1.6; }
.batch-notice > text { flex: 1 1 240px; min-width: 0; }
.batch-notice .small { flex: none; min-height: 36px; padding: 6px 12px; font-size: 13px; }
.icon-card.icon-folder { --type-color: #b6811f; border-radius: 4px 11px 11px 11px; background: #fffbf1; }
/* 左上角那个凸起的页签：文件夹之所以一眼看出来不是一张纸。 */
.icon-card.icon-folder::before { content: ''; position: absolute; top: 0; left: 0; width: 92px; height: 9px; background: var(--type-color); border-radius: 0 7px 0 0; }
/* 与 InvoiceIconPreview 的 `.document` 同尺寸：文件夹与纸在一个网格里要齐。 */
.folder-face { height: 324px; overflow: hidden; box-sizing: border-box; }
.folder-face .document-top { height: 30px; display: flex; align-items: center; color: inherit; font-size: 12px; font-weight: 750; letter-spacing: .06em; }
.folder-window { height: calc(100% - 30px); display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 2px; overflow: hidden; border: 1px dashed #e0cb97; border-radius: 5px; background: #fffdf7; }
.ui-button.small { min-height: 38px; padding: 6px 14px; font-size: 13px; }
.folder-count { color: var(--type-color); font-size: 40px; font-weight: 750; line-height: 1.1; }
.folder-count-unit { color: var(--type-color); font-size: 13px; font-weight: 650; }
.folder-files { margin-top: 8px; color: var(--muted); font-size: 12px; }
.card-tag.folder-open { color: var(--green); background: #e8f3ec; }
.card-tag.folder-closed { color: var(--muted); background: #eef0ed; }
.card-tag.folder-failed { color: var(--error); background: #fdeeeb; }
.overlay { position: fixed; inset: 0; z-index: 20; display: flex; align-items: center; justify-content: center; padding: 16px; background: var(--dialog-scrim); }
.sheet { width: min(100%, 420px); max-height: 86vh; overflow-y: auto; display: flex; flex-direction: column; gap: 10px; padding: 20px; }
.sheet-title { color: var(--ink); font-size: 16px; font-weight: 700; overflow-wrap: anywhere; }
/* 问句是黑字：它是要人回答的那一句，不是背景说明。 */
.sheet-text { color: var(--ink); font-size: 14px; line-height: 1.6; }
.sheet-actions { display: flex; flex-wrap: wrap; gap: 10px; margin-top: 4px; }
.conflict-text { color: var(--error); font-size: 14px; line-height: 1.6; }
.ui-button.danger { border-color: var(--error); background: var(--error); color: #fff; }
.ui-button.danger:active { background: #812f25; }
.page-heading { display: flex; align-items: end; justify-content: space-between; gap: 16px; }
.heading-actions { display: flex; flex-wrap: wrap; gap: 8px; }
.upload-primary { display: flex; flex-direction: column; justify-content: center; align-items: flex-start; gap: 3px; min-width: 240px; min-height: 82px; margin: 0; padding: 10px 22px; border: 0; border-radius: 10px; background: var(--green); color: #fff; text-align: left; cursor: pointer; box-shadow: 0 5px 14px #176b4b30; }
.upload-primary::after { border: 0; }
.upload-primary:hover, .upload-primary:focus-visible { filter: brightness(1.08); }
.upload-primary-title { font-size: 22px; font-weight: 750; }
.upload-primary-hint { font-size: 12px; opacity: .87; }
/* U08：相机与文件两个按钮一行并排，相机那个占宽一些——它是「大的」那一个。 */
.upload-pair { display: flex; align-items: stretch; gap: 8px; }
.upload-pair .upload-primary { flex: 1.7 1 0; min-width: 0; }
.upload-pair .upload-files { flex: 1 1 0; min-width: 0; margin: 0; }
.page-title { display: block; margin: 8px 0 6px; font-size: 30px; font-weight: 700; }
.tabs { display: flex; gap: 24px; border-bottom: 1px solid var(--line); }
.tabs button { min-height: 44px; margin: 0; padding: 8px 4px; border: 0; border-bottom: 3px solid transparent; border-radius: 0; background: transparent; color: var(--muted); font-size: 15px; cursor: pointer; }
.tabs button::after { border: 0; }
.tabs button.active { border-color: var(--green); color: var(--ink); font-weight: 700; }
.export-bar { display: flex; align-items: center; flex-wrap: wrap; gap: 10px; padding: 14px 16px; border: 1px solid var(--line); border-radius: 9px; background: #f7faf7; }
.export-bar > text:first-child { flex: 1 1 260px; }
.export-bar .card-error { flex-basis: 100%; }

.list-toolbar { display: flex; align-items: center; flex-wrap: wrap; gap: 10px; margin-bottom: -6px; }
.sort { position: relative; }
.sort-toggle { min-height: 40px; margin: 0; padding: 7px 14px; display: flex; align-items: center; gap: 8px; border: 1px solid var(--line); border-radius: 8px; background: #fff; color: var(--ink); font-size: 14px; font-weight: 650; cursor: pointer; }
.sort-toggle::after { border: 0; }
.caret { color: var(--muted); font-size: 12px; }
.sort-menu { position: absolute; z-index: 20; top: calc(100% + 6px); left: 0; min-width: 180px; display: flex; flex-direction: column; padding: 4px; border: 1px solid var(--line); border-radius: 9px; background: #fff; box-shadow: 0 8px 24px rgb(0 0 0 / 12%); }
.sort-item { min-height: 40px; margin: 0; padding: 8px 12px; border: 0; border-radius: 6px; background: transparent; color: var(--ink); font-size: 14px; text-align: left; cursor: pointer; }
.sort-item::after { border: 0; }
.sort-item[aria-checked="true"] { color: var(--green); background: #eef5ef; font-weight: 650; }
.chip { min-height: 40px; margin: 0; padding: 7px 14px; border: 1px solid var(--line); border-radius: 999px; background: transparent; color: var(--muted); font-size: 14px; line-height: 1.4; cursor: pointer; }
.chip::after { border: 0; }
.chip.active { border-color: var(--green); color: var(--green); background: #eef5ef; font-weight: 650; }
.range-panel { display: flex; align-items: center; flex-wrap: wrap; gap: 10px; padding: 14px 16px; border: 1px solid var(--line); border-radius: 9px; background: #fafbfa; }
.range-panel .small { min-height: 40px; padding: 6px 14px; font-size: 13px; }
.range-note { flex-basis: 100%; font-size: 13px; }

.state-card { min-height: 140px; display: flex; align-items: center; justify-content: center; flex-direction: column; gap: 12px; padding: 24px; border: 1px dashed var(--line); border-radius: 9px; text-align: center; }
.month-layout { display: grid; grid-template-columns: minmax(0, 1fr); }
.month-layout.has-month-rail { grid-template-columns: minmax(0, 1fr) 116px; column-gap: 18px; }
.month-stream { min-width: 0; display: flex; flex-direction: column; gap: 30px; }
.month-section { scroll-margin-top: 24px; }
.month-heading { display: flex; align-items: center; gap: 16px; margin: 0 0 16px; color: var(--ink); font-size: 18px; font-weight: 700; }
.month-heading > view { flex: 1; border-top: 1px solid var(--line); }
/* 标题行是「名字 — 横线」，全选挤在名字和横线之间，所以它不许撑开行高。 */
.group-pick { flex: none; min-height: 32px; margin: 0; padding: 4px 12px; font-size: 13px; font-weight: 600; white-space: nowrap; }
.month-rail { position: sticky; z-index: 10; top: clamp(88px, 20vh, 220px); grid-column: 2; grid-row: 1; align-self: start; min-width: 0; display: flex; flex-direction: column; align-items: flex-end; max-height: 70vh; overflow-y: auto; padding: 8px 2px; border-right: 2px solid var(--line); background: var(--canvas); }
/* `width: 100%` 而不是写死 115px：轨道自己 `overflow` 不是 visible，按钮比它宽
   哪怕只宽 3px，露在外面的那一条就被轨道剪掉——剪的正好是标签的第一个字母。 */
.month-tick { display: flex; align-items: center; justify-content: flex-end; gap: 7px; width: 100%; min-height: 36px; margin: 0; padding: 4px 0; border: 0; background: transparent; color: var(--muted); cursor: pointer; }
.month-tick::after { border: 0; }
.tick-line { flex: none; display: block; width: 18px; height: 3px; border-radius: 3px; background: var(--muted); transition: width .15s ease, background .15s ease; }
/* 商家名比「2026 年 11 月」长得多，所以这里要截断：轨道只有 115px 宽，
   让它溢出会把名字糊到右边的单据卡上。完整名字留在 title 里。
   ⚠️ 必须 `text-align: left`：靠右对齐时被切掉的是**开头**，于是
   `FNG YUAN MEAT` 显示成「NG YUAN …」——省略号在尾巴上，第一个字母却没了。
   认一家店靠的是前几个字，所以宁可丢尾巴。 */
.tick-label { order: -1; min-width: 0; overflow: hidden; visibility: hidden; white-space: nowrap; text-overflow: ellipsis; text-align: left; font-size: 12px; }
.month-tick.active { color: var(--green); }
.month-tick.active .tick-line, .month-tick:hover .tick-line, .month-tick:focus-visible .tick-line { width: 34px; background: var(--green); }
.month-tick.active .tick-label, .month-tick:hover .tick-label, .month-tick:focus-visible .tick-label { visibility: visible; }
.icon-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(230px, 1fr)); gap: 18px; align-items: stretch; }
.icon-card { --type-color: #60726b; position: relative; min-width: 0; padding: 14px; display: flex; flex-direction: column; gap: 9px; overflow: hidden; border: 2px solid var(--type-color); border-radius: 11px; background: #fff; color: var(--type-color); }
.icon-card.icon-pdf { --type-color: #ba4f42; border-radius: 11px 35px 11px 11px; background: #fff9f7; }
.icon-card.icon-pdf::after { content: ''; position: absolute; top: -2px; right: -2px; width: 26px; height: 26px; border-left: 2px solid var(--type-color); border-bottom: 2px solid var(--type-color); border-radius: 0 0 0 6px; background: #fff; pointer-events: none; }
.icon-card.icon-table { --type-color: #25805d; border-radius: 7px; background: #f6fbf7; }
.icon-card.icon-photo { --type-color: #7650a4; border-radius: 14px; background: #faf7ff; }
.icon-card.icon-table::before, .icon-card.icon-photo::before { content: ''; position: absolute; top: 0; left: 0; right: 0; height: 6px; background: var(--type-color); }
.icon-card.icon-photo::before { background: linear-gradient(90deg, #7650a4 35%, #b89bd6 35%); }
.icon-heading { min-height: 30px; display: flex; align-items: center; gap: 7px; }
.icon-pdf .icon-heading { padding-right: 24px; }
.icon-heading .export-check { width: 30px; min-width: 30px; height: 30px; min-height: 30px; }
.icon-date { margin-left: auto; color: var(--ink); font-size: 18px; font-weight: 700; font-variant-numeric: tabular-nums; white-space: nowrap; }
.icon-open { display: block; width: 100%; min-height: 0; margin: 0; padding: 0; border: 0; background: transparent; text-align: left; cursor: pointer; }
.icon-open::after { border: 0; }
.icon-open:focus-visible { outline: 3px solid var(--green); outline-offset: 3px; border-radius: 11px; }
.icon-details { min-width: 0; display: flex; flex: 1; flex-direction: column; gap: 4px; }
.icon-title { overflow: hidden; white-space: nowrap; text-overflow: ellipsis; color: var(--ink); font-size: 16px; font-weight: 700; }
.icon-subtitle { overflow: hidden; white-space: nowrap; text-overflow: ellipsis; color: var(--muted); font-size: 12px; }
.icon-review-note { color: var(--warning); font-size: 12px; }
.icon-actions { display: flex; flex-wrap: wrap; gap: 6px; margin-top: auto; padding-top: 6px; }
.icon-actions button { min-height: 35px; margin: 0; padding: 4px 7px; border: 0; background: transparent; color: var(--green); font-size: 12px; cursor: pointer; }
.icon-actions button::after { border: 0; }
.icon-actions .danger { color: var(--error); }
.icon-rename { display: flex; flex-wrap: wrap; gap: 5px; margin-top: 6px; }
.icon-rename .ui-input { width: 100%; }
.icon-rename .ui-button { min-height: 35px; padding: 4px 10px; font-size: 12px; }
.export-check { flex: none; display: grid; place-items: center; width: 44px; min-width: 44px; height: 44px; min-height: 44px; margin: 0; padding: 0; border: 0; background: transparent; cursor: pointer; }
.export-check::after { border: 0; }
.export-check:disabled { opacity: .45; cursor: not-allowed; }
.export-box { display: grid; place-items: center; width: 22px; height: 22px; border: 2px solid var(--green); border-radius: 4px; background: #fff; color: #fff; font-size: 16px; line-height: 1; }
.export-check[aria-checked="true"] .export-box { background: var(--green); }
.card-tag { padding: 4px 8px; border-radius: 5px; color: var(--warning); background: #fff5e9; font-size: 12px; font-weight: 700; }
.rename-note { flex-basis: 100%; font-size: 12px; }
.card-error { color: var(--error); font-size: 13px; line-height: 1.5; }
.pagination { display: flex; align-items: center; justify-content: space-between; gap: 12px; color: var(--muted); font-size: 14px; }
.page-actions { display: flex; gap: 8px; }
.page-actions .ui-button { min-width: 84px; }
@media (max-width: 899px) { .page-heading { align-items: start; flex-direction: column; }.heading-actions { width: 100%; }.heading-actions .ui-button { flex: 1; padding: 8px; font-size: 12px; }.upload-primary { flex: 1; }.upload-pair { flex: 1; }.page-title { font-size: 26px; } }
@media (max-width: 540px) { .heading-actions { flex-direction: column-reverse; }.upload-primary { width: 100%; min-height: 76px; }.heading-actions .ui-button { flex: none; }
  /* 窄屏上那一列是 column-reverse，所以「拍照」在最上面；这一对自己仍是一行。 */
  .upload-pair { width: 100%; }.upload-pair .upload-primary { width: auto; }.upload-pair .upload-files { flex: 1 1 0; padding: 8px; font-size: 12px; } }
@media (max-width: 540px) { .month-layout.has-month-rail { grid-template-columns: minmax(0, 1fr) 42px; column-gap: 8px; }.month-rail { top: 72px; }.month-tick { width: 38px; }.tick-label { display: none; }.icon-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px; }.icon-card { padding: 8px; }.icon-heading { flex-wrap: wrap; }.icon-date { font-size: 15px; }.icon-actions button { padding: 4px; }.icon-open :deep(.document) { height: 190px; }.folder-face { height: 190px; }.folder-count { font-size: 30px; } }
</style>
