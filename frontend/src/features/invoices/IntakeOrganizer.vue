<script setup lang="ts">
/**
 * 按日期和商家整理（M10）：左边待归类卡片，右边「日期 → 商家」目标组。
 *
 * ### Three ways to move, one command
 *
 * Dragging a grip, pressing 移入所选 on a group, and choosing a target in the
 * 移到… panel all end up in `dispatchMove`, which posts the single M06 command
 * (`POST /api/intake-batches/<id>/moves`). That is the plan's requirement
 * (section 4) and also the only way the three paths cannot drift apart: the
 * version check, the idempotency key and the undo journal are the server's,
 * not three client-side variations of them.
 *
 * ### Handing a suggested or edited group to review
 *
 * 整理 ends here; 填写 and 逐行确认 do not live on this page. The 送入审核 button
 * posts the M08 command for the **explicitly selected** contents of one
 * group — never for "the group", because a 日期/商家 group may hold
 * several real invoices and a draft made of all of them would be a fake single
 * invoice. A handed-off content stops accepting moves; the card says so instead
 * of waiting for the server's 409.
 *
 * Dragging is the desktop shortcut only. Every move is reachable by keyboard
 * and by single taps, which is what makes the narrow layout and W3C G219 work.
 *
 * ### What the board is, and is not
 *
 * The right-hand side is a read-only projection of paper candidates plus human
 * edits. A same-file unambiguous date can disambiguate the other pages. Group
 * labels show the suggestion count; nothing is written as a human decision
 * until the person edits the group or sends selected contents to review.
 *
 * ### Conflicts and failures
 *
 * Contents carry a version. The whole batch of a move is checked before the
 * first write, so a stale card fails the move instead of half-applying it; the
 * page then says so and re-reads. A failure that is not a conflict keeps the
 * same `request_key` for 重试这一步, so a retry cannot move anything twice.
 */
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import {
  ApiError, closeIntakeBatch, createIntakeDateGroup, deleteIntakeDateGroup, deleteIntakeItem, deleteIntakeItems, errorMessage, getIntakeBatch, getIntakeGroupItems, getIntakeGroups, getInvoice, voidInvoice,
  getCurrentIntakeBatch, getIntakeItems, moveIntakeItems, processIntakeBatch, startIntakeForms,
  recognizeIntakeBatch,
  refillIntakeForm, setIntakeItemNotPurchase, undoIntakeMove, withdrawIntakeForms,
  type IntakeBatch, type IntakeGroup, type IntakeItem, type IntakeSource, type Invoice
} from '../../shared/api'
import FoodItemIntakePage from './FoodItemIntakePage.vue'
import { isNarrowViewport, watchViewport } from '../../shared/platform/viewport'
import { attachFloatingHandle, boardDragSupported, cancelBoardDrag, startBoardDrag } from '../../shared/platform/dragBoard'
import DateFieldInput from './DateFieldInput.vue'
import IntakeCard from './IntakeCard.vue'
import OriginalDocumentViewer from './OriginalDocumentViewer.vue'
import {
  alreadyThere, bucketKey, buildBoard, cardLocation, dropKey, handoffProblem, isHandedOff,
  isIsoDate, knownSourceOf, monthDayLabel, paperSourceOf, parseDropKey, recognitionNote,
  sameSource, suggestionsOf, unreadableFields, yearLabel,
  zoneAction, zoneLabel, zoneTarget,
  type BoardTarget, type DropZone
} from './intakeBoard'

/**
 * `autoRecognize` 是上传页「开始/继续填表」按下的那一次：每按一次加一，整理页一打开
 * 就自己开始识别（2026-12-02 反馈）。它是计数而不是布尔，因为同一个批次可能在
 * 上传页和整理页之间来回走好几趟，布尔说不出「这是新的一次请求」。
 */
const props = withDefaults(defineProps<{ batchId?: number | null; active?: boolean; autoRecognize?: number }>(), { batchId: null, active: true, autoRecognize: 0 })
const emit = defineEmits<{
  upload: []; ledger: []; opened: [id: number]; review: [invoiceIds: number[]]; finished: []
}>()

/** How many cards one page of a bucket holds. 加载更多 asks for the next page. */
const PAGE_SIZE = 20
/** Groups per request; a batch with more than this many groups keeps paging. */
const GROUP_PAGE = 100
const MAX_GROUPS = 300
/**
 * 一次驱动识别队列读几页。与后端的 `RECOGNITION_WORKERS` 对齐：那几页在服务端是
 * **同时读**的，所以一次要够它们一起跑；要一页一页地问，并发就白给了。
 * 它也是遮罩的时长——第一轮读完就放人进来，所以不能太大。
 */
const RECOGNIZE_CHUNK = 4

interface Bucket {
  items: IntakeItem[]
  total: number
  loading: boolean
  error: string
}

const PENDING: BoardTarget = { purchaseDate: null, sourceName: null }
const PENDING_ZONE: DropZone = { kind: 'pending' }
/** Dropping into the empty right column opens the existing date/source form. */
const CREATE_DROP_KEY = JSON.stringify(['create-group'])

const batch = ref<IntakeBatch | null>(null)
/** Older running backends do not yet send the two completion counters. */
const fallbackCounts = ref<{ batchId: number; total: number; unfinished: number } | null>(null)
const groups = ref<IntakeGroup[]>([])
const buckets = ref<Record<string, Bucket>>({})
const expanded = ref<string[]>([])
const manuallyClosed = new Set<string>()
const selection = ref<IntakeItem[]>([])
const loading = ref(true)
const error = ref('')
const conflict = ref('')
const notice = ref('')
const moving = ref(false)
const processing = ref(false)
const recognizing = ref(false)
/** 自动这一趟在等后台切页：识别要读的那几页还没切出来。 */
const splitting = ref(false)
/**
 * 遮罩只罩到**第一批读完**为止，不是罩到整批读完。
 *
 * ⚠️ 这一条是 2026-12-02 反馈的落点：单页 10—18 秒是远端模型的时间，十几页就是
 * 三四分钟。全程锁页等于把这三四分钟原样摆在人面前；而第一批读完，右边已经有
 * 几组可以动手了，剩下的页在后台一轮一轮读、自己补到板子上——这正是加遮罩之前
 * 「感觉挺快」的那个样子。
 */
const blocking = ref(false)
/** 这一轮识别已经读完几项——**数出来的那个数**，不是编的百分比（同后端 README 5.6）。 */
const recognizedCount = ref(0)
const lastMove = ref<{ id: number; text: string } | null>(null)
const failed = ref<{ key: string; zone: DropZone; items: IntakeItem[] } | null>(null)
const preview = ref<IntakeItem | null>(null)
const cardMenu = ref<IntakeItem | null>(null)
/** U03：入库前的食材页。整批一页，所以入口在这里而不在每张草稿上。 */
const foodIntakeOpen = ref(false)
/** U01a：归档成「不是进货单」的那几页，以及它们那一折的开合与出错提示。 */
const ARCHIVED_PAGE = 50
const archived = ref<IntakeItem[]>([])
const archivedOpen = ref(false)
const archiveBusy = ref(false)
const archiveError = ref('')
const deleteAsk = ref<IntakeItem | null>(null)
const deleteInvoice = ref<Invoice | null>(null)
const deleteLoading = ref(false)
const deleting = ref(false)
const deleteError = ref('')
/** U07：多选条上的「删除选中的 N 项」——问一次，然后一次请求全删或全不删。 */
const deleteSelectedAsk = ref<IntakeItem[] | null>(null)
const deletingSelected = ref(false)
const deleteSelectedError = ref('')
interface MovePanel {
  items: IntakeItem[]
  /** `pick` uses a date already on the board, `type` the typed one. */
  dateMode: 'pick' | 'type'
  date: string
  typedDate: string
  /** `unknown` = 商家待定: the move then writes only the date. */
  sourceMode: 'unknown' | 'pick' | 'new'
  source: string
  typedSource: string
}
const panel = ref<MovePanel | null>(null)
/**
 * 改日期/改商家的那张小面板。`single` 为真时改的是**一张卡片**（第 17 节 ①），
 * `choices` 是可以直接点的商家名：这张纸自己读出的，加上这一批里已经有的。
 */
const groupEdit = ref<{
  kind: 'date' | 'source'; items: IntakeItem[]; value: string
  single: boolean; choices: string[]
} | null>(null)
const loadingGroupEdit = ref(false)
/**
 * 「这一张要放进别人家吗」——拖到某个商家组、而这张卡片自己已经有商家时问一次。
 *
 * ⚠️ 这不是多一道手续，而是一次实际发生过的静默覆盖：`03_Kunkee_Trading_1p.pdf`
 * 那一页纸面读出 KUN KEE TRADING INC.，一下拖进 NEW MOY'S 组就被写成了
 * NEW MOY'S，之后再怎么改日期都跟着错（第 17 节 ②）。两条路都留着：合并过去，
 * 或者只改日期、把它自己的商家留着。
 */
const sourceClash = ref<{ zone: DropZone; items: IntakeItem[]; target: string; names: string[] } | null>(null)
const handing = ref(false)
/** The cards a pending 撤回填表 would clear; `null` while nothing is being asked. */
const withdrawAsk = ref<IntakeItem[] | null>(null)
const withdrawing = ref(false)
/**
 * 撤回的结果，就留在刚才点的那个对话框里。
 *
 * ⚠️ 原来成功就把对话框关掉、把一句话写在**页面顶上**。整理页很长，用户点的
 * 是屏幕中段某一组里的按钮，于是「点了撤回，一点反应都没有」（2026-11-24 反馈，
 * 第 13 节 ③）。结果必须出现在手指落下的地方。
 */
const withdrawResult = ref<{ ok: boolean; text: string } | null>(null)
/**
 * 已完成的那张单据要重来一遍：问一句，然后清空它并落进新的空表（第 20 节）。
 *
 * ⚠️ 这里没有「结果对话框」——撤回填表需要一个（撤完人还站在整理页上，第 13 节 ③），
 * 而重新填写成功的反馈是**整页换成了那张空表**，再弹一句只是挡路。失败才留在原地说。
 */
const refillAsk = ref<IntakeItem | null>(null)
const refilling = ref(false)
const refillError = ref('')
/**
 * 「确认完成所有填写」正在收口（第 22 节）。
 *
 * 失败就留在按钮旁边说（同第 13 节 ③：反馈要落在手指边上）；成功的反馈是
 * 整页换成了单据库，再弹一句只是挡路。
 */
const finishing = ref(false)
const finishError = ref('')
const newDate = ref('')
const dateBusy = ref(false)
const dateToDelete = ref<string | null>(null)
const narrow = ref(isNarrowViewport())
/** 标题旁边那个「▾」展开的显示形式菜单（卡片整理 / 财务表格）。 */
const viewMenu = ref(false)
/**
 * 这一批还有几项识别失败——**只为了决定「重试识别失败项」要不要出现**。
 *
 * 不能数页面上已加载的卡片：整理页只加载展开了的那几组，一张收起来的组里的失败
 * 项数不到。所以问服务端一次 `missing=recognition_failed`，只要 `total`。
 */
const failedCount = ref(0)
const stickerOpen = ref(true)
const stickerPosition = ref({ left: 12, top: 176 })
const stickerGrip = ref<unknown>(null)
const stickerPanel = ref<unknown>(null)
const dragging = ref<{ count: number; x: number; y: number } | null>(null)
const hoverKey = ref<string | null>(null)
const canDrag = boardDragSupported()

let dragItems: IntakeItem[] = []
let moveCounter = 0
let stopped = false
let stopViewport = () => {}
let detachSticker = () => {}
let poll: ReturnType<typeof setInterval> | null = null

const board = computed(() => buildBoard(groups.value))
const canMove = computed(() => batch.value?.status === 'open')
/**
 * 什么时候罩住整页：等切页、以及第一批页正在读。之后让人进来干活。
 *
 * ⚠️ `blocking` 后面**与 `recognizing` 相乘**，不是单看它自己（2026-12-02）：遮罩
 * 说的是「正在读」，所以它不能活得比那次读更久。`recognize()` 任何一条提前返回
 * 的路（批次换了、已经有一轮在跑、页面要走了）都因此不会把遮罩留在屏幕上——
 * 这比「每条返回路上都记得清一次标志」可靠，漏一条就是一块撤不掉的遮罩。
 */
const busy = computed(() => splitting.value || (blocking.value && recognizing.value))
/**
 * 还剩几项没填完——**问服务端的那个数**，不是数页面上的卡片。
 *
 * 整理页只加载展开了的那几组，一个收起来的组里还剩几项数不到，那样这个按钮会在
 * 真还没填完时亮起来——比少一个按钮糟得多（同第 18 节 ①）。
 */
const itemCount = computed(() => {
  if (!batch.value) return null
  if (typeof batch.value.item_count === 'number') return batch.value.item_count
  return fallbackCounts.value?.batchId === batch.value.id ? fallbackCounts.value.total : null
})
const unfinishedCount = computed(() => {
  if (!batch.value) return null
  if (typeof batch.value.unfinished_item_count === 'number') return batch.value.unfinished_item_count
  return fallbackCounts.value?.batchId === batch.value.id ? fallbackCounts.value.unfinished : null
})
/** 按不动时说得出还差什么（第 13 节 ⑥：按钮自己暗着并解释，不是点下去才被拒）。 */
const finishBlocked = computed(() => {
  if (!batch.value) return ''
  if (!canMove.value) return '这一批已经结束了。'
  if (itemCount.value === null || unfinishedCount.value === null) return '正在核对这一批的填写状态…'
  if (itemCount.value === 0) return '这一批还没有可整理的内容。'
  if (unfinishedCount.value > 0) {
    return `还有 ${unfinishedCount.value} 项没有填完：每一项都要填完并「完成单据」，或者在上传页把用不上的文件移除。`
  }
  return ''
})
const pendingBucket = computed(() => buckets.value[bucketKey(PENDING)] ?? null)
const contentTotal = computed(() => groups.value.reduce((sum, group) => sum + group.item_count, 0))
const groupedTotal = computed(() => contentTotal.value - board.value.pendingCount)

/** Read every item only when the running API lacks the completion counters. */
async function loadFallbackCounts(current: IntakeBatch) {
  if (typeof current.item_count === 'number' && typeof current.unfinished_item_count === 'number') {
    fallbackCounts.value = null
    return
  }
  fallbackCounts.value = null
  let offset = 0
  let total = 0
  let unfinished = 0
  do {
    const page = await getIntakeItems(current.id, 200, offset)
    total = page.total
    unfinished += page.items.filter((item) => item.review_status !== 'completed').length
    offset += page.items.length
    if (!page.items.length && offset < total) throw new Error('无法读取完整批次内容，请刷新后重试。')
  } while (offset < total)
  if (!stopped && batch.value?.id === current.id) fallbackCounts.value = { batchId: current.id, total, unfinished }
}
const selectedIds = computed(() => new Set(selection.value.map((item) => item.id)))
/** Every supplier name decided anywhere in this batch, for the 移到… panel. */
const knownSources = computed(() => {
  const names = new Map<string, string>()
  for (const group of groups.value) {
    if (group.source_name) names.set(group.source_name_normalized ?? group.source_name, group.source_name)
  }
  return [...names.values()]
})
const unsettledFiles = computed(() =>
  (batch.value?.files ?? []).filter((file) => file.status === 'pending' || file.status === 'failed'))

/**
 * 补填队列：**读完一页算一页**，读不出日期/商家的那张立刻排进来（2026-12-02）。
 *
 * ⚠️ 为什么要有这条队列：这些页等多久都不会自己变好——识别已经跑完了，纸上那一
 * 格就是没读出来。后台还在读别的页，人这时候正好把它们补掉，两件事叠在一起走。
 *
 * 队列只进**没在填表**的页：已经送审的页要在填表页改分类，整理页动不了它。
 */
const fixQueue = ref<IntakeItem[]>([])
/** 人点了「先不补了」。新来的页不再把它弹回来——那是打扰，不是提醒。 */
const fixDismissed = ref(false)
const fixOpen = ref(false)
const fixDraft = ref<{ date: string; source: string }>({ date: '', source: '' })
/** 格子里现在装的是哪一张卡片的值。换了卡片才重新取值，否则会冲掉正在打的字。 */
let fixDraftFor: number | null = null
/** 已经处理过的「开始/继续填表」计数（见 `autoRecognizeIfAsked`）。声明放在这里，是因为
 *  补填队列要用它判断「识别马上就要开始」，而那段代码在上面。 */
let autoHandled = 0
const fixSaving = ref(false)
/**
 * 人自己从卡片上点「改日期」挑的那一张（2026-12-02 反馈）。
 *
 * ⚠️ 它借的是补填队列**那一张面板**：对着原件填日期，和队列里做的是同一件事，
 * 没有理由一个给整张原图、另一个给一个光秃秃的小对话框。区别只有两处：要填哪
 * 几格是点的时候定的（队列里是「识别读不出来的那几格」），以及它不排队——填完
 * 或取消就回到板子上。
 */
const fixPick = ref<{ item: IntakeItem; fields: ('purchase_date' | 'source_name')[] } | null>(null)
const fixCurrent = computed(() => fixPick.value?.item ?? fixQueue.value[0] ?? null)
const fixMissing = computed(() => fixPick.value
  ? fixPick.value.fields
  : (fixCurrent.value ? unreadableFields(fixCurrent.value) : []))
/** 面板开着没有：队列开着，或者人自己挑了一张。 */
const fixShown = computed(() => (fixOpen.value || fixPick.value !== null) && fixCurrent.value !== null)
/** 面板上那一行大字：这张要你填什么。它是整页唯一的说明。 */
const fixAsk = computed(() => {
  // 自己点进来改一张已经有值的：说「改」才对得上他按的那个按钮。
  const picked = fixPick.value
  if (picked && picked.fields.length === 1) {
    const date = picked.fields[0] === 'purchase_date'
    const has = date ? picked.item.decided_purchase_date : picked.item.decided_source_name
    return `请${has ? '修改' : '填写'}这张单据的${date ? '日期' : '商家'}`
  }
  if (fixMissing.value.length === 2) return '请填写这张单据的日期和商家'
  if (fixMissing.value[0] === 'source_name') return '请填写这张单据的商家'
  return '请填写这张单据的日期'
})
/** 这一张缺的那几格都填上了才算补完；只缺商家时不要求填日期，反之亦然。 */
const fixReady = computed(() => {
  const missing = fixMissing.value
  if (!missing.length) return false
  if (missing.includes('purchase_date') && !isIsoDate(fixDraft.value.date.trim())) return false
  if (missing.includes('source_name') && !fixDraft.value.source.trim()) return false
  return true
})

/**
 * ⚠️ Returns the bucket **read back out of the ref**, never the object that was
 * just put in. Writing to the plain object would skip the reactive proxy, and
 * the symptom is specific and misleading: the group keeps showing 正在读取…
 * forever because the finished load never reaches the template.
 */
function bucketOf(target: BoardTarget): Bucket {
  const key = bucketKey(target)
  if (!buckets.value[key]) buckets.value[key] = { items: [], total: 0, loading: false, error: '' }
  return buckets.value[key]
}

function isExpanded(target: BoardTarget): boolean {
  return expanded.value.includes(bucketKey(target))
}

async function toggleExpanded(target: BoardTarget) {
  const key = bucketKey(target)
  if (expanded.value.includes(key)) {
    manuallyClosed.add(key)
    expanded.value = expanded.value.filter((value) => value !== key)
    return
  }
  manuallyClosed.delete(key)
  expanded.value = [...expanded.value, key]
  if (!buckets.value[key]?.items.length) await loadBucket(target)
}

/** A re-read hands over fresh versions; the selection must follow them. */
function syncSelection(items: IntakeItem[]) {
  if (!selection.value.length) return
  const byId = new Map(items.map((item) => [item.id, item]))
  selection.value = selection.value.map((item) => byId.get(item.id) ?? item)
}

async function loadBucket(target: BoardTarget, append = false) {
  if (!batch.value) return
  const bucket = bucketOf(target)
  bucket.loading = true
  try {
    const page = await getIntakeGroupItems(batch.value.id, {
      purchaseDate: target.purchaseDate, sourceName: target.sourceName
    }, PAGE_SIZE, append ? bucket.items.length : 0)
    bucket.items = append ? [...bucket.items, ...page.items] : page.items
    bucket.total = page.total
    bucket.error = ''
    syncSelection(page.items)
  } catch (reason) {
    bucket.error = errorMessage(reason)
  } finally {
    bucket.loading = false
  }
}

/** 只问个数；失败了就当作「没有失败项」，不拿它去打扰工具栏。 */
async function loadFailedCount(batchId: number) {
  try {
    failedCount.value = (await getIntakeItems(batchId, 1, 0, { missing: 'recognition_failed' })).total
  } catch { failedCount.value = 0 }
}

/**
 * U01a：这一批里被归档成「不是进货单」的那几页。
 *
 * 它们不在任何一组里（服务端的分组查询把它们排除掉了），所以必须单独读一遍——
 * 否则「它去哪了」在界面上没有答案，而归档本来就是**可撤销**的。
 */
async function loadArchived(batchId: number) {
  try {
    archived.value = (await getIntakeItems(batchId, ARCHIVED_PAGE, 0, { notPurchase: 'true' })).items
  } catch { archived.value = [] }
}

/**
 * 「这不是进货单」：归档这一页，或者把归档撤销。
 *
 * ⚠️ 归档**不是删除**：原件、读出来的候选与人确认过的日期/商家一个字都不动，
 * 所以这里不问「确定吗」——红色对话框留给真会清空东西的操作（第 13 节 ②）。
 */
async function setNotPurchase(item: IntakeItem, archive: boolean) {
  if (!batch.value || archiveBusy.value) return
  archiveBusy.value = true
  archiveError.value = ''
  cardMenu.value = null
  try {
    await setIntakeItemNotPurchase(batch.value.id, item.id, item.version, archive)
    archivedOpen.value = true
    await refresh()
  } catch (reason) {
    archiveError.value = errorMessage(reason)
  } finally { archiveBusy.value = false }
}

async function loadGroups(batchId: number) {
  const collected: IntakeGroup[] = []
  for (;;) {
    const page = await getIntakeGroups(batchId, GROUP_PAGE, collected.length)
    collected.push(...page.groups)
    if (!page.groups.length || collected.length >= page.total || collected.length >= MAX_GROUPS) break
  }
  groups.value = collected
}

/**
 * 这一批填完了（第 22 节）：收口，回单据库。
 *
 * 没有确认对话框：按钮只有在这一批**一项不剩**时才按得动，收口不删任何东西、
 * 也不动已经入账的采购记录，多问一句只是挡路（红色对话框留给真会清空东西的那些
 * 操作，第 13 节 ②）。
 */
async function finishBatch() {
  if (!batch.value || finishing.value || finishBlocked.value) return
  finishing.value = true
  finishError.value = ''
  try {
    batch.value = await closeIntakeBatch(batch.value.id)
    emit('finished')
  } catch (reason) {
    finishError.value = errorMessage(reason)
    await refresh()
  } finally { finishing.value = false }
}

async function addDateGroup() {
  if (!batch.value || dateBusy.value) return
  const value = newDate.value.trim()
  if (!isIsoDate(value)) { error.value = '请填写合法的 YYYY-MM-DD 日期。'; return }
  dateBusy.value = true
  try {
    await createIntakeDateGroup(batch.value.id, value)
    newDate.value = ''
    error.value = ''
    notice.value = `已新建 ${monthDayLabel(value)} 日期类别。`
    await refresh()
  } catch (reason) { error.value = errorMessage(reason) }
  finally { dateBusy.value = false }
}

async function removeDateGroup() {
  const value = dateToDelete.value
  if (!batch.value || !value || dateBusy.value) return
  dateBusy.value = true
  try {
    await deleteIntakeDateGroup(batch.value.id, value)
    dateToDelete.value = null
    error.value = ''
    notice.value = `已删除 ${monthDayLabel(value)} 空日期类别。`
    await refresh()
  } catch (reason) { error.value = errorMessage(reason) }
  finally { dateBusy.value = false }
}

/**
 * 每一组默认都是展开的，卡片直接露在外面。
 *
 * ⚠️ 原来只有小看板（≤12 组且 ≤30 项）才自动展开，再大一点就每组都要先点一下
 * 「查看内容」（2026-12-02 反馈）。整理这件事要做的就是一张张看纸，收起来是
 * 帮倒忙——而且组越多、纸越多，要点的次数越多，正好反了。「收起」按钮留着，
 * 手动收起过的那几组仍然记着（`manuallyClosed`），刷新不会把它们弹回来。
 *
 * 代价是每次刷新按组各取一页（每页 20 张）：组多的时候请求也多，但都是小 JSON，
 * 而且本来展开了就要取。
 */
async function reloadVisible() {
  const live = new Set(groups.value.map((group) =>
    bucketKey({ purchaseDate: group.purchase_date, sourceName: group.source_name })))
  expanded.value = expanded.value.filter((key) => live.has(key))
  const visibleGroups = groups.value.filter((group) =>
    group.purchase_date !== null || group.source_name !== null)
  expanded.value = [...new Set([...expanded.value, ...visibleGroups
    .map((group) => bucketKey({ purchaseDate: group.purchase_date, sourceName: group.source_name }))
    .filter((key) => !manuallyClosed.has(key))])]
  const targets: BoardTarget[] = [PENDING]
  for (const group of groups.value) {
    const target = { purchaseDate: group.purchase_date, sourceName: group.source_name }
    if (expanded.value.includes(bucketKey(target))) targets.push(target)
  }
  await Promise.all(targets.map((target) => loadBucket(target)))
}

async function refresh(showSpinner = false) {
  if (!batch.value) return
  if (showSpinner) loading.value = true
  try {
    const [current] = await Promise.all([
      getIntakeBatch(batch.value.id), loadGroups(batch.value.id), loadFailedCount(batch.value.id),
      loadArchived(batch.value.id), reloadFixQueue(batch.value.id)])
    if (stopped) return
    batch.value = current
    await loadFallbackCounts(current)
    await reloadVisible()
    error.value = ''
  } catch (reason) {
    error.value = errorMessage(reason)
  } finally {
    loading.value = false
  }
}

async function boot() {
  loading.value = true
  try {
    const opened = props.batchId ? await getIntakeBatch(props.batchId) : await getCurrentIntakeBatch()
    if (stopped) return
    batch.value = opened
    emit('opened', opened.id)
    await Promise.all([loadGroups(opened.id), loadFailedCount(opened.id), loadFallbackCounts(opened),
      loadArchived(opened.id), reloadFixQueue(opened.id)])
    await reloadVisible()
  } catch (reason) {
    if (reason instanceof ApiError && reason.status === 404 && props.batchId === null) batch.value = null
    else error.value = errorMessage(reason)
  } finally {
    loading.value = false
  }
  void autoRecognizeIfAsked()
}

/** Page splitting runs in the background, so a pending file is worth re-reading. */
async function process() {
  if (!batch.value || processing.value) return
  processing.value = true
  try {
    batch.value = (await processIntakeBatch(batch.value.id, true)).batch
    await refresh()
  } catch (reason) {
    error.value = errorMessage(reason)
  } finally {
    processing.value = false
  }
}

/**
 * Recognition sends scanned pages to the configured OCR provider. 从上传页点
 * 「开始/继续填表」时自动读取 pending；失败项仍由「重试识别失败项」处理。
 */
async function recognize(retryFailed = false) {
  // 没跑起来就别留着遮罩（与 `busy` 那条乘法互为双保险）。
  if (!batch.value || recognizing.value) { blocking.value = false; return }
  const batchId = batch.value.id
  recognizing.value = true
  recognizedCount.value = 0
  notice.value = '正在读取日期和商家；扫描页可能需要几分钟。'
  try {
    let count = 0
    let failedCount = 0
    for (;;) {
      const result = await recognizeIntakeBatch(batchId, retryFailed, retryFailed ? 50 : RECOGNIZE_CHUNK)
      if (stopped || batch.value?.id !== batchId) return
      if (!result.results.length) break
      count += result.results.length
      recognizedCount.value = count
      failedCount += result.results.filter((item) => item.outcome === 'failed').length
      // 第一批读完就撤遮罩：右边已经有东西可以动手了，剩下的页继续在后台读。
      blocking.value = false
      // ⚠️ 一轮读一次板子，**不是一页读一次**。一次 refresh 是 12—13 个请求
      // （2026-12-02 本机日志实测），一页一次时它们整整齐齐夹在两次模型调用之间，
      // 而遮罩盖着的那一轮还没人看得见。
      await refresh()
      notice.value = `已读取 ${count} 项；可在右侧核对和修改建议分组。`
      // A failed item stays eligible for retry. Never retry it in a tight loop.
      if (retryFailed) break
    }
    await refresh()
    notice.value = count
      ? `本次读取 ${count} 项${failedCount ? `，其中 ${failedCount} 项失败，可重试` : ''}。可在右侧核对和修改建议分组。`
      : '没有待识别的内容；已有建议会显示在右侧。'
  } catch (reason) {
    if (!stopped) error.value = errorMessage(reason)
  } finally {
    recognizing.value = false
    // 出错、批次换掉、页面离开时也要把人放出来，不能把遮罩留在屏幕上。
    blocking.value = false
  }
}

/**
 * 重算补填队列。每读完一轮叫一次，所以它要**便宜**：只问「人还没定日期或商家」
 * 的那些页（服务端筛掉大半），读不出来的判断在本地做——接口上的 `missing=` 回答
 * 不了「识别有没有读出候选」。
 *
 * 已经在队列里的页保持原来的位置：一张卡片在人填着的时候跳到别处就填错了。
 */
async function reloadFixQueue(batchId: number) {
  try {
    const page = await getIntakeItems(batchId, 200, 0, { missing: 'any' })
    if (stopped || batch.value?.id !== batchId) return
    const waiting = page.items.filter((item) => !isHandedOff(item) && unreadableFields(item).length)
    const order = new Map(fixQueue.value.map((item, index) => [item.id, index]))
    fixQueue.value = waiting.sort((left, right) =>
      (order.get(left.id) ?? Number.MAX_SAFE_INTEGER) - (order.get(right.id) ?? Number.MAX_SAFE_INTEGER))
    if (!fixQueue.value.length) { fixOpen.value = false; return }
    // 第一张排进来就弹出来——除非人已经说过「先不补了」，或者遮罩还盖着。
    //
    // ⚠️ `autoPending`：刚从上传页按着「开始/继续填表」进来、识别**马上就要开始**时也
    // 先不弹。那一刻 `boot` 已经读到上一轮留下的读不出的页，而遮罩还没升起来，
    // 于是面板会先弹出来、再被遮罩盖住——2026-12-02 实际遇到的就是这一幕。
    //
    // 人正对着自己挑的那一张填（`fixPick`）时也不动：换走他手里的纸就是填错。
    const autoPending = props.autoRecognize !== autoHandled
    if (fixPick.value) return
    if (!fixDismissed.value && !busy.value && !autoPending && canMove.value && !fixOpen.value) openFix()
    else if (fixOpen.value) loadFixDraft()
  } catch {
    // 补填队列是帮忙的，读不到就安静退场：页头的「刷新」仍然能把它带回来。
  }
}

/**
 * 把手里这张卡片的现有值放进格子里。
 *
 * ⚠️ **同一张卡片不重放一次**：后台每读完一轮就 `refresh` 一次（十几秒一轮），
 * 那时候人正一位一位地敲日期——重放等于每十几秒把他打的字清一遍。只有换了
 * 卡片才重新取值。
 */
function loadFixDraft() {
  const item = fixCurrent.value
  if (item && fixDraftFor === item.id) return
  fixDraftFor = item?.id ?? null
  fixDraft.value = {
    date: item?.decided_purchase_date ?? '',
    source: item ? knownSourceOf(item) ?? '' : ''
  }
}

function openFix() {
  if (!fixQueue.value.length) return
  fixDismissed.value = false
  fixOpen.value = true
  loadFixDraft()
}

function closeFix() {
  // ⚠️ 取消一张**自己挑的**卡片不等于说「先不补了」：那会把识别读不出来的那一队
  // 也一起按下去，而他根本没看过它们。
  if (fixPick.value) {
    fixPick.value = null
    fixDraftFor = null
    loadFixDraft()
    return
  }
  fixOpen.value = false
  fixDismissed.value = true
}

/**
 * 「这张不是进货单」：补填面板上的归档出口。
 *
 * ⚠️ 走的是卡片菜单上**同一条路**（`setNotPurchase` → U01a 的归档接口），不另开
 * 写路径。归档不是删除：原件、读出来的候选与已确认的值一个字都不动，撤销就回来，
 * 所以这里和卡片菜单上一样不问「确定吗」。
 *
 * ⚠️ **不自己动 `fixQueue`**：服务端的内容查询默认排除归档过的页，`setNotPurchase`
 * 末尾的 `refresh()` 会重算队列，这一张自己就不在了。两处各删一次迟早出现
 * 「界面上没了、服务端还在」。队列空了由 `reloadFixQueue` 关掉面板。
 *
 * 人自己挑的那一张（`fixPick`）归档完要放回板子：那张纸已经不用填了，还停在
 * 「请填写这张单据的商家」上，就是在问一个没有答案的问题。
 */
async function archiveFix() {
  const item = fixCurrent.value
  if (!item || fixSaving.value || archiveBusy.value) return
  await setNotPurchase(item, true)
  // ⚠️ 归档没成功就不要把人从这张纸上弹走：错误写在按钮上面那一行，他还看着原件。
  if (stopped || archiveError.value) return
  if (fixPick.value?.item.id === item.id) {
    fixPick.value = null
    fixDraftFor = null
  }
  loadFixDraft()
}

/** 这张先放着：排到队尾，不写任何决定（跳过不是「填错了也认」）。 */
function skipFix() {
  if (fixQueue.value.length < 2) { closeFix(); return }
  fixQueue.value = [...fixQueue.value.slice(1), fixQueue.value[0]]
  loadFixDraft()
}

/**
 * 补填这一张：走的是**同一条 `/moves` 命令**（第 4 节），不另开写路径——拖拽、
 * 多选批量、点目标组、这里，四条路进同一个版本检查、同一个幂等键、同一本撤销账。
 */
async function saveFix() {
  const item = fixCurrent.value
  if (!item || !fixReady.value || fixSaving.value) return
  // ⚠️ 自己挑的那一张**只写他点的那一格**：点「改日期」就只发日期。格子里的商家
  // 是为了显示才填上的，顺手把它写成人工决定就是一次没人要的覆盖（第 17 节 ②）。
  // 队列那条路不受影响：它要填的就是识别读不出来的那几格。
  const fields = fixPick.value?.fields ?? null
  const date = !fields || fields.includes('purchase_date') ? fixDraft.value.date.trim() : ''
  const source = !fields || fields.includes('source_name') ? fixDraft.value.source.trim() : ''
  const zone: DropZone = date && source
    ? { kind: 'group', purchaseDate: date, sourceName: source }
    : date ? { kind: 'date', purchaseDate: date } : { kind: 'source', sourceName: source }
  fixSaving.value = true
  try {
    // confirmed：人正看着这一页的原件在填它自己的商家，不是把它拖进别人家的组。
    await dispatchMove(zone, [item], undefined, true)
  } finally {
    fixSaving.value = false
  }
  if (stopped) return
  // 自己挑的那一张填完就回板子上，不接着往下排队。
  if (fixPick.value?.item.id === item.id) {
    fixPick.value = null
    fixDraftFor = null
    loadFixDraft()
    return
  }
  // dispatchMove 末尾会 refresh，队列随之重算；这张填完了就不在队列里了。
  if (fixCurrent.value?.id === item.id) skipFix()
  else loadFixDraft()
  if (!fixQueue.value.length) fixOpen.value = false
}

const delay = (ms: number) => new Promise<void>((resolve) => { setTimeout(resolve, ms) })

/**
 * 切页在后台跑。这时候开始识别，只会读到已经切出来的那几页，剩下的留在
 * 「等待识别」里。所以先等切页落定，最多约两分钟；等不到就照常开始，
 * 其余内容可从上传页按「开始/继续填表」续读。失败的切页仍可点「重试文件处理」。
 */
async function waitForSplit() {
  const pending = () => batch.value?.files.some((file) => file.status === 'pending') ?? false
  if (!pending()) return
  splitting.value = true
  try {
    for (let tries = 0; tries < 40; tries += 1) {
      await delay(3000)
      if (stopped || !batch.value) return
      await refresh()
      if (stopped || !pending()) return
    }
  } finally {
    splitting.value = false
  }
}

/**
 * 上传页的「开始/继续填表」会触发识别；其它入口只回看，避免意外调用 OCR。
 *
 * ⚠️ 只认**新的一次**请求：`autoHandled` 记下已经处理过的计数，所以在整理页里
 * 刷新、切到财务表格再切回来都不会再发一轮 OCR 调用。
 */
async function autoRecognizeIfAsked() {
  const token = props.autoRecognize
  if (!token || token === autoHandled) return
  autoHandled = token
  if (!batch.value || batch.value.status !== 'open' || recognizing.value) return
  await waitForSplit()
  if (stopped || !batch.value || batch.value.status !== 'open') return
  // 自动这一趟只罩到第一批读完；进入整理页时无需再点一次识别。
  blocking.value = true
  await recognize(false)
}

// --- 选择 -------------------------------------------------------------------

function toggle(item: IntakeItem) {
  selection.value = selectedIds.value.has(item.id)
    ? selection.value.filter((selected) => selected.id !== item.id)
    : [...selection.value, item]
}

function selectAllPending() {
  const items = pendingBucket.value?.items ?? []
  const missing = items.filter((item) => !selectedIds.value.has(item.id))
  selection.value = missing.length
    ? [...selection.value, ...missing]
    : selection.value.filter((item) => !items.some((loaded) => loaded.id === item.id))
}

function clearSelection() {
  selection.value = []
}

// --- 移动 -------------------------------------------------------------------

function nextRequestKey(action: string): string {
  moveCounter += 1
  return `org-${batch.value?.id ?? 0}-${action}-${Date.now().toString(36)}-${moveCounter}`
}

async function dispatchMove(zone: DropZone, items: IntakeItem[], reuseKey?: string, confirmed = false) {
  if (!batch.value || moving.value) return
  if (!canMove.value) {
    conflict.value = '这个批次已经收口或作废，不能再移动内容。'
    return
  }
  // Already in a draft: say why instead of letting the server refuse the batch.
  const locked = items.filter(isHandedOff)
  const movable = items.filter((item) => !isHandedOff(item))
  if (!movable.length) {
    conflict.value = locked.length === 1
      ? '这一项正在填表，整理页不能移动它；可在填表页修改分类，或用「撤回填表」退回。'
      : `选中的 ${locked.length} 项都在填表中，整理页不能移动它们；可在填表页修改分类，或先「撤回填表」。`
    return
  }
  const pending = movable.filter((item) => !alreadyThere(item, zone))
  if (!pending.length) {
    notice.value = `选中的内容已经在 ${zoneLabel(zone)}，这一步没有改动任何内容。`
    return
  }
  const action = zoneAction(zone)
  const target = zoneTarget(zone)
  // 把一张已经有商家的卡片放进另一家的组里，先问一句（第 17 节 ②）。
  if (action === 'group' && !confirmed) {
    const clashing = pending.filter((item) =>
      knownSourceOf(item) !== null && !sameSource(knownSourceOf(item), target.sourceName))
    if (clashing.length) {
      sourceClash.value = {
        zone, items: pending, target: target.sourceName ?? '',
        names: [...new Set(clashing.map((item) => knownSourceOf(item) as string))]
      }
      return
    }
  }
  const key = reuseKey ?? nextRequestKey(action)
  moving.value = true
  notice.value = ''
  try {
    const result = await moveIntakeItems(batch.value.id, {
      request_key: key,
      action,
      items: pending.map((item) => ({ id: item.id, version: item.version })),
      ...(action === 'date' || action === 'group' ? { purchase_date: target.purchaseDate as string } : {}),
      ...(action === 'source' || action === 'group' ? { source_name: target.sourceName as string } : {})
    })
    const moved = new Set(result.items.map((item) => item.id))
    selection.value = selection.value.filter((item) => !moved.has(item.id))
    const skipped = locked.length ? `，另有 ${locked.length} 项在填表中没有移动` : ''
    lastMove.value = {
      id: result.move_id,
      text: `已把 ${result.items.length} 项移到 ${zoneLabel(zone)}${skipped}`
    }
    failed.value = null
    conflict.value = ''
    error.value = ''
    if (zone.kind !== 'pending') expanded.value = [...new Set([...expanded.value, bucketKey(target)])]
    await refresh()
  } catch (reason) {
    if (reason instanceof ApiError && reason.status === 409) {
      // The server rolled the whole move back, so nothing moved by halves.
      conflict.value = `${reason.message}（没有内容被改动）`
      failed.value = null
      await refresh()
    } else {
      error.value = errorMessage(reason)
      failed.value = { key, zone, items: pending }
    }
  } finally {
    moving.value = false
  }
}

/**
 * 「合并过去」还是「只改日期」。
 *
 * 只改日期这一条走的是普通的 `date` 命令：卡片自己的商家（人定的或纸面读出的）
 * 一个字不动，于是它会在那一天下面**自成一组**，而不是并进别人家。
 */
function resolveSourceClash(keepSource: boolean) {
  const ask = sourceClash.value
  if (!ask) return
  sourceClash.value = null
  const target = zoneTarget(ask.zone)
  if (!keepSource) { void dispatchMove(ask.zone, ask.items, undefined, true); return }
  if (target.purchaseDate) void dispatchMove({ kind: 'date', purchaseDate: target.purchaseDate }, ask.items)
}

function retryFailedMove() {
  const pendingRetry = failed.value
  if (pendingRetry) void dispatchMove(pendingRetry.zone, pendingRetry.items, pendingRetry.key)
}

async function undoLast() {
  const move = lastMove.value
  if (!batch.value || !move || moving.value) return
  moving.value = true
  try {
    await undoIntakeMove(batch.value.id, move.id)
    lastMove.value = null
    conflict.value = ''
    notice.value = '已撤销上一步移动。'
    await refresh()
  } catch (reason) {
    if (reason instanceof ApiError && reason.status === 409) conflict.value = reason.message
    else error.value = errorMessage(reason)
  } finally {
    moving.value = false
  }
}

/** 移入所选 on a group, and the keyboard equivalent of dropping. */
function moveSelected(zone: DropZone) {
  if (selection.value.length) void dispatchMove(zone, [...selection.value])
}

// --- 送入审核（M08 的命令，闭环的下一步） -----------------------------------

/**
 * The selected contents currently displayed in this suggested or edited group.
 *
 * Handing off takes **what the user picked**, not the group: one group can hold
 * several real invoices, so the page must not decide where one invoice ends.
 */
function selectedIn(target: BoardTarget): IntakeItem[] {
  const ids = new Set((buckets.value[bucketKey(target)]?.items ?? []).map((item) => item.id))
  return selection.value.filter((item) => ids.has(item.id))
}

function handoffBlocked(target: BoardTarget): string {
  if (!selection.value.length) return '先勾选要一起填表的文件；只填一份的话，点那张卡片上的「开始填表」。'
  // 用户的原话（2026-11-24）：这正是按钮暗下来时鼠标悬停要看到的那句。
  if (selection.value.length !== selectedIn(target).length) return '无法同时入库来自不同日期或者不同来源的文件。'
  return handoffProblem(selectedIn(target), true)
}

/**
 * Why this one card cannot start a form by itself, or `''`.
 *
 * 单张不看别处的勾选：它要的只是这张卡片**当前所在的组**已经有日期和商家。
 */
function startProblem(item: IntakeItem, purchaseDate: string | null, sourceName: string | null): string {
  if (!canMove.value) return '这个批次已经结束，不能再开始填表。'
  if (purchaseDate === null && sourceName === null) return '先确认采购日期和商家，再开始填表。'
  if (purchaseDate === null) return '先确认采购日期，再开始填表。'
  if (sourceName === null) return '先确认商家，再开始填表。'
  return handoffProblem([item], true)
}

/** 卡片上的「开始填表」：只送这一张，不动用户已经勾上的其它内容。 */
function startOne(item: IntakeItem, purchaseDate: string | null, sourceName: string | null) {
  void handOff({ purchaseDate, sourceName }, [item], startProblem(item, purchaseDate, sourceName))
}

async function handOff(target: BoardTarget, picked?: IntakeItem[], blocked?: string) {
  if (!batch.value || handing.value || moving.value) return
  const items = picked ?? selectedIn(target)
  const problem = blocked ?? handoffBlocked(target)
  if (problem) { conflict.value = problem; return }
  handing.value = true
  notice.value = ''
  try {
    const result = await startIntakeForms(
      batch.value.id, items.map((item) => ({ id: item.id, version: item.version })),
      { purchase_date: target.purchaseDate!, source_name: target.sourceName! })
    conflict.value = ''
    error.value = ''
    lastMove.value = null
    const sent = new Set(items.map((item) => item.id))
    selection.value = selection.value.filter((item) => !sent.has(item.id))
    notice.value = result.created
      ? `已为 ${items.length} 项准备 ${result.invoice_ids.length} 张填表草稿。`
      : '这些内容已有填表草稿，没有重复建单。'
    await refresh()
    emit('review', result.invoice_ids)
  } catch (reason) {
    if (reason instanceof ApiError && reason.status === 409) {
      conflict.value = reason.message
      await refresh()
    } else error.value = errorMessage(reason)
  } finally {
    handing.value = false
  }
}

// --- 继续填表与撤回填表（第 11 节 ③④） --------------------------------------

/**
 * Back into the draft this card is being filled in.
 *
 * Without this the only way back was the 单据列表, which is exactly the detour
 * this page is supposed to remove: leaving the fill page used to leave the card
 * marked 编辑中 with no way in.
 */
function resumeForm(item: IntakeItem) {
  cardMenu.value = null
  if (item.review_invoice_id === null) {
    conflict.value = '这一项的填表草稿找不到了，请刷新整理页。'
    return
  }
  emit('review', [item.review_invoice_id])
}

/** Asks first: withdrawing throws away what was typed into that draft. */
function askWithdraw(items: IntakeItem[]) {
  cardMenu.value = null
  const editing = items.filter((item) => isHandedOff(item) && item.review_status !== 'completed')
  if (!editing.length) {
    conflict.value = items.some(isHandedOff)
      ? '选中的内容已经完成入库；要改它，请在单据里撤销确认或修改分类。'
      : '选中的内容都还没开始填表，不需要撤回。'
    return
  }
  withdrawResult.value = null
  withdrawAsk.value = editing
}

/** 关掉撤回对话框，连同它里面的结果。 */
function closeWithdraw() {
  withdrawAsk.value = null
  withdrawResult.value = null
}

async function confirmWithdraw() {
  const items = withdrawAsk.value
  if (!batch.value || !items || withdrawing.value) return
  withdrawing.value = true
  try {
    const result = await withdrawIntakeForms(
      batch.value.id, items.map((item) => ({ id: item.id, version: item.version })))
    selection.value = []
    lastMove.value = null
    conflict.value = ''
    error.value = ''
    // The server withdraws whole drafts, so this count can exceed the selection.
    const done = `已撤回 ${result.item_ids.length} 项的填表草稿，填过的 ${result.cleared_lines} 行已清空；日期和商家保留。`
    withdrawResult.value = { ok: true, text: done }
    notice.value = done
    await refresh()
  } catch (reason) {
    const failure = reason instanceof ApiError && reason.status === 409
      ? reason.message : errorMessage(reason)
    withdrawResult.value = { ok: false, text: failure }
    if (reason instanceof ApiError && reason.status === 409) {
      conflict.value = reason.message
      await refresh()
    } else error.value = errorMessage(reason)
  } finally {
    withdrawing.value = false
  }
}

/**
 * U07「删除选中的 N 项」：多选条上那一下。
 *
 * 以前挑着删几页只能逐张点「更多 → 删除」。这一条走 `DELETE /<id>/items`，形状与
 * `/moves` 一样（`{request_key, items:[{id, version}]}`），服务端**先全量校验再写**，
 * 所以一次点击要么全删、要么一项不动——不会留下「删了 11 项、剩 6 项没动」。
 *
 * ⚠️ 已经开始填表的项**在按钮上就被挡住**：按钮暗着并把原因写在自己身上
 * （第 13 节 ⑥「按钮自己解释，而不是点下去才被拒」）。服务端仍然会拦——另一个
 * 标签页可能刚把它送去填表。
 *
 * ⚠️ **不进撤销日志**：删除不可撤销，塞进去会做出一个点下去什么也恢复不了的
 * 「撤销上一步」（第 16 节踩过这个坑）。所以删完要把 `lastMove` 清掉。
 */
const deleteSelectedBlocked = computed(() => {
  const started = selection.value.filter(isHandedOff)
  if (!canMove.value) return '这个批次已经收口或作废，不能删除内容。'
  if (started.length) return `其中 ${started.length} 项已经开始填表，先撤回填表再删`
  return ''
})

function askDeleteSelected() {
  if (deleteSelectedBlocked.value || !selection.value.length) return
  deleteSelectedAsk.value = [...selection.value]
  deleteSelectedError.value = ''
}

function closeDeleteSelected() {
  if (deletingSelected.value) return
  deleteSelectedAsk.value = null
  deleteSelectedError.value = ''
}

async function confirmDeleteSelected() {
  const items = deleteSelectedAsk.value
  if (!batch.value || !items || deletingSelected.value) return
  deletingSelected.value = true
  deleteSelectedError.value = ''
  try {
    const result = await deleteIntakeItems(
      batch.value.id, nextRequestKey('delete'),
      items.map((item) => ({ id: item.id, version: item.version })))
    selection.value = []
    lastMove.value = null
    conflict.value = ''
    deleteSelectedAsk.value = null
    notice.value = `已删 ${result.item_ids.length} 项`
      + (result.removed_file_count
        ? `；其中 ${result.removed_file_count} 份文件一项不剩，已从这一批撤下，重新上传会当作全新的一份。`
        : '。')
    await refresh()
  } catch (reason) {
    deleteSelectedError.value = reason instanceof ApiError
      ? reason.message : errorMessage(reason)
    // 版本过期、刚被送去填表、已经被别处删掉：三种都要让人看到现在的真实样子。
    if (reason instanceof ApiError && (reason.status === 409 || reason.status === 404)) {
      await refresh()
    }
  } finally {
    deletingSelected.value = false
  }
}

/**
 * 重新填写：先问一句，因为它会清空这张单据，并把它已经入账的采购一并撤销。
 *
 * 只对**已完成**的卡片开口。还在填的那张有红色的「撤回填表」，两者落点不同
 * （一个回到「还没开始填」，一个直接落进新的空表），不合成一个按钮。
 */
function askRefill(item: IntakeItem) {
  cardMenu.value = null
  if (item.review_status !== 'completed') {
    conflict.value = '这一项还没有完成，要重来请用「撤回填表」。'
    return
  }
  refillError.value = ''
  refillAsk.value = item
}

function closeRefill() {
  refillAsk.value = null
  refillError.value = ''
}

async function confirmRefill() {
  const item = refillAsk.value
  if (!batch.value || !item || refilling.value) return
  refilling.value = true
  refillError.value = ''
  try {
    const result = await refillIntakeForm(batch.value.id, [{ id: item.id, version: item.version }])
    selection.value = []
    lastMove.value = null
    conflict.value = ''
    error.value = ''
    refillAsk.value = null
    // 落进那张新的空表。整页换掉本身就是反馈，所以这里不再弹一句话。
    emit('review', [result.invoice_id])
  } catch (reason) {
    refillError.value = reason instanceof ApiError && reason.status === 409
      ? reason.message : errorMessage(reason)
    if (reason instanceof ApiError && reason.status === 409) await refresh()
  } finally {
    refilling.value = false
  }
}

// --- 拖拽 -------------------------------------------------------------------

function beginDrag(item: IntakeItem, event: unknown) {
  if (!canMove.value || moving.value) return
  // Dragging a card that is not selected drags that card alone; dragging a
  // selected one takes the whole selection, with the count on the preview.
  dragItems = selectedIds.value.has(item.id) ? [...selection.value] : [item]
  const fromPending = pendingBucket.value?.items.some((entry) => entry.id === item.id) ?? false
  const started = startBoardDrag({
    event,
    ignoreTargetKey: fromPending ? dropKey(PENDING_ZONE) : undefined,
    onStart: () => { dragging.value = { count: dragItems.length, x: 0, y: 0 } },
    onMove: (position, key) => {
      if (dragging.value) dragging.value = { count: dragItems.length, x: position.x, y: position.y }
      hoverKey.value = key
    },
    onEnd: (key) => {
      const items = dragItems
      dragItems = []
      dragging.value = null
      hoverKey.value = null
      if (key === CREATE_DROP_KEY) { openPanel(items); return }
      const zone = parseDropKey(key)
      if (zone && items.length) void dispatchMove(zone, items)
    }
  })
  if (!started) dragItems = []
}

function zoneClass(zone: DropZone) {
  const key = dropKey(zone)
  return { droppable: dragging.value !== null, over: hoverKey.value === key }
}

// --- 更多菜单与移到面板 -----------------------------------------------------

function openCardMenu(item: IntakeItem) {
  cardMenu.value = item
}

function openPanel(items: IntakeItem[]) {
  if (!items.length) return
  cardMenu.value = null
  panel.value = {
    items, dateMode: 'pick', date: '', typedDate: '', sourceMode: 'unknown', source: '', typedSource: ''
  }
}

function panelDate(): string | null {
  const open = panel.value
  if (!open) return null
  const chosen = open.dateMode === 'type' ? open.typedDate.trim() : open.date
  return isIsoDate(chosen) ? chosen : null
}

/** `null` means 商家待定 — a deliberate choice, not a missing answer. */
function panelSource(): string | null {
  const open = panel.value
  if (!open || open.sourceMode === 'unknown') return null
  const name = open.sourceMode === 'new' ? open.typedSource.trim() : open.source
  return name.length ? name : null
}

const panelProblem = computed(() => {
  const open = panel.value
  if (!open) return ''
  if (open.dateMode === 'pick' && !open.date) return '先选一个日期，或改用「其它日期」填写。'
  if (!panelDate()) return '日期请按 2026-11-08 这样填写，并且确实存在。'
  if (open.sourceMode === 'new' && !open.typedSource.trim()) return '填写商家名，或改选「商家待定」。'
  if (open.sourceMode === 'pick' && !open.source) return '先选一个商家。'
  return ''
})

function pickPanelDate(value: string) {
  if (!panel.value) return
  panel.value.dateMode = 'pick'
  panel.value.date = value
}

function pickPanelSource(mode: 'unknown' | 'pick' | 'new', value = '') {
  if (!panel.value) return
  panel.value.sourceMode = mode
  panel.value.source = value
}

function submitPanel() {
  const open = panel.value
  if (!open || panelProblem.value) return
  const date = panelDate()
  if (!date) return
  const source = panelSource()
  const zone: DropZone = source === null
    ? { kind: 'date', purchaseDate: date }
    : { kind: 'group', purchaseDate: date, sourceName: source }
  const items = open.items
  panel.value = null
  void dispatchMove(zone, items)
}

async function openGroupEdit(kind: 'date' | 'source', targets: BoardTarget[], value: string, count: number) {
  if (!batch.value || !canMove.value || loadingGroupEdit.value) return
  if (count > 200) { error.value = '这一组超过 200 项，请在财务表格里分批修改。'; return }
  loadingGroupEdit.value = true
  try {
    const pages = await Promise.all(targets.map((target) => getIntakeGroupItems(batch.value!.id, target, 200)))
    if (pages.some((page) => page.total > 200)) { error.value = '这一组超过 200 项，请分批修改。'; return }
    const items = pages.flatMap((page) => page.items)
    if (!items.length) { error.value = '组内没有可修改的内容，请刷新。'; return }
    groupEdit.value = { kind, items, value, single: false, choices: [] }
    error.value = ''
  } catch (reason) { error.value = errorMessage(reason) }
  finally { loadingGroupEdit.value = false }
}

/**
 * 只改这一张卡片的商家（第 17 节 ①）。
 *
 * 用的是组上「修改商家」那条同一个命令（`action: "source"`，带版本检查与撤销
 * 记录），只是作用在一项上，日期一个字不动。面板上先给两类现成的名字：**这张纸
 * 自己读出的**（放错组之后它仍然在候选里，只是不再显示），和这一批里已有的商家。
 */
function openSourceEdit(item: IntakeItem) {
  cardMenu.value = null
  if (!canMove.value) { conflict.value = '这个批次已经结束，不能再修改商家。'; return }
  if (isHandedOff(item)) {
    conflict.value = '这一项正在填表，整理页不能改它的商家；可在填表页修改，或先「撤回填表」。'
    return
  }
  const paper = paperSourceOf(item)
  const choices = [...new Set([...(paper ? [paper] : []), ...knownSources.value])]
    .filter((name) => !sameSource(name, item.decided_source_name))
  groupEdit.value = {
    kind: 'source', items: [item], value: item.decided_source_name ?? paper ?? '',
    single: true, choices
  }
  error.value = ''
}

/**
 * 只改这一张卡片的日期（2026-12-02 反馈）。
 *
 * ⚠️ 弹的是**补填队列那一张面板**，不是一个小对话框（同日第二次反馈）：日期就
 * 写在纸上，不给原件就只能凭记忆填。两条路因此共用同一块界面，区别只有「要填
 * 哪一格是点的时候定的」。保存走 `action: "date"`，只写日期——「只定了商家，还缺
 * 日期」那一组的商家是人定的，别被一次补日期顺手改掉。
 */
function openDateEdit(item: IntakeItem) {
  cardMenu.value = null
  if (!canMove.value) { conflict.value = '这个批次已经结束，不能再修改日期。'; return }
  if (isHandedOff(item)) {
    conflict.value = '这一项正在填表，整理页不能改它的日期；可在填表页修改，或先「撤回填表」。'
    return
  }
  const paper = item.candidates.find(
    (candidate) => candidate.field === 'purchase_date' && candidate.value)?.value ?? null
  fixPick.value = { item, fields: ['purchase_date'] }
  fixDraftFor = item.id
  fixDraft.value = {
    date: item.decided_purchase_date ?? paper ?? '',
    source: knownSourceOf(item) ?? ''
  }
  error.value = ''
}

function saveGroupEdit() {
  const edit = groupEdit.value
  if (!edit) return
  const value = edit.value.trim()
  if (edit.kind === 'date' && !isIsoDate(value)) { error.value = '请填写合法的 YYYY-MM-DD 日期。'; return }
  if (edit.kind === 'source' && !value) { error.value = '请填写商家名称。'; return }
  groupEdit.value = null
  const zone: DropZone = edit.kind === 'date'
    ? { kind: 'date', purchaseDate: value } : { kind: 'source', sourceName: value }
  void dispatchMove(zone, edit.items)
}

function sendToPending(items: IntakeItem[]) {
  cardMenu.value = null
  if (items.length) void dispatchMove(PENDING_ZONE, items)
}

function confirmSuggestedDate(item: IntakeItem, date: string) {
  if (!isIsoDate(date)) { error.value = '日期建议无效，请在「移到…」里填写日期。'; return }
  const zone: DropZone = item.decided_source_name
    ? { kind: 'group', purchaseDate: date, sourceName: item.decided_source_name }
    : { kind: 'date', purchaseDate: date }
  void dispatchMove(zone, [item])
}

function openPreview(item: IntakeItem) {
  cardMenu.value = null
  preview.value = item
}

/**
 * The 更多 menu acts on the card it was opened from. These wrappers exist so
 * the template never has to narrow `cardMenu` itself.
 */
function menuPreview() {
  if (cardMenu.value) openPreview(cardMenu.value)
}

function menuPanel() {
  if (cardMenu.value) openPanel([cardMenu.value])
}

function menuPending() {
  if (cardMenu.value) sendToPending([cardMenu.value])
}

function menuToggle() {
  if (cardMenu.value) toggle(cardMenu.value)
  cardMenu.value = null
}

async function menuDelete() {
  const item = cardMenu.value
  if (!item) return
  cardMenu.value = null
  deleteAsk.value = item
  deleteInvoice.value = null
  deleteError.value = ''
  if (item.review_invoice_id === null) return
  deleteLoading.value = true
  try {
    deleteInvoice.value = await getInvoice(item.review_invoice_id)
  } catch (reason) {
    deleteError.value = errorMessage(reason)
  } finally {
    deleteLoading.value = false
  }
}

function closeDelete() {
  if (deleting.value) return
  deleteAsk.value = null
  deleteInvoice.value = null
  deleteError.value = ''
}

async function confirmDelete() {
  const item = deleteAsk.value
  if (!batch.value || !item || deleting.value || deleteLoading.value) return
  deleting.value = true
  deleteError.value = ''
  try {
    if (item.review_invoice_id !== null) {
      const invoice = deleteInvoice.value
      if (!invoice || invoice.id !== item.review_invoice_id) return
      const booked = invoice.lines.filter((line) => line.status === 'confirmed').map((line) => line.id)
      await voidInvoice(invoice.id, booked.length ? booked : undefined)
    } else {
      await deleteIntakeItem(batch.value.id, item.id, item.version)
    }
    selection.value = []
    lastMove.value = null
    deleteAsk.value = null
    deleteInvoice.value = null
    await refresh()
  } catch (reason) {
    deleteError.value = errorMessage(reason)
    if (reason instanceof ApiError && reason.status === 409) await refresh()
  } finally {
    deleting.value = false
  }
}

/** The viewer reads batch bytes through the content's own reference. */
function viewerSource(item: IntakeItem | null): IntakeSource[] {
  if (!item) return []
  return [{
    batch_id: item.batch_id, item_id: item.id, batch_file_id: item.batch_file_id,
    version: item.version, kind: item.kind, page_no: item.page_no, row_no: item.row_no,
    original_name: item.original_name, content_type: null
  }]
}
const previewSource = computed<IntakeSource[]>(() => viewerSource(preview.value))
const fixSource = computed<IntakeSource[]>(() => viewerSource(fixCurrent.value))
/** 补填面板里能直接点的商家名：这张纸自己读出的，加上这一批已经有的。 */
const fixChoices = computed(() => {
  const paper = fixCurrent.value ? paperSourceOf(fixCurrent.value) : null
  return [...new Set([...(paper ? [paper] : []), ...knownSources.value])]
})

watch(() => props.batchId, (next, previous) => {
  if (next === previous || next === null) return
  batch.value = null
  groups.value = []
  buckets.value = {}
  expanded.value = []
  manuallyClosed.clear()
  selection.value = []
  void boot()
})
watch(() => props.active, (active) => {
  if (active && batch.value) void refresh()
})
// 组件已经挂着、只是从上传页又按了一次「开始/继续填表」时，`boot` 不会重跑。
watch(() => props.autoRecognize, () => { if (!loading.value) void autoRecognizeIfAsked() })

function bindSticker() {
  detachSticker()
  // Keep the tray above the workspace's bottom navigation, including a phone safe area.
  detachSticker = narrow.value && stickerOpen.value
    ? attachFloatingHandle(stickerGrip.value, stickerPanel.value, (left, top) => {
      stickerPosition.value = { left, top }
    }, 100)
    : () => {}
}
watch([narrow, stickerOpen], bindSticker, { flush: 'post' })

onMounted(() => {
  void boot()
  bindSticker()
  stopViewport = watchViewport((value) => { narrow.value = value })
  // Only while splitting is still running: a finished batch is not re-read.
  poll = setInterval(() => {
    if (batch.value && !moving.value && !processing.value
      && batch.value.files.some((file) => file.status === 'pending')) void refresh()
  }, 3000)
})
onUnmounted(() => {
  stopped = true
  stopViewport()
  detachSticker()
  cancelBoardDrag()
  if (poll) clearInterval(poll)
})
</script>

<template>
  <view class="organizer">
    <view class="ui-card head">
      <!-- 标题右边的「▾」是这一批的**显示形式**：卡片整理 / 财务表格。
           它原来是工具栏上一个叫「财务表格」的按钮，和「刷新」「开始识别」这些
           **动作**挤在一排，而它根本不是动作，是换一种看法（第 18 节 ①）。 -->
      <!-- ⚠️ 标题上**不写批次号**（第 19 节）。它是 `intake_batches.id`，库里的主键，
           而界面上从来没有「在几个批次里挑一个」这回事：要么是刚传完的这一批，
           要么是侧栏「接着整理」打开的 `/current`。它真正的用处在 URL
           （`?view=organize&batch=2`）、接口和日志里——同第 13 节 ① 删掉「单据 #27」
           的那条理由。`data-batch-id` 留在元素上，浏览器实跑仍认得出是哪一批。 -->
      <view class="title-row" :data-batch-id="batch ? batch.id : undefined">
        <text class="title">按日期和商家整理</text>
        <view v-if="!narrow" class="view-switch">
          <button class="caret" :aria-expanded="viewMenu ? 'true' : 'false'" aria-label="切换显示形式"
            @click="viewMenu = !viewMenu">▾</button>
          <view v-if="viewMenu" class="view-menu">
            <button class="ui-button ghost" @click="viewMenu = false; emit('ledger')">财务表格形式</button>
          </view>
        </view>
      </view>
      <text class="muted">从上传页点「开始/继续填表」会自动读出还没读过的日期和商家；中途离开后，返回上传页再点一次就接着读。自动读出的建议和你自己改过的会分开标明。</text>
      <view class="actions">
        <button class="ui-button secondary" @click="emit('upload')">返回上传</button>
        <button class="ui-button secondary" :disabled="loading || moving" @click="refresh(true)">刷新</button>
        <!-- 没有失败项时这个按钮什么也做不了，所以干脆不出现（第 18 节 ①）。 -->
        <button v-if="failedCount > 0" class="ui-button secondary" :disabled="!batch || recognizing || processing"
          @click="recognize(true)">重试识别失败项（{{ failedCount }}）</button>
        <!-- 点了「先不补了」之后，补填队列从这里回来（没有队列时不出现，同第 18 节 ①）。 -->
        <button v-if="fixQueue.length && !fixOpen" class="ui-button secondary" :disabled="!canMove"
          @click="openFix">补填读不出的日期/商家（{{ fixQueue.length }}）</button>
        <button v-if="lastMove" class="ui-button secondary" :disabled="moving" @click="undoLast">撤销上一步</button>
      </view>
      <text v-if="batch" class="muted counts">
        待归类 {{ board.pendingCount }} 项 · 右侧已整理 {{ groupedTotal }} 项 · 共 {{ contentTotal }} 项
      </text>
      <text v-if="batch && !canMove" class="warn-text">这个批次已经结束，只能查看，不能再移动内容。</text>
      <!-- 后台还在读时，这一行是唯一的说法：人已经可以动手了，所以它要说「可以照常
           干活」，而不是「请等待」（2026-12-02 反馈）。 -->
      <text v-if="recognizing" class="muted" role="status">
        正在后台继续识别（已读取 {{ recognizedCount }} 项）：可以照常整理和填表，读好的页会自己补到右边；刷新不会启动识别。
      </text>
    </view>

    <view v-if="unsettledFiles.length" class="ui-card notice">
      <text class="notice-title">有文件还没处理完</text>
      <text v-for="file in unsettledFiles" :key="file.id" class="muted">
        {{ file.original_name }} · {{ file.status === 'pending' ? '等待切页' : '处理失败' }}{{ file.error ? ` · ${file.error.message}` : '' }}
      </text>
      <button class="ui-button secondary" :disabled="processing" @click="process">重试文件处理</button>
    </view>

    <view v-if="lastMove" class="ui-card notice undo" role="status">
      <text>{{ lastMove.text }}</text>
      <button class="ui-button secondary" :disabled="moving" @click="undoLast">撤销这一步</button>
    </view>
    <button v-if="narrow && batch && !stickerOpen" class="ui-card collapsed-sticker" :aria-expanded="false" @click="stickerOpen = true">
      展开待归类（{{ board.pendingCount }}）
    </button>
    <view v-if="conflict" class="ui-card notice conflict" role="alert">
      <text class="conflict-text">{{ conflict }}</text>
      <text class="muted">页面已经刷新成最新的样子，请确认后再移动。</text>
    </view>
    <view v-if="error" class="ui-card notice conflict" role="alert">
      <text class="conflict-text">{{ error }}</text>
      <button v-if="failed" class="ui-button secondary" :disabled="moving" @click="retryFailedMove">重试这一步</button>
    </view>
    <text v-if="notice" class="muted notice-line" role="status">{{ notice }}</text>

    <text v-if="loading" class="muted" role="status">正在读取整理批次…</text>
    <view v-else-if="!batch" class="ui-card empty">
      <text>当前没有正在整理的批次。</text>
      <button class="ui-button" @click="emit('upload')">去上传文件</button>
    </view>
    <template v-else>
      <view class="layout" :class="{ narrow }">
        <view v-if="!narrow || stickerOpen" ref="stickerPanel" class="ui-card column pending" :class="[zoneClass(PENDING_ZONE), { 'floating-stickers': narrow, 'dragging-origin': narrow && dragging }]"
          :style="narrow ? { left: `${stickerPosition.left}px`, top: `${stickerPosition.top}px` } : undefined"
          :data-drop-key="dropKey(PENDING_ZONE)">
          <view class="column-head">
            <text class="section-title">待归类 · {{ board.pendingCount }} 项</text>
            <view class="pending-head-actions">
              <button v-if="pendingBucket?.items.length" class="ui-button ghost small" @click="selectAllPending">
                {{ pendingBucket.items.every(item => selectedIds.has(item.id)) ? '取消本页选择' : '选中本页' }}
              </button>
              <view v-if="narrow" ref="stickerGrip" class="sticker-grip" aria-label="长按移动待归类贴片">长按移动 ⠿</view>
              <button v-if="narrow" class="ui-button ghost small" @click="stickerOpen = false">收起</button>
            </view>
          </view>
          <text class="muted hint">
            {{ narrow ? '长按顶部可移动贴片；按卡片右侧的拖动手柄可拖到分组，也可选中后点目标组。' : canDrag ? '按住卡片右边的手柄拖动：拖到日期标题只定日期，拖到商家组同时定日期和商家。也可以选中后点目标组的按钮。' : '选中内容后点目标组的按钮完成归类。' }}
          </text>
          <view v-if="pendingBucket?.error" class="warn-text" role="alert">{{ pendingBucket.error }}</view>
          <text v-if="pendingBucket?.loading && !pendingBucket.items.length" class="muted" role="status">正在读取…</text>
          <view v-else-if="!pendingBucket?.items.length" class="empty-inline">
            <text v-if="contentTotal === 0">这一批还没有可整理的内容。文件切页完成后，页和表格行会出现在这里。</text>
            <text v-else>待归类是空的——这一批的内容都已经有日期或商家了。</text>
          </view>
          <view v-else class="cards">
            <IntakeCard v-for="item in pendingBucket.items" :key="item.id" :item="item"
              :selected="selectedIds.has(item.id)" :draggable="canDrag && canMove" :confirmable="canMove && !moving"
              :compact="narrow"
              :proposed-date="false" :proposed-source="false" :start-problem="startProblem(item, null, null)"
              @toggle="toggle(item)" @preview="openPreview(item)" @menu="openCardMenu(item)"
              @drag="beginDrag(item, $event)" @confirm-date="confirmSuggestedDate(item, $event)"
              @resume="resumeForm(item)" @withdraw="askWithdraw([item])" @refill="askRefill(item)" @start="startOne(item, null, null)"
              @edit-source="openSourceEdit(item)" @edit-date="openDateEdit(item)" />
            <button v-if="pendingBucket.items.length < pendingBucket.total" class="ui-button secondary"
              :disabled="pendingBucket.loading" @click="loadBucket(PENDING, true)">
              加载更多（还有 {{ pendingBucket.total - pendingBucket.items.length }} 项）
            </button>
          </view>
        </view>

        <view class="column groups">
          <view class="ui-card new-date">
            <text class="section-title">新建日期类别</text>
            <DateFieldInput v-model="newDate" label="新日期类别" :disabled="dateBusy || !canMove" />
            <button class="ui-button" :disabled="dateBusy || !canMove || !isIsoDate(newDate.trim())" @click="addDateGroup">新建日期</button>
          </view>
          <view v-if="!board.dated.length && !board.undated.length" class="ui-card empty empty-drop"
            :class="{ droppable: dragging !== null, over: hoverKey === CREATE_DROP_KEY }"
            :data-drop-key="CREATE_DROP_KEY">
            <text>还没有任何日期分组。</text>
            <text class="muted">把待归类项拖到这里，松手后填写日期和商家；也可先选中，再点「移到…」。</text>
            <button class="ui-button" :disabled="!selection.length" @click="openPanel([...selection])">移到…</button>
          </view>
          <!-- ⚠️ 整块都是「只定这一天」的投放区（第 17 节 ②），不只是标题那一条：
               用户说的「拖到 Day1 里面」指的就是这一整块。里面的商家组各有自己的
               `data-drop-key`，`closest()` 取最近的那个，所以放到某一家头上仍然是
               「日期和商家一起定」。 -->
          <view v-for="section in board.dated" :key="section.purchaseDate" class="ui-card section"
            :class="zoneClass({ kind: 'date', purchaseDate: section.purchaseDate })"
            :data-drop-key="dropKey({ kind: 'date', purchaseDate: section.purchaseDate })">
            <view class="section-head" :class="zoneClass({ kind: 'date', purchaseDate: section.purchaseDate })">
              <view class="section-title-wrap">
                <text class="date-label">{{ monthDayLabel(section.purchaseDate) }}</text>
                <text class="muted">{{ yearLabel(section.purchaseDate) }} · {{ section.itemCount }} 项<text v-if="section.suggestedCount"> · 系统建议 {{ section.suggestedCount }} 项</text></text>
              </view>
              <button class="ui-button ghost small" :disabled="loadingGroupEdit || moving || !canMove"
                @click="openGroupEdit('date', section.groups, section.purchaseDate, section.itemCount)">修改日期</button>
              <button v-if="section.itemCount === 0" class="ui-button ghost small" :disabled="dateBusy || !canMove"
                @click="dateToDelete = section.purchaseDate">删除类别</button>
              <button class="ui-button secondary small" :disabled="!selection.length || moving || !canMove"
                @click="moveSelected({ kind: 'date', purchaseDate: section.purchaseDate })">
                只定这一天（{{ selection.length }}）
              </button>
            </view>
            <text v-if="section.itemCount === 0" class="muted empty-inline">这个日期暂无内容，可把原件拖到这里，或选中后点「只定这一天」。</text>
            <view v-for="group in section.groups" :key="group.sourceName ?? 'unknown'" class="group"
              :class="zoneClass({ kind: 'group', purchaseDate: section.purchaseDate, sourceName: group.sourceName })"
              :data-drop-key="dropKey({ kind: 'group', purchaseDate: section.purchaseDate, sourceName: group.sourceName })">
              <view class="group-head">
                <text class="group-name" :class="{ unknown: group.sourceName === null }">
                  {{ group.sourceName ?? '商家待定' }} · {{ group.itemCount }} 项
                </text>
                <text v-if="group.suggestedCount" class="muted">系统建议 {{ group.suggestedCount }} 项</text>
                <view class="group-actions">
                  <button class="ui-button ghost small" :disabled="loadingGroupEdit || moving || !canMove"
                    @click="openGroupEdit('source', [{ purchaseDate: section.purchaseDate, sourceName: group.sourceName }], group.sourceName ?? '', group.itemCount)">修改商家</button>
                  <button class="ui-button secondary small" :disabled="!selection.length || moving || !canMove"
                    @click="moveSelected({ kind: 'group', purchaseDate: section.purchaseDate, sourceName: group.sourceName })">
                    移入所选（{{ selection.length }}）
                  </button>
                  <button v-if="group.sourceName !== null" class="ui-button small"
                    :disabled="handing || moving || !canMove
                      || handoffBlocked({ purchaseDate: section.purchaseDate, sourceName: group.sourceName }) !== ''"
                    :title="handoffBlocked({ purchaseDate: section.purchaseDate, sourceName: group.sourceName })"
                    @click="handOff({ purchaseDate: section.purchaseDate, sourceName: group.sourceName })">
                    勾选多个文件填表
                  </button>
                  <button class="ui-button ghost small"
                    @click="toggleExpanded({ purchaseDate: section.purchaseDate, sourceName: group.sourceName })">
                    {{ isExpanded({ purchaseDate: section.purchaseDate, sourceName: group.sourceName }) ? '收起' : '查看内容' }}
                  </button>
                </view>
              </view>
              <view v-if="isExpanded({ purchaseDate: section.purchaseDate, sourceName: group.sourceName })" class="cards">
                <text v-if="buckets[bucketKey({ purchaseDate: section.purchaseDate, sourceName: group.sourceName })]?.loading
                  && !buckets[bucketKey({ purchaseDate: section.purchaseDate, sourceName: group.sourceName })]?.items.length"
                  class="muted" role="status">正在读取…</text>
                <text v-else-if="buckets[bucketKey({ purchaseDate: section.purchaseDate, sourceName: group.sourceName })]?.error"
                  class="conflict-text" role="alert">
                  {{ buckets[bucketKey({ purchaseDate: section.purchaseDate, sourceName: group.sourceName })].error }}
                </text>
                <IntakeCard
                  v-for="item in buckets[bucketKey({ purchaseDate: section.purchaseDate, sourceName: group.sourceName })]?.items ?? []"
                  :key="item.id" :item="item" :selected="selectedIds.has(item.id)" :draggable="canDrag && canMove" :confirmable="canMove && !moving"
                  :proposed-date="!item.decided_purchase_date" :proposed-source="!item.decided_source_name && group.sourceName !== null"
                  :start-problem="startProblem(item, section.purchaseDate, group.sourceName)"
                  @toggle="toggle(item)" @preview="openPreview(item)" @menu="openCardMenu(item)"
                  @drag="beginDrag(item, $event)" @confirm-date="confirmSuggestedDate(item, $event)"
                  @resume="resumeForm(item)" @withdraw="askWithdraw([item])" @refill="askRefill(item)"
                  @start="startOne(item, section.purchaseDate, group.sourceName)"
                  @edit-source="openSourceEdit(item)" @edit-date="openDateEdit(item)" />
                <button
                  v-if="(buckets[bucketKey({ purchaseDate: section.purchaseDate, sourceName: group.sourceName })]?.items.length ?? 0)
                    < (buckets[bucketKey({ purchaseDate: section.purchaseDate, sourceName: group.sourceName })]?.total ?? 0)"
                  class="ui-button secondary"
                  @click="loadBucket({ purchaseDate: section.purchaseDate, sourceName: group.sourceName }, true)">
                  加载更多
                </button>
              </view>
            </view>
          </view>

          <view v-if="board.undated.length" class="ui-card section">
            <view class="section-head plain">
              <view class="section-title-wrap">
                <text class="date-label">只定了商家，还缺日期</text>
                <text class="muted">给它们补一个采购日期，就会进入那一天的分组。</text>
              </view>
            </view>
            <view v-for="group in board.undated" :key="group.sourceName ?? 'unknown'" class="group">
              <view class="group-head">
                <text class="group-name">{{ group.sourceName }} · {{ group.itemCount }} 项</text>
                <button class="ui-button ghost small" :disabled="loadingGroupEdit || moving || !canMove"
                  @click="openGroupEdit('source', [group], group.sourceName ?? '', group.itemCount)">修改商家</button>
                <button class="ui-button ghost small" @click="toggleExpanded(group)">
                  {{ isExpanded(group) ? '收起' : '查看内容' }}
                </button>
              </view>
              <view v-if="isExpanded(group)" class="cards">
                <IntakeCard v-for="item in buckets[bucketKey(group)]?.items ?? []" :key="item.id" :item="item"
                  :selected="selectedIds.has(item.id)" :draggable="canDrag && canMove" :confirmable="canMove && !moving"
                  :proposed-date="false" :proposed-source="!item.decided_source_name"
                  :start-problem="startProblem(item, null, group.sourceName)"
                  @toggle="toggle(item)" @preview="openPreview(item)" @menu="openCardMenu(item)"
                  @drag="beginDrag(item, $event)" @confirm-date="confirmSuggestedDate(item, $event)"
                  @resume="resumeForm(item)" @withdraw="askWithdraw([item])" @refill="askRefill(item)"
                  @start="startOne(item, null, group.sourceName)"
                  @edit-source="openSourceEdit(item)" @edit-date="openDateEdit(item)" />
              </view>
            </view>
          </view>
          <!-- U03：入库前的食材页。**整批一页**，所以入口在这里（最后一组下面、
               收口按钮上面），不在每张草稿上——那正是这一步要从逐行入账里拆出来的
               东西。 -->
          <view v-if="canMove" class="ui-card food-intake-entry">
            <text class="muted">数字填完之后，在这里确认食材并入库。只问第一次出现的商品。</text>
            <button class="ui-button" @click="foodIntakeOpen = true">入库前确认食材</button>
          </view>
          <!-- U01a：归档成「不是进货单」的那几页。它们不在任何一组里，所以单独
               列在这里——归档是可撤销的，撤不回来的归档就是删除。 -->
          <view v-if="archived.length" class="ui-card archived">
            <view class="archived-head">
              <text class="archived-title">不是进货单 · {{ archived.length }} 项</text>
              <button class="ui-button ghost small" @click="archivedOpen = !archivedOpen">
                {{ archivedOpen ? '收起' : '查看' }}
              </button>
            </view>
            <text class="muted small">这里的文件不会入库。</text>
            <view v-if="archivedOpen" class="archived-rows">
              <view v-for="item in archived" :key="item.id" class="archived-row">
                <text class="archived-name">{{ item.original_name }} · {{ cardLocation(item) }}</text>
                <view class="archived-actions">
                  <button class="ui-button ghost small" @click="openPreview(item)">看原件</button>
                  <button class="ui-button secondary small" :disabled="!canMove || archiveBusy"
                    @click="setNotPurchase(item, false)">撤销归档</button>
                </view>
              </view>
            </view>
            <text v-if="archiveError" class="conflict-text" role="alert">{{ archiveError }}</text>
          </view>
          <!-- 这一批填完了就在这里收口（第 22 节）。它在**最后一组的下面**，
               因为这是整理这件事做完的地方；还剩项没填完时它自己暗着并说出还差什么
               （第 13 节 ⑥），而不是点下去才被拒。 -->
          <view v-if="canMove" class="ui-card finish">
            <view class="finish-row">
              <text v-if="finishBlocked" class="muted finish-note">{{ finishBlocked }}</text>
              <text v-else class="muted finish-note">这一批的 {{ itemCount }} 项全部填完了。收口之后这一批不再接收新文件，侧栏会显示「多张单据整理」。</text>
              <button class="ui-button finish-all" :disabled="!!finishBlocked || finishing"
                :title="finishBlocked || undefined" @click="finishBatch">确认完成所有填写</button>
            </view>
            <text v-if="finishError" class="conflict-text" role="alert">{{ finishError }}</text>
          </view>
        </view>
      </view>
    </template>

    <view v-if="selection.length" class="select-bar">
      <text class="select-count">已选 {{ selection.length }} 项</text>
      <view class="select-actions">
        <button class="ui-button" :disabled="moving || !canMove" @click="openPanel([...selection])">移到…</button>
        <button class="ui-button secondary" :disabled="moving || !canMove" @click="sendToPending([...selection])">移回待归类</button>
        <button v-if="selection.some((item) => isHandedOff(item) && item.review_status !== 'completed')"
          class="ui-button secondary" :disabled="withdrawing" @click="askWithdraw([...selection])">
          撤回填表（{{ selection.filter((item) => isHandedOff(item) && item.review_status !== 'completed').length }}）
        </button>
        <!--
          U07 挑着删几页。⚠️ 选中项里有已经开始填表的就暗着，并把原因写在按钮的
          `title` 上与它旁边——按钮自己解释，而不是点下去才被拒（第 13 节 ⑥）。
        -->
        <button class="ui-button danger" :disabled="!!deleteSelectedBlocked || deletingSelected"
          :title="deleteSelectedBlocked || undefined" @click="askDeleteSelected">
          删除选中（{{ selection.length }}）
        </button>
        <button class="ui-button secondary" @click="clearSelection">清空选择</button>
      </view>
      <text v-if="deleteSelectedBlocked" class="select-note">{{ deleteSelectedBlocked }}</text>
    </view>

    <view v-if="groupEdit" class="overlay" @click.self="groupEdit = null">
      <view class="ui-card sheet">
        <text class="sheet-title">
          {{ groupEdit.single
            ? `修改「${groupEdit.items[0].original_name} ${cardLocation(groupEdit.items[0])}」的商家`
            : `修改这 ${groupEdit.items.length} 项的${groupEdit.kind === 'date' ? '日期' : '商家'}` }}
        </text>
        <text class="muted">
          {{ groupEdit.single
            ? '只改这一张；它的采购日期不动。改完它会落到那一天的这家商家下面。'
            : '系统建议尚未写成人工决定；这里的修改会应用到这一组的所有内容。' }}
        </text>
        <view v-if="groupEdit.choices.length" class="choices">
          <button v-for="name in groupEdit.choices" :key="name" class="choice"
            :class="{ active: groupEdit.value === name }" @click="groupEdit.value = name">{{ name }}</button>
        </view>
        <DateFieldInput v-if="groupEdit.kind === 'date'" v-model="groupEdit.value" label="新日期" />
        <input v-else v-model="groupEdit.value" class="ui-input" placeholder="商家名称" aria-label="新商家名称" />
        <view class="sheet-actions">
          <button class="ui-button" @click="saveGroupEdit">保存</button>
          <button class="ui-button secondary" @click="groupEdit = null">取消</button>
        </view>
      </view>
    </view>

    <view v-if="sourceClash" class="overlay" @click.self="sourceClash = null">
      <view class="ui-card sheet" role="dialog" aria-modal="true" aria-label="这些内容已经有商家">
        <text class="sheet-title">这 {{ sourceClash.items.length }} 项已经有商家</text>
        <text class="muted">
          放进「{{ sourceClash.target }}」会把它们的商家改成「{{ sourceClash.target }}」。
          现在读到的是：{{ sourceClash.names.join('、') }}。
        </text>
        <text class="muted">只改日期的话，它们会在那一天下面自成一组，商家保持不变。</text>
        <view class="sheet-actions">
          <button class="ui-button" :disabled="moving" @click="resolveSourceClash(true)">只改日期，保留原商家</button>
          <button class="ui-button secondary" :disabled="moving" @click="resolveSourceClash(false)">
            改成「{{ sourceClash.target }}」
          </button>
          <button class="ui-button ghost" @click="sourceClash = null">取消</button>
        </view>
      </view>
    </view>

    <view v-if="withdrawAsk" class="overlay" @click.self="closeWithdraw">
      <view v-if="withdrawResult" class="ui-card sheet" role="dialog" aria-modal="true" aria-label="撤回填表的结果">
        <text class="sheet-title">{{ withdrawResult.ok ? '已撤回填表' : '撤回没有成功' }}</text>
        <text :class="withdrawResult.ok ? 'muted' : 'conflict-text'" role="status">{{ withdrawResult.text }}</text>
        <view class="sheet-actions"><button class="ui-button" @click="closeWithdraw">知道了</button></view>
      </view>
      <view v-else class="ui-card sheet" role="dialog" aria-modal="true" aria-label="撤回填表">
        <text class="sheet-title">撤回这 {{ withdrawAsk.length }} 项的填表？</text>
        <text class="muted">
          回到待填表状态会清空这{{ withdrawAsk.length > 1 ? '些' : '张' }}单据已经填写的数据，是否继续？
        </text>
        <text class="muted">
          日期和商家会保留，内容回到分类好、还没开始填的状态；要连分类一起清掉，撤回后再用「移回待归类」。
          同一张草稿里的其它页会一起撤回。
        </text>
        <view class="sheet-actions">
          <button class="ui-button" :disabled="withdrawing" @click="confirmWithdraw">继续，清空填写数据</button>
          <button class="ui-button secondary" :disabled="withdrawing" @click="closeWithdraw">取消</button>
        </view>
      </view>
    </view>

    <view v-if="refillAsk" class="overlay" @click.self="closeRefill">
      <view class="ui-card sheet" role="dialog" aria-modal="true" aria-label="重新填写">
        <text class="sheet-title">重新填写这张单据？</text>
        <text class="muted">确认清空数据，重新填写吗？</text>
        <text class="muted">
          这张单据已经完成。清空之后它填过的行没有了，已经入账的采购记录会一并撤销，价格历史里不再计入；
          日期和商家保留，同一张单据里的其它页一起重来。
        </text>
        <text v-if="refillError" class="conflict-text" role="alert">{{ refillError }}</text>
        <view class="sheet-actions">
          <button class="ui-button" :disabled="refilling" @click="confirmRefill">
            {{ refilling ? '正在清空…' : '继续，清空并重新填写' }}
          </button>
          <button class="ui-button secondary" :disabled="refilling" @click="closeRefill">取消</button>
        </view>
      </view>
    </view>

    <view v-if="dateToDelete" class="overlay" @click.self="dateToDelete = null">
      <view class="ui-card sheet" role="dialog" aria-modal="true" aria-label="删除日期类别">
        <text class="sheet-title">删除 {{ monthDayLabel(dateToDelete) }} 类别？</text>
        <text class="muted">这个日期类别为空，删除后将不再显示。</text>
        <view class="sheet-actions">
          <button class="ui-button" :disabled="dateBusy" @click="removeDateGroup">删除类别</button>
          <button class="ui-button secondary" @click="dateToDelete = null">取消</button>
        </view>
      </view>
    </view>

    <view v-if="foodIntakeOpen && batch" class="overlay" @click.self="foodIntakeOpen = false">
      <view class="ui-card sheet wide food-intake-sheet" role="dialog" aria-modal="true" aria-label="入库前确认食材">
        <FoodItemIntakePage :batch-id="batch.id" @back="foodIntakeOpen = false" @booked="refresh()" />
      </view>
    </view>

    <view v-if="cardMenu" class="overlay" @click.self="cardMenu = null">
      <view class="ui-card sheet">
        <text class="sheet-title">{{ cardMenu.original_name }}</text>
        <text class="muted">{{ cardLocation(cardMenu) }}</text>
        <button class="ui-button secondary" @click="menuPreview">看原件</button>
        <template v-if="isHandedOff(cardMenu)">
          <!-- 有草稿的卡片只有两条路：回到那张草稿，或者撤回填表。撤回填表 2026-11-24
               起是卡片上的红按钮（第 13 节 ②），这里不再重复一遍；已完成的「重新填写」
               同理只在卡片上（第 20 节），菜单里只留看那张单据。 -->
          <button class="ui-button" @click="resumeForm(cardMenu)">
            {{ cardMenu.review_status === 'completed' ? '查看单据' : '继续填表' }}
          </button>
        </template>
        <template v-else>
          <button class="ui-button" :disabled="!canMove" @click="menuPanel">把这一张移到…</button>
          <button class="ui-button secondary" :disabled="!canMove" @click="menuPending">移回待归类</button>
          <!-- U01a（导师第 8 条）：废油回收单、外卖平台出餐单一下归档，不用删掉、
               也不用一行行写跳过原因。⚠️ 它不是红的——归档不丢任何东西。 -->
          <button class="ui-button secondary" :disabled="!canMove || archiveBusy"
            @click="setNotPurchase(cardMenu, true)">这不是进货单</button>
        </template>
        <button class="ui-button secondary" @click="menuToggle">
          {{ selectedIds.has(cardMenu.id) ? '取消选中' : '选中这一张' }}
        </button>
        <button class="ui-button danger" :disabled="!canMove && cardMenu.review_invoice_id === null"
          @click="menuDelete">删除</button>
        <button class="ui-button ghost" @click="cardMenu = null">关闭</button>
      </view>
    </view>

    <view v-if="deleteAsk" class="overlay" @click.self="closeDelete">
      <view class="ui-card sheet" role="dialog" aria-modal="true" aria-label="删除本张单据">
        <text class="sheet-title">删除{{ deleteAsk.review_invoice_id !== null ? '本张单据' : '这一张内容' }}？</text>
        <text class="muted">{{ deleteAsk.original_name }} · {{ cardLocation(deleteAsk) }}</text>
        <text v-if="deleteLoading" class="muted">正在核对单据和入账记录…</text>
        <template v-else-if="deleteAsk.review_invoice_id !== null && deleteInvoice">
          <text class="muted">这张单据填过的内容会清空，关联的 {{ deleteInvoice.intake_sources.length }} 项内容会从整理页一起移除。</text>
          <text v-if="deleteInvoice.lines.some((line) => line.status === 'confirmed')" class="conflict-text">
            已入账的 {{ deleteInvoice.lines.filter((line) => line.status === 'confirmed').length }} 行采购记录会作废，不再计入价格统计；修改历史保留。
          </text>
        </template>
        <text v-else-if="deleteAsk.review_invoice_id === null" class="muted">这张内容及其分类、识别建议会从整理页移除。若它是文件的最后一项，重新上传该文件会从头开始。</text>
        <text v-if="deleteError" class="conflict-text" role="alert">{{ deleteError }}</text>
        <view class="sheet-actions">
          <button class="ui-button danger" :disabled="deleting || deleteLoading || (deleteAsk.review_invoice_id !== null && !deleteInvoice)"
            @click="confirmDelete">{{ deleting ? '正在删除…' : '确认删除' }}</button>
          <button class="ui-button secondary" :disabled="deleting" @click="closeDelete">取消</button>
        </view>
      </view>
    </view>

    <view v-if="deleteSelectedAsk" class="overlay" @click.self="closeDeleteSelected">
      <view class="ui-card sheet" role="dialog" aria-modal="true" aria-label="删除选中的内容">
        <text class="sheet-title">删除选中的 {{ deleteSelectedAsk.length }} 项？</text>
        <text class="muted">这几页/行的分类与识别建议会一起删掉，不能反悔；要恢复只能重新上传那份文件，之前做过的分类不会回来。</text>
        <text class="muted">原件还留着，别的上传任务不受影响。</text>
        <text v-if="deleteSelectedError" class="conflict-text" role="alert">{{ deleteSelectedError }}</text>
        <view class="sheet-actions">
          <button class="ui-button danger" :disabled="deletingSelected" @click="confirmDeleteSelected">
            {{ deletingSelected ? '正在删除…' : '确认删除' }}
          </button>
          <button class="ui-button secondary" :disabled="deletingSelected" @click="closeDeleteSelected">取消</button>
        </view>
      </view>
    </view>

    <view v-if="panel" class="overlay" @click.self="panel = null">
      <view class="ui-card sheet wide">
        <text class="sheet-title">把 {{ panel.items.length }} 项移到</text>
        <text class="field-label">采购日期</text>
        <view class="choices">
          <button v-for="section in board.dated" :key="section.purchaseDate" class="choice"
            :class="{ active: panel.dateMode === 'pick' && panel.date === section.purchaseDate }"
            @click="pickPanelDate(section.purchaseDate)">
            {{ monthDayLabel(section.purchaseDate) }}
          </button>
          <button class="choice" :class="{ active: panel.dateMode === 'type' }" @click="panel.dateMode = 'type'">
            其它日期
          </button>
        </view>
        <DateFieldInput v-if="panel.dateMode === 'type'" v-model="panel.typedDate" label="采购日期" />
        <text class="field-label">商家</text>
        <view class="choices">
          <button class="choice" :class="{ active: panel.sourceMode === 'unknown' }" @click="pickPanelSource('unknown')">
            商家待定（只定日期）
          </button>
          <button v-for="name in knownSources" :key="name" class="choice"
            :class="{ active: panel.sourceMode === 'pick' && panel.source === name }"
            @click="pickPanelSource('pick', name)">{{ name }}</button>
          <button class="choice" :class="{ active: panel.sourceMode === 'new' }" @click="pickPanelSource('new')">
            新的商家
          </button>
        </view>
        <input v-if="panel.sourceMode === 'new'" v-model="panel.typedSource" class="ui-input" placeholder="纸面上的商家名"
          aria-label="商家名" />
        <text v-if="panelProblem" class="warn-text">{{ panelProblem }}</text>
        <view class="sheet-actions">
          <button class="ui-button" :disabled="!!panelProblem || moving" @click="submitPanel">确定移动</button>
          <button class="ui-button secondary" @click="panel = null">取消</button>
        </view>
      </view>
    </view>

    <view v-if="preview" class="overlay" @click.self="preview = null">
      <view class="ui-card preview-card">
        <view class="preview-head">
          <view class="preview-text">
            <text class="sheet-title">{{ preview.original_name }} · {{ cardLocation(preview) }}</text>
            <text v-if="preview.decided_purchase_date || preview.decided_source_name" class="muted">
              已确认：{{ preview.decided_purchase_date ? monthDayLabel(preview.decided_purchase_date) : '日期待定' }}
              / {{ preview.decided_source_name ?? '商家待定' }}
            </text>
            <text v-for="chip in suggestionsOf(preview)" :key="chip.id" class="muted">
              建议 {{ chip.text }} · {{ chip.basis }}（未确认）
            </text>
            <text v-if="recognitionNote(preview)" class="muted">{{ recognitionNote(preview) }}</text>
          </view>
          <button class="ui-button secondary" @click="preview = null">关闭</button>
        </view>
        <OriginalDocumentViewer class="preview-viewer" :files="[]" :sources="previewSource" eyebrow="批次原件"
          :is-fake="preview.recognition.is_fake === true" :focus="null" :visible="true" />
      </view>
    </view>

    <!--
      补填面板。盖住板子是故意的：手里这一张纸填完才看得清下一张（2026-12-02）。
      后台还在读别的页，所以这里只管「这一张读不出来的」，不打断识别。

      ⚠️ 这一页上**只有两样东西**：原图，和下面要填的那一格（2026-12-02 反馈）。
      原来还有文件名、页号、识别失败原因、「商家已读出」、一句「填好的值算人工
      已确认」，加上查看器自己那一排（文件名、第几页、上一页/下一页、缩放、下载）
      ——十来行字围着一个空格子，人反而不知道自己要干什么。要填什么写在最上面
      一行，大字；其余全部拿掉，查看器的头和工具条用 CSS 收起来。
    -->
    <!-- ⚠️ `!busy`：遮罩和这张面板**永不同时在屏幕上**（2026-12-02 实际遇到过——
         识别的转圈盖在正要填的日期格子上）。遮罩起来时它暂时让位，遮罩撤走后
         自己回来，填了一半的值也还在。 -->
    <view v-if="fixShown && fixCurrent && !busy" class="overlay" @click.self="closeFix">
      <view class="ui-card fix-card" role="dialog" aria-modal="true" :aria-label="fixAsk">
        <view class="fix-head">
          <!-- 队列是竖着排的，手里永远是最上面那一张，所以只说「还剩几张」。
               自己从卡片上点进来的那一张不排队，这里改说它是哪一页。 -->
          <text class="muted fix-count">{{ fixPick
            ? `${fixPick.item.original_name} ${cardLocation(fixPick.item)}`
            : `还有 ${fixQueue.length} 张要补` }}</text>
        </view>
        <OriginalDocumentViewer class="fix-viewer" :files="[]" :sources="fixSource" eyebrow="批次原件"
          :is-fake="fixCurrent.recognition.is_fake === true" :focus="null" :visible="true" />
        <!-- 这行大字挨着格子，不在页顶（2026-12-02 反馈）：要填什么和在哪儿填是
             同一件事，隔着一整张原图就又要人自己把两头连起来。 -->
        <text class="fix-ask">{{ fixAsk }}</text>
        <view class="fix-fill">
          <DateFieldInput v-if="fixMissing.includes('purchase_date')" class="fix-date"
            v-model="fixDraft.date" label="采购日期" :disabled="fixSaving" />
          <input v-if="fixMissing.includes('source_name')" v-model="fixDraft.source"
            class="ui-input fix-source" placeholder="商家名称" aria-label="商家名称" :disabled="fixSaving" />
          <button class="ui-button fix-save" :disabled="!fixReady || fixSaving || moving" @click="saveFix">
            {{ fixSaving ? '正在保存…' : !fixPick && fixQueue.length > 1 ? '保存并看下一张' : '保存' }}
          </button>
        </view>
        <!-- 商家靠点的比打字快，所以这几个名字留着；只在真缺商家时出现。 -->
        <view v-if="fixMissing.includes('source_name') && fixChoices.length" class="choices fix-choices">
          <button v-for="name in fixChoices" :key="name" class="choice"
            :class="{ active: sameSource(fixDraft.source, name) }"
            @click="fixDraft.source = name">{{ name }}</button>
        </view>
        <!-- 归档失败时错误要写在这张面板上：那一折（`archived-card`）此刻在遮罩底下。 -->
        <text v-if="archiveError" class="conflict-text fix-archive-error" role="alert">{{ archiveError }}</text>
        <!-- 自己挑的那一张没有队列可跳，所以只给一个「取消」。
             「这张不是进货单」靠右：左边两个是「这张先放着」，它是**对这张纸的决定**。 -->
        <view class="fix-later">
          <button v-if="!fixPick" class="ui-button secondary" :disabled="fixSaving" @click="skipFix">这张先跳过</button>
          <button class="ui-button ghost" :disabled="fixSaving" @click="closeFix">
            {{ fixPick ? '取消' : '先不补了' }}
          </button>
          <button class="ui-button warning fix-archive" :disabled="fixSaving || archiveBusy" @click="archiveFix">
            {{ archiveBusy ? '正在归档…' : '这张不是进货单' }}
          </button>
        </view>
      </view>
    </view>

    <view v-if="dragging" class="drag-ghost" :style="{ left: `${dragging.x}px`, top: `${dragging.y}px` }">
      <text>{{ hoverKey === CREATE_DROP_KEY ? '松手填写日期和商家' : `${dragging.count} 项` }}</text>
    </view>

    <!-- 识别一页十几秒，这段时间里右边的分组自己在变。整页先停住，转着的那圈和
         「已读取 N 项」说明它在做什么。**没有百分比**：后端给的是一项一项的结果，
         拿它编一条进度条就是编数字（同 F05 识别任务卡的口径）。 -->
    <view v-if="busy" class="overlay busy" role="status" aria-live="polite" aria-busy="true"
      aria-label="正在自动分类">
      <view class="ui-card busy-card">
        <view class="spinner" aria-hidden="true"><view class="ring"></view></view>
        <text class="sheet-title">{{ splitting ? '正在拆分文件' : '正在自动分类' }}</text>
        <text class="muted">
          {{ splitting
            ? '文件还在按页切开，切完就接着读日期和商家。'
            : `正在同时读 ${RECOGNIZE_CHUNK} 页的日期和商家，扫描页通常一页十几秒。` }}
        </text>
      </view>
    </view>
  </view>
</template>

<style scoped>
.organizer { display: flex; flex-direction: column; gap: 12px; padding-bottom: 96px; }
.head { display: flex; flex-direction: column; gap: 10px; padding: 20px; }
.title-row { position: relative; display: flex; align-items: center; gap: 6px; }
.title { font-size: 21px; font-weight: 700; }
/* 「▾」挨着标题：它说的是「这一批还能怎么看」，不是一个动作。 */
.view-switch { position: relative; display: flex; align-items: center; }
.caret { width: 36px; min-height: 36px; margin: 0; padding: 0; border: 0; background: transparent; color: var(--green); font-size: 16px; line-height: 1; cursor: pointer; }
.caret::after { border: 0; }
.view-menu { position: absolute; top: calc(100% + 4px); left: 0; z-index: 8; min-width: 160px; padding: 6px; border: 1px solid var(--line); border-radius: 8px; background: #fff; box-shadow: 0 10px 28px #173b2e20; }
.view-menu .ui-button { width: 100%; margin: 0; text-align: left; }
.muted { color: var(--muted); font-size: 13px; line-height: 1.6; }
.counts { font-size: 13px; font-weight: 650; }
.actions { display: flex; flex-wrap: wrap; gap: 10px; }
.warn-text { color: var(--warning); font-size: 13px; }
.notice { display: flex; flex-direction: column; gap: 8px; padding: 14px 18px; }
.notice-title { font-weight: 650; }
.notice.undo { flex-direction: row; align-items: center; justify-content: space-between; gap: 12px; border-color: var(--green); background: #f3f8f3; }
.notice.conflict { border-color: var(--error); }
.conflict-text { color: var(--error); font-size: 14px; line-height: 1.6; }
.ui-button.danger { border-color: var(--error); background: var(--error); color: #fff; }
.ui-button.danger:active { background: #812f25; }
/* 归档是**可撤销**的，所以用警示黄而不是 `.danger` 的红——红留给真会清空东西的那几个。 */
.ui-button.warning { border-color: var(--warning); background: var(--warning); color: #fff; }
.ui-button.warning:active { background: #8a3f07; }
.notice-line { padding: 0 4px; }
.empty { display: flex; flex-direction: column; align-items: flex-start; gap: 10px; padding: 20px; }
.empty-drop { min-height: 180px; }
.empty-inline { padding: 8px 0; color: var(--muted); font-size: 13px; line-height: 1.6; }
.layout { display: grid; grid-template-columns: minmax(300px, 360px) 1fr; gap: 12px; align-items: start; }
.layout.narrow { grid-template-columns: 1fr; }
.column { min-width: 0; }
.pending { position: sticky; top: 12px; max-height: calc(100vh - 24px); overflow-y: auto; display: flex; flex-direction: column; gap: 10px; padding: 16px; }
.column-head { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 8px; }
.pending-head-actions { display: flex; flex-wrap: wrap; align-items: center; gap: 4px; }
.collapsed-sticker { align-self: flex-start; min-height: 44px; margin: 0; padding: 10px 16px; border: 1px solid var(--green); border-radius: 9px; background: #eef6ef; color: var(--green); font-size: 14px; font-weight: 700; cursor: pointer; }
.collapsed-sticker::after { border: 0; }
.sticker-grip { min-height: 44px; display: flex; align-items: center; padding: 6px 10px; border: 1px dashed var(--green); border-radius: 8px; color: var(--green); font-size: 12px; font-weight: 650; cursor: grab; touch-action: none; user-select: none; }
.section-title { font-size: 16px; font-weight: 650; }
.hint { font-size: 12px; }
.cards { display: flex; flex-direction: column; gap: 8px; }
.groups { display: flex; flex-direction: column; gap: 12px; }
.section { display: flex; flex-direction: column; gap: 8px; padding: 14px 16px; }
.section-head { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 10px; padding: 8px; border: 1px dashed transparent; border-radius: 8px; }
.section-title-wrap { min-width: 0; display: flex; flex-direction: column; gap: 2px; }
.date-label { font-size: 18px; font-weight: 700; }
.group { display: flex; flex-direction: column; gap: 8px; padding: 10px; border: 1px solid var(--line); border-radius: 8px; }
.group-head { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 8px; }
.group-name { font-size: 15px; font-weight: 650; overflow-wrap: anywhere; }
.group-name.unknown { color: var(--warning); }
.group-actions { display: flex; flex-wrap: wrap; gap: 8px; }
.ui-button.small { min-height: 44px; padding: 6px 10px; font-size: 13px; font-weight: 500; }
/* A drop zone only announces itself while something is being dragged. */
.droppable { border: 1px dashed var(--green); background: #f6faf6; }
.over { border: 2px solid var(--green); background: #e6f1e9; }
.finish { display: flex; flex-direction: column; gap: 8px; }
.finish-row { display: flex; flex-wrap: wrap; align-items: center; justify-content: flex-end; gap: 12px; }
.finish-note { flex: 1 1 220px; text-align: right; }
/* U01a 的「已归档」那一折。灰调，不抢收口按钮的注意力——它是一摞处理完的纸。
   ⚠️ `.ui-card` 自己不带 padding（`tokens.css`），每处自己给：漏了这一行，
   标题和文件名就直接贴在卡片边框上。值与 `.notice` 取齐。 */
.archived { gap: 8px; padding: 14px 18px; }
/* U03 的入口与那一页。整批一页，所以它和收口按钮在同一列上。 */
.food-intake-entry { display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap; }
.food-intake-sheet { max-height: 86vh; overflow: auto; padding: 0; }
.archived-head { display: flex; align-items: center; justify-content: space-between; gap: 10px; }
.archived-title { font-size: 15px; font-weight: 600; }
.archived-rows { display: flex; flex-direction: column; gap: 8px; margin-top: 6px; }
.archived-row { display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap; padding: 8px 0; border-top: 1px solid var(--line); }
.archived-name { font-size: 14px; overflow-wrap: anywhere; }
.archived-actions { display: flex; gap: 8px; flex-wrap: wrap; }
.select-bar { position: fixed; left: 0; right: 0; bottom: 0; z-index: 12; display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 10px; padding: 12px 20px calc(12px + env(safe-area-inset-bottom)); border-top: 1px solid var(--line); background: #fff; }
.select-count { font-size: 15px; font-weight: 650; }
.select-actions { display: flex; flex-wrap: wrap; gap: 8px; }
/* 暗着的那个「删除选中」把原因写在这里，而不是等人点下去才说。 */
.select-note { flex: 1 1 100%; color: var(--muted); font-size: 13px; line-height: 1.5; }
@media (max-width: 899px), (max-width: 1199px) and (orientation: portrait), (max-width: 1199px) and (pointer: coarse) {
  .select-bar { bottom: calc(66px + env(safe-area-inset-bottom)); padding-bottom: 12px; }
}
.overlay { position: fixed; inset: 0; z-index: 20; display: flex; align-items: center; justify-content: center; padding: 16px; background: var(--dialog-scrim); }
.sheet { width: min(100%, 420px); max-height: 86vh; overflow-y: auto; display: flex; flex-direction: column; gap: 10px; padding: 20px; }
.sheet.wide { width: min(100%, 520px); }
.sheet-title { font-size: 16px; font-weight: 700; overflow-wrap: anywhere; }
.sheet-actions { display: flex; flex-wrap: wrap; gap: 10px; margin-top: 4px; }
.field-label { margin-top: 6px; font-size: 13px; font-weight: 650; }
.choices { display: flex; flex-wrap: wrap; gap: 8px; }
.choice { min-height: 44px; margin: 0; padding: 8px 12px; border: 1px solid var(--line); border-radius: 8px; background: #fff; color: var(--ink); font-size: 14px; cursor: pointer; }
.choice::after { border: 0; }
.choice.active { border-color: var(--green); background: #e6f1e9; font-weight: 650; }
.preview-card { width: min(100%, 980px); height: min(90vh, 900px); display: flex; flex-direction: column; gap: 8px; padding: 16px; }
.preview-head { display: flex; align-items: flex-start; justify-content: space-between; gap: 12px; }
.preview-text { min-width: 0; display: flex; flex-direction: column; gap: 4px; }
.preview-viewer { flex: 1; min-height: 0; border: 1px solid var(--line); border-radius: 8px; }
/* 补填面板：一行大字说要填什么，中间整张原图，下面那一格。没有第四样东西。 */
.fix-card { width: min(100%, 860px); height: min(88vh, 880px); display: flex; flex-direction: column; gap: 10px; padding: 16px 20px 20px; }
/* 页顶只剩这一个计数，所以它靠右站着。 */
.fix-head { display: flex; align-items: baseline; justify-content: flex-end; gap: 12px; }
/*
 * 整页唯一的说明，所以它比标题还大一号：人一眼要知道自己在干什么。
 * 它紧挨着下面那一行格子（上面留白、下面不留），两者看上去是一组。
 */
.fix-ask { margin-top: 6px; font-size: 22px; font-weight: 700; }
.fix-count { white-space: nowrap; font-weight: 650; }
.fix-viewer { flex: 1; min-height: 0; border: 1px solid var(--line); border-radius: 8px; }
/*
 * 查看器自己那一排（文件名、第几页、上一页/下一页、缩放、下载）在这里全部收起来：
 * 手里就这一页，它们回答的都不是「这张是哪一天」。⚠️ 这是**只在补填面板里**的收
 * 起，填写页与预览里那些按钮照常——所以用 :deep 作用在这一个容器上，而不是改
 * OriginalDocumentViewer 本身。
 */
.fix-viewer :deep(.viewer-head),
.fix-viewer :deep(.toolbar),
.fix-viewer :deep(.file-tabs) { display: none; }
.fix-viewer :deep(.canvas) { height: 100%; }
/* 要填的那一格和「保存」挨在一起，在原图正下方：视线从纸上落下来就是它。 */
.fix-fill { display: flex; flex-wrap: wrap; align-items: center; gap: 12px; }
.fix-date :deep(.box) { min-height: 52px; font-size: 20px; font-weight: 650; border-color: var(--green); }
.fix-date :deep(.box.year) { width: 108px; }
.fix-date :deep(.box.part) { width: 76px; }
.fix-source { flex: 1 1 220px; min-height: 52px; font-size: 18px; }
.fix-save { min-height: 52px; padding: 0 22px; font-size: 16px; }
.fix-choices { margin: 0; }
/* 「先跳过」「先不补了」退到最下面一行：它们是出口，不是这一页要做的事。 */
.fix-later { display: flex; flex-wrap: wrap; align-items: center; gap: 10px; }
/* 右下角：`margin-left: auto` 把它推到这一行的另一头，与左边两个出口分开。 */
.fix-archive { margin-left: auto; }
.fix-archive-error { padding: 0 4px; }
/* 挡住整页：z-index 要在浮动贴片（11）、底部选择栏（12）和别的浮层（20）之上。 */
.busy { z-index: 24; }
.busy-card { width: min(100%, 360px); display: flex; flex-direction: column; align-items: center; gap: 10px; padding: 24px; text-align: center; }
.spinner { width: 44px; height: 44px; }
.ring { width: 100%; height: 100%; border: 4px solid #e6f1e9; border-top-color: var(--green); border-radius: 50%; animation: organizer-spin 900ms linear infinite; }
@keyframes organizer-spin { to { transform: rotate(360deg); } }
/* 关掉动效的系统里仍要看得出它在动，但慢到不会引起不适。 */
@media (prefers-reduced-motion: reduce) { .ring { animation-duration: 2400ms; } }
.drag-ghost { position: fixed; z-index: 30; margin: 8px 0 0 8px; padding: 6px 12px; border-radius: 8px; background: var(--green); color: #fff; font-size: 13px; font-weight: 700; pointer-events: none; box-shadow: 3px 3px 0 0 rgba(23, 59, 46, .35), 6px 6px 0 0 rgba(23, 59, 46, .18); }
@media (max-width: 899px) {
  .head { padding: 16px; }
  .section { padding: 12px; }
  .group-actions { width: 100%; }
  .pending.floating-stickers { position: fixed; z-index: 11; width: min(250px, calc(100vw - 28px)); max-height: min(64vh, 580px, calc(100vh - 280px - env(safe-area-inset-bottom))); padding: 10px; background: #fffef8; border-color: var(--green); box-shadow: 0 10px 28px rgba(23, 59, 46, .22); }
  .pending.floating-stickers.dragging-origin { opacity: .55; }
  .floating-stickers .hint { display: none; }
  .floating-stickers .column-head { position: sticky; top: -10px; z-index: 1; padding: 5px 0; background: #fffef8; }
  .floating-stickers .section-title { font-size: 14px; }
  .floating-stickers .pending-head-actions { width: 100%; justify-content: space-between; }
  .floating-stickers .pending-head-actions .ui-button { min-height: 40px; }
}
</style>
