<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref } from 'vue'
import {
  ApiError, errorMessage, exportExpensesByCategory, exportWeeklyCosts, getInvoiceMonths,
  userMessage, type ImportOptions, type ImportPreview, type Invoice
} from '../../shared/api'
import { createDialogFocus } from '../../shared/platform/dialogFocus'
import { downloadAttachment } from '../../shared/platform/download'
import { formatBytes } from '../../shared/format'
import {
  isCancelledPick, pickSpreadsheet, type PickedFile
} from '../../shared/platform/filePicker'
import { confirmLeave, registerLeaveGuard } from '../../shared/platform/leaveGuard'
import { uploadOne, type UploadHandle } from '../../shared/platform/upload'
import { t, type DictKey } from '../../shared/i18n'

/**
 * ⚠️ 这个组件有三种用法：
 * 1. `batchId === null`：单据库里的「导入表格」面板。
 * 2. `batchId !== null`：上传任务页里的「表格对应」（`IntakeBatchUpload.vue`）。
 * 3. `exportOnly`：**只开「选择清单格式」对话框**，不渲染任何导入界面。
 *
 * 第 3 种是 2026-12-16 第 6 次拆按钮加的（用户 2026-12-14 拍板：「导入是上传那条路
 * 上的事，导出是看历史那条路上的事，现在挤在同一个按钮里」）。导出入口原来是
 * 「导入表格」面板**底部**的绿按钮，而面板的说明句写的是「先看一眼读出来对不对，
 * 再加进来」——一句讲导入的话压在导出按钮上方。现在「导出清单」直接挂在「已完成」
 * 的工具栏上，走这条路进来的只要这个对话框。
 */
const props = withDefaults(defineProps<{
  batchId?: number | null; initialFile?: PickedFile | null; exportOnly?: boolean
}>(), {
  batchId: null, initialFile: null, exportOnly: false
})
const emit = defineEmits<{ created: [id: number]; openExisting: [id: number]; stored: []; close: []; selectExport: [format: 'csv' | 'xlsx']; exported: [message: string] }>()
const file = ref<PickedFile | null>(props.initialFile)
const preview = ref<ImportPreview | null>(null)
const previewValid = ref(false)
const state = ref<'idle' | 'previewing' | 'creating'>('idle')
const failure = ref('')
const duplicateId = ref<number | null>(null)
const duplicateConfirmation = ref(false)
const progress = ref(0)
const sheet = ref('')
const availableSheets = ref<string[]>([])
const headerRow = ref('1')
const encoding = ref('utf-8-sig')
const delimiter = ref(',')
const numberFormat = ref('strict')
const dateOrder = ref('strict')
const sourceName = ref('')
const currency = ref('USD')
const mapping = ref<Record<string, string>>({})
const mappingConfirmed = ref(false)
/**
 * 读取设置默认收着（2026-12-15 用户拍板）。
 *
 * ⚠️ 2026-12-14 实测：选完一个 xlsx 之后，页面先要人过一遍 16 个输入框（工作表、
 * 表头所在行、文字编码、分隔符、数字格式、日期顺序、整批采购来源、整批币种，外加
 * 8 个列号），才肯让人看见一行数据——而这 16 个全都已经有能用的默认值。对初中高中
 * 电脑水平的人，「文字编码」「分隔符」这几个词本身就是一堵墙。
 *
 * 现在倒过来：选完文件直接用默认值读一遍给人看，这些框收进一句「读出来不对？」。
 */
const showSettings = ref(false)
const manualReview = ref(false)
const exportFormat = ref<'csv' | 'xlsx'>('xlsx')
// 两种导出版式差得太远（一行一品项的采购清单 vs 按类别摊开月份的费用表），连触发方式都不一样：
// 一个要回列表勾单据，一个要填月份区间。所以先弹对话框让人挑版式，挑完再问那一种自己的参数。
const exportDialog = ref(props.exportOnly)
const exportKind = ref<'ledger' | 'expenses' | 'weekly'>('ledger')
let active: UploadHandle<unknown> | null = null

/**
 * 列名。⚠️ 值是**字典 key**，不是现成的字，所以切语言这一排跟着变；英文那侧抄的是
 * 导出文件自己印的那半边表头（`spreadsheets/service.py`），界面和文件不会各说各的。
 */
const fields = [
  ['description', 'invoices.import.fieldDescription'], ['quantity', 'invoices.import.fieldQuantity'],
  ['purchase_unit', 'invoices.import.fieldPurchaseUnit'], ['unit_price', 'invoices.import.fieldUnitPrice'],
  ['line_amount', 'invoices.import.fieldLineAmount'], ['purchase_date', 'invoices.import.fieldPurchaseDate'],
  ['source_name', 'invoices.import.fieldSourceName'], ['currency', 'invoices.import.fieldCurrency']
] as const satisfies ReadonlyArray<readonly [string, DictKey]>
function fieldLabel(key: string): string {
  const found = fields.find(([field]) => field === key)?.[1]
  return t(found ?? 'invoices.import.fieldFallback')
}
const isCsv = computed(() => /\.csv$/i.test(file.value?.name ?? ''))
/**
 * 可选的工作表。
 *
 * ⚠️ 2026-12-14 实测：传一个多工作表的 xlsx，后端 400 并在 details.sheets 里把表名
 * 都列了出来，页面却只把它们写成一行灰字，要人照着一字不差手打回上面那个输入框——
 * 而那个框离报错有 450px。已经知道有哪几张，就该给选的。
 */
const sheetChoices = computed(() => (isCsv.value ? [] : availableSheets.value))
const sheetBlocked = computed(() => !preview.value && !sheet.value && sheetChoices.value.length > 1)
const issueCount = computed(() => preview.value?.rows.reduce((n, row) => n + row.review_issues.length, 0) ?? 0)
const canCreate = computed(() => !!file.value && !!preview.value && previewValid.value && state.value === 'idle'
  && mappingConfirmed.value && (issueCount.value === 0 || manualReview.value))

function invalidate() {
  previewValid.value = false
  mappingConfirmed.value = false
  manualReview.value = false
  failure.value = ''
  duplicateId.value = null
  duplicateConfirmation.value = false
}

function choose() {
  pickSpreadsheet().then((files) => {
    if (!files.length) return
    const selected = files[0]
    if (!/\.(csv|xlsx)$/i.test(selected.name)) {
      failure.value = t('invoices.import.wrongType')
      return
    }
    file.value = selected
    preview.value = null
    sheet.value = ''
    availableSheets.value = []
    mapping.value = {}
    invalidate()
    // 先读一遍给人看，不先问设置。
    void runPreview()
  }).catch((reason) => { if (!isCancelledPick(reason)) failure.value = errorMessage(reason) })
}

/**
 * 后端那句话里这一列还叫「商品描述」，界面上现在叫「品名」。两个名字指同一列，
 * 不对齐的话人会在设置里找一个不存在的东西。整句改写要动后端，先把名字对上。
 */
function failureText(raw: string): string {
  // 英文模式下 `errorMessage()` 给的已经是按 code 兜底的英文，里面没有「商品描述」，
  // 这一替换空转（见 `shared/api/errors.ts`）。
  return raw.replace(/商品描述/g, t('invoices.import.fieldDescription'))
}

/**
 * `import_metadata.notice`：后端回的那一句定值（`spreadsheets/service.py`）。
 *
 * ⚠️ 「后端来的中文」里的一处——**后端一个字没改**，前端照 `dateProblemText()`
 * 那条做法按形状换；对不上就原样回显，不编一句假的。
 */
function noticeText(raw: string): string {
  // 中文模式下字典里存的就是后端原话，查回来和 `raw` 一模一样——中文一个字没变。
  return raw.startsWith('需要修改时') ? t('invoices.import.noticeLibraryText') : raw
}

function pickSheet(name: string) {
  if (sheet.value === name || state.value !== 'idle') return
  sheet.value = name
  invalidate()
  void runPreview()
}

function options(): ImportOptions {
  const columns: Record<string, number | null> = {}
  for (const [field, value] of Object.entries(mapping.value)) {
    if (value === '0') columns[field] = null
    else if (value.trim()) {
      const parsed = Number(value)
      if (!Number.isSafeInteger(parsed) || parsed < 1) throw new Error(t('invoices.import.columnBadNumber', { field: fieldLabel(field) }))
      columns[field] = parsed
    }
  }
  // 当前界面只录采购行；显式忽略表格中的类型列，避免自动映射出调整行。
  columns.line_kind = null
  const row = Number(headerRow.value)
  if (!Number.isSafeInteger(row) || row < 1 || row > 5000) throw new Error(t('invoices.import.headerRowOutOfRange'))
  return {
    ...(!isCsv.value && sheet.value ? { sheet: sheet.value } : {}), header_row: row, mapping: columns,
    encoding: encoding.value, delimiter: delimiter.value,
    number_format: numberFormat.value, date_order: dateOrder.value,
    defaults: {
      ...(sourceName.value.trim() ? { source_name: sourceName.value.trim() } : {}),
      ...(currency.value ? { currency: currency.value } : {})
    }
  }
}

function send<T>(path: `/${string}`, selected: PickedFile, payload: ImportOptions, confirmDuplicate = false) {
  const handle = uploadOne<T>(path, selected, {
    fieldName: 'file', context: props.batchId === null ? 'invoice' : 'batch', formData: {
      options: JSON.stringify(payload),
      ...(confirmDuplicate ? { confirm_duplicate: 'true' } : {})
    },
    onProgress: (value) => { progress.value = value.progress }
  })
  active = handle
  return handle.response
}

async function runPreview() {
  if (!file.value || state.value !== 'idle') return
  const selected = file.value
  invalidate()
  state.value = 'previewing'
  progress.value = 0
  try {
    const path: `/${string}` = props.batchId === null
      ? '/api/imports/preview'
      : `/api/intake-batches/${props.batchId}/spreadsheets/preview`
    const result = await send<ImportPreview>(path, selected, options())
    preview.value = result
    previewValid.value = true
    availableSheets.value = result.sheets
    if (!sheet.value && !isCsv.value) sheet.value = result.import_metadata.sheet
    mapping.value = Object.fromEntries(Object.entries(result.import_metadata.mapping)
      .filter(([key]) => key !== 'line_kind')
      .map(([key, value]) => [key, String(value)]))
  } catch (error) {
    failure.value = failureText(errorMessage(error))
    // 读不出来，就把那排设置打开——「读出来不对？」这句话此刻已经有了答案。
    showSettings.value = true
    if (error instanceof ApiError && Array.isArray(error.details?.sheets)) {
      availableSheets.value = error.details.sheets.filter((name): name is string => typeof name === 'string')
    }
  }
  finally { state.value = 'idle'; active = null }
}

async function create() {
  if (!canCreate.value || !file.value) return
  state.value = 'creating'
  failure.value = ''
  duplicateId.value = null
  progress.value = 0
  let createdId: number | null = null
  try {
    const path: `/${string}` = props.batchId === null
      ? '/api/imports'
      : `/api/intake-batches/${props.batchId}/spreadsheets`
    const result = await send<Invoice | { batch_file_id: number }>(path, file.value, options(), duplicateConfirmation.value)
    file.value = null
    preview.value = null
    previewValid.value = false
    if (props.batchId === null && 'id' in result) createdId = result.id
    if (props.batchId !== null) emit('stored')
  } catch (error) {
    failure.value = errorMessage(error)
    if (error instanceof ApiError && error.status === 409) {
      const id = error.details?.invoice_id
      if (typeof id === 'number') duplicateId.value = id
      if (props.batchId !== null && (Array.isArray(error.details?.shared_with_batch_ids)
        || Array.isArray(error.details?.same_bytes_invoice_ids))) duplicateConfirmation.value = true
    }
  } finally { state.value = 'idle'; active = null }
  if (createdId !== null) emit('created', createdId)
}

/**
 * 关掉对话框**并告诉宿主它关了**。
 *
 * ⚠️ **三条下载路径都必须走这里**（2026-12-17 用户实测报出来的 bug）。原来
 * `downloadExpenses` / `downloadWeekly` 直接写 `exportDialog.value = false`：
 * 对话框看上去是关了，但 `exportOnly` 这条路的宿主（`InvoiceList`）还以为它开着
 * ——`exportPicker` 仍是 `true`。再点「导出单据」只是把 `true` 又赋成 `true`，
 * 没有变化就没有重新渲染，**按钮从此是死的**，必须刷新整页才能再导一次。
 *
 * 不能复用 `closeExportDialog()`：那个函数在 `expenseBusy / weeklyBusy` 为真时
 * 会早退（导出中不许关），而这里正是在 `finally` 把 busy 放掉之前调用的。
 */
function dismissExportDialog() {
  exportDialog.value = false
  closeDialogFocus()
  if (props.exportOnly) emit('close')
}

function download() {
  dismissExportDialog()
  emit('selectExport', exportFormat.value)
}

// --- 导出前先数一遍这段时间里有多少张单据 -----------------------------------
/**
 * ⚠️ **空区间照样导出，是这块屏幕最贵的一个洞**（2026-12-16 用户拍板补上守卫）。
 *
 * 实测：`POST /api/purchases/expense-export {month_from:"2026-12",month_to:"2026-12"}`
 * 返回 200，工作簿里唯一的数据行是 `合计 Total | 0.00 | 0.00`；
 * `POST /api/purchases/weekly-cost-export {2026-11-19, 2026-12-16}` 返回 200，五行
 * 周次全是 0.00、一列分类都没有。而这两个区间**正是界面自己预填的默认值**——它们
 * 取的是今天的日期（`currentMonth()` / `daysAgo()`），不是库里的数据，而库里最新的
 * 单据是 2026-11-03。老板按一下绿按钮就把空表发给记账员，要靠电话才发现。
 *
 * 守卫用的是列表和时间轴**本来就在用**的那条索引（`GET /api/invoices/months`），
 * 不加接口、不动后端：同一个区间里有几张已完成单据，它早就知道。
 */
/**
 * ⚠️ `invalid` 和 `idle` 是两件事（2026-12-17 补）。
 *
 * 原来只有 `idle`：框里的字解析不出月份就把探针**整个归零**，于是「这段时间有 N 张」
 * 和「导出来会是一张空表」一起消失，下载按钮也跟着亮回来。实测在起始月里打
 * `2026-13`，守卫（正是 2026-12-16 用户点名要的那个）当场失效——**一个错字就能把
 * 它关掉**，而它本来是用来防「把空表发给记账员」的。
 *
 * 现在分开：两头留空是「还没填完」（`idle`），填了但读不出月份是「填错了」
 * （`invalid`）。两种都不让按，但说的话不一样。
 * `bad` 记的是哪个框出的问题，这样那句话能贴在出错的那一个底下。
 */
type ProbeState = 'idle' | 'checking' | 'ready' | 'failed' | 'invalid'
type RangeProbe = { state: ProbeState; count: number; latest: string; bad: '' | 'from' | 'to' | 'both' }
const emptyProbe = (): RangeProbe => ({ state: 'idle', count: 0, latest: '', bad: '' })

/** `2026-09` → `2026-09-01`；月末按下个月 0 号算，闰年不用自己判。 */
function monthStart(month: string): string | null {
  if (!/^\d{4}-\d{2}$/.test(month)) return null
  const [year, index] = month.split('-').map(Number)
  if (!index || index < 1 || index > 12) return null
  return `${year}-${String(index).padStart(2, '0')}-01`
}
function monthEnd(month: string): string | null {
  if (!monthStart(month)) return null
  const [year, index] = month.split('-').map(Number)
  const day = new Date(Date.UTC(year!, index!, 0)).getUTCDate()
  return `${year}-${String(index).padStart(2, '0')}-${String(day).padStart(2, '0')}`
}
const isDay = (value: string) => /^\d{4}-\d{2}-\d{2}$/.test(value)

/**
 * 查一个日期区间里有多少张已完成单据，顺便记下整库最新有单据的那个月。
 * 两头都给空就只查「最新是哪个月」。
 */
async function probeRange(from: string, to: string): Promise<RangeProbe> {
  const query = `?completed=true&order=invoice_date`
    + (from ? `&date_from=${from}` : '') + (to ? `&date_to=${to}` : '')
  const [inRange, all] = await Promise.all([
    getInvoiceMonths(query), getInvoiceMonths('?completed=true&order=invoice_date'),
  ])
  const count = inRange.months.reduce((sum, month) => sum + month.count, 0)
  // months 按 invoice_date 倒序，offset 0 就是最新的那一段；'undated' 不算。
  const latest = all.months.find((month) => month.key !== 'undated')?.key ?? ''
  return { state: 'ready', count, latest, bad: '' }
}

/**
 * 两个框里的字能不能读成日期：返回坏掉的是哪一个。
 *
 * 空着不算坏——那是「还没填」。`ok` 由调用方给（月份用 `monthStart`，周成本用
 * `isDay`），这样两个面板共用同一条判断。
 */
function badSides(from: string, to: string, ok: (value: string) => boolean): '' | 'from' | 'to' | 'both' {
  const badFrom = from !== '' && !ok(from)
  const badTo = to !== '' && !ok(to)
  if (badFrom && badTo) return 'both'
  if (badFrom) return 'from'
  if (badTo) return 'to'
  return ''
}
/** 「月份要写成 2026-11 这样」——点名出问题的那个框。 */
function badRangeText(bad: '' | 'from' | 'to' | 'both', unit: DictKey, sample: string, names: [DictKey, DictKey]): string {
  const which = bad === 'both'
    ? t('invoices.export.badRangeBoth', { a: t(names[0]), b: t(names[1]) })
    : t(bad === 'from' ? names[0] : names[1])
  return t('invoices.export.badRange', { which, unit: t(unit), sample })
}

// --- 按类别费用导出（E04 版式）---
// 触发方式与采购清单导出不同：给的是**月份区间**而不是勾选单据。报表的价值就在跨月
// 那几列，让人手工勾三个月的单据等于把工作量加回去。
function currentMonth(): string {
  const now = new Date()
  return `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}`
}

const expenseFrom = ref(currentMonth())
const expenseTo = ref(currentMonth())
const expenseCurrency = ref('')
const expenseBusy = ref(false)
const expenseError = ref('')
const expenseProbe = ref<RangeProbe>(emptyProbe())

const isMonth = (value: string) => monthStart(value) !== null
/** 这个面板里哪个框填错了；填对了就是空字符串。 */
const expenseBad = computed(() => badSides(expenseFrom.value.trim(), expenseTo.value.trim(), isMonth))

async function checkExpenseRange() {
  // ⚠️ 先把上一次的报错清掉（2026-12-17 修）。原来只在 `downloadExpenses` 开头清，
  // 于是「多币种，请指定」这种报错会一直挂在那儿：人照着提示把币种改成 USD、
  // 再改月份重数一遍，红字还在原地，看起来像是又失败了一次。报错只对发出它的
  // 那一次下载有效，参数一动它就过期了。
  expenseError.value = ''
  const rawFrom = expenseFrom.value.trim()
  const rawTo = expenseTo.value.trim()
  const bad = expenseBad.value
  // 填错了就停在这儿，**不要归零**——归零等于把守卫关掉（见 RangeProbe 上的说明）。
  if (bad) { expenseProbe.value = { state: 'invalid', count: 0, latest: '', bad }; return }
  const from = monthStart(rawFrom)
  const to = monthEnd(rawTo)
  if (!from || !to) { expenseProbe.value = emptyProbe(); return }
  expenseProbe.value = { ...expenseProbe.value, state: 'checking', bad: '' }
  try { expenseProbe.value = await probeRange(from, to) }
  // 数不出来就别挡路：守卫是帮人看一眼，不是新的一道闸。
  catch { expenseProbe.value = { state: 'failed', count: 0, latest: '', bad: '' } }
}
/**
 * 边打字边放行：把字改对了，红字当场就撤。
 *
 * ⚠️ **只往回撤，不往前判。** 打「2026-11」的过程中会路过「2026-1」，那一刻按
 * 「填错了」处理就是在打断一个正在好好打字的人。真正要挡住的是「打完了错的还去
 * 点下载」——而点按钮之前浏览器一定先把输入框 blur 掉，`@blur` 里的 `checkExpenseRange`
 * 就是那道闸。
 */
function relaxExpenseShape() {
  expenseError.value = ''
  if (expenseProbe.value.state === 'invalid' && !expenseBad.value) expenseProbe.value = emptyProbe()
}

/** 「改成最近有单据的那个月」：一下子把两个框都填好。 */
function useLatestExpenseMonth() {
  const latest = expenseProbe.value.latest
  if (!latest) return
  expenseFrom.value = latest
  expenseTo.value = latest
  void checkExpenseRange()
}

/**
 * 按不动的三种理由，按钮和底下那句话共用这一个判断。
 *
 * ⚠️ 不包含 `failed`：探针自己坏了的时候要放行（见 `checkExpenseRange` 里那句
 * 「数不出来就别挡路」）。
 */
/**
 * ⚠️ `idle` 有两种来历，只有一种该挡：
 * · **有一个框是空的**——挡住，没有区间就没有东西可导。
 * · 刚把填错的字改对、还没失去焦点（`relaxExpenseShape` 把状态退回了 idle）
 *   ——**不能挡**。那一刻两个框都是好的，只是还没数。挡住的话，人点「下载」
 *   那一下浏览器先 blur、再 click，而重新渲染赶不上这两下之间，按钮还是灰的：
 *   第一下白点，第二下才管用。
 */
const expenseBlank = computed(() => !expenseFrom.value.trim() || !expenseTo.value.trim())
const expenseBlocked = computed(() => expenseProbe.value.state === 'invalid'
  || (expenseProbe.value.state === 'idle' && expenseBlank.value)
  || (expenseProbe.value.state === 'ready' && expenseProbe.value.count === 0))

async function downloadExpenses() {
  if (expenseBusy.value || expenseBlocked.value) return
  expenseBusy.value = true
  expenseError.value = ''
  try {
    const response = await exportExpensesByCategory(
      expenseFrom.value.trim(), expenseTo.value.trim(), expenseCurrency.value || null,
    )
    const name = `expenses-by-category-${expenseFrom.value}_${expenseTo.value}.xlsx`
    downloadAttachment(response, name)
    // 文件一落地对话框就收掉，屏幕上必须留下一句话说这件事发生过，
    // 否则和「点了取消」长得一模一样（2026-12-17 用户正是在这条路上没看到任何回执）。
    emit('exported', t('invoices.export.doneExpenses', { name }))
    dismissExportDialog()
  } catch (error) {
    // 多币种时后端会 400 并在 details.available 里列出可选币种——照着说，不替他挑一个。
    const available = error instanceof ApiError ? error.details?.available : undefined
    expenseError.value = Array.isArray(available)
      ? t('invoices.export.currencyChoices', { message: errorMessage(error), list: available.join(' / ') })
      : errorMessage(error)
  } finally { expenseBusy.value = false }
}

// --- 每周食材 vs 杂货成本导出（E03 版式）---
// 给的是**起止日期**而不是月份：周不按月对齐，给月份就得替人猜月初那半周算哪一边。
// 后端会把区间向外对齐到完整的自然周，并把真正导出的范围写在表头上。
function daysAgo(days: number): string {
  const day = new Date()
  day.setDate(day.getDate() - days)
  return `${day.getFullYear()}-${String(day.getMonth() + 1).padStart(2, '0')}-${String(day.getDate()).padStart(2, '0')}`
}

const weeklyFrom = ref(daysAgo(27))
const weeklyTo = ref(daysAgo(0))
const weeklyCurrency = ref('')
const weeklyBusy = ref(false)
const weeklyError = ref('')
const weeklyProbe = ref<RangeProbe>(emptyProbe())

const weeklyBad = computed(() => badSides(weeklyFrom.value.trim(), weeklyTo.value.trim(), isDay))

async function checkWeeklyRange() {
  weeklyError.value = ''
  const from = weeklyFrom.value.trim()
  const to = weeklyTo.value.trim()
  const bad = weeklyBad.value
  if (bad) { weeklyProbe.value = { state: 'invalid', count: 0, latest: '', bad }; return }
  if (!isDay(from) || !isDay(to)) { weeklyProbe.value = emptyProbe(); return }
  weeklyProbe.value = { ...weeklyProbe.value, state: 'checking', bad: '' }
  try { weeklyProbe.value = await probeRange(from, to) }
  catch { weeklyProbe.value = { state: 'failed', count: 0, latest: '', bad: '' } }
}

function relaxWeeklyShape() {
  weeklyError.value = ''
  if (weeklyProbe.value.state === 'invalid' && !weeklyBad.value) weeklyProbe.value = emptyProbe()
}

/** 「改成最近有单据的那四周」：拿最新那个月的整月当区间，后端会向外补成自然周。 */
function useLatestWeeklyRange() {
  const latest = weeklyProbe.value.latest
  const from = monthStart(latest)
  const to = monthEnd(latest)
  if (!from || !to) return
  weeklyFrom.value = from
  weeklyTo.value = to
  void checkWeeklyRange()
}

const weeklyBlank = computed(() => !weeklyFrom.value.trim() || !weeklyTo.value.trim())
const weeklyBlocked = computed(() => weeklyProbe.value.state === 'invalid'
  || (weeklyProbe.value.state === 'idle' && weeklyBlank.value)
  || (weeklyProbe.value.state === 'ready' && weeklyProbe.value.count === 0))

async function downloadWeekly() {
  if (weeklyBusy.value || weeklyBlocked.value) return
  weeklyBusy.value = true
  weeklyError.value = ''
  try {
    const response = await exportWeeklyCosts(
      weeklyFrom.value.trim(), weeklyTo.value.trim(), weeklyCurrency.value || null,
    )
    const name = `weekly-food-vs-supplies-${weeklyFrom.value}_${weeklyTo.value}.xlsx`
    downloadAttachment(response, name)
    emit('exported', t('invoices.export.doneWeekly', { name }))
    dismissExportDialog()
  } catch (error) {
    const available = error instanceof ApiError ? error.details?.available : undefined
    weeklyError.value = Array.isArray(available)
      ? t('invoices.export.currencyChoices', { message: errorMessage(error), list: available.join(' / ') })
      : errorMessage(error)
  } finally { weeklyBusy.value = false }
}

// --- 每种版式的样表 ---
// 文字写不清「导出来长什么样」，所以每张卡片里给一份样表。⚠️ 三份样表用的是**同一批
// 虚构采购**（Market 1 / Market 2 两家，牛腩、胡萝卜、背心袋三样，外加一张退货单），
// 于是它们之间的数字是真能对上的：周报与费用表的总计都是 197.00，采购清单的合计是
// 212.00——差的正是那张不进采购清单的退货单。样表写错会比不给样表更误导人。
type PreviewTable = { caption?: string; headers: string[]; rows: string[][]; rest?: string }

/**
 * ⚠️ **样表给的是形状，不是复制件**（2026-12-16 第 6 次改法）。
 *
 * 原来采购清单样表铺开真实文件的全部 13 列，渲染在 11px，实测 `scrollWidth 1036`
 * 装在 `clientWidth 547` 里——**单价 / 金额 / 币种 / 类别 / 小类 五列全在屏幕外**，
 * 而那正是记账员要看的那几列；横向滚动条还没有任何提示。字号提到 14px 之后 13 列
 * 更装不下，所以改成「挑几列给人看清楚，剩下的用一句话点名」。每张表的 `rest`
 * 就是那句话。周报同理：它原来把 肉类与禽类 / 蔬菜 / 餐盒包装 画成固定列，而真实
 * 文件的分类列是按区间里实际出现的分类生成的，**可能比样表少**（实测默认区间导出
 * 的文件里一列分类都没有）。
 *
 * ⚠️ 三份样表仍然用**同一批虚构采购**，数字仍然互相对得上：周报与费用表总计都是
 * 197.00，采购清单合计 212.00，差的正是那张不进采购清单的退货单。改样表时要一起改。
 *
 * ⚠️ **2026-12-17：上面那条「挑几列」当时只对采购清单做到了。** 实测 1280 宽的
 * 对话框里 `.preview-scroll` 的 `clientWidth` 是 573，而费用表第一页 `scrollWidth`
 * 629、周报 625——两张都正好把**最后一列裁掉，那一列是合计**。一份样表存在的理由
 * 就是让人看见「导出来长什么样」，裁掉总计之后它反而在教人一件错事。这一轮把
 * 费用表的 类别/小类 并成一列、周报的 起/止 并成一列（都去掉英文），列数从 6/7 降到
 * 5/6，两张都落回 573 以内；被并掉、被省掉的东西写进各自的 `rest`。
 *
 * ⚠️ **改这里的时候要重新量一遍 `.preview-scroll` 的 scrollWidth/clientWidth**，
 * 别只看着「好像装得下」。加一列中文就是 ~90px，在 573 这个宽度上一列定生死。
 */
/**
 * ⚠️ **`computed`，不是常量**（英文版开发计划第 4 次）：三份样表整个跟着界面语言
 * 走，所以它必须在 `locale` 变的时候重算。写成模块级常量的话，切到英文只会把
 * 一张中文表留在屏幕上。
 */
const PREVIEWS = computed<Record<'ledger' | 'expenses' | 'weekly', PreviewTable[]>>(() => ({
  ledger: [{
    caption: t('invoices.sample.ledgerCaption'),
    headers: [t('invoices.sample.colDate'), t('invoices.sample.colVendor'), t('invoices.sample.colItem'),
      t('invoices.sample.colQty'), t('invoices.sample.colAmount'), t('invoices.sample.colSub')],
    rows: [
      ['2026-11-20', 'Market 1', t('invoices.sample.itemBeef'), '2', '97.00', t('invoices.sample.catMeat')],
      ['2026-11-20', 'Market 1', t('invoices.sample.itemCarrot'), '1', '22.00', t('invoices.sample.catVeg')],
      ['2026-11-24', 'Market 2', t('invoices.sample.itemBag'), '3', '93.00', t('invoices.sample.catPack')],
      [t('invoices.sample.totalCaps'), '', '', '', '212.00', ''],
    ],
    rest: t('invoices.sample.ledgerRest'),
  }],
  expenses: [{
    caption: t('invoices.sample.expensesCaption1'),
    headers: [t('invoices.sample.colCatSub'), '2026-10', '2026-11', t('invoices.sample.colTotal'), t('invoices.sample.colChange')],
    rows: [
      [t('invoices.sample.rowFoodMeat'), '80.00', '97.00', '177.00', '21.25%'],
      [t('invoices.sample.rowFoodVeg'), '20.00', '22.00', '42.00', '10.00%'],
      [t('invoices.sample.rowSuppliesPack'), '0.00', '93.00', '93.00', ''],
      [t('invoices.sample.rowAdjustment'), '0.00', '-15.00', '-15.00', ''],
      [t('invoices.sample.total'), '100.00', '197.00', '297.00', '97.00%'],
    ],
    rest: t('invoices.sample.expensesRest1'),
  }, {
    caption: t('invoices.sample.expensesCaption2'),
    headers: [t('invoices.sample.colDate'), t('invoices.sample.colType'), t('invoices.sample.colVendor'),
      t('invoices.sample.colSub'), t('invoices.sample.colAmount')],
    rows: [
      ['2026-11-20', t('invoices.sample.typeBill'), 'Market 1', t('invoices.sample.catMeat'), '97.00'],
      ['2026-11-20', t('invoices.sample.typeBill'), 'Market 1', t('invoices.sample.catVeg'), '22.00'],
      ['2026-11-24', t('invoices.sample.typeBill'), 'Market 2', t('invoices.sample.catPack'), '93.00'],
      ['2026-11-26', t('invoices.sample.typeCredit'), 'Market 2', t('invoices.sample.catFreight'), '-15.00'],
    ],
    rest: t('invoices.sample.expensesRest2'),
  }],
  weekly: [{
    caption: t('invoices.sample.weeklyCaption'),
    headers: [t('invoices.sample.colWeek'), t('invoices.sample.colThisWeek'), t('invoices.sample.colFoodTotal'),
      t('invoices.sample.colSuppliesTotal'), t('invoices.sample.colAdjustment'), t('invoices.sample.colGrandTotal')],
    rows: [
      ['2026-W47', t('invoices.sample.weekRange', { from: '11-16', to: '11-22' }), '119.00', '0.00', '0.00', '119.00'],
      ['2026-W48', t('invoices.sample.weekRange', { from: '11-23', to: '11-29' }), '0.00', '93.00', '-15.00', '78.00'],
      [t('invoices.sample.total'), '', '119.00', '93.00', '-15.00', '197.00'],
    ],
    rest: t('invoices.sample.weeklyRest'),
  }],
}))

// 卡片上只留表名。区别全部交给「预览」里的样表：看一眼真实列头比读一句说明准，
// 一句说明再准也只是样表的转述。
const FORMAT_OPTIONS = [
  { kind: 'ledger', title: 'invoices.export.kindLedger' },
  { kind: 'expenses', title: 'invoices.export.kindExpenses' },
  { kind: 'weekly', title: 'invoices.export.kindWeekly' },
] as const satisfies ReadonlyArray<{ kind: 'ledger' | 'expenses' | 'weekly'; title: DictKey }>

const previewKind = ref<'ledger' | 'expenses' | 'weekly' | null>(null)

/**
 * 样表有没有被右边切掉一截（2026-12-17）。
 *
 * 并列之后三张表在 1280 / 1440 的对话框里都装得下，但手机上（390 宽，对话框贴底
 * 占满）必然还是要横着滑。⚠️ 这件事**不能只靠「看上去像被切了」表达**：产品硬性
 * 要求是状态不靠颜色/视觉单独承载。所以切到了就多写一句话，右边那层渐变只是陪衬。
 */
const previewClipped = ref(false)
function measurePreview() {
  // #ifdef H5
  const nodes = Array.from(document.querySelectorAll<HTMLElement>('.export-dialog .preview-scroll'))
  previewClipped.value = nodes.some((node) => node.scrollWidth - node.clientWidth > 1)
  // #endif
}

/**
 * 样表的列轨道。每列按内容撑开，**最后一列吃掉剩下的宽度**。
 *
 * 不让最后一列铺满的话，表格右边会空出一段白：外面那个带边框的框是满宽的，里面的
 * 格子只到内容为止，看上去像「环比」这一列没有右边界，又像后面还藏着什么。
 */
function gridColumns(count: number): string {
  if (count < 2) return 'minmax(88px, 1fr)'
  return `repeat(${count - 1}, minmax(88px, max-content)) minmax(88px, 1fr)`
}

function togglePreview(kind: 'ledger' | 'expenses' | 'weekly') {
  previewKind.value = previewKind.value === kind ? null : kind
  if (previewKind.value === null) { previewClipped.value = false; return }
  void nextTick(measurePreview)
}

/**
 * 换版式时把别人家的预览收起来。
 *
 * ⚠️ 原来 `previewKind` 和 `exportKind` 互不相干：展开采购清单的样表、再选「按类别
 * 费用报表」，那张 13 列的表会**留在上方**，把所选版式的起止月顶出对话框的可视区
 * ——人正看着一份自己不导的样表，而真正要填的两个框在屏幕外（1440×900 实测）。
 */
function chooseKind(kind: 'ledger' | 'expenses' | 'weekly') {
  exportKind.value = kind
  if (previewKind.value !== kind) previewKind.value = null
  else void nextTick(measurePreview)
  probeFor(kind)
}

/** 换到哪一种，就数哪一种的区间。 */
function probeFor(kind: 'ledger' | 'expenses' | 'weekly') {
  if (kind === 'expenses') void checkExpenseRange()
  if (kind === 'weekly') void checkWeeklyRange()
}

// 2026-12-16 把「导出清单」从导入面板搬到「已完成」工具栏之后，这个对话框只剩
// `exportOnly` 一条进路（`onMounted` 里开），原来的 `openExportDialog()` 没人调了，删掉。

function closeExportDialog() {
  // 导出中不关：文件还没落地就把对话框收掉，人会以为没点中。
  if (expenseBusy.value || weeklyBusy.value) return
  exportDialog.value = false
  closeDialogFocus()
  if (props.exportOnly) emit('close')
}

/**
 * 对话框的键盘行为（2026-12-16 第 6 次补）。
 *
 * 它本来就写着 `role="dialog" aria-modal="true"`，但实测焦点从不进去、Esc 在
 * `document`／对话框／遮罩上派发都 `defaultPrevented=false`、Tab 会一路走到背后那
 * 69 个控件上、关掉也不归位——用键盘的人等于被困在一个看不见的弹层后面。
 *
 * ⚠️ 2026-12-19 第 8 次通查：实现搬进了 `shared/platform/dialogFocus.ts`，和单据库
 * 的删除框、整理页那 10 张浮层共用一份。
 */
const dialogFocus = createDialogFocus()
function openDialogFocus() {
  dialogFocus.open({
    root: '.export-overlay .export-dialog',
    onEscape: closeExportDialog,
    initialFocus: '.export-dialog .format-choice.picked',
  })
}
function closeDialogFocus() {
  dialogFocus.close()
}

async function close() {
  if (props.batchId !== null) { emit('close'); return }
  if (await confirmLeave()) emit('close')
}

function openExisting() {
  if (duplicateId.value === null) return
  const id = duplicateId.value
  file.value = null
  preview.value = null
  emit('openExisting', id)
}

function headerFor(field: string): string {
  const fields = preview.value?.rows[0]?.raw_fields.fields
  if (!fields || typeof fields !== 'object') return ''
  const entry = (fields as Record<string, unknown>)[field]
  if (!entry || typeof entry !== 'object') return ''
  const header = (entry as Record<string, unknown>).header
  return typeof header === 'string' ? header : ''
}

const stopGuard = registerLeaveGuard(
  () => state.value !== 'idle' ? t('invoices.import.leaveUploading')
    : file.value ? t(props.batchId === null ? 'invoices.import.leaveLibrary' : 'invoices.import.leaveBatch') : null,
  () => { active?.abort(); file.value = null; preview.value = null }
)
// 从上传任务页递进来的那一张，也是先读一遍再说。
onMounted(() => {
  if (file.value) void runPreview()
  // exportOnly 这条路进来时对话框一上来就是开的，焦点也得跟着进去。
  if (props.exportOnly) openDialogFocus()
  // #ifdef H5
  // 窗口一窄，原来装得下的样表就装不下了，那句「右边还有一截」要跟着出现。
  window.addEventListener('resize', measurePreview, { passive: true })
  // #endif
})
onUnmounted(() => {
  stopGuard(); active?.abort(); dialogFocus.dispose()
  // #ifdef H5
  window.removeEventListener('resize', measurePreview)
  // #endif
})
</script>

<template>
  <view :class="props.exportOnly ? 'export-host' : 'sheet-panel ui-card'">
    <template v-if="!props.exportOnly">
    <view class="heading"><view><text class="title">{{ t(props.batchId === null ? 'invoices.import.titleLibrary' : 'invoices.import.titleBatch') }}</text><text class="muted">{{ t(props.batchId === null ? 'invoices.import.captionLibrary' : 'invoices.import.captionBatch') }}</text></view><button class="ui-button secondary" :disabled="state !== 'idle'" @click="close">{{ t('invoices.import.collapse') }}</button></view>
    <view class="actions"><button class="ui-button secondary" :disabled="state !== 'idle'" @click="choose">{{ t('invoices.import.pickFile') }}</button><text v-if="file">{{ t('invoices.import.fileMeta', { name: file.name, size: formatBytes(file.size) }) }}</text></view>
    <template v-if="file">
      <!-- 已经知道有哪几张表了，就给选的，不要人照着灰字手打。报错也写在这儿，
           不是写在 450px 以外的地方。 -->
      <view v-if="sheetChoices.length > 1" class="sheet-pick" role="group" :aria-label="t('invoices.import.sheetGroup')">
        <text class="section-title">{{ t('invoices.import.sheetPrompt') }}</text>
        <view class="sheet-buttons">
          <button v-for="name in sheetChoices" :key="name" class="choice sheet-choice" :class="{ picked: sheet === name }"
            :aria-pressed="sheet === name" :disabled="state !== 'idle'" @click="pickSheet(name)">{{ sheet === name ? '◉' : '○' }} {{ name }}</button>
        </view>
      </view>

      <view class="actions">
        <button class="ui-button secondary" :disabled="state !== 'idle'" @click="runPreview">{{ t(preview ? 'invoices.import.readAgain' : 'invoices.import.readOnce') }}</button>
        <text v-if="state !== 'idle'" role="status">{{ t('invoices.import.progress', { what: t(state === 'previewing' ? 'invoices.import.progressReading' : 'invoices.import.progressAdding'), percent: progress }) }}</text>
      </view>

      <!-- 读取设置收在这一句后面：十六个框全都有能用的默认值，先让人看见数据。 -->
      <view class="settings">
        <button class="disclosure" :aria-expanded="showSettings" @click="showSettings = !showSettings">{{ showSettings ? '▾' : '▸' }} {{ t('invoices.import.settingsToggle') }}</button>
        <view v-if="showSettings" class="options">
          <label v-if="!isCsv && !sheetChoices.length">{{ t('invoices.import.optSheet') }}<input v-model="sheet" :placeholder="t('invoices.import.optSheetHint')" @input="invalidate" /></label>
          <label>{{ t('invoices.import.optHeaderRow') }}<input v-model="headerRow" type="number" min="1" max="5000" @input="invalidate" /></label>
          <label>{{ t('invoices.import.optEncoding') }}<select v-model="encoding" @change="invalidate"><option value="utf-8-sig">{{ t('invoices.import.optEncodingAuto') }}</option><option value="utf-8">UTF-8</option><option value="gb18030">{{ t('invoices.import.optEncodingLegacyCn') }}</option><option value="utf-16">UTF-16</option></select></label>
          <label>{{ t('invoices.import.optDelimiter') }}<select v-model="delimiter" @change="invalidate"><option value=",">{{ t('invoices.import.optDelimiterComma') }}</option><option value=";">{{ t('invoices.import.optDelimiterSemicolon') }}</option><option value="&#9;">{{ t('invoices.import.optDelimiterTab') }}</option></select></label>
          <label>{{ t('invoices.import.optNumber') }}<select v-model="numberFormat" @change="invalidate"><option value="strict">{{ t('invoices.import.optUnsure') }}</option><option value="decimal_dot">{{ t('invoices.import.optNumberDot') }}</option><option value="decimal_comma">{{ t('invoices.import.optNumberComma') }}</option></select></label>
          <label>{{ t('invoices.import.optDateOrder') }}<select v-model="dateOrder" @change="invalidate"><option value="strict">{{ t('invoices.import.optUnsure') }}</option><option value="mdy">{{ t('invoices.import.optDateMdy') }}</option><option value="dmy">{{ t('invoices.import.optDateDmy') }}</option></select></label>
          <label>{{ t('invoices.import.optVendor') }}<input v-model="sourceName" :placeholder="t('invoices.import.optVendorHint')" @input="invalidate" /></label>
          <label>{{ t('invoices.import.optCurrency') }}<select v-model="currency" @change="invalidate"><option value="USD">USD</option><option value="CNY">CNY</option></select></label>
        </view>
      </view>

      <view v-if="preview" class="preview">
        <text class="section-title">{{ t('invoices.import.previewTitle', { sheet: preview.import_metadata.sheet, n: preview.import_metadata.row_count }) }}</text>
        <text v-if="!previewValid" class="issue">{{ t('invoices.import.previewStale') }}</text>
        <text class="muted">{{ t('invoices.import.previewSkipped', { n: preview.import_metadata.blank_rows_ignored }) }}</text>
        <view v-for="row in preview.rows" :key="row.source_row" class="row">
          <text class="row-title">{{ t('invoices.import.rowTitle', { n: row.source_row, what: row.values.description || t('invoices.import.rowNoDescription') }) }}</text>
          <text>{{ t('invoices.import.rowValues', { quantity: row.values.quantity ?? t('invoices.import.blank'), unit: row.values.purchase_unit ?? t('invoices.import.blank'), unitPrice: row.values.unit_price ?? t('invoices.import.blank'), amount: row.values.line_amount ?? t('invoices.import.blank'), date: row.values.purchase_date ?? t('invoices.import.blank') }) }}</text>
          <text v-for="(issue, index) in row.review_issues" :key="index" class="issue">{{ t('invoices.import.rowIssue', { where: issue.cell || t('invoices.import.rowRef', { n: row.source_row }), field: fieldLabel(issue.field), message: userMessage(issue.message) }) }}</text>
        </view>
      </view>
      <!-- 列对应始终在：自动认不出来的时候，它就是唯一的出路。有预览时它紧跟在
           读出来的那几行下面，看着真实的数据去指；没有预览时它接在设置后面。 -->
      <view class="mapping"><text class="section-title">{{ t('invoices.import.columnsTitle', { n: headerRow }) }}</text><text class="muted">{{ t('invoices.import.columnsHint') }}</text><view class="mapping-grid"><label v-for="[key, label] in fields" :key="key">{{ t(label) }}<text v-if="headerFor(key)" class="muted">{{ t('invoices.import.columnHeader', { header: headerFor(key) }) }}</text><input v-model="mapping[key]" type="number" min="0" :placeholder="t('invoices.import.columnAuto')" @input="invalidate" /></label></view></view>
      <view v-if="preview" class="preview">
        <text v-if="issueCount" class="issue">{{ t('invoices.import.issueCount', { n: issueCount }) }}</text>
        <button class="choice" :aria-pressed="mappingConfirmed" @click="mappingConfirmed = !mappingConfirmed">{{ mappingConfirmed ? '☑' : '□' }} {{ t('invoices.import.confirmColumns') }}</button>
        <button v-if="issueCount" class="choice" :aria-pressed="manualReview" @click="manualReview = !manualReview">{{ manualReview ? '☑' : '□' }} {{ t('invoices.import.confirmIssues') }}</button>
        <text class="muted">{{ props.batchId === null ? noticeText(preview.import_metadata.notice) : t('invoices.import.noticeBatch') }}</text>
        <button class="ui-button" :disabled="!canCreate" @click="create">{{ t(props.batchId === null ? 'invoices.import.createLibrary' : (duplicateConfirmation ? 'invoices.import.createDuplicate' : 'invoices.import.createBatch')) }}</button>
      </view>
    </template>
      <view v-if="failure && !sheetBlocked" role="alert" class="failure">
      <text v-if="!preview && file" class="error">{{ t('invoices.import.defaultsFailed') }}</text>
      <text class="error">{{ failure }}</text>
      <button v-if="duplicateId && props.batchId === null" class="link" @click="openExisting">{{ t('invoices.import.openExisting') }}</button>
    </view>
    </template>
    <!-- ⚠️ 这里原来有一块「导出清单」：一个绿按钮，挂在标题写着「导入表格」、说明句
         写着「先看一眼读出来对不对，再加进来」的面板底部。2026-12-14 用户拍板把它
         拆出去，2026-12-16 第 6 次实施——导出入口现在在「已完成」页签的工具栏上
         （`InvoiceList.vue`），走那条路进来的组件带 `export-only`，只有下面这个
         对话框。 -->

    <view v-if="exportDialog" class="export-overlay" @click.self="closeExportDialog">
      <view class="export-dialog ui-card" role="dialog" aria-modal="true" :aria-label="t('invoices.export.dialogLabel')">
        <view class="dialog-top">
          <view><text class="title">{{ t('invoices.export.dialogTitle') }}</text><text class="muted">{{ t('invoices.export.dialogHint') }}</text></view>
          <button class="ui-button secondary" :disabled="expenseBusy || weeklyBusy" @click="closeExportDialog">{{ t('invoices.export.close') }}</button>
        </view>

        <!-- ⚠️ `role="radiogroup"` / `role="radio"` 在这里是假的：uni-app 的
             `<button>` 组件会把 `role` 改写成 `button`（实测渲染出来是
             `<uni-button role="button" aria-checked="…">`），于是 radiogroup 里
             一个 radio 都没有。改成 `group` + `aria-pressed`，说的就是渲染出来
             真实的那套语义。 -->
        <view class="format-list" role="group" :aria-label="t('invoices.export.dialogLabel')">
          <!-- 整张卡都是选择目标：原来可点的只有卡片顶部 564×38 的那一条，而看起来
               能点的是整张 ~100px 的卡——瞄着卡片中间点下去什么都不会发生。 -->
          <button v-for="option in FORMAT_OPTIONS" :key="option.kind" class="format-choice"
            :class="{ picked: exportKind === option.kind }" :aria-pressed="exportKind === option.kind"
            @click="chooseKind(option.kind)">
            <text class="format-name"><text class="format-mark" aria-hidden="true">{{ exportKind === option.kind ? '◉' : '○' }}</text>{{ t(option.title) }}</text>
          </button>
        </view>

        <!-- 样表只跟着**选中的**那一种走。原来三张卡各有一个「预览」，展开的那张和
             选中的那张可以不是同一种：展开采购清单的 13 列表再改选费用报表，表格
             留在上方，所选版式的起止月被顶出可视区（1440×900 实测）。 -->
        <view class="format-preview-slot">
          <button class="ui-button secondary preview-link" :aria-expanded="previewKind === exportKind" @click="togglePreview(exportKind)">{{ t(previewKind === exportKind ? 'invoices.export.previewClose' : 'invoices.export.previewOpen') }}</button>
          <view v-if="previewKind === exportKind" class="format-preview">
            <view v-for="table in PREVIEWS[exportKind]" :key="table.caption" class="preview-table">
              <text class="preview-caption">{{ table.caption }}</text>
              <!-- ⚠️ 列必须真的是**同一列**（2026-12-17 修）。原来每一行各是一个
                   `display:flex` 的容器，每个格子 `flex:0 0 auto` 按自己的内容撑
                   宽——于是同一列的格子在每一行各有各的宽度，实测费用表那五个金额
                   （177.00 / 42.00 / 93.00 / −15.00 / 297.00）落在五个不同的 x 上，
                   「合计」表头悬在一片空白上方，「环比」被挤成「21.2…」。一张教人
                   「导出来长什么样」的样表，自己把列画歪了，比不给样表更糟。
                   现在整张表是**一个 grid**，列数由表头给（每张表列数不同，所以写在
                   行内 style 上），行退成 `display: contents` 只留分组和斑马线。 -->
              <view class="preview-scroll">
                <view class="preview-grid" :style="`grid-template-columns: ${gridColumns(table.headers.length)};`">
                  <view class="preview-row head"><text v-for="head in table.headers" :key="head" class="preview-cell">{{ head }}</text></view>
                  <view v-for="(row, index) in table.rows" :key="index" class="preview-row"><text v-for="(cell, column) in row" :key="column" class="preview-cell">{{ cell }}</text></view>
                </view>
              </view>
              <text v-if="table.rest" class="muted">{{ table.rest }}</text>
            </view>
            <!-- 窄屏上表还是会被切掉一截，那就说出来，不靠「看上去像被切了」。 -->
            <text v-if="previewClipped" class="muted preview-clip-note" role="status">{{ t('invoices.export.previewClipped') }}</text>
            <text class="muted">{{ t('invoices.export.previewMadeUp') }}</text>
          </view>
        </view>

        <view v-if="exportKind === 'ledger'" class="format-body">
          <view class="options"><label>{{ t('invoices.export.format') }}<select v-model="exportFormat" :aria-label="t('invoices.export.formatLabel')"><option value="xlsx">XLSX</option><option value="csv">CSV</option></select></label></view>
          <text class="muted">{{ t('invoices.export.ledgerHint') }}</text>
          <button class="ui-button" @click="download">{{ t('invoices.export.ledgerNext') }}</button>
        </view>

        <view v-else-if="exportKind === 'expenses'" class="format-body">
          <view class="options">
            <!-- `@blur` 是那道闸（点按钮之前浏览器一定先 blur），`@input` 只负责
                 「改对了就把红字撤掉」，见 `relaxExpenseShape`。 -->
            <label>{{ t('invoices.export.fromMonth') }}<input v-model="expenseFrom" class="ui-input" :class="{ bad: expenseProbe.state === 'invalid' && expenseProbe.bad !== 'to' }" placeholder="2026-09" :aria-label="t('invoices.export.expenseFromLabel')" @input="relaxExpenseShape" @blur="checkExpenseRange" /></label>
            <label>{{ t('invoices.export.toMonth') }}<input v-model="expenseTo" class="ui-input" :class="{ bad: expenseProbe.state === 'invalid' && expenseProbe.bad !== 'from' }" placeholder="2026-11" :aria-label="t('invoices.export.expenseToLabel')" @input="relaxExpenseShape" @blur="checkExpenseRange" /></label>
            <label>{{ t('invoices.export.currency') }}<select v-model="expenseCurrency" :aria-label="t('invoices.export.expenseCurrencyLabel')"><option value="">{{ t('invoices.export.currencyAuto') }}</option><option value="USD">USD</option><option value="CNY">CNY</option></select></label>
          </view>
          <!-- 区间里有几张单据，按下去之前就说出来；一张都没有就不让按。 -->
          <!-- ⚠️ 填错了要**自己说一句**，不能悄悄把上面那几句话撤掉（2026-12-17）：
               守卫消失和守卫放行在屏幕上长得一模一样。 -->
          <text v-if="expenseProbe.state === 'invalid'" class="error" role="alert">{{ badRangeText(expenseProbe.bad, 'invoices.export.unitMonth', '2026-11', ['invoices.export.fromMonth', 'invoices.export.toMonth']) }}</text>
          <text v-else-if="expenseProbe.state === 'idle' && expenseBlank" class="error" role="alert">{{ t('invoices.export.monthsBlank') }}</text>
          <text v-else-if="expenseProbe.state === 'idle'" class="muted" role="status">{{ t('invoices.export.probeIdle') }}</text>
          <text v-else-if="expenseProbe.state === 'checking'" class="muted" role="status">{{ t('invoices.export.probeChecking') }}</text>
          <text v-else-if="expenseProbe.state === 'ready' && expenseProbe.count" class="muted" role="status">{{ t('invoices.export.probeCount', { n: expenseProbe.count }) }}</text>
          <view v-else-if="expenseProbe.state === 'ready'" class="range-empty" role="status">
            <text>{{ t('invoices.export.probeEmpty') }}{{ expenseProbe.latest ? t('invoices.export.probeLatest', { month: expenseProbe.latest }) : '' }}</text>
            <button v-if="expenseProbe.latest" class="ui-button secondary small" @click="useLatestExpenseMonth">{{ t('invoices.export.useLatestMonth', { month: expenseProbe.latest }) }}</button>
          </view>
          <text class="muted">{{ t('invoices.export.expenseNote') }}</text>
          <text v-if="expenseError" class="error" role="alert">{{ expenseError }}</text>
          <button class="ui-button" :disabled="expenseBusy || expenseBlocked" @click="downloadExpenses">{{ t(expenseBusy ? 'invoices.export.busy' : 'invoices.export.downloadExpenses') }}</button>
        </view>

        <view v-else class="format-body">
          <view class="options">
            <label>{{ t('invoices.export.fromDay') }}<input v-model="weeklyFrom" class="ui-input" :class="{ bad: weeklyProbe.state === 'invalid' && weeklyProbe.bad !== 'to' }" placeholder="2026-11-02" :aria-label="t('invoices.export.weeklyFromLabel')" @input="relaxWeeklyShape" @blur="checkWeeklyRange" /></label>
            <label>{{ t('invoices.export.toDay') }}<input v-model="weeklyTo" class="ui-input" :class="{ bad: weeklyProbe.state === 'invalid' && weeklyProbe.bad !== 'from' }" placeholder="2026-11-29" :aria-label="t('invoices.export.weeklyToLabel')" @input="relaxWeeklyShape" @blur="checkWeeklyRange" /></label>
            <label>{{ t('invoices.export.currency') }}<select v-model="weeklyCurrency" :aria-label="t('invoices.export.weeklyCurrencyLabel')"><option value="">{{ t('invoices.export.currencyAuto') }}</option><option value="USD">USD</option><option value="CNY">CNY</option></select></label>
          </view>
          <text v-if="weeklyProbe.state === 'invalid'" class="error" role="alert">{{ badRangeText(weeklyProbe.bad, 'invoices.export.unitDay', '2026-11-02', ['invoices.export.fromDay', 'invoices.export.toDay']) }}</text>
          <text v-else-if="weeklyProbe.state === 'idle' && weeklyBlank" class="error" role="alert">{{ t('invoices.export.daysBlank') }}</text>
          <text v-else-if="weeklyProbe.state === 'idle'" class="muted" role="status">{{ t('invoices.export.probeIdle') }}</text>
          <text v-else-if="weeklyProbe.state === 'checking'" class="muted" role="status">{{ t('invoices.export.probeChecking') }}</text>
          <text v-else-if="weeklyProbe.state === 'ready' && weeklyProbe.count" class="muted" role="status">{{ t('invoices.export.probeCount', { n: weeklyProbe.count }) }}</text>
          <view v-else-if="weeklyProbe.state === 'ready'" class="range-empty" role="status">
            <text>{{ t('invoices.export.probeEmpty') }}{{ weeklyProbe.latest ? t('invoices.export.probeLatest', { month: weeklyProbe.latest }) : '' }}</text>
            <button v-if="weeklyProbe.latest" class="ui-button secondary small" @click="useLatestWeeklyRange">{{ t('invoices.export.useLatestWeekly', { month: weeklyProbe.latest }) }}</button>
          </view>
          <!-- 没填日期的采购进不了任何一周，而这张表的文件里本来就印着这句横幅
               （费用面板早就写了同样的话，周成本面板漏了）。 -->
          <text class="muted">{{ t('invoices.export.weeklyNote') }}</text>
          <text v-if="weeklyError" class="error" role="alert">{{ weeklyError }}</text>
          <button class="ui-button" :disabled="weeklyBusy || weeklyBlocked" @click="downloadWeekly">{{ t(weeklyBusy ? 'invoices.export.busy' : 'invoices.export.downloadWeekly') }}</button>
        </view>
      </view>
    </view>
  </view>
</template>

<style scoped>
.sheet-panel { display: flex; flex-direction: column; gap: 20px; padding: 24px; }
.heading,.actions { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 12px; }
.heading > view { display: flex; flex-direction: column; gap: 4px; }
.title { font-size: 21px; font-weight: 700; }.section-title { display: block; font-size: 16px; font-weight: 700; }.muted { display: block; color: var(--muted); font-size: 14px; line-height: 1.55; }.muted .strong { color: var(--ink); font-weight: 650; }
.options,.mapping-grid { display: grid; grid-template-columns: repeat(auto-fit,minmax(185px,1fr)); gap: 12px; }.options label,.mapping-grid label { display: flex; flex-direction: column; gap: 5px; font-size: 14px; }
input,select { box-sizing: border-box; width: 100%; min-height: 44px; padding: 10px 12px; border: 1px solid #aebeb3; border-radius: 7px; background: #fff; color: var(--ink); font: inherit; font-size: 16px; }
/* 读不出来的那个框自己也标一下。⚠️ 红边只是陪衬，真正说清楚的是底下那句话——
   状态不靠颜色单独承载（PRODUCT.md）。用 inset 阴影加粗，不动 border-width，
   免得加粗那一刻整行跟着跳。 */
input.bad { border-color: var(--error); box-shadow: inset 0 0 0 1px var(--error); }
/* exportOnly 这条路只渲染对话框，宿主不占版面。 */
.export-host { display: contents; }
.mapping,.preview,.export { display: flex; flex-direction: column; gap: 10px; }.row { display: flex; flex-direction: column; gap: 4px; padding: 10px 0; border-top: 1px solid var(--line); font-size: 15px; line-height: 1.55; }.row-title { font-weight: 700; }.issue,.error { color: var(--error); font-size: 14px; line-height: 1.55; }.choice { min-height: 44px; margin: 0; padding: 10px 12px; border: 1px solid var(--line); border-radius: 8px; background: #fff; color: var(--ink); text-align: left; font-size: 15px; cursor: pointer; }.choice::after,.link::after { border: 0; }.link { min-height: 44px; border: 0; background: transparent; color: var(--green); text-decoration: underline; }.export { padding-top: 18px; border-top: 1px solid var(--line); }
.export-overlay { position: fixed; z-index: 30; inset: 0; display: flex; align-items: center; justify-content: center; padding: 24px; background: var(--dialog-scrim); }
.export-dialog { display: flex; flex-direction: column; gap: 16px; width: min(100%, 640px); max-height: 90vh; overflow: auto; padding: 24px; }
.dialog-top { display: flex; align-items: start; justify-content: space-between; gap: 12px; }
.dialog-top > view { display: flex; flex-direction: column; gap: 4px; }
.format-list { display: flex; flex-direction: column; gap: 10px; }
/* 整张卡就是那个可点的东西（最小 44px，实际约 68px）。原来可点的只有顶部那条
   564×38 的 `.format-pick`，卡片其余部分是死的。 */
.format-choice { display: flex; flex-direction: column; justify-content: center; gap: 2px; width: 100%; min-height: 44px; margin: 0; padding: 14px 16px; border: 1px solid var(--line); border-radius: 8px; background: #fff; color: var(--ink); text-align: left; cursor: pointer; }
.format-choice::after,.preview-link::after { border: 0; }
.format-choice.picked { border-color: var(--green); box-shadow: inset 0 0 0 1px var(--green); }
.format-name { display: block; font-size: 16px; font-weight: 700; }
/* 标记本身不进无障碍名字：选中与否由 `aria-pressed` 和边框说，文字只说这是哪一种。 */
.format-mark { margin-right: 8px; }
.format-preview-slot { display: flex; flex-direction: column; gap: 8px; }
/* 绿色的「看看这种表长什么样」：它开的是样表，不是导出，所以做成链接而不是第二个按钮。 */
/* ⚠️ 2026-12-17 用户反馈：原来这里是一条加下划线的绿字，「不醒目，而且不像那种能点击的
   按钮」。样表是这个对话框里最有用的东西，入口却是全屏最不像按钮的一个元素。改成和
   「关闭」同一套的次按钮（白底、绿字、绿边框），不再用下划线假装自己是链接。 */
.preview-link { align-self: start; min-height: 44px; margin: 0; font-size: 15px; color: var(--green); border-color: var(--green); font-weight: 650; }
.format-preview { display: flex; flex-direction: column; gap: 10px; }
.preview-table { display: flex; flex-direction: column; gap: 6px; }
.preview-caption { font-size: 14px; font-weight: 700; color: var(--muted); }
.preview-scroll { overflow-x: auto; border: 1px solid var(--line); border-radius: 6px; }
/* 整张表一个 grid；列宽由 `grid-template-columns` 统一定，行不再各算各的。 */
.preview-grid { display: grid; width: max-content; min-width: 100%; }
/* 行只留下来做分组和「最后一行不画下边框」，布局交给上面那个 grid。 */
.preview-row { display: contents; }
.preview-row.head .preview-cell { background: #f3f1ea; font-weight: 700; }
.preview-cell { padding: 8px 10px; border-right: 1px solid var(--line); border-bottom: 1px solid var(--line); font-size: 14px; line-height: 1.4; white-space: nowrap; }
.preview-row:last-child .preview-cell { border-bottom: 0; }
.preview-cell:last-child { border-right: 0; }
/**
 * 第一列封顶 200px 并允许换行（英文版开发计划第 4 次）。
 *
 * 费用表第一页的第一列是「类别 / 小类」，英文那格最长是 `Adjustment · Freight,
 * discounts & tax`——实测把列撑到 249px，中文同一格只要 141px。多出来的这 108px
 * 正好把最后一列「Change」顶出 `.preview-scroll` 之外（601 装在 588 里），于是样表
 * 又回到 2026-12-17 要修的那个毛病：**裁掉的是合计那一侧**。
 *
 * 封顶走格子自己的 `max-width` 而不是改列轨道：`minmax(88px, max-content)` 里塞不进
 * `fit-content()`，而格子上的 `max-width` 会把它对列宽的贡献一起封住，88px 的下限
 * 还留着。**中文四张样表的第一列最宽 141px，封在 200px 上一个像素都不受影响。**
 */
.preview-cell:first-child { max-width: 200px; white-space: normal; }
.preview-clip-note { color: #704007; font-weight: 650; }
.format-body { display: flex; flex-direction: column; gap: 10px; }
/* 待核黄：这是「这样导出来是空的」，要人看一眼，不是报错。 */
.range-empty { display: flex; flex-wrap: wrap; align-items: center; gap: 10px; padding: 10px 12px; border-radius: 6px; color: #704007; background: #fff5e9; font-size: 15px; line-height: 1.55; }
.range-empty > text { flex: 1 1 240px; min-width: 0; }
.range-empty .small { flex: none; min-height: 44px; padding: 10px 14px; font-size: 15px; }
.sheet-pick,.settings,.failure { display: flex; flex-direction: column; align-items: flex-start; gap: 6px; }
.sheet-buttons { display: flex; flex-wrap: wrap; gap: 8px; }
.sheet-choice { flex: 0 1 auto; }
.sheet-choice.picked { border-color: var(--green); box-shadow: inset 0 0 0 1px var(--green); font-weight: 650; }
/* 「读出来不对？」是一句话，不是一个按钮的样子——它开的是一排设置，不是一个动作。 */
.disclosure { align-self: flex-start; min-height: 44px; margin: 0; padding: 10px 0; border: 0; background: transparent; color: var(--green); font-size: 15px; font-weight: 650; text-align: left; cursor: pointer; }
.disclosure::after { border: 0; }
@media(max-width:899px) {
  .sheet-panel { padding: 16px; }
  .options,.mapping-grid { grid-template-columns: 1fr; }
  .export-overlay { align-items: end; padding: 0; }
  .export-dialog { width: 100%; max-height: 85vh; border-radius: 16px 16px 0 0; padding-bottom: calc(24px + env(safe-area-inset-bottom)); }
}
</style>
