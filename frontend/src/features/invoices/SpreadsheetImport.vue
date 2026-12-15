<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import {
  ApiError, errorMessage, exportExpensesByCategory, exportWeeklyCosts, userMessage,
  type ImportOptions, type ImportPreview, type Invoice
} from '../../shared/api'
import { downloadAttachment } from '../../shared/platform/download'
import { formatBytes } from '../../shared/format'
import {
  isCancelledPick, pickSpreadsheet, type PickedFile
} from '../../shared/platform/filePicker'
import { confirmLeave, registerLeaveGuard } from '../../shared/platform/leaveGuard'
import { uploadOne, type UploadHandle } from '../../shared/platform/upload'

const props = withDefaults(defineProps<{ batchId?: number | null; initialFile?: PickedFile | null }>(), {
  batchId: null, initialFile: null
})
const emit = defineEmits<{ created: [id: number]; openExisting: [id: number]; stored: []; close: []; selectExport: [format: 'csv' | 'xlsx'] }>()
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
const exportDialog = ref(false)
const exportKind = ref<'ledger' | 'expenses' | 'weekly'>('ledger')
let active: UploadHandle<unknown> | null = null

const fields = [
  ['description', '品名'], ['quantity', '数量'], ['purchase_unit', '单位'],
  ['unit_price', '单价'], ['line_amount', '金额'], ['purchase_date', '采购日期'],
  ['source_name', '供应商'], ['currency', '币种']
] as const
function fieldLabel(key: string): string {
  return fields.find(([field]) => field === key)?.[1] ?? '这一项'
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
      failure.value = '请选 .csv 或 .xlsx 文件。老的 .xls 用不了。'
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
function failureText(raw: string): string { return raw.replace(/商品描述/g, '品名') }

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
      if (!Number.isSafeInteger(parsed) || parsed < 1) throw new Error(`${fieldLabel(field)}的列号要从 1 开始，填 0 表示这一列不要。`)
      columns[field] = parsed
    }
  }
  // 当前界面只录采购行；显式忽略表格中的类型列，避免自动映射出调整行。
  columns.line_kind = null
  const row = Number(headerRow.value)
  if (!Number.isSafeInteger(row) || row < 1 || row > 5000) throw new Error('表头的行号要在 1 到 5000 之间。')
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

function download() {
  exportDialog.value = false
  emit('selectExport', exportFormat.value)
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

async function downloadExpenses() {
  if (expenseBusy.value) return
  expenseBusy.value = true
  expenseError.value = ''
  try {
    const response = await exportExpensesByCategory(
      expenseFrom.value.trim(), expenseTo.value.trim(), expenseCurrency.value || null,
    )
    downloadAttachment(response, `expenses-by-category-${expenseFrom.value}_${expenseTo.value}.xlsx`)
    exportDialog.value = false
  } catch (error) {
    // 多币种时后端会 400 并在 details.available 里列出可选币种——照着说，不替他挑一个。
    const available = error instanceof ApiError ? error.details?.available : undefined
    expenseError.value = Array.isArray(available)
      ? `${errorMessage(error)}（可选：${available.join(' / ')}）`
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

async function downloadWeekly() {
  if (weeklyBusy.value) return
  weeklyBusy.value = true
  weeklyError.value = ''
  try {
    const response = await exportWeeklyCosts(
      weeklyFrom.value.trim(), weeklyTo.value.trim(), weeklyCurrency.value || null,
    )
    downloadAttachment(response, `weekly-food-vs-supplies-${weeklyFrom.value}_${weeklyTo.value}.xlsx`)
    exportDialog.value = false
  } catch (error) {
    const available = error instanceof ApiError ? error.details?.available : undefined
    weeklyError.value = Array.isArray(available)
      ? `${errorMessage(error)}（可选：${available.join(' / ')}）`
      : errorMessage(error)
  } finally { weeklyBusy.value = false }
}

// --- 每种版式的样表 ---
// 文字写不清「导出来长什么样」，所以每张卡片里给一份样表。⚠️ 三份样表用的是**同一批
// 虚构采购**（Market 1 / Market 2 两家，牛腩、胡萝卜、背心袋三样，外加一张退货单），
// 于是它们之间的数字是真能对上的：周报与费用表的总计都是 197.00，采购清单的合计是
// 212.00——差的正是那张不进采购清单的退货单。样表写错会比不给样表更误导人。
type PreviewTable = { caption?: string; headers: string[]; rows: string[][] }

const PREVIEWS: Record<'ledger' | 'expenses' | 'weekly', PreviewTable[]> = {
  ledger: [{
    caption: '采购清单（示例数据）',
    headers: ['日期', '供应商', '单号', '品名(中)', '品名(英)', '规格', '数量', '单位',
              '单价', '金额', '币种', '类别', '小类'],
    rows: [
      ['2026-11-20', 'Market 1', '514002', '牛腩', 'Beef Brisket', '25LB', '2', 'CS',
       '48.50', '97.00', 'USD', '食材 Food', '肉类与禽类 Meat & Poultry'],
      ['2026-11-20', 'Market 1', '514002', '胡萝卜', 'Carrot', '50LB', '1', 'BAG',
       '22.00', '22.00', 'USD', '食材 Food', '蔬菜 Vegetables'],
      ['2026-11-24', 'Market 2', '139317', '背心袋', 'T-Shirt Bag', '1000ct', '3', 'CS',
       '31.00', '93.00', 'USD', '杂货 Supplies', '餐盒包装 Packaging'],
      ['', '', '', '', '', '', '', '合计 TOTAL', '', '212.00', 'USD', '', ''],
    ],
  }],
  expenses: [{
    caption: '第一页 · 按类别汇总',
    headers: ['类别', '小类', '2026-10', '2026-11', '合计', '环比'],
    rows: [
      ['食材 Food', '肉类与禽类 Meat & Poultry', '80.00', '97.00', '177.00', '21.25%'],
      ['食材 Food', '蔬菜 Vegetables', '20.00', '22.00', '42.00', '10.00%'],
      ['杂货 Supplies', '餐盒包装 Packaging', '0.00', '93.00', '93.00', ''],
      ['调整 Adjustment', '运费 / 折让 / 税', '0.00', '-15.00', '-15.00', ''],
      ['合计 Total', '', '100.00', '197.00', '297.00', '97.00%'],
    ],
  }, {
    caption: '第二页 · 交易明细',
    headers: ['日期', '类型', '单号', '供应商', '摘要', '类别', '小类', '金额'],
    rows: [
      ['2026-11-20', 'Bill 进货', '514002', 'Market 1', '1 行 · 肉类与禽类',
       '食材 Food', '肉类与禽类 Meat & Poultry', '97.00'],
      ['2026-11-20', 'Bill 进货', '514002', 'Market 1', '1 行 · 蔬菜',
       '食材 Food', '蔬菜 Vegetables', '22.00'],
      ['2026-11-24', 'Bill 进货', '139317', 'Market 2', '1 行 · 餐盒包装',
       '杂货 Supplies', '餐盒包装 Packaging', '93.00'],
      ['2026-11-26', 'Vendor Credit 退货/折让', 'CM-229815', 'Market 2', '1 行 · 折让',
       '调整 Adjustment', '运费 / 折让 / 税', '-15.00'],
    ],
  }],
  weekly: [{
    caption: '每周成本（示例数据）',
    headers: ['周 Week', '起 From', '止 To', '肉类与禽类', '蔬菜', '食材小计',
              '餐盒包装', '杂货小计', '调整', '进货合计'],
    rows: [
      ['2026-W47', '2026-11-16', '2026-11-22', '97.00', '22.00', '119.00',
       '0.00', '0.00', '0.00', '119.00'],
      ['2026-W48', '2026-11-23', '2026-11-29', '0.00', '0.00', '0.00',
       '93.00', '93.00', '-15.00', '78.00'],
      ['合计 Total', '', '', '97.00', '22.00', '119.00', '93.00', '93.00', '-15.00', '197.00'],
    ],
  }],
}

// 卡片上只留表名。区别全部交给「预览」里的样表：看一眼真实列头比读一句说明准，
// 一句说明再准也只是样表的转述。
const FORMAT_OPTIONS = [
  { kind: 'ledger', title: '采购清单' },
  { kind: 'expenses', title: '按类别费用报表' },
  { kind: 'weekly', title: '每周食材 vs 杂货成本' },
] as const

const previewKind = ref<'ledger' | 'expenses' | 'weekly' | null>(null)

function togglePreview(kind: 'ledger' | 'expenses' | 'weekly') {
  previewKind.value = previewKind.value === kind ? null : kind
}

function openExportDialog() {
  previewKind.value = null
  expenseError.value = ''
  weeklyError.value = ''
  exportDialog.value = true
}

function closeExportDialog() {
  // 导出中不关：文件还没落地就把对话框收掉，人会以为没点中。
  if (expenseBusy.value || weeklyBusy.value) return
  exportDialog.value = false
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
  () => state.value !== 'idle' ? '表格还在传。离开会把这次中断。'
    : file.value ? (props.batchId === null ? '这张表还没加进来，离开会丢掉刚才读出来的内容。' : '这张表还没加进这个上传任务，离开会丢掉刚才读出来的内容。') : null,
  () => { active?.abort(); file.value = null; preview.value = null }
)
// 从上传任务页递进来的那一张，也是先读一遍再说。
onMounted(() => { if (file.value) void runPreview() })
onUnmounted(() => { stopGuard(); active?.abort() })
</script>

<template>
  <view class="sheet-panel ui-card">
    <view class="heading"><view><text class="title">{{ props.batchId === null ? '导入表格' : '表格对应' }}</text><text class="muted">{{ props.batchId === null ? '先看一眼读出来对不对，再加进来。这一步不会保存数据。' : '先看一眼哪一列是什么，再把表格里的行加进这个上传任务。这一步不会保存数据。' }}</text></view><button class="ui-button secondary" :disabled="state !== 'idle'" @click="close">收起</button></view>
    <view class="actions"><button class="ui-button secondary" :disabled="state !== 'idle'" @click="choose">选择表格文件</button><text v-if="file">{{ file.name }} · {{ formatBytes(file.size) }}</text></view>
    <template v-if="file">
      <!-- 已经知道有哪几张表了，就给选的，不要人照着灰字手打。报错也写在这儿，
           不是写在 450px 以外的地方。 -->
      <view v-if="sheetChoices.length > 1" class="sheet-pick" role="group" aria-label="选择要用哪一张表">
        <text class="section-title">这个表格文件里有好几张表，先选要用哪一张</text>
        <view class="sheet-buttons">
          <button v-for="name in sheetChoices" :key="name" class="choice sheet-choice" :class="{ picked: sheet === name }"
            :aria-pressed="sheet === name" :disabled="state !== 'idle'" @click="pickSheet(name)">{{ sheet === name ? '◉' : '○' }} {{ name }}</button>
        </view>
      </view>

      <view class="actions">
        <button class="ui-button secondary" :disabled="state !== 'idle'" @click="runPreview">{{ preview ? '重新读一遍' : '读一遍看看' }}</button>
        <text v-if="state !== 'idle'" role="status">{{ state === 'previewing' ? '正在读' : '正在加进来' }} · {{ progress }}%</text>
      </view>

      <!-- 读取设置收在这一句后面：十六个框全都有能用的默认值，先让人看见数据。 -->
      <view class="settings">
        <button class="disclosure" :aria-expanded="showSettings" @click="showSettings = !showSettings">{{ showSettings ? '▾' : '▸' }} 读出来不对？改读取设置</button>
        <view v-if="showSettings" class="options">
          <label v-if="!isCsv && !sheetChoices.length">用哪一张表<input v-model="sheet" placeholder="留空就用第一张" @input="invalidate" /></label>
          <label>表头在第几行<input v-model="headerRow" type="number" min="1" max="5000" @input="invalidate" /></label>
          <label>文字编码<select v-model="encoding" @change="invalidate"><option value="utf-8-sig">通用（推荐）</option><option value="utf-8">UTF-8</option><option value="gb18030">简体中文旧格式</option><option value="utf-16">UTF-16</option></select></label>
          <label>每一列拿什么隔开<select v-model="delimiter" @change="invalidate"><option value=",">逗号</option><option value=";">分号</option><option value="&#9;">制表符</option></select></label>
          <label>数字写法<select v-model="numberFormat" @change="invalidate"><option value="strict">看不准就留着不填</option><option value="decimal_dot">小数点 .</option><option value="decimal_comma">小数逗号 ,</option></select></label>
          <label>日期顺序<select v-model="dateOrder" @change="invalidate"><option value="strict">看不准就留着不填</option><option value="mdy">月 / 日 / 年</option><option value="dmy">日 / 月 / 年</option></select></label>
          <label>整张表都是这家供应商<input v-model="sourceName" placeholder="可以不填" @input="invalidate" /></label>
          <label>币种<select v-model="currency" @change="invalidate"><option value="USD">USD</option><option value="CNY">CNY</option></select></label>
        </view>
      </view>

      <view v-if="preview" class="preview">
        <text class="section-title">读出来是这样 · {{ preview.import_metadata.sheet }} · {{ preview.import_metadata.row_count }} 行</text>
        <text v-if="!previewValid" class="issue">设置改过了，下面还是上一次读的。请再读一遍。</text>
        <text class="muted">跳过了 {{ preview.import_metadata.blank_rows_ignored }} 行空白。加进来之后还要一行一行核对。</text>
        <view v-for="row in preview.rows" :key="row.source_row" class="row">
          <text class="row-title">表格第 {{ row.source_row }} 行 · {{ row.values.description || '品名待填' }}</text>
          <text>数量 {{ row.values.quantity ?? '待填' }} · 单位 {{ row.values.purchase_unit ?? '待填' }} · 单价 {{ row.values.unit_price ?? '待填' }} · 金额 {{ row.values.line_amount ?? '待填' }} · 日期 {{ row.values.purchase_date ?? '待填' }}</text>
          <text v-for="(issue, index) in row.review_issues" :key="index" class="issue">{{ issue.cell || `第 ${row.source_row} 行` }} · {{ fieldLabel(issue.field) }}：{{ userMessage(issue.message) }}</text>
        </view>
      </view>
      <!-- 列对应始终在：自动认不出来的时候，它就是唯一的出路。有预览时它紧跟在
           读出来的那几行下面，看着真实的数据去指；没有预览时它接在设置后面。 -->
      <view class="mapping"><text class="section-title">哪一列是什么 · 表头在第 {{ headerRow }} 行</text><text class="muted">留空就自动认。要自己指的话，列号从 1 开始，填 0 表示这一列不要。改完要再读一遍。</text><view class="mapping-grid"><label v-for="[key, label] in fields" :key="key">{{ label }}<text v-if="headerFor(key)" class="muted">表头：{{ headerFor(key) }}</text><input v-model="mapping[key]" type="number" min="0" placeholder="自动" @input="invalidate" /></label></view></view>
      <view v-if="preview" class="preview">
        <text v-if="issueCount" class="issue">有 {{ issueCount }} 处看不准。可以改一下数字或日期的写法再读一遍，也可以先加进来，填表的时候一行一行改。</text>
        <button class="choice" :aria-pressed="mappingConfirmed" @click="mappingConfirmed = !mappingConfirmed">{{ mappingConfirmed ? '☑' : '□' }} 我看过了，列、数字和日期都对</button>
        <button v-if="issueCount" class="choice" :aria-pressed="manualReview" @click="manualReview = !manualReview">{{ manualReview ? '☑' : '□' }} 剩下的问题填表时一行一行改</button>
        <text class="muted">{{ props.batchId === null ? preview.import_metadata.notice : '加进来之后还要核对日期、供应商和明细；这里不会直接入库。' }}</text>
        <button class="ui-button" :disabled="!canCreate" @click="create">{{ props.batchId === null ? '加进来，待会儿填表' : (duplicateConfirmation ? '确认是重复的，还是加进来' : '加进这个上传任务') }}</button>
      </view>
    </template>
      <view v-if="failure && !sheetBlocked" role="alert" class="failure">
      <text v-if="!preview && file" class="error">这张表按默认设置读不出来。下面的「读取设置」已经打开——最常见的原因是「表头在第几行」填得不对。</text>
      <text class="error">{{ failure }}</text>
      <button v-if="duplicateId && props.batchId === null" class="link" @click="openExisting">打开已导入的单据</button>
    </view>
    <view v-if="props.batchId === null" class="export">
      <view class="actions"><button class="ui-button" @click="openExportDialog">导出清单</button></view>
    </view>

    <view v-if="exportDialog" class="export-overlay" @click.self="closeExportDialog">
      <view class="export-dialog ui-card" role="dialog" aria-modal="true" aria-label="选择清单格式">
        <view class="dialog-top">
          <view><text class="title">选择清单格式</text><text class="muted">拿不准的话点「预览」看样表。</text></view>
          <button class="link" :disabled="expenseBusy" @click="closeExportDialog">关闭</button>
        </view>

        <view class="format-list" role="radiogroup" aria-label="清单格式">
          <view v-for="option in FORMAT_OPTIONS" :key="option.kind" class="format-choice" :class="{ picked: exportKind === option.kind }">
            <button class="format-pick" role="radio" :aria-checked="exportKind === option.kind" @click="exportKind = option.kind">
              <text class="format-name">{{ exportKind === option.kind ? '◉' : '○' }} {{ option.title }}</text>
            </button>
            <button class="preview-link" :aria-expanded="previewKind === option.kind" @click="togglePreview(option.kind)">{{ previewKind === option.kind ? '收起预览' : '预览' }}</button>
            <view v-if="previewKind === option.kind" class="format-preview">
              <view v-for="table in PREVIEWS[option.kind]" :key="table.caption" class="preview-table">
                <text class="preview-caption">{{ table.caption }}</text>
                <view class="preview-scroll">
                  <view class="preview-row head"><text v-for="head in table.headers" :key="head" class="preview-cell">{{ head }}</text></view>
                  <view v-for="(row, index) in table.rows" :key="index" class="preview-row"><text v-for="(cell, column) in row" :key="column" class="preview-cell">{{ cell }}</text></view>
                </view>
              </view>
              <text class="muted">示例数据，不是你的单据。列按库里实际有的分类生成，所以真实导出的列数可能更多。</text>
            </view>
          </view>
        </view>

        <view v-if="exportKind === 'ledger'" class="format-body">
          <view class="options"><label>文件格式<select v-model="exportFormat" aria-label="导出格式"><option value="xlsx">XLSX</option><option value="csv">CSV</option></select></label></view>
          <text class="muted">确认后回到下面的「已完成」列表勾选要导出的单据，一次最多 200 张。</text>
          <button class="ui-button" @click="download">下一步：去勾选单据</button>
        </view>

        <view v-else-if="exportKind === 'expenses'" class="format-body">
          <view class="options">
            <label>起始月<input v-model="expenseFrom" class="ui-input" placeholder="2026-09" aria-label="费用导出起始月" /></label>
            <label>结束月<input v-model="expenseTo" class="ui-input" placeholder="2026-11" aria-label="费用导出结束月" /></label>
            <label>币种<select v-model="expenseCurrency" aria-label="费用导出币种"><option value="">自动</option><option value="USD">USD</option><option value="CNY">CNY</option></select></label>
          </view>
          <text class="muted">科目号留空，由记账员自己加。没填日期的采购不进任何月份，表里会写明有几条。</text>
          <text v-if="expenseError" class="error" role="alert">{{ expenseError }}</text>
          <button class="ui-button" :disabled="expenseBusy" @click="downloadExpenses">{{ expenseBusy ? '正在导出…' : '下载费用报表（XLSX）' }}</button>
        </view>

        <view v-else class="format-body">
          <view class="options">
            <label>起始日<input v-model="weeklyFrom" class="ui-input" placeholder="2026-11-02" aria-label="每周成本起始日" /></label>
            <label>结束日<input v-model="weeklyTo" class="ui-input" placeholder="2026-11-29" aria-label="每周成本结束日" /></label>
            <label>币种<select v-model="weeklyCurrency" aria-label="每周成本币种"><option value="">自动</option><option value="USD">USD</option><option value="CNY">CNY</option></select></label>
          </view>
          <text class="muted">起止日落在周中会向外补成完整的一周。不出营业额与占比——系统里没有销售数据。</text>
          <text v-if="weeklyError" class="error" role="alert">{{ weeklyError }}</text>
          <button class="ui-button" :disabled="weeklyBusy" @click="downloadWeekly">{{ weeklyBusy ? '正在导出…' : '下载每周成本（XLSX）' }}</button>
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
.export label { display: flex; flex-direction: column; gap: 5px; font-size: 13px; }
.options,.mapping-grid { display: grid; grid-template-columns: repeat(auto-fit,minmax(185px,1fr)); gap: 12px; }.options label,.mapping-grid label { display: flex; flex-direction: column; gap: 5px; font-size: 14px; }
input,select { box-sizing: border-box; width: 100%; min-height: 44px; padding: 10px 12px; border: 1px solid #aebeb3; border-radius: 7px; background: #fff; color: var(--ink); font: inherit; font-size: 16px; }
.mapping,.preview,.export { display: flex; flex-direction: column; gap: 10px; }.row { display: flex; flex-direction: column; gap: 4px; padding: 10px 0; border-top: 1px solid var(--line); font-size: 15px; line-height: 1.55; }.row-title { font-weight: 700; }.issue,.error { color: var(--error); font-size: 14px; line-height: 1.55; }.choice { min-height: 44px; margin: 0; padding: 10px 12px; border: 1px solid var(--line); border-radius: 8px; background: #fff; color: var(--ink); text-align: left; font-size: 15px; cursor: pointer; }.choice::after,.link::after { border: 0; }.link { min-height: 44px; border: 0; background: transparent; color: var(--green); text-decoration: underline; }.export { padding-top: 18px; border-top: 1px solid var(--line); }
.export-overlay { position: fixed; z-index: 30; inset: 0; display: flex; align-items: center; justify-content: center; padding: 24px; background: var(--dialog-scrim); }
.export-dialog { display: flex; flex-direction: column; gap: 16px; width: min(100%, 640px); max-height: 90vh; overflow: auto; padding: 24px; }
.dialog-top { display: flex; align-items: start; justify-content: space-between; gap: 12px; }
.dialog-top > view { display: flex; flex-direction: column; gap: 4px; }
.format-list { display: flex; flex-direction: column; gap: 10px; }
.format-choice { display: flex; flex-direction: column; gap: 2px; padding: 12px; border: 1px solid var(--line); border-radius: 8px; background: #fff; }
.format-choice.picked { border-color: var(--green); box-shadow: inset 0 0 0 1px var(--green); }
.format-pick { display: flex; flex-direction: column; margin: 0; padding: 0; border: 0; background: transparent; color: var(--ink); text-align: left; cursor: pointer; }
.format-pick::after,.preview-link::after { border: 0; }
.format-name { display: block; font-size: 15px; font-weight: 700; }
/* 绿色的「预览」：它开的是样表，不是导出，所以做成链接而不是第二个按钮。 */
.preview-link { align-self: start; min-height: 32px; margin: 0; padding: 4px 0; border: 0; background: transparent; color: var(--green); font-size: 13px; font-weight: 650; text-decoration: underline; cursor: pointer; }
.format-preview { display: flex; flex-direction: column; gap: 8px; padding-top: 4px; }
.preview-table { display: flex; flex-direction: column; gap: 4px; }
.preview-caption { font-size: 12px; font-weight: 700; color: var(--muted); }
.preview-scroll { overflow-x: auto; border: 1px solid var(--line); border-radius: 6px; }
.preview-row { display: flex; }
.preview-row.head { background: #f3f1ea; font-weight: 700; }
.preview-cell { flex: 0 0 auto; min-width: 74px; padding: 5px 8px; border-right: 1px solid var(--line); border-bottom: 1px solid var(--line); font-size: 11px; line-height: 1.4; white-space: nowrap; }
.preview-row:last-child .preview-cell { border-bottom: 0; }
.preview-cell:last-child { border-right: 0; }
.format-body { display: flex; flex-direction: column; gap: 10px; }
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
