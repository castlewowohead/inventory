<script setup lang="ts">
/**
 * One invoice: the original on one side, what the system read on the other.
 *
 * F04 built this as a single column (header, extraction task, line overview,
 * files). F06 turns it into the review layout from the plan (section 3): the
 * original document at ~45% and everything else at ~55% on a desktop, and one
 * of the two at a time on a phone.
 *
 * Why the narrow switch is `v-show` and not `v-if`: toggling 原件 / 填写 must
 * keep the current line, the page being read and the zoom. Unmounting the
 * viewer would throw all three away, and the user would be back to finding the
 * row again — the plan calls this out explicitly for the phone layout.
 *
 * F07 adds the draft form: the invoice header stays here, and LineEditor owns
 * one line. F08 keeps counts and line states from the server after each action.
 */
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import {
  acceptPageNumbers,
  addInvoiceLine, ApiError, bookFoodItemIntake, completeInvoice, deleteInvoiceFile, errorMessage,
  getFoodItemIntake, getPackSpecContext, getInvoice,
  getInvoiceFileContent, getInvoices, getIntakeBatch,
  getIntakeItemOriginal, reassignIntakeReviewContents, setInvoiceNotPurchase,
  startExtraction, voidInvoice,
  type ExtractionJob, type Invoice, type InvoiceLine
} from '../../shared/api'
import { formatBytes } from '../../shared/format'
import { downloadAttachment } from '../../shared/platform/download'
import { isNarrowViewport, watchViewport } from '../../shared/platform/viewport'
import { readLineEvidence } from './evidence'
import ExtractionStatus from './ExtractionStatus.vue'
import FoodItemIntakePage from './FoodItemIntakePage.vue'
import CompletedInvoiceView from './CompletedInvoiceView.vue'
import InvoiceUpload from './InvoiceUpload.vue'
import LineEditor from './LineEditor.vue'
import InvoiceHeaderEditor from './InvoiceHeaderEditor.vue'
import LineTable from './LineTable.vue'
import OriginalDocumentViewer from './OriginalDocumentViewer.vue'

const props = defineProps<{ invoiceId: number | null }>()
const emit = defineEmits<{ back: [batchId: number | null]; saved: []; completed: [batchId: number | null]; openExisting: [id: number] }>()
/**
 * 这张单据的那几页来自哪一批；手工上传的单据没有出处，返回 null。
 *
 * 它只标识出处；是否还能返回分类页还要核对批次状态。
 */
function sourceBatchId(item: Invoice | null): number | null {
  return item?.intake_sources[0]?.batch_id ?? null
}
const invoice = ref<Invoice | null>(null)
const returnBatchId = ref<number | null>(null)
watch(() => sourceBatchId(invoice.value), async (batchId, _previous, onCleanup) => {
  returnBatchId.value = null
  if (batchId === null) return
  let active = true
  onCleanup(() => { active = false })
  try {
    const batch = await getIntakeBatch(batchId)
    if (active && batch.status === 'open') returnBatchId.value = batchId
  } catch { /* If the batch cannot be checked, the invoice library is a safe return target. */ }
}, { immediate: true })
function returnFromInvoice() { emit('back', returnBatchId.value) }
const state = ref<'loading' | 'ready' | 'error'>('loading')
const failure = ref('')
const saving = ref(false)
const appending = ref(false)
const narrow = ref(isNarrowViewport())
const panel = ref<'document' | 'form'>('form')
const selectedLineId = ref<number | null>(null)
/** Page the user asked the viewer to show, overriding the line's own page. */
const pageOverride = ref<number | null>(null)
/** 原件清单与识别诊断保留折叠；单据信息始终展开。 */
const filesOpen = ref(false)
const diagnosticsOpen = ref(false)
/** 识别任务卡自己报它有没有话说；只有 'done' 可以藏起来。 */
const extractionActivity = ref<'loading' | 'busy' | 'failed' | 'warned' | 'done' | 'none' | 'error'>('loading')
const extractionJobs = ref<ExtractionJob[]>([])
const extractionSettling = ref(false)
const extractionSettleError = ref('')
const waitingLong = ref(false)
const originalOnly = ref(false)
const manualAfterFailure = ref(false)
let waitTimer: ReturnType<typeof setTimeout> | null = null
/**
 * The line editor, asked before the selection moves: unsaved cell edits belong
 * to it, and the plan requires that switching lines save or prompt first.
 */
const lineEditor = ref<{
  confirmLeaveLine: () => Promise<boolean>
  /** 把光标放到这一行第一个还空着的格子上；没有这样一格时返回 false。 */
  focusFirstGap: () => Promise<boolean>
} | null>(null)
const headerEditor = ref<{
  hasUnsavedChanges: () => boolean
  savePending: () => Promise<boolean>
  acceptAllSuggestions: () => Promise<boolean>
} | null>(null)
/** 自动填好之后那一句说明。不是错误，也不是人点出来的，所以与 `actionNote` 分开。 */
const autoFillNote = ref('')
const addingLine = ref(false)
const addLineError = ref('')
const closeoutOpen = ref(false)
const checkedOriginal = ref(false)
const completing = ref(false)
const closeoutError = ref('')
const closeoutSnapshot = ref('')
const actionBusy = ref(false)
const actionError = ref('')
const actionNote = ref('')
const originalDownloadError = ref('')
const extractionStatus = ref<{ refresh: () => Promise<void> } | null>(null)
let requestSequence = 0
let stopViewport = () => {}

const extractionGate = computed<'loading' | 'busy' | 'failed' | 'error' | null>(() => {
  if (!invoice.value || invoice.value.entry_source === 'import' || invoice.value.status === 'voided') return null
  if (extractionSettling.value) return 'loading'
  if (extractionSettleError.value || extractionActivity.value === 'error') return 'error'
  if (extractionActivity.value === 'loading') return 'loading'
  if (extractionActivity.value === 'busy') return 'busy'
  // A failed attempt may leave earlier or manually entered lines intact. Once
  // there are lines to review, show them with the failure card above the form.
  if (extractionActivity.value === 'failed' && !manualAfterFailure.value && invoice.value.lines.length === 0) return 'failed'
  return null
})
/**
 * 「识别进度」这张卡什么时候不该出现（第 17 节 ③）。
 *
 * 批次来的单据没有自己的 `files`——原件挂在 `intake_sources` 上，识别在整理页就已经
 * 做完了，这张单据上**永远不会有**识别任务。于是这张卡只会写一句「请先上传可识别
 * 的单据文件。」，而用户面前明明摆着原件和识别出来的行。它占掉的是表格和原件的
 * 位置，却一个问题也回答不了。
 *
 * ⚠️ 只有 `none`（既没有任务、也没有可识别的文件）才藏。真的有任务在跑、失败或
 * 带着警告时照常显示——那几种状态要么需要等，要么需要人动手。
 */
const extractionSilent = computed(() => {
  const item = invoice.value
  return !!item && item.files.length === 0 && item.intake_sources.length > 0
    && extractionActivity.value === 'none'
})
const waitingText = computed(() => extractionJobs.value.some((job) => job.status === 'running')
  ? '正在识别原件，完成后会显示完整的待核对行。'
  : '原件已保存，正在等待识别。完成后会显示完整的待核对行。')

watch(extractionGate, (gate) => {
  if (waitTimer !== null) { clearTimeout(waitTimer); waitTimer = null }
  waitingLong.value = false
  if (gate === 'busy') waitTimer = setTimeout(() => { waitingLong.value = true }, 20_000)
})

const statusLabel: Record<Invoice['status'], string> = {
  draft: '草稿', in_review: '审核中', ready_to_complete: '待完成', completed: '已完成',
  voided: '已作废', not_purchase: '不是进货单'
}
const lineStatusLabel = { pending: '待核对', confirmed: '已入账', skipped: '已跳过' }
const canManage = computed(() => invoice.value?.status !== 'completed'
  && invoice.value?.status !== 'voided' && invoice.value?.status !== 'not_purchase')

/**
 * U02：整页对账的那句话。
 *
 * 对平就只说结果与那一下放行；对不平**只在服务端定位到单独一格时**才指那一格，
 * 多格同时错时只标整页——指出一格会给出一个看起来很确定的错误答案。
 * ⚠️ 这个界面不自己判对不对得平：`released` 为空时按钮就按不动，闸门在服务端。
 */
const pageCheck = computed(() => invoice.value?.page_check ?? null)
const releasableCount = computed(() => pageCheck.value?.released.length ?? 0)
const pageCheckLine = computed(() => {
  const check = pageCheck.value
  if (!check) return ''
  switch (check.status) {
    case 'balanced':
      return `整页对账通过：各行金额合计 ${check.line_total} = 纸面总额 ${check.paper_total}。`
    case 'mismatch':
      return check.difference === null
        ? `这一页对不了账：有 ${check.unreadable_lines} 行的金额没读出来。`
        : `各行金额合计 ${check.line_total}，纸面总额 ${check.paper_total}，差 ${check.difference}。`
    case 'no_total':
      return '这张纸上没有总额，合计对不了账——没有自动填好的数字请对着原件逐格核对。'
    default:
      return ''
  }
})
/** 服务端定位到的那一格；没有唯一解时是 null，界面据此决定标一格还是标整页。 */
const locatedLineId = computed(() => pageCheck.value?.located?.line_id ?? null)

/** U01b：那一句提示。**只提示**——不折叠、不跳过、不自动归档。 */
const purchaseDocHint = computed(() => invoice.value?.purchase_doc_hint ?? null)

/**
 * U03：入库前的食材页，单张单据版。
 *
 * ⚠️ **它只有一个入口，而且是整张单据的最后那一下**（2026-12-07 用户定）。
 * 第一版有三个入口：右上角一个常驻按钮、逐行「确认此行并入账」被拦下时弹一次、
 * 整页入账剩下待建食材时再弹一次。于是同一张单上它会弹好几回，每回只问一个
 * 商品——而这一页存在的全部理由就是「同一句描述只问一次、整张单一起问」。
 *
 * 现在：`confirmWholePage()` 先问服务端这张单有没有初次入库的商品，
 * **有才打开、没有就直接入账**（原先连「没有要建的食材」也会弹出来给人看一眼）。
 * 批次来的单据另有整批一页在整理页上，那条路不变。
 */
const foodIntakeOpen = ref(false)
const canComplete = computed(() => {
  const item = invoice.value
  return !!item && item.status === 'ready_to_complete'
    && item.reconciliation.line_count > 0 && item.reconciliation.pending_count === 0
    && !!item.invoice_date
})
/** 「完成单据」为什么还是灰的。没有理由就是能点了。 */
const blockedReason = computed(() => {
  const item = invoice.value
  if (!item || canComplete.value) return ''
  const pending = item.reconciliation.pending_count
  if (pending > 0) return `还有 ${pending} 行待核对${item.invoice_date ? '' : '；请填写单据日期'}`
  if (!item.invoice_date) return '请填写单据日期'
  if (item.reconciliation.line_count === 0) return '这张单据还没有行'
  return '暂时不能完成，请重新读取详情'
})

/**
 * 只在**对不上**的时候说话。对上了，上面的「差额 0.00」已经说完了同一件事，
 * 再写一句「在容差 0.05 内对上了」只是把它翻译成系统的词。
 */
const reconciliationNote = computed(() => {
  const result = invoice.value?.reconciliation
  switch (result?.status) {
    case 'balanced': return ''
    case 'not_checked': return `还有 ${result.pending_count} 行没处理完，算不了差额。`
    case 'no_total': return '单据上没有总额，算不了差额。'
    case 'mixed_currencies': return '这张单里有多种币种，金额不能直接相加。'
    case 'currency_required': return '还没填币种，算不了差额。'
    case 'currency_mismatch': return '行的币种和单据上的不一样，算不了差额。'
    case 'mismatch': return `入账金额和单据总额差 ${result.difference ?? '未知'}，可能漏了行或者哪一行金额填错了。`
    default: return ''
  }
})

const lines = computed<InvoiceLine[]>(() => invoice.value?.lines ?? [])
const selectedLine = computed<InvoiceLine | null>(() =>
  lines.value.find((line) => line.id === selectedLineId.value) ?? null)

/** Where the viewer should look: the selected line's evidence, unless the user moved. */
const viewerFocus = computed(() => {
  const line = selectedLine.value
  if (!line) return pageOverride.value === null ? null : { fileId: null, page: pageOverride.value }
  const evidence = readLineEvidence(line)
  return { fileId: evidence.fileId ?? (evidence.intakeItemId === null ? null : -evidence.intakeItemId), page: pageOverride.value ?? evidence.page }
})
const documentVisible = computed(() => !narrow.value || panel.value === 'document')
const formVisible = computed(() => !narrow.value || panel.value === 'form')

const headerDirty = computed(() => headerEditor.value?.hasUnsavedChanges() ?? false)
async function saveHeaderBeforeConfirm(): Promise<boolean> {
  const saved = await headerEditor.value?.savePending() ?? true
  if (saved) await nextTick()
  return saved
}
onUnmounted(() => {
  stopViewport()
  if (waitTimer !== null) clearTimeout(waitTimer)
})
onMounted(() => { stopViewport = watchViewport((value) => { narrow.value = value }) })

/**
 * 识别结果一就位就自动填（2026-12-06）。
 *
 * 挂在 `extractionGate` 上而不是 `load()` 里：打开单据时提取可能还在跑，行还没
 * 出来；gate 落回 `null` 才是「可以审核了」那一刻。`autoFillChecked` 自己按单据 id
 * 记一次，所以重读多少次都只跑一回。
 */
watch([extractionGate, releasableCount, () => invoice.value?.id],
  () => { void autoFillChecked() }, { immediate: true })

/** Keeps the selected line across re-reads; defaults to the first pending one. */
function keepSelection(item: Invoice) {
  if (item.lines.some((line) => line.id === selectedLineId.value)) return
  const pending = item.lines.find((line) => line.status === 'pending')
  selectedLineId.value = (pending ?? item.lines[0])?.id ?? null
  pageOverride.value = null
}

async function load() {
  const sequence = ++requestSequence
  if (props.invoiceId === null) {
    state.value = 'error'
    failure.value = '链接中没有有效的单据 ID。请返回单据列表重新打开。'
    return
  }
  state.value = 'loading'
  failure.value = ''
  try {
    const item = await getInvoice(props.invoiceId)
    if (sequence !== requestSequence) return
    invoice.value = item
    keepSelection(item)
    state.value = 'ready'
  } catch (error) {
    if (sequence !== requestSequence) return
    invoice.value = null
    failure.value = errorMessage(error)
    state.value = 'error'
  }
}

/**
 * Re-read without flipping the view back to its loading state.
 *
 * `load()` replaces the whole pane with "正在读取…", which unmounts the editor
 * and the original viewer — that is right for opening an invoice and wrong for
 * refreshing after a save: it would throw away the version-conflict panel the
 * refresh was fetching the data *for*, along with the page and zoom the user
 * had set on the paper.
 */
async function refreshQuiet() {
  if (props.invoiceId === null) return
  const sequence = ++requestSequence
  try {
    const item = await getInvoice(props.invoiceId)
    if (sequence !== requestSequence) return
    invoice.value = item
    keepSelection(item)
    state.value = 'ready'
    addLineError.value = ''
    emit('saved')
  } catch (error) {
    if (sequence !== requestSequence) return
    // The invoice on screen is still the last good read, so it stays; only the
    // refresh failed, and saying which is the difference between "your edit was
    // lost" and "the list may be a few seconds stale".
    addLineError.value = `重新读取单据失败：${errorMessage(error).replace(/[。！!？?]+$/, '')}。界面上的内容是上一次读到的，请重试读取。`
  }
}

/**
 * One line replaced by the server's stored version, including its new `version`.
 *
 * ⚠️ 换上来的这一版带着**重算过的** `amount_check`（服务端每次 PATCH 都算一遍），
 * 所以行内那块「数字对不上」的面板跟着这一下就说新结论——改成逐格保存之后，
 * 「改完要重新算对不对」靠的就是这条路（2026-12-07）。
 */
function applyLine(stored: InvoiceLine) {
  const item = invoice.value
  if (!item) return
  const previous = item.lines.find((line) => line.id === stored.id)
  const numbersChanged = Boolean(previous) && (
    previous!.quantity !== stored.quantity
    || previous!.unit_price !== stored.unit_price
    || previous!.line_amount !== stored.line_amount)
  // ⚠️ 三个数一改，「原件上就是这个数」认的就不是这一版了（2026-12-07）。
  // 那一下认的是**当时纸面上的那组数字**，不是「这一行以后怎么填都算核对过了」。
  // 不撤掉的话，人把金额改成另一个也对不上的数，页面会说「已按纸面金额确认」，
  // 而整页那一下就会带着 `accept_amount_mismatch` 把一个没人看过的数入了账。
  if (numbersChanged && acceptedMismatches.value.has(stored.id)) {
    const next = new Set(acceptedMismatches.value)
    next.delete(stored.id)
    acceptedMismatches.value = next
  }
  invoice.value = {
    ...item,
    lines: item.lines.map((line) => (line.id === stored.id ? stored : line))
  }
  emit('saved')
  // 行内那条算术跟着 `stored.amount_check` 当场就对了，**整页那条没有**：
  // `page_check` 挂在单据上，只有重读才会重算。一个数改完，页面底部那张卡还在说
  // 「去看第 1 行」，而那一行上已经没有话说了——人没有办法把它消掉。
  // ⚠️ 只在**三个数真的动过**时重读：其余格子（商品名称、单位、这一行的日期）
  // 改一次重读一次，等于逐格保存配一发 GET，而它们一个都进不了那条算术。
  lineWrites += 1
  if (numbersChanged) void refreshAfterLineWrite(lineWrites)
}

/**
 * 存下一行之后在后台把整页重读一遍，**只为了 `page_check`**（2026-12-07）。
 *
 * ⚠️ 这一发回来得比下一次保存晚是常事：逐格保存之后，人填完「数量」接着填「单价」，
 * 两下之间也就一两秒。拿一份**比屏幕上还旧**的单据盖回去，最轻是整页结论倒退一拍，
 * 最重是把 `version` 也一起倒退——下一次 PATCH 就撞 409，而人什么都没做错。
 * 所以这里不是「谁后到谁算数」，是 `lineWrites` 对不上就整发丢掉。
 */
let lineWrites = 0

async function refreshAfterLineWrite(at: number) {
  const id = props.invoiceId
  if (id === null) return
  const sequence = requestSequence
  try {
    const item = await getInvoice(id)
    // 期间又存下了一行 / 换了一张单 / 重新读过一次：这一发已经不作数了。
    if (at !== lineWrites || sequence !== requestSequence || invoice.value?.id !== id) return
    invoice.value = item
    keepSelection(item)
    emit('saved')
  } catch {
    // 整页那条结论晚一会儿到位就是了。这一行的数已经存下、也已经重算过，
    // 不值得为一发后台重读在页面上写一条红字。
  }
}

function applyStoredInvoice(stored: Invoice, advance: boolean) {
  invoice.value = stored
  if (advance && selectedLineId.value !== null) {
    const index = stored.lines.findIndex((line) => line.id === selectedLineId.value)
    const current = index >= 0 ? stored.lines[index] : undefined
    if (current && current.status !== 'pending') {
      // 审一张单子是从上往下走一遍，所以先往后找；后面没有了再回头找前面漏下的。
      const after = stored.lines.slice(index + 1).find((line) => line.status === 'pending')
      const before = stored.lines.slice(0, index).find((line) => line.status === 'pending')
      selectedLineId.value = (after ?? before)?.id ?? null
    }
  }
  keepSelection(stored)
  emit('saved')
}

async function selectLine(line: InvoiceLine) {
  // 再点一次已经展开的行 = 收起它，好让人一眼扫完整张单据的识别结果。
  // 收起同样要先过未保存提示：折叠和切到别的行一样会让输入离开视野。
  if (selectedLineId.value === line.id) {
    if (lineEditor.value && !await lineEditor.value.confirmLeaveLine()) return
    selectedLineId.value = null
    return
  }
  if (lineEditor.value && !await lineEditor.value.confirmLeaveLine()) return
  selectedLineId.value = line.id
  // The new line carries its own page; a page the user picked for the old line
  // must not follow them to the next one.
  pageOverride.value = null
  await revealSelectedLine()
}

/** U02：跳到服务端定位出来的那一格所在的行。没有定位到就什么也不做。 */
async function selectLocatedLine() {
  const located = pageCheck.value?.located
  const line = invoice.value?.lines.find((row) => row.id === located?.line_id)
  if (line) await selectLine(line)
}

/** Add an empty line and select it, so the user can start filling cells at once. */
async function addLine() {
  if (addingLine.value || !invoice.value) return
  if (lineEditor.value && !await lineEditor.value.confirmLeaveLine()) return
  addingLine.value = true
  addLineError.value = ''
  try {
    const created = await addInvoiceLine(invoice.value.id, { line_kind: 'purchase' })
    selectedLineId.value = created.id
    pageOverride.value = null
    if (narrow.value) panel.value = 'form'
    await refreshQuiet()
    selectedLineId.value = created.id
  } catch (error) {
    addLineError.value = errorMessage(error)
  } finally { addingLine.value = false }
}

/** Files added from the detail view: re-read so page order and counts are the server's. */
async function filesStored() {
  await load()
  emit('saved')
}

// --- 拆分 / 合并：填表期的单据边界修正 --------------------------------------
//
// 单据边界只认纸面单号，读不出单号就一页一张（docs/multifiles.md 第 12 节）。
// 那条规则宁可多拆：合错了两张发票的金额会相加，而「各行之和对不上单据总额」
// 这个检查正好因此失效；拆错了在这里一眼看得见，并回去就是。
// 没有这个入口，一张读不出单号的两页发票就再也合不回一张。

/** 选中的整理内容（`intake_sources` 的 `item_id`）。 */
const selectedSources = ref<number[]>([])
const mergeTargetId = ref<number | null>(null)
const mergeCandidates = ref<Invoice[]>([])
const boundaryBusy = ref(false)
const boundaryError = ref('')
const boundaryNote = ref('')

const intakeBatchId = computed(() => invoice.value?.intake_sources[0]?.batch_id ?? null)
/** 已经入账的行不能靠挪页改归属，那条路是撤销确认。 */
const canReassign = computed(() => !!invoice.value && canManage.value
  && invoice.value.intake_sources.length > 0
  && invoice.value.reconciliation.confirmed_count === 0)
const canSplit = computed(() => canReassign.value && selectedSources.value.length > 0
  && selectedSources.value.length < (invoice.value?.intake_sources.length ?? 0))

function toggleSource(itemId: number) {
  selectedSources.value = selectedSources.value.includes(itemId)
    ? selectedSources.value.filter((value) => value !== itemId)
    : [...selectedSources.value, itemId]
}

function sourceEntries(itemIds: number[]) {
  return (invoice.value?.intake_sources ?? [])
    .filter((source) => itemIds.includes(source.item_id))
    .map((source) => ({ id: source.item_id, version: source.version }))
}

/**
 * 能并进去的其它草稿：同一批次、同一天、同一商家、还没入账过。
 *
 * 这四个条件是服务端自己的规则，先在界面上筛一遍，免得让人选中一个必然被拒的
 * 目标。真正的判定仍在服务端，被拒的理由原样显示出来。
 */
async function loadMergeCandidates() {
  const item = invoice.value
  mergeCandidates.value = []
  mergeTargetId.value = null
  if (!item || !item.invoice_date || !item.source_name || intakeBatchId.value === null) return
  const page = await getInvoices(`?completed=false&limit=50`
    + `&date_from=${item.invoice_date}&date_to=${item.invoice_date}`
    + `&source=${encodeURIComponent(item.source_name)}`)
  mergeCandidates.value = page.items.filter((row) => row.id !== item.id
    && row.entry_source === item.entry_source
    && row.reconciliation.confirmed_count === 0
    && row.intake_sources.some((source) => source.batch_id === intakeBatchId.value))
}

async function runReassign(itemIds: number[], targetInvoiceId?: number) {
  const item = invoice.value
  if (!item || intakeBatchId.value === null || boundaryBusy.value) return
  boundaryBusy.value = true
  boundaryError.value = ''
  boundaryNote.value = ''
  try {
    const result = await reassignIntakeReviewContents(
      intakeBatchId.value, item.id, sourceEntries(itemIds), targetInvoiceId
    )
    selectedSources.value = []
    if (result.source_invoice_id === item.id && itemIds.length === item.intake_sources.length) {
      // 整张并走之后这张草稿已经作废，留在这里只会显示一张空单据。
      emit('saved')
      emit('openExisting', result.target_invoice_id)
      return
    }
    boundaryNote.value = result.created
      ? `已拆出单据 #${result.target_invoice_id}。两张的单据总额都已清空，请各自照纸面填。`
      : `已并入单据 #${result.target_invoice_id}。单据总额已清空，请照纸面填。`
    emit('saved')
    await refreshQuiet()
    await loadMergeCandidates()
  } catch (error) {
    boundaryError.value = errorMessage(error)
  } finally {
    boundaryBusy.value = false
  }
}

/** 展开原件清单时才去查可并入的草稿：收着的时候没人需要这份名单。 */
function toggleFiles() {
  filesOpen.value = !filesOpen.value
  boundaryError.value = ''
  boundaryNote.value = ''
  selectedSources.value = []
  if (filesOpen.value && canReassign.value) void loadMergeCandidates()
}

async function splitSelected() {
  if (!canSplit.value) return
  if (!await confirmAction('拆成另一张单据',
    '选中的页会变成一张新的草稿。两张的单据总额都会清空，需要各自照纸面重新填。')) return
  await runReassign(selectedSources.value)
}

async function mergeIntoTarget() {
  const item = invoice.value
  if (!item || mergeTargetId.value === null) return
  if (!await confirmAction('并入另一张单据',
    `这张草稿的 ${item.intake_sources.length} 页会全部并入单据 #${mergeTargetId.value}，`
    + '本草稿随即作废。单据总额会清空，需要照纸面重新填。')) return
  await runReassign(item.intake_sources.map((source) => source.item_id), mergeTargetId.value)
}

function confirmAction(title: string, content: string): Promise<boolean> {
  return new Promise((resolve) => uni.showModal({
    title, content, confirmText: '继续', cancelText: '取消', confirmColor: '#176b4d',
    success: (result) => resolve(Boolean(result.confirm)), fail: () => resolve(false)
  }))
}

/**
 * `allowArchived`：归档成「不是进货单」之后 `canManage` 是 false，于是这一页上
 * 几乎什么都按不动——**撤销归档除外**，否则归档就成了一条单程路。
 */
async function prepareAction(allowArchived = false): Promise<boolean> {
  const manageable = canManage.value
    || (allowArchived && invoice.value?.status === 'not_purchase')
  if (actionBusy.value || !invoice.value || !manageable) return false
  actionError.value = ''
  actionNote.value = ''
  if (headerDirty.value) {
    actionError.value = '单据头有未保存的修改，请先保存或取消。'
    return false
  }
  return !lineEditor.value || await lineEditor.value.confirmLeaveLine()
}

async function syncAfterAction() {
  await refreshQuiet()
  await extractionStatus.value?.refresh()
}

/** Keep the review DOM absent until the finished job's lines have been reread. */
async function extractionFinished() {
  if (props.invoiceId === null) return
  extractionSettling.value = true
  extractionSettleError.value = ''
  const sequence = ++requestSequence
  try {
    const item = await getInvoice(props.invoiceId)
    if (sequence !== requestSequence) return
    invoice.value = item
    keepSelection(item)
    emit('saved')
  } catch (error) {
    if (sequence === requestSequence) extractionSettleError.value = errorMessage(error)
  } finally {
    if (sequence === requestSequence) extractionSettling.value = false
  }
}

async function retryExtraction() {
  if (!await prepareAction() || !invoice.value) return
  const id = invoice.value.id
  if (!await confirmAction('重新识别', '重新识别会更新尚未修改的内容。你已经修改的行会保留，但仍需核对；如果已有明细入账，请先处理这些明细。')) return
  actionBusy.value = true
  extractionSettling.value = true
  originalOnly.value = false
  manualAfterFailure.value = false
  try {
    await startExtraction(id)
    actionNote.value = '已开始重新识别。识别完成后，请逐行核对。'
  } catch (error) {
    actionError.value = `${errorMessage(error)} 请按最新状态处理后再试。`
  } finally {
    await syncAfterAction()
    extractionSettling.value = false
    actionBusy.value = false
  }
}

async function enterManualReview() {
  manualAfterFailure.value = true
  originalOnly.value = false
  await addLine()
}

async function removeFile(fileId: number, name: string) {
  if (!await prepareAction() || !invoice.value) return
  const id = invoice.value.id
  if (!await confirmAction('删除原件', `确定删除「${name}」？删除后无法查看这份文件，请先确认单据还有其他原件。`)) return
  actionBusy.value = true
  try {
    invoice.value = await deleteInvoiceFile(id, fileId)
    actionNote.value = '文件已删除；请核对引用该原件的草稿行。'
    emit('saved')
  } catch (error) {
    actionError.value = `${errorMessage(error)} 请查看最新文件与任务状态。`
  } finally {
    await syncAfterAction()
    actionBusy.value = false
  }
}

/**
 * 删除本张单据：清空数据，并把它从整理页上彻底移除（第 17 节 ④）。
 *
 * ⚠️ 问的那句话照用户 2026-11-24 的原话写。批次来的单据，服务端连它在整理页上的
 * 那几页内容一起真删——所以这里说得出「整理页上也不会再有它」，而不是让用户回到
 * 整理页才发现几张「草稿已作废」的卡片还杵在那里。删完就**离开这一页**：单据没
 * 了，留在它的详情页上只能看到一个空壳。
 */
async function cancelInvoice() {
  if (!await prepareAction() || !invoice.value) return
  const id = invoice.value.id
  const onBoard = invoice.value.intake_sources.length
  if (!await confirmAction('删除本张单据', onBoard
    ? `是否清空数据，并彻底移除本张单据？这张单据填过的内容会清空，它在整理页上的 ${onBoard} 项内容也会一并移除；重新上传同一份文件会当作全新的一份。`
    : '是否清空数据，并彻底移除本张单据？这张单据和它的原件都会删掉，同一个文件之后可以重新上传。')) return
  const bookedIds = invoice.value.lines.filter((line) => line.status === 'confirmed').map((line) => line.id)
  if (bookedIds.length && !await confirmAction(
    '确认移除已入账数据',
    `这张单据有 ${bookedIds.length} 行已经入账。确认删除后，这些采购记录会作废，不再计入价格统计；原件也会删除。是否确认移除？`
  )) return
  actionBusy.value = true
  let removed = false
  try {
    const result = await voidInvoice(id, bookedIds.length ? bookedIds : undefined)
    invoice.value = result.invoice
    if (result.status !== 'voided') throw new Error('暂时无法确认删除结果，请重新读取单据。')
    actionNote.value = '单据已删除。'
    removed = true
    emit('saved')
  } catch (error) {
    actionError.value = `${errorMessage(error)} 请根据最新状态处理后再试。`
  } finally {
    // 删成功就别再去读它了：那几页内容已经不在整理页上，详情也只剩一个空壳。
    if (!removed) await syncAfterAction()
    actionBusy.value = false
  }
  // 回到来的地方（整理页或单据库）。
  if (removed) emit('back', returnBatchId.value)
}

/**
 * U01a「这不是进货单」：一下归档整张单据，或者把归档撤销。
 *
 * ⚠️ 与「删除本张单据」是两件事，所以它**不是红的**、也不离开这一页：删除会连
 * 原件和整理页上的那几页一起清掉，归档一个字都不删——废油回收单与外卖平台出餐单
 * 是真实收到的纸，只是不该变成采购。
 *
 * 已经入账的行由服务端 409 挡住，消息里说得出先去撤销哪几行。
 */
async function toggleNotPurchase(archive: boolean) {
  if (!await prepareAction(!archive) || !invoice.value) return
  const id = invoice.value.id
  if (archive && !await confirmAction(
    '这不是进货单',
    '把这张单据归档为「不是进货单」？它不会变成采购记录，也不用逐行写跳过原因；'
    + '原件和已经填过的内容都留着，随时可以撤销。'
  )) return
  actionBusy.value = true
  try {
    const result = await setInvoiceNotPurchase(id, archive)
    invoice.value = result.invoice
    actionNote.value = result.message
    emit('saved')
  } catch (error) {
    actionError.value = errorMessage(error)
  } finally {
    await syncAfterAction()
    actionBusy.value = false
  }
}

/**
 * 打开单据时自动填好，不再问一句（2026-12-06 用户决定，改写 U02 的落点）。
 *
 * 导师第 1 条要的是「拍照 → 看一眼 → 点一下保存」。U02 把逐格的「此数据正确」收成
 * 了一个「这一页的数字都对，一次填好」的按钮，但**那仍然是一次点击，而且它问的是
 * 一个人答不上来的问题**——人还没看原件就要先答「对不对」。现在改成：能填的直接
 * 填好，页面落到**人真正要自己填的那一格**上，人只核对与补那些。
 *
 * 闸门在服务端：算术依据要求整页对平，双模型一致的五个行内字段与对账结果无关。
 * 这里读到什么填什么，界面不自己判断依据。填的只是**草稿值**，入账仍要人点整页按钮。
 *
 * ⚠️ **每张单据只自动跑一次**（`autoFilled`）。不记这一笔的话，人手动清空一个被
 * 填错的格子，`released` 立刻又非空，下一次重读就把它填回去——那个格子会变成删不掉的。
 */
const autoFilled = new Set<number>()

async function autoFillChecked() {
  const item = invoice.value
  if (!item || !canManage.value || autoFilled.has(item.id)) return
  // ⚠️ 提取还在跑的时候行还没出来，「现在没有可填的格子」不等于填完了。这时候记下
  // 这一笔，提取结束那一刻就再也不会自动填——整件事会悄悄失效。
  if (extractionGate.value !== null) return
  autoFilled.add(item.id)
  const id = item.id
  const cells = releasableCount.value
  // ⚠️ 先把行编辑器卸下来再写。`LineEditor` **只 watch `line.id`**（「父组件换上
  // 服务端版本的同一行时，人打字的内容必须留着」），而自动填改的正是同一行的
  // **值**：draft 停在旧的空值上，`dirty` 就成了 true，于是人什么都没动，下一个
  // 动作就被「这一行还没保存」拦住——那句话还会把系统填的值说成是人改的。
  selectedLineId.value = null
  await nextTick()
  try {
    if (cells > 0) {
      const result = await acceptPageNumbers(id)
      if (invoice.value?.id !== id) return
      invoice.value = result.invoice
      emit('saved')
    }
    // 头部那几格与行内三格依据不同（见 `acceptAllSuggestions` 的注释），但按
    // 2026-12-06 的决定一起认掉，所以放在同一下里。
    await nextTick()
    const headerFilled = await headerEditor.value?.acceptAllSuggestions() ?? false
    if (invoice.value?.id !== id) return
    if (cells > 0 || headerFilled) {
      // ⚠️ 这一句**不说依据**。放行分几类证据（整页对账的算术、双模型一致），那是
      // 实现的事；站在这一页前的人要知道的只有「哪些已经填好了、他还要看什么」。
      // 依据本身仍然逐格记在服务端，`evidence.ts` 的逐格说明也还在。
      autoFillNote.value = '可识别信息已自动填好。请核对下面还要你填的内容。'
    }
  } catch {
    // 自动填失败就是没填：页面回到逐格核对的样子，不拿一条红字吓人。
    autoFilled.delete(id)
  } finally {
    if (invoice.value?.id === id) {
      await refreshQuiet()
      void locateNeedsInput(invoice.value)
    }
  }
}

/**
 * 自动填完之后落到**人真正要自己填的那一行**。
 *
 * 判据与服务端 `_line_stage()` 的 `incomplete` 同源：必填值没齐，或者还有拦路的
 * 待核对问题——两者都会在 `_confirm_one` 里拦住入账。截图里那张 #48 自动填完数字
 * 之后剩的就是第 2 行的商品名称，落点正是它。
 */
async function locateNeedsInput(item: Invoice) {
  const target = item.lines.find(needsTyping)
  if (!target) { locatePending(item); return }
  if (selectedLineId.value !== target.id) {
    if (lineEditor.value && !await lineEditor.value.confirmLeaveLine()) return
    selectedLineId.value = target.id
    pageOverride.value = null
  }
  if (narrow.value) panel.value = 'form'
  await revealSelectedLine()
  // ⚠️ 必须真的把光标放上去。那一行**可能本来就是展开的**（整页那一下就摆在页面
  // 顶上，而人点它的时候第 1 行往往已经打开着），此时只改选中行等于什么都没发生：
  // 页面不动、光标不动，按钮看起来是坏的。2026-12-06 实跑撞到的就是这一下。
  await lineEditor.value?.focusFirstGap()
}

/**
 * 把选中的那一行滚进视野。
 *
 * 用 DOM 的 `scrollIntoView` 而不是 `uni.pageScrollTo`：这一页上会滚的东西不止一个
 * （窄屏是整页滚，宽屏是右边那一栏自己滚），`scrollIntoView` 不用关心是哪一个。
 */
async function revealSelectedLine() {
  await nextTick()
  if (typeof document === 'undefined') return
  const node = document.querySelector('.line-wrap.active') as HTMLElement | null
  node?.scrollIntoView({ block: 'start', behavior: 'smooth' })
}

/**
 * 人点过「原件上就是这个数」的行（2026-12-07）。
 *
 * ⚠️ **只活在这一次打开期间，不落库。** 它是原来逐行「仍按纸面金额入账」那一下
 * 的同一个东西，只是入账挪到了整页，所以那一下也跟着挪了位置。刷新会再问一次——
 * 这是故意的：没有人点过的那一下，服务端的 `create_purchase` 就该继续拦着
 * （闸门仍然在服务端，不在这里）。
 */
const acceptedMismatches = ref<Set<number>>(new Set())
function acceptMismatch(lineId: number) {
  acceptedMismatches.value = new Set(acceptedMismatches.value).add(lineId)
}

/**
 * 这一行还要**人自己看一眼**吗？判据与服务端 `_line_stage()` 的 `incomplete` 同源，
 * 外加一条 2026-12-07 加的：**行内算术对不上，而人还没说「纸面就是这个数」**。
 *
 * ⚠️ `food_item_id` **不算**：「这句描述是哪个食材」归入库前那一页（U03），
 * 它不是「这一格 AI 没读出来」。两件事混在一个判据里，整页就永远停在
 * 「还有 N 行要填」上，而人去填了也没有一格可填。
 *
 * ⚠️ 算术那一条**写在这里，不写进 `_line_stage()`**：服务端那个判据管的是
 * 「这一行能不能入账」（`create_purchase` 自己会拦对不上的行），而这里管的是
 * 「要不要先请人看一眼」——后者是界面的判断。写进服务端会让对不上的行连
 * `accept_amount_mismatch` 都走不到，因为 `_ready_options` 根本不会选它。
 * ⚠️ 乘法是**服务端算的**（`line.amount_check`）：前端不做乘除，那是 `lineDraft.ts`
 * 的契约。
 */
function needsTyping(line: Invoice['lines'][number]): boolean {
  return line.status === 'pending'
    && (line.missing_fields.some((name) => name !== 'food_item_id')
      || line.review_issues.length > 0
      || (line.amount_check?.status === 'mismatch'
        && !acceptedMismatches.value.has(line.id)))
}
const needsTypingLines = computed(() => (invoice.value?.lines ?? []).filter(needsTyping))
/** 其中「算术对不上」的那几行，横幅上单独说一句——它和「有空格要填」不是一回事。 */
const arithmeticLines = computed(() => needsTypingLines.value.filter(
  (line) => line.amount_check?.status === 'mismatch'))
/** 数据定稿、等着入账的行（含还差食材的——它们不进价格历史，但不拦别的行）。 */
const settledPendingCount = computed(() => (invoice.value?.lines ?? [])
  .filter((line) => line.status === 'pending' && !needsTyping(line)).length)

const pageBusy = ref(false)
const pageNote = ref('')

/**
 * 「确认此行」之后去哪儿（2026-12-07）。
 *
 * 这一下**没有入账**——它只是「这条我填完了」。所以这里要做的就一件事：
 * 把人送到**下一条还要他看一眼的行**。一条都没有了就说一句「这一页填完了」，
 * 并指回页面底部「完成单据」那张卡上那个真正会入账的按钮。
 */
async function goToNextLine(doneLineId: number) {
  const item = invoice.value
  if (!item) return
  const rest = item.lines.filter((line) => needsTyping(line) && line.id !== doneLineId)
  if (rest.length === 0) {
    // ⚠️ 说「下面」：那一下在页面底部「完成单据」那张卡上（2026-12-07 搬过去的）。
    pageNote.value = '这一页都填完了。到页面底部点「全部正确，入账并完成」把整张单据入账。'
    selectedLineId.value = null
    return
  }
  selectedLineId.value = rest[0].id
  pageOverride.value = null
  if (narrow.value) panel.value = 'form'
  await revealSelectedLine()
  await lineEditor.value?.focusFirstGap()
}

/**
 * **一次点完整页**（2026-12-06 用户要的效果）。
 *
 * 两模型一致的格子在提取那一刻就进了草稿，整页对平的数字格打开时已由
 * `autoFillChecked` 填好——所以到这里，人要做的只剩「最后点一下」。这一下按
 * 固定顺序做四件事：
 *
 * 1. 先存单据头上还没保存的修改（`saveHeaderBeforeConfirm`）；
 * 2. **先问食材，再入账**：读一次 `/food-item-intake`，这张单有初次入库的商品就
 *    把那一页整个打开，**一次把它们全问完**；没有就跳过这一步；
 * 3. 调 `/food-item-intake/book`：「数据定稿 + 食材已知」的行**一次全部入账**；
 * 4. 行都入完、单据能收口时**顺势收口**，不再要人去点第二个按钮。
 *
 * ⚠️ **第 2 步在第 3 步之前，这是 2026-12-07 改的那一下。** 原先是先入账、入不完
 * 的再弹食材页——结果食材页变成了「入账的失败回执」：一张单可能弹两次，而且
 * 没有新食材时它也照样弹出来给人看一句「没有要建的食材」。先问后账之后，
 * 那一页要么一次问完所有新商品，要么根本不出现。
 *
 * ⚠️ **服务端的闸门一个字没放宽**：`purchases.food_item_id` 对采购行仍然必须非空、
 * 收口仍然要求没有待核对行。这里省掉的是原本 2N+1 下里的那 2N 下，不是任何一道校验。
 */
async function confirmWholePage() {
  const item = invoice.value
  if (!item || pageBusy.value || !canManage.value) return
  if (needsTypingLines.value.length) { await locateNeedsInput(item); return }
  pageBusy.value = true
  pageNote.value = ''
  actionError.value = ''
  try {
    if (!await saveHeaderBeforeConfirm()) {
      actionError.value = '单据信息还有没保存的修改，请先在「单据信息」那张卡上处理。'
      return
    }
    // 待确认与已在本页选定的描述都进食材页：重新打开时仍能取消选择。
    // 历史精确命中的行不在这两组里，仍然直接入账。
    if (settledPendingCount.value > 0) {
      const intake = await getFoodItemIntake({ invoiceId: item.id })
      const specChecks = await Promise.allSettled(intake.ready_lines.map(line =>
        getPackSpecContext({ purchase_unit: line.purchase_unit || '',
          food_item_id: line.food_item_id || undefined, base_unit: line.base_unit || undefined,
          description: line.description || undefined, source_name: line.source_name || undefined })))
      const needsSpec = specChecks.some(check => check.status === 'rejected'
        || check.value.needs_confirmation)
      if (intake.entries.length > 0 || (intake.selected_entries?.length ?? 0) > 0 || needsSpec) {
        pageNote.value = intake.entries.length > 0
          ? `这张单上还有 ${intake.entries.length} 个商品待确认。`
          : ''
        foodIntakeOpen.value = true
        return
      }
    }
    await bookAndComplete(item.id)
  } catch (error) {
    actionError.value = errorMessage(error)
    if (error instanceof ApiError && error.status === 409) await refreshQuiet()
  } finally {
    pageBusy.value = false
  }
}

/**
 * 入账 + 顺势收口。`confirmWholePage` 在没有新食材时直接走这里；食材页上点完
 * 「入库这 N 行」之后也回到这里，所以那一页不是终点，整张单在同一下里走完。
 */
async function bookAndComplete(invoiceId: number) {
  let waiting = 0
  try {
    // ⚠️ 只有人点过「原件上就是这个数」才带 true。闸门仍在服务端：
    // `create_purchase` 不带它就是 400，这是行内算术唯一的那道闸。
    const outcome = await bookFoodItemIntake(
      { invoiceId }, acceptedMismatches.value.size > 0)
    waiting = outcome.intake.needs_food_item_line_count
    if (outcome.booked > 0) pageNote.value = `已入账 ${outcome.booked} 行。`
    if (outcome.failed > 0) {
      const first = outcome.results.find((row) => !row.ok)
      actionError.value = `有 ${outcome.failed} 行没能入账：${first?.error?.message ?? '请逐行核对。'}`
    }
  } catch (error) {
    // 409「没有可以入库的行」= 该入的都入过了，或者剩下的还差数字。不是错误。
    if (!(error instanceof ApiError && error.status === 409)) throw error
  }
  await completeAfterBooking(invoiceId, waiting)
}

/** 入账那一步之后剩下的：重读、该收口就收口。食材页自己入过账，所以它走这一半。 */
async function completeAfterBooking(invoiceId: number, waiting: number, autoComplete = true) {
  const latest = await getInvoice(invoiceId)
  invoice.value = latest
  emit('saved')
  if (waiting > 0) {
    // 食材页上人可以只挂一部分就走；剩下的照 U03「不阻断」留在原地。
    pageNote.value += ` 还有 ${waiting} 行在等食材，它们没有入账，也不进价格统计。`
    return
  }
  if (needsTypingLines.value.length) { await locateNeedsInput(latest); return }
  if (autoComplete && canComplete.value) {
    const outcome = await completeInvoice(latest.id)
    invoice.value = outcome.invoice
    emit('completed', sourceBatchId(outcome.invoice))
    return
  }
  if (blockedReason.value) pageNote.value += ` ${blockedReason.value}`
}

/**
 * 食材页点完「入库这 N 行」之后：关掉它，把单据走完。
 *
 * ⚠️ **这里不再 book 一次**——那一页自己已经入过账了，`waiting` 就是它入完之后
 * 还剩几行在等食材。再调一次只会拿到一个 409。
 */
async function finishAfterFoodIntake(booked: number, waiting: number, priceSummary = '') {
  const item = invoice.value
  foodIntakeOpen.value = false
  if (!item) return
  pageBusy.value = true
  try {
    pageNote.value = `已入账 ${booked} 行。`
    await completeAfterBooking(item.id, waiting, false)
    if (priceSummary) pageNote.value = `${pageNote.value} ${priceSummary}`.trim()
  } catch (error) {
    actionError.value = errorMessage(error)
    if (error instanceof ApiError && error.status === 409) await refreshQuiet()
  } finally {
    pageBusy.value = false
  }
}

function locatePending(item: Invoice, numbers?: unknown) {
  const pending = item.lines.find((line) => line.status === 'pending'
    && (!Array.isArray(numbers) || numbers.includes(line.line_no)))
  if (pending) {
    selectedLineId.value = pending.id
    pageOverride.value = null
    if (narrow.value) panel.value = 'form'
  }
}

function closeoutValues(item: Invoice): string {
  return JSON.stringify({
    files: [...item.files.map((file) => [file.id, file.page_order]),
      ...item.intake_sources.map((source) => [source.item_id, source.page_no ?? source.row_no])],
    lines: item.lines.map((line) => [line.id, line.status, line.version]),
    header: [item.invoice_date, item.invoice_total, item.currency, item.header_reviewed_fields],
    reconciliation: item.reconciliation
  })
}

async function openCloseout() {
  if (!invoice.value || closeoutOpen.value) return
  closeoutError.value = ''
  if (headerDirty.value) {
    closeoutError.value = '单据头还有未保存的修改。请先保存或取消，再检查收口摘要。'
    return
  }
  if (lineEditor.value && !await lineEditor.value.confirmLeaveLine()) return
  try {
    const item = await getInvoice(invoice.value.id)
    invoice.value = item
    keepSelection(item)
    if (item.status === 'completed') { emit('completed', sourceBatchId(item)); return }
    if (!canComplete.value) {
      locatePending(item)
      closeoutError.value = item.reconciliation.pending_count > 0
        ? `还有 ${item.reconciliation.pending_count} 行待核对，请逐行确认或跳过。`
        : !item.invoice_date ? '请先填写单据日期。' : '单据尚不能完成；请先添加并处理至少一行。'
      return
    }
    checkedOriginal.value = false
    closeoutSnapshot.value = closeoutValues(item)
    closeoutOpen.value = true
  } catch (error) { closeoutError.value = `读取最新对账结果失败：${errorMessage(error)}` }
}

async function finishInvoice() {
  if (!invoice.value || !checkedOriginal.value || completing.value) return
  completing.value = true
  closeoutError.value = ''
  try {
    const latest = await getInvoice(invoice.value.id)
    invoice.value = latest
    if (latest.status === 'completed') { emit('completed', sourceBatchId(latest)); return }
    if (!canComplete.value) {
      closeoutOpen.value = false
      checkedOriginal.value = false
      locatePending(latest)
      closeoutError.value = latest.invoice_date ? '单据状态已变化，请处理待核对行后重新检查收口摘要。' : '请先填写单据日期。'
      return
    }
    if (closeoutValues(latest) !== closeoutSnapshot.value) {
      closeoutOpen.value = false
      checkedOriginal.value = false
      closeoutError.value = '单据内容已变化，请重新检查最新的原件、行数和对账结果。'
      return
    }
    const outcome = await completeInvoice(latest.id)
    invoice.value = outcome.invoice
    if (outcome.status !== 'completed' || outcome.invoice.status !== 'completed') {
      throw new Error('暂时无法确认单据是否完成，请重新读取单据。')
    }
    emit('completed', sourceBatchId(outcome.invoice))
  } catch (error) {
    closeoutError.value = errorMessage(error)
    if (error instanceof ApiError && error.status === 409) {
      const numbers = error.details?.pending_line_nos
      try {
        const latest = await getInvoice(invoice.value.id)
        invoice.value = latest
        closeoutOpen.value = false
        checkedOriginal.value = false
        locatePending(latest, numbers)
        if (Array.isArray(numbers) && numbers.length) {
          closeoutError.value += ` 请处理第 ${numbers.join('、')} 行。已定位到第一条未处理行。`
        }
      } catch { closeoutError.value += ' 请重新读取详情。' }
    } else {
      // A lost response may follow a successful POST. Re-read before offering a retry.
      try {
        const latest = await getInvoice(invoice.value.id)
        invoice.value = latest
        if (latest.status === 'completed') emit('completed', sourceBatchId(latest))
      } catch { closeoutError.value += ' 请重新读取详情确认是否已完成。' }
    }
  } finally { completing.value = false }
}

async function downloadOriginal(fileId: number, filename: string) {
  if (!invoice.value) return
  originalDownloadError.value = ''
  try {
    downloadAttachment(await getInvoiceFileContent(invoice.value.id, fileId), filename)
  } catch (error) { originalDownloadError.value = errorMessage(error) }
}

async function downloadIntakeOriginal(batchId: number, itemId: number, filename: string) {
  originalDownloadError.value = ''
  try {
    downloadAttachment(await getIntakeItemOriginal(batchId, itemId), filename)
  } catch (error) { originalDownloadError.value = errorMessage(error) }
}

watch(() => props.invoiceId, () => {
  extractionActivity.value = 'loading'
  extractionJobs.value = []
  extractionSettling.value = false
  extractionSettleError.value = ''
  waitingLong.value = false
  originalOnly.value = false
  manualAfterFailure.value = false
  appending.value = false
  autoFillNote.value = ''
  selectedLineId.value = null
  pageOverride.value = null
  panel.value = 'form'
  closeoutOpen.value = false
  filesOpen.value = false
  diagnosticsOpen.value = false
  checkedOriginal.value = false
  closeoutError.value = ''
  actionError.value = ''
  actionNote.value = ''
  void load()
}, { immediate: true })
</script>

<template>
  <CompletedInvoiceView v-if="invoice && state === 'ready' && invoice.status === 'completed'" :invoice="invoice" :return-to-board="returnBatchId !== null" @back="returnFromInvoice" @open-existing="emit('openExisting', $event)" @currency-changed="applyStoredInvoice($event, false)" @reopened="applyStoredInvoice($event, false)" />
  <view v-else class="detail-layout" :class="{ narrow }">
    <view class="detail-heading">
      <view class="heading-primary"><button class="back-link" @click="returnFromInvoice">← {{ returnBatchId !== null ? '返回分类页面' : '返回单据' }}</button><text class="page-title">单据{{ invoice ? ` #${invoice.id}` : '' }}</text></view>
      <!-- 右上角只有这一个动作（第 17 节 ④）。原来是一个「单据更多操作」菜单，
           里面混着重新提取、识别记录和删除拍坏文件——那三样都是对着原件做的事，
           已经搬到原件查看器的「管理原件」入口里。 -->
      <view v-if="invoice && canManage && !extractionGate" class="more-actions">
        <!-- ⚠️ 2026-12-07：这里原先有一个常驻的「确认食材并入库」。撤掉了。
             入库前那一页现在**只从整张单据最后那一下进**（`confirmWholePage`），
             而且只在真有初次入库的商品时才出现。留一个常驻入口等于告诉人
             「填到一半可以去那边建食材」——那正是 U03 要搬走的那件事，
             只是换了个地方问。 -->
        <!-- U01a：导师第 8 条。废油回收单、外卖平台出餐单一下归档，不用一行行写
             跳过原因。⚠️ 它不是红的——红留给「真的会清空已经填的东西」。 -->
        <button class="ui-button secondary" :disabled="actionBusy" @click="toggleNotPurchase(true)">这不是进货单</button>
        <button class="ui-button ghost delete-invoice" :disabled="actionBusy" @click="cancelInvoice">删除本张单据</button>
      </view>
    </view>
    <view v-if="state === 'loading'" class="state-card" role="status" aria-live="polite">正在读取单据详情…</view>
    <view v-else-if="state === 'error'" class="state-card" role="alert"><text>单据详情读取失败：{{ failure }}</text><button v-if="invoiceId !== null" class="ui-button secondary" @click="load">重试读取</button></view>
    <template v-else-if="invoice">
      <!-- U01a：归档之后这一页只剩一句话和一个撤销。⚠️ 它说的是「归档了」，
           不是「删掉了」——原件、已填的内容与整理页上那几页都还在。 -->
      <view v-if="invoice.status === 'not_purchase'" class="ui-card section archived-card" role="status">
        <text class="hint-title">这张单据已归档为「不是进货单」</text>
        <text class="muted">它不会变成采购记录，也不进价格历史。原件和已经填过的内容都留着。</text>
        <view class="form-actions">
          <button class="ui-button secondary" :disabled="actionBusy" @click="toggleNotPurchase(false)">撤销归档</button>
        </view>
        <text v-if="actionError" class="field-error" role="alert">{{ actionError }}</text>
      </view>
      <!-- Keep the poller mounted while the review DOM is absent. -->
      <ExtractionStatus
        v-if="invoice.entry_source !== 'import'"
        ref="extractionStatus"
        :invoice-id="invoice.id"
        :files="invoice.files"
        :is-fake="invoice.recognition.is_fake"
        :read-only="!canManage"
        :hidden="extractionGate !== null || extractionSilent || (extractionActivity === 'done' && !diagnosticsOpen)"
        @finished="extractionFinished"
        @activity="extractionActivity = $event"
        @jobs="extractionJobs = $event"
      />
      <view v-if="extractionGate" class="extraction-screen">
        <template v-if="originalOnly && (extractionGate === 'busy' || extractionGate === 'failed')">
          <view class="escape-actions"><button class="ui-button secondary" @click="originalOnly = false">返回识别状态</button></view>
          <view class="ui-card original-only"><OriginalDocumentViewer :invoice-id="invoice.id" :files="invoice.files" :sources="invoice.intake_sources" :is-fake="invoice.recognition.is_fake" :focus="null" :visible="true" /></view>
        </template>
        <view v-else-if="extractionGate === 'busy'" class="extraction-wait" role="status" aria-live="polite">
          <view class="wait-indicator" aria-hidden="true" />
          <text class="wait-title">{{ waitingText }}</text>
          <text class="muted">{{ invoice.source_name || '来源待填' }} · {{ invoice.files.length + invoice.intake_sources.length }} 个原件内容</text>
          <view v-if="waitingLong" class="wait-escape">
            <text>先去忙别的，识别完会留在待办里。</text>
            <view class="escape-actions">
              <button class="ui-button secondary" @click="returnFromInvoice">{{ returnBatchId !== null ? '返回分类页面' : '返回单据列表' }}</button>
              <button class="ui-button secondary" @click="originalOnly = true">只看原件</button>
              <button class="ui-button ghost" @click="extractionStatus?.refresh()">刷新识别状态</button>
            </view>
          </view>
        </view>
        <view v-else-if="extractionGate === 'failed'" class="extraction-wait failed-screen" role="alert">
          <text class="wait-title">原件识别失败</text>
          <text>请重试识别；如果仍然失败，可以对照原件手工录入。</text>
          <text class="muted">{{ invoice.source_name || '来源待填' }} · {{ invoice.files.length + invoice.intake_sources.length }} 个原件内容</text>
          <view class="escape-actions">
            <button class="ui-button secondary" @click="originalOnly = true">查看原件</button>
            <button class="ui-button secondary" @click="enterManualReview">加一行</button>
            <button class="ui-button" :disabled="actionBusy" @click="retryExtraction">重试提取</button>
          </view>
          <text v-if="actionError" class="field-error">{{ actionError }}</text>
        </view>
        <view v-else-if="extractionGate === 'error'" class="state-card" role="alert">
          <text>读取识别状态失败{{ extractionSettleError ? `：${extractionSettleError}` : '，请重试。' }}</text>
          <button class="ui-button secondary" @click="extractionSettleError ? extractionFinished() : extractionStatus?.refresh()">重试读取</button>
        </view>
        <view v-else class="state-card" role="status" aria-live="polite">正在核对单据状态…</view>
      </view>
      <template v-else>
      <view v-if="extractionActivity === 'failed' && invoice.lines.length > 0" class="ui-card section failed-review" role="alert">
        <text>有原件没有识别完成。请核对已有明细与原件。</text>
        <view class="escape-actions">
          <button class="ui-button secondary" @click="panel = 'document'">查看原件</button>
          <button class="ui-button secondary" @click="addLine">加一行</button>
          <button class="ui-button" :disabled="actionBusy" @click="retryExtraction">重试提取</button>
        </view>
      </view>
      <!-- U01b：只提示。不折叠、不跳过、不自动归档——判断权在人手里。 -->
      <view v-if="purchaseDocHint" class="ui-card section hint-card" role="status">
        <text class="hint-title">{{ purchaseDocHint.message }}</text>
        <text v-for="(detail, index) in purchaseDocHint.details" :key="index" class="muted">{{ detail }}</text>
        <text v-if="purchaseDocHint.evidence" class="muted small">纸面上写着「{{ purchaseDocHint.evidence }}」。</text>
        <text class="muted small">确实是进货单就照常往下填；不是的话，点右上角「这不是进货单」。</text>
      </view>
      <!--
        U02：整页对账。对平的数字**打开就已经填好了**（`autoFillChecked`），这里只
        说发生了什么，不再问一句「要不要填」——2026-12-06 用户决定。对不平时照旧，
        只在单格可解释时才指那一格。
      -->
      <view v-if="pageCheck && pageCheckLine" class="ui-card section page-check" :class="pageCheck.status" role="status">
        <text class="page-check-line">{{ pageCheckLine }}</text>
        <text v-if="autoFillNote" class="auto-filled">{{ autoFillNote }}</text>
        <text v-if="pageCheck.located" class="check-located">{{ pageCheck.located.message }}</text>
        <text v-for="(note, index) in pageCheck.notes" :key="index" class="muted small">{{ note }}</text>
        <view v-if="pageCheck.located && canManage" class="form-actions">
          <button class="ui-button secondary" @click="selectLocatedLine()">去看第 {{ pageCheck.located.line_no }} 行</button>
        </view>
      </view>
      <!--
        2026-12-06：**最后那一下**。两模型一致的格子在提取时就进了草稿，整页对平的
        数字格打开就填好了，所以这一页上人该做的只剩两件事之一：要么去看模型没读成
        同一个值（或者算不平）的那几行，要么点一下把整页入账并完成。

        ⚠️ **2026-12-07：那一下搬到了页面底部「完成单据」那张卡上。** 这里原来也有
        一个绿按钮，于是一页上有两个看起来都像「完成」的主按钮：上面这个能用，
        底下那个因为「还有 N 行待核对」**永远是灰的**——而入账已经不在逐行那一下了，
        人在任何一行上都没有办法把那句话消掉。实跑撞到的就是这个死胡同。
        现在这张卡只负责**说现在卡在哪、把人送过去**，不再提供第二个「完成」。
      -->
      <view v-if="canManage && !extractionGate && invoice.reconciliation.line_count > 0
        && needsTypingLines.length > 0"
        class="ui-card section page-confirm" role="region" aria-label="还要看的行">
        <!-- ⚠️ 两种原因，说清是哪一种：模型没读成同一个值（要人打字），
             或者这一行的 数量 × 单价 和金额对不上（要人对着原件看一眼）。
             合成一句「要你自己填」会让人打开那一行后找不到空格子。 -->
        <text class="page-confirm-line">
          还有 {{ needsTypingLines.length }} 行要你自己看一眼<template v-if="arithmeticLines.length">，其中 {{ arithmeticLines.length }} 行的 数量 × 单价 和金额对不上</template>。
        </text>
        <!-- ⚠️ `secondary`：整页只有**一个**绿按钮，它在页面底部那张「完成单据」卡上。
             这里是「现在卡在哪、点一下送你过去」的指路牌，不是第二个主动作。 -->
        <button class="ui-button secondary" :disabled="pageBusy" @click="confirmWholePage">
          去看第 {{ needsTypingLines[0].line_no }} 行
        </button>
      </view>
      <view v-if="invoice.possible_duplicate_invoice_ids.length" class="ui-card section" role="status">
        <text class="history-note">这张单据的来源、单号和总额与以下单据相同；请核对是否重复上传。</text>
        <view class="form-actions"><button v-for="id in invoice.possible_duplicate_invoice_ids" :key="id" class="ui-button secondary" @click="emit('openExisting', id)">打开可能重复的单据 #{{ id }}</button></view>
      </view>
      <text v-if="actionError" class="field-error" role="alert">{{ actionError }}</text>
      <text v-if="actionNote" class="history-note" role="status">{{ actionNote }}</text>
      <view v-if="narrow" class="panel-tabs" aria-label="审核视图">
        <button :class="{ active: panel === 'document' }" :aria-current="panel === 'document' ? 'true' : undefined" @click="panel = 'document'">原件</button>
        <button :class="{ active: panel === 'form' }" :aria-current="panel === 'form' ? 'true' : undefined" @click="panel = 'form'">填写</button>
      </view>

      <view class="review-grid">
        <view v-if="foodIntakeOpen" v-show="formVisible" class="food-intake-overlay" @click.self="foodIntakeOpen = false">
          <view class="ui-card food-intake-sheet" role="dialog" aria-modal="false" aria-label="入库前确认食材">
            <text v-if="narrow" class="intake-mobile-hint">核对原件时可点上方「原件」，再点「填写」继续。</text>
            <FoodItemIntakePage :invoice-id="invoice.id" @back="foodIntakeOpen = false"
              @booked="void finishAfterFoodIntake($event.booked, $event.waiting, $event.priceSummary)" />
          </view>
        </view>
        <view v-show="documentVisible" class="ui-card document-pane">
          <view v-if="invoice.entry_source === 'import'" class="section">
            <text class="section-title">原始表格</text>
            <text class="muted">表格没有原图，下载原始文件核对。</text>
            <button class="ui-button secondary" @click="toggleFiles">管理原件</button>
            <button v-for="file in invoice.files" :key="file.id" class="ui-button secondary" @click="downloadOriginal(file.id, file.original_name)">下载 {{ file.original_name }}</button>
            <button v-for="source in invoice.intake_sources" :key="source.item_id" class="ui-button secondary" @click="downloadIntakeOriginal(source.batch_id, source.item_id, source.original_name)">下载 {{ source.original_name }} · 第 {{ source.row_no }} 行</button>
            <text v-if="originalDownloadError" class="field-error" role="alert">{{ originalDownloadError }}</text>
          </view>
          <OriginalDocumentViewer
            v-else
            :invoice-id="invoice.id"
            :files="invoice.files"
            :sources="invoice.intake_sources"
            :is-fake="invoice.recognition.is_fake"
            :focus="viewerFocus"
            :visible="documentVisible"
          >
            <template #actions><button class="ui-button secondary small" @click="toggleFiles">管理原件</button></template>
          </OriginalDocumentViewer>
        </view>

        <view v-show="formVisible && !(narrow && foodIntakeOpen)" class="form-pane" :aria-hidden="foodIntakeOpen ? 'true' : undefined">
          <!-- 主角：识别出来的东西。 -->
          <LineTable
            :invoice="invoice"
            :selected-line-id="selectedLineId"
            :narrow="narrow"
            :can-manage="canManage"
            :adding-line="addingLine"
            @select="selectLine"
            @add-line="addLine">
            <!-- 草稿表单长在它自己那一行里：改第 4 行不用滚到页面下半部分再滚回来。 -->
            <template #editor="{ line }">
              <LineEditor
                ref="lineEditor"
                :key="line.id"
                :invoice="invoice"
                :line="line"
                :mismatch-accepted="acceptedMismatches.has(line.id)"
                @applied="applyLine"
                @stored="applyStoredInvoice"
                @reload="refreshQuiet"
                @accept-mismatch="acceptMismatch"
                @line-done="goToNextLine"
              />
            </template>
          </LineTable>
          <text v-if="addLineError" class="field-error" role="alert">{{ addLineError }}</text>

          <!-- 收口：对账数字只在真要完成时出现，平时不占地方。 -->
          <InvoiceHeaderEditor ref="headerEditor" :invoice="invoice" :can-manage="canManage" @stored="applyStoredInvoice($event, false)" />

          <view v-if="invoice.reconciliation.line_count > 0" class="ui-card section page-finish" role="region" aria-label="完成单据">
            <text v-if="invoice.status === 'completed'" class="muted">单据已完成。</text>
            <text v-else-if="invoice.status === 'voided'" class="muted">单据已作废。</text>
            <template v-else>
              <!--
                2026-12-07：**这张卡是整张单据唯一的主动作**，三种形状，永远有一个
                按得动的：

                1. 还有行要人看一眼 → 「去看第 N 行」（送过去，不是灰着）；
                2. 数据都齐了、还没入账 → 「全部正确，入账并完成（N 行）」；
                3. 已经入账完、只差收口 → 「检查原件并完成单据」，照旧要勾那一下。

                ⚠️ 之前这里只有第 3 种，判据是 `canComplete`（所有行都已入账）。
                而入账已经收口到整张单据那一下，于是人填完两行、滚到页面底部，
                看到的是一个灰按钮加一句「还有 2 行待核对」——**而他在任何一行上
                都没有办法把那句话消掉**，入账的按钮在页面另一头。实跑撞到的就是
                这个死胡同，所以把那一下搬到了这里。
              -->
              <template v-if="!closeoutOpen && canManage && !extractionGate && needsTypingLines.length">
                <button class="ui-button" :disabled="pageBusy" @click="confirmWholePage">
                  去看第 {{ needsTypingLines[0].line_no }} 行
                </button>
                <text class="muted blocked-reason">
                  还有 {{ needsTypingLines.length }} 行要你自己看一眼<template v-if="arithmeticLines.length">，其中 {{ arithmeticLines.length }} 行的 数量 × 单价 和金额对不上</template>。
                </text>
              </template>
              <template v-else-if="!closeoutOpen && canManage && !extractionGate && settledPendingCount > 0">
                <button class="ui-button" :disabled="pageBusy" @click="confirmWholePage">
                  {{ pageBusy ? '处理中…' : `全部正确，入账并完成（${settledPendingCount} 行）` }}
                </button>
                <text class="muted blocked-reason">还没建过的食材会在下一页一次问完，同一句描述只问一次。</text>
              </template>
              <template v-else-if="!closeoutOpen">
                <button class="ui-button" :disabled="!canComplete"
                  :aria-disabled="!canComplete" @click="openCloseout">检查原件并完成单据</button>
                <text v-if="blockedReason" class="muted blocked-reason">{{ blockedReason }}</text>
              </template>
              <text v-if="pageNote" class="auto-filled" role="status">{{ pageNote }}</text>
              <view v-if="closeoutOpen && canComplete" class="closeout-panel">
                <text class="section-title">最后核对</text>
                <view class="summary-grid">
                  <view><text class="label">原件内容</text><text>{{ invoice.files.length + invoice.intake_sources.length }} 个</text></view>
                  <view><text class="label">已入账 / 已跳过</text><text>{{ invoice.reconciliation.confirmed_count }} / {{ invoice.reconciliation.skipped_count }} 行</text></view>
                  <view><text class="label">单据总额</text><text>{{ invoice.reconciliation.invoice_total ?? '未知' }}</text></view>
                  <view><text class="label">已入账金额</text><text>{{ invoice.reconciliation.confirmed_amount ?? '无法汇总' }}</text></view>
                  <view><text class="label">差额</text><text>{{ invoice.reconciliation.difference ?? '无法计算' }}</text></view>
                </view>
                <view v-if="invoice.reconciliation.status === 'mixed_currencies' || invoice.reconciliation.by_category.length || invoice.reconciliation.adjustment_total || invoice.reconciliation.notes.length" class="category-breakdown" aria-label="这张单花在哪">
                  <text v-if="invoice.reconciliation.by_category.length" class="section-title">这张单花在哪</text>
                  <text v-if="invoice.reconciliation.status === 'mixed_currencies'" class="muted">这张单有多种币种，不按分类汇总。</text>
                  <template v-else>
                    <view v-if="invoice.reconciliation.by_category.length" class="category-list">
                      <view v-for="category in invoice.reconciliation.by_category" :key="category.category_id ?? category.name" class="category-row">
                        <text class="category-name">{{ category.name_zh || category.name }}<text v-if="category.name_zh" class="category-name-en"> · {{ category.name }}</text></text>
                        <text class="category-count">{{ category.line_count }} 行</text>
                        <text class="category-amount">{{ category.amount }}</text>
                      </view>
                    </view>
                    <view v-if="invoice.reconciliation.adjustment_total" class="adjustment-row">
                      <text class="category-name">运费 / 折让</text>
                      <text class="category-count">{{ invoice.reconciliation.adjustment_total.line_count }} 行</text>
                      <text class="category-amount">{{ invoice.reconciliation.adjustment_total.amount }}</text>
                    </view>
                  </template>
                  <text v-for="(note, index) in invoice.reconciliation.notes" :key="index" class="category-note">{{ note.replace(/\*\*/g, '') }}</text>
                </view>
                <text v-if="reconciliationNote" class="warning-note" role="status">{{ reconciliationNote }}</text>
                <!--
                  ⚠️ 这一行曾经是 `<label>` 包着一个 `<checkbox>`，而那是个**哑火的勾**
                  （2026-11-24 反馈，第 20 节 ①）：uni-app 的 `label` 在点击目标不是
                  勾选框本身时，直接调勾选框组件内部的 `_onClick`，**不派发 DOM click**。
                  于是点这行文字＝勾看上去打上了（组件自己的内部状态）、`checkedOriginal`
                  仍是 false、「完成单据」继续灰着，而且没有任何解释。
                  现在整行就是一个按钮，勾的样子由 `checkedOriginal` 一处决定，没有第二
                  份状态可以和它打架。方框的尺寸沿用整理页那一个（第 13 节 ④）。
                -->
                <button class="check-line" role="checkbox" :aria-checked="checkedOriginal"
                  @click="checkedOriginal = !checkedOriginal">
                  <text class="check-box">{{ checkedOriginal ? '✓' : '' }}</text><text>我已检查原件有无漏行</text>
                </button>
                <view class="form-actions"><button class="ui-button" :disabled="!checkedOriginal || completing" @click="finishInvoice">{{ completing ? '正在完成…' : '完成单据' }}</button><button class="ui-button secondary" :disabled="completing" @click="closeoutOpen = false; checkedOriginal = false">取消</button></view>
              </view>
            </template>
            <text v-if="closeoutError" class="field-error" role="alert">{{ closeoutError }}</text>
          </view>

          <!-- 原件操作从左侧查看器的工具条打开；页面底部不再有「原件文件」卡片。 -->
          <view v-if="filesOpen" class="overlay" @click.self="filesOpen = false">
            <view class="ui-card files-sheet" role="dialog" aria-modal="true" aria-label="管理原件">
              <view class="files-sheet-head">
                <text class="section-title">管理原件</text>
                <button class="ui-button ghost" @click="filesOpen = false">关闭</button>
              </view>
              <view v-if="invoice.files.length" class="rows">
                <view v-for="file in invoice.files" :key="file.id" class="row">
                  <text>第 {{ file.page_order }} 页 · {{ file.original_name }}</text>
                  <text>{{ formatBytes(file.size) }}</text>
                  <button v-if="invoice.entry_source === 'import'" class="ui-button secondary" @click="downloadOriginal(file.id, file.original_name)">下载原始表格</button>
                </view>
              </view>
              <view v-if="invoice.intake_sources.length" class="rows">
                <view v-for="source in invoice.intake_sources" :key="source.item_id" class="row">
                  <button v-if="canReassign" class="source-pick"
                    :aria-pressed="selectedSources.includes(source.item_id) ? 'true' : 'false'"
                    :aria-label="`${selectedSources.includes(source.item_id) ? '取消选中' : '选中'} ${source.original_name} ${source.kind === 'page' ? `第 ${source.page_no} 页` : `第 ${source.row_no} 行`}`"
                    @click="toggleSource(source.item_id)">
                    <text class="tick">{{ selectedSources.includes(source.item_id) ? '✓' : '' }}</text>
                    <text>{{ source.original_name }} · {{ source.kind === 'page' ? `第 ${source.page_no} 页` : `第 ${source.row_no} 行` }}</text>
                  </button>
                  <text v-else>{{ source.original_name }} · {{ source.kind === 'page' ? `第 ${source.page_no} 页` : `第 ${source.row_no} 行` }}</text>
                  <button class="ui-button secondary" @click="downloadIntakeOriginal(source.batch_id, source.item_id, source.original_name)">下载原件</button>
                </view>
              </view>

              <!--
                单据边界的修正入口。读不出单号时一页一张是默认值（第 12 节），
                所以「这两页其实是一张」必须有一条合回去的路。
              -->
              <view v-if="canReassign" class="boundary">
                <text class="muted boundary-note">这张单据包含上面这些页。它们不是一张发票时，在这里拆开或并到另一张。</text>
                <view class="boundary-actions">
                  <button class="ui-button secondary" :disabled="!canSplit || boundaryBusy" @click="splitSelected">
                    拆出选中的 {{ selectedSources.length }} 页
                  </button>
                  <picker
                    v-if="mergeCandidates.length"
                    :range="mergeCandidates.map((row) => `单据 #${row.id}${row.invoice_number ? ' · 单号 ' + row.invoice_number : ' · 无单号'}`)"
                    :value="mergeCandidates.findIndex((row) => row.id === mergeTargetId)"
                    @change="mergeTargetId = mergeCandidates[Number($event.detail.value)]?.id ?? null"
                  >
                    <view class="picker-face">{{ mergeTargetId === null ? '选择要并入的单据' : `并入单据 #${mergeTargetId}` }}</view>
                  </picker>
                  <button class="ui-button secondary" :disabled="mergeTargetId === null || boundaryBusy" @click="mergeIntoTarget">
                    整张并过去
                  </button>
                </view>
                <text v-if="!mergeCandidates.length" class="muted boundary-note">同一天、同一商家没有别的待填草稿，所以只能拆、不能并。</text>
                <text v-if="boundaryNote" class="muted boundary-note">{{ boundaryNote }}</text>
                <text v-if="boundaryError" class="field-error" role="alert">{{ boundaryError }}</text>
              </view>
              <text v-if="!invoice.files.length && !invoice.intake_sources.length" class="muted">暂无原件文件。</text>
              <text v-if="originalDownloadError" class="field-error" role="alert">{{ originalDownloadError }}</text>
              <button v-if="canManage" class="ui-button secondary" :aria-pressed="appending" @click="appending = !appending">{{ appending ? '收起补传' : '补传文件' }}</button>
              <!-- 原「单据更多操作」菜单里的三样，都是对着这些原件做的事，所以住在这里。 -->
              <view v-if="canManage" class="form-actions">
                <button v-if="invoice.entry_source !== 'import' && !invoice.intake_sources.length" class="ui-button secondary" :disabled="actionBusy" @click="retryExtraction">重新提取 / 失败重试</button>
                <!-- 批次来的单据在这一页上没有识别任务，这个按钮只会打开一张空卡。 -->
                <button v-if="invoice.entry_source !== 'import' && !extractionSilent" class="ui-button secondary" :aria-pressed="diagnosticsOpen" @click="diagnosticsOpen = !diagnosticsOpen; filesOpen = false">{{ diagnosticsOpen ? '收起识别记录' : '查看识别记录' }}</button>
              </view>
              <view v-if="canManage && invoice.files.length" class="file-delete-list">
                <text class="muted">删除拍坏文件</text>
                <button v-for="file in invoice.files" :key="file.id" class="ui-button ghost" :disabled="actionBusy" @click="removeFile(file.id, file.original_name)">删除第 {{ file.page_order }} 页 · {{ file.original_name }}</button>
              </view>
              <InvoiceUpload
                v-if="appending"
                mode="append"
                :invoice-id="invoice.id"
                :existing-files="invoice.files.length"
                @stored="filesStored"
                @open-existing="emit('openExisting', $event)"
              />
            </view>
          </view>
        </view>
      </view>
      </template>
    </template>
  </view>
</template>

<style scoped>
/* 行内展开的那一块：表单与证据直接排在这一行下面，不再是一张独立的卡。 */
.files-sheet { width: min(760px, 100%); max-height: 86vh; display: flex; flex-direction: column; gap: 14px; overflow: auto; padding: 20px; }
.files-sheet-head { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
.detail-layout { display: flex; flex-direction: column; gap: 10px; min-width: 0; }
.detail-heading { position: relative; display: flex; align-items: center; justify-content: space-between; gap: 12px; min-height: 48px; }
.heading-primary { display: flex; align-items: center; gap: 12px; min-width: 0; }
.back-link { min-height: 44px; margin: 0; padding: 8px 10px; border: 0; background: transparent; color: var(--green); text-align: left; }
.back-link::after { border: 0; }
.page-title { display: block; font-size: 23px; font-weight: 700; white-space: nowrap; }
.state-card { min-height: 140px; display: flex; align-items: center; justify-content: center; flex-direction: column; gap: 12px; padding: 24px; border: 1px dashed var(--line); border-radius: 9px; text-align: center; }
.extraction-screen { min-width: 0; }
.extraction-wait { min-height: min(70vh, 560px); display: flex; align-items: center; justify-content: center; flex-direction: column; gap: 16px; padding: 24px; text-align: center; overflow-wrap: anywhere; }
.wait-title { font-size: 19px; font-weight: 650; line-height: 1.5; }
.wait-indicator { width: 38px; height: 38px; border: 4px solid #dce9df; border-top-color: var(--green); border-radius: 50%; animation: wait-spin 1s linear infinite; }
@keyframes wait-spin { to { transform: rotate(360deg); } }
@media (prefers-reduced-motion: reduce) { .wait-indicator { animation: none; border-color: var(--green); } }
.wait-escape { display: flex; flex-direction: column; align-items: center; gap: 12px; max-width: 100%; }
.escape-actions { display: flex; justify-content: center; flex-wrap: wrap; gap: 10px; max-width: 100%; }
.escape-actions .ui-button { min-height: 44px; max-width: 100%; white-space: normal; }
.failed-screen { min-height: min(60vh, 480px); }
.failed-review { border-color: var(--error); }
.original-only { min-width: 0; margin-top: 12px; overflow: hidden; }
.original-only > * { min-height: 60vh; }
.panel-tabs { display: flex; padding: 4px; border-radius: 9px; background: #e5ebe2; }
.panel-tabs button { flex: 1; min-height: 44px; margin: 0; border: 0; border-radius: 7px; background: transparent; color: var(--muted); font-size: 14px; cursor: pointer; }
.panel-tabs button::after { border: 0; }
.panel-tabs button.active { background: #fff; color: var(--ink); font-weight: 700; }
/* Desktop: original and form side by side, each with its own scroll, so
   switching lines never scrolls the original back to the top. */
.review-grid { min-width: 0; height: max(520px, calc(100vh - 104px)); display: grid; grid-template-columns: minmax(0, 45fr) minmax(0, 55fr); grid-template-rows: minmax(0, 1fr); align-items: start; gap: 20px; }
.document-pane { grid-column: 1; grid-row: 1; min-width: 0; height: 100%; overflow: hidden; padding: 0; }
.form-pane { grid-column: 2; grid-row: 1; min-width: 0; height: 100%; display: flex; flex-direction: column; gap: 16px; overflow-y: auto; }
.food-intake-overlay { grid-column: 2; grid-row: 1; z-index: 20; display: flex; align-items: stretch; min-width: 0; min-height: 0; height: 100%; padding: 10px; overflow: hidden; background: rgba(17, 24, 20, 0.45); }
.food-intake-sheet { width: 100%; height: 100%; min-width: 0; min-height: 0; overflow: auto; padding: 0; }
.intake-mobile-hint { display: block; padding: 12px 16px 0; color: var(--muted); font-size: 13px; }
.section { display: flex; flex-direction: column; gap: 16px; padding: 22px; min-width: 0; }
.section-heading { display: flex; justify-content: space-between; align-items: center; gap: 12px; }
.section-title { font-size: 18px; font-weight: 650; }
.status-tag { color: var(--warning); font-size: 13px; font-weight: 700; }
.header-grid { display: grid; grid-template-columns: repeat(2,minmax(0,1fr)); gap: 18px 24px; }
.header-grid > view { display: flex; flex-direction: column; gap: 6px; min-width: 0; overflow-wrap: anywhere; }
.label { color: var(--muted); font-size: 13px; }
.edit-form { display: flex; flex-direction: column; gap: 16px; }
.picker-text { display: flex; align-items: center; }
.field-error { color: var(--error); font-size: 13px; }
.source-pick { min-width: 0; min-height: 44px; margin: 0; padding: 4px 0; display: flex; align-items: center; gap: 10px; border: 0; background: transparent; color: inherit; font-size: 14px; text-align: left; cursor: pointer; }
.source-pick::after { border: 0; }
.tick { flex: none; width: 22px; height: 22px; display: flex; align-items: center; justify-content: center; border: 1px solid var(--line); border-radius: 5px; color: var(--green); font-size: 14px; font-weight: 700; }
.source-pick[aria-pressed="true"] .tick { border-color: var(--green); background: #eef5ef; }
.boundary { display: flex; flex-direction: column; gap: 10px; margin-top: 14px; padding-top: 14px; border-top: 1px solid var(--line); }
.boundary-actions { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; }
.boundary-note { font-size: 13px; line-height: 1.6; }
.picker-face { min-height: 44px; display: flex; align-items: center; padding: 8px 14px; border: 1px solid var(--line); border-radius: 8px; font-size: 14px; }
.history-note { padding: 12px; border-radius: 6px; background: #fff5e9; color: #704007; font-size: 13px; line-height: 1.5; }
/* U01b 的提示与 U01a 的归档说明：同一种信息卡，琥珀色，不是错误红——
   它们都不阻断任何操作。 */
.hint-card, .archived-card { gap: 8px; border-left: 4px solid #d79a3c; }
/* 整屏弹层只留给管理原件；食材确认占右栏，左栏原件可继续操作。 */
.overlay { position: fixed; inset: 0; z-index: 40; display: flex; align-items: center; justify-content: center; padding: 16px; background: rgba(17, 24, 20, 0.45); }
.hint-title { font-size: 15px; font-weight: 600; color: #704007; }
/* U02 的整页对账。对平是绿的（这一页可以一下放行），对不平是琥珀色。 */
.page-check { gap: 8px; border-left: 4px solid var(--line); }
.page-check.balanced { border-left-color: var(--green); }
.page-check.mismatch { border-left-color: #d79a3c; }
.page-check-line { font-size: 15px; font-weight: 600; }
.check-located { font-size: 14px; line-height: 1.6; color: #704007; }
.auto-filled { font-size: 14px; line-height: 1.6; }
/* 「最后那一下」：整页唯一的主动作，所以它比逐行按钮更显眼，且在第一屏。 */
.page-confirm { gap: 10px; border-left: 4px solid var(--green); }
.page-confirm-line { font-size: 15px; font-weight: 600; }
.form-actions { display: flex; gap: 10px; flex-wrap: wrap; }
.check-line:focus-visible { outline: 3px solid var(--focus); outline-offset: 2px; }
.evidence-toggle { align-self: flex-start; padding-left: 0; }
.header-evidence { display: flex; flex-direction: column; gap: 10px; padding-top: 4px; }
.rows { border-top: 1px solid var(--line); }
.counts-row { display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap; }
.row { display: flex; justify-content: space-between; gap: 16px; padding: 12px 0; border-bottom: 1px solid var(--line); font-size: 14px; }
.row text:first-child { min-width: 0; overflow-wrap: anywhere; }
.row text:last-child { flex: none; color: var(--muted); }
.more-actions { display: flex; flex-direction: column; align-items: flex-start; gap: 8px; }
/* 红字、不是红底：它真的会清空这张单据（第 13 节 ② 的口径），但它独自待在标题行
   右上角，一整块红在那里比按钮本身更吵。确认仍在对话框里问一次。 */
.delete-invoice { color: var(--error); }
.file-delete-list { display: flex; flex-direction: column; align-items: flex-start; gap: 6px; }
.file-delete-list .ui-button { max-width: 100%; overflow-wrap: anywhere; text-align: left; }
.line-row { display: flex; justify-content: space-between; align-items: center; gap: 16px; width: 100%; min-height: 48px; margin: 0; padding: 12px 8px; border: 0; border-bottom: 1px solid var(--line); border-radius: 0; background: transparent; font-size: 14px; text-align: left; cursor: pointer; }
.line-row::after { border: 0; }
.line-row.active { background: #eef4ec; font-weight: 650; }
.line-row text:first-child { min-width: 0; overflow-wrap: anywhere; }
.line-row text:last-child { flex: none; color: var(--muted); font-weight: 400; }
.hint { font-size: 13px; }
.summary-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 14px 22px; }
.summary-grid > view { display: flex; flex-direction: column; gap: 5px; min-width: 0; overflow-wrap: anywhere; }
.category-breakdown { display: flex; flex-direction: column; gap: 10px; min-width: 0; padding-top: 14px; border-top: 1px solid var(--line); }
.category-list { display: flex; flex-direction: column; gap: 8px; min-width: 0; }
.category-row, .adjustment-row { display: grid; grid-template-columns: minmax(0, 1fr) auto auto; align-items: baseline; gap: 8px 14px; min-width: 0; padding: 9px 12px; border-radius: 6px; background: var(--surface); }
.category-name { min-width: 0; overflow-wrap: anywhere; font-weight: 650; }
.category-name-en, .category-count, .category-note { color: var(--muted); font-size: 13px; font-weight: 400; }
.category-amount { text-align: right; font-weight: 700; font-variant-numeric: tabular-nums; }
.adjustment-row { border: 1px dashed var(--line); background: transparent; }
.category-note { line-height: 1.5; overflow-wrap: anywhere; }
.warning-note { padding: 12px; border-radius: 6px; background: #fff5e9; color: #704007; line-height: 1.5; }
.blocked-reason { font-size: 14px; }
.closeout-panel { display: flex; flex-direction: column; gap: 14px; padding: 16px; border: 1px solid var(--line); border-radius: 8px; background: #f7faf6; }
.check-line { display: flex; align-items: center; gap: 10px; min-height: 44px; margin: 0; padding: 0 4px 0 0; border: 0; background: transparent; color: inherit; font: inherit; text-align: left; cursor: pointer; }
.check-line::after { border: 0; }
/* 点击区是整行（≥44px 高），看得见的方框 22px——与整理页的勾选框同一个样子。 */
.check-box { width: 22px; height: 22px; flex: none; display: flex; align-items: center; justify-content: center; border: 2px solid #8aa394; border-radius: 4px; background: #fff; color: transparent; font-size: 15px; font-weight: 800; line-height: 1; }
.check-line[aria-checked="true"] .check-box { border-color: var(--green); background: var(--green); color: #fff; }
/* Narrow: one pane at a time, both kept mounted (see the component comment). */
.detail-layout.narrow .review-grid { display: block; height: auto; }
.detail-layout.narrow .food-intake-overlay { height: auto; padding: 0; overflow: visible; background: transparent; }
.detail-layout.narrow .food-intake-sheet { height: auto; overflow: visible; }
/* ⚠️ The narrow pane keeps a bounded height on purpose. With `height: auto` the
   original scrolls the *page* instead of the pane, and the page scroll is shared
   with the form — so coming back from 填写 would drop the user wherever the form
   had scrolled to, losing the spot on the paper they were reading. */
.detail-layout.narrow .document-pane { height: max(340px, calc(100vh - 250px)); }
.detail-layout.narrow .form-pane { height: auto; overflow: visible; gap: 12px; }
@media (max-width: 899px) {
  .detail-layout.narrow .back-link { display: none; }
  .detail-heading { align-items: start; }
  .detail-heading .ui-button { max-width: 135px; padding: 8px; font-size: 12px; }
  .page-title { font-size: 23px; }
  .section { padding: 16px; }
  .header-grid { grid-template-columns: 1fr; gap: 14px; }
  .summary-grid { grid-template-columns: 1fr; }
  .category-row, .adjustment-row { grid-template-columns: minmax(0, 1fr) auto; }
  .category-amount { grid-column: 2; }
  .category-count { grid-column: 1; grid-row: 2; }
}
</style>
