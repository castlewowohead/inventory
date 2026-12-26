<script setup lang="ts">
/**
 * 按日期和供应商整理（M10）：左边待整理卡片，右边「日期 → 供应商」目标组。
 *
 * 这一页只做组装。真正的三件事各自住在 `organizer/` 下：
 *
 * - `useBoard`：这一批、分组、每组的卡片、展开状态（含手动收起过的那几组）和勾选，
 *   以及整页的枢纽 `refresh()`；
 * - `useBoardMoves`：那一条 `/moves` 命令、撤销、`request_key` 重试、409 处理，
 *   以及「放进别人家的组」要先问一句；
 * - `useRecognition`：识别循环与 `RECOGNIZE_CHUNK`，加上读不出日期/供应商时的补填队列。
 *
 * 留在这个文件里的是「板子以外的那些界面」：原件预览、更多菜单、删除与撤回的几张
 * 对话框、「移到…」面板、拖拽，以及窄屏那张浮动贴片。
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
 * ### Handing a card to review
 *
 * 整理 ends here; 填写 and 逐行确认 do not live on this page. 卡片上的「开始填表」
 * posts the M08 command for **that one card** (2026-12-13：整批勾选一次填好几张
 * 那条路已撤下). A handed-off content stops accepting moves; the card says so
 * instead of waiting for the server's 409.
 *
 * Dragging is the desktop shortcut only. Every move is reachable by keyboard
 * and by single taps, which is what makes the narrow layout and W3C G219 work.
 *
 * ### What the board is, and is not
 *
 * The right-hand side is a read-only projection of paper candidates plus human
 * edits. A same-file unambiguous date can disambiguate the other pages. Group
 * labels show the suggestion count; nothing is written as a human decision
 * until the person edits the group or starts a form from a card.
 */
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import {
  ApiError, deleteIntakeItem, deleteIntakeItems, errorMessage, getInvoice, startIntakeForms,
  voidInvoice, withdrawIntakeForms, refillIntakeForm,
  type IntakeItem, type IntakeSource, type Invoice
} from '../../shared/api'
import { createDialogFocus } from '../../shared/platform/dialogFocus'
import { isNarrowViewport, watchViewport } from '../../shared/platform/viewport'
import { attachFloatingHandle, boardDragSupported, cancelBoardDrag, startBoardDrag } from '../../shared/platform/dragBoard'
import DateFieldInput from './DateFieldInput.vue'
import OriginalDocumentViewer from './OriginalDocumentViewer.vue'
import BoardCards from './organizer/BoardCards.vue'
import BoardDateSection from './organizer/BoardDateSection.vue'
import { PENDING, useBoard } from './organizer/useBoard'
import { PENDING_ZONE, useBoardMoves } from './organizer/useBoardMoves'
import { RECOGNIZE_CHUNK, useRecognition } from './organizer/useRecognition'
import type { CardActions } from './organizer/types'
import {
  bucketKey, cardLocation, dropKey, fullDateLabel, handoffProblem, isHandedOff, isIsoDate,
  monthDayLabel, parseDropKey, recognitionNote, sameSource, suggestionsOf, type DropZone
} from './intakeBoard'
import { t } from '../../shared/i18n'

/**
 * `autoRecognize` 是上传页「开始/继续填表」按下的那一次：每按一次加一，整理页一打开
 * 就自己开始识别（2026-12-02 反馈）。它是计数而不是布尔，因为同一个批次可能在
 * 上传页和整理页之间来回走好几趟，布尔说不出「这是新的一次请求」。
 */
const props = withDefaults(defineProps<{ batchId?: number | null; active?: boolean; autoRecognize?: number }>(), { batchId: null, active: true, autoRecognize: 0 })
/**
 * 2026-12-13：`review` 只送**一张**单据。整批勾选一次填好几张那条路已经撤下，
 * 填表一次只开一张（卡片上的「开始填表」）。
 */
const emit = defineEmits<{
  upload: []; opened: [id: number]; review: [invoiceId: number]; finished: []
}>()

const boardState = useBoard({
  batchId: () => props.batchId,
  onOpened: (id) => emit('opened', id),
  onFinished: () => emit('finished')
})
const moves = useBoardMoves(boardState)
const recognition = useRecognition(boardState, moves, () => props.autoRecognize)
// 刷新板子时补填队列跟着重算；`boot` 读完这一批之后才看要不要自动识别。
boardState.onRefresh(recognition.reloadFixQueue)
boardState.onBoot(recognition.autoRecognizeIfAsked)

const {
  batch, buckets, expanded, selection, loading, error, conflict, notice,
  archived, archivedOpen, archiveBusy, archiveError, failedCount, failedCountError,
  finishing, finishError, newDate, dateBusy, dateToDelete,
  board, canMove, selectedIds, pendingBucket, contentTotal, groupedTotal, suggestedTotal,
  knownSources, unsettledFiles, itemCount, finishBlocked, deleteSelectedBlocked,
  isExpanded, toggleExpanded, loadBucket, refresh, boot, reset,
  setNotPurchase, finishBatch, addDateGroup, removeDateGroup,
  toggle, selectAllPending, clearSelection
} = boardState
const {
  moving, lastMove, failed, sourceClash, groupEdit, loadingGroupEdit,
  nextRequestKey, dispatchMove, resolveSourceClash, retryFailedMove, undoLast,
  moveSelected, sendToPending: dispatchToPending, confirmSuggestedDate, openGroupEdit, saveGroupEdit
} = moves
const {
  processing, recognizing, splitting, recognizedCount, busy,
  fixQueue, fixOpen, fixDraft, fixSaving, fixPick,
  fixCurrent, fixMissing, fixShown, fixAsk, fixReady, fixChoices,
  process, recognize, openFix, closeFix, skipFix, saveFix
} = recognition

/** Dropping into the empty right column opens the existing date/source form. */
const CREATE_DROP_KEY = JSON.stringify(['create-group'])

const preview = ref<IntakeItem | null>(null)
const cardMenu = ref<IntakeItem | null>(null)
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
  step: 'date' | 'source'
  showOtherSources: boolean
  /** `pick` uses a date already on the board, `type` the typed one. */
  dateMode: 'pick' | 'type'
  date: string
  typedDate: string
  /** `unknown` = 供应商待填: the move then writes only the date. */
  sourceMode: 'unknown' | 'pick' | 'new' | null
  source: string
  typedSource: string
}
const panel = ref<MovePanel | null>(null)
const showNewDate = ref(false)
async function createDateAndClose() {
  await addDateGroup()
  if (!newDate.value && !error.value) showNewDate.value = false
}
function cancelNewDate() {
  newDate.value = ''
  showNewDate.value = false
}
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
const narrow = ref(isNarrowViewport())
const stickerOpen = ref(true)
const pendingPanelKey = (batchId: number) => `inventory:organizer:${batchId}:pending-open`
function setStickerOpen(open: boolean) {
  stickerOpen.value = open
  if (!batch.value) return
  try { uni.setStorageSync(pendingPanelKey(batch.value.id), open) } catch { /* Storage is optional. */ }
}
const stickerPosition = ref({ left: 12, top: 176 })
const stickerGrip = ref<unknown>(null)
const stickerPanel = ref<unknown>(null)
const dragging = ref<{ count: number; x: number; y: number } | null>(null)
const hoverKey = ref<string | null>(null)
const canDrag = boardDragSupported()

let dragItems: IntakeItem[] = []
let stopViewport = () => {}
let detachSticker = () => {}
let poll: ReturnType<typeof setInterval> | null = null

const closeCardMenu = () => { cardMenu.value = null }
const archiveItem = (item: IntakeItem, archive: boolean) =>
  setNotPurchase(item, archive, closeCardMenu)

// --- 送入审核（M08 的命令，闭环的下一步） -----------------------------------

/**
 * Why this one card cannot start a form by itself, or `''`.
 *
 * 单张不看别处的勾选：它要的只是这张卡片**当前所在的组**已经有日期和供应商。
 */
function startProblem(item: IntakeItem, purchaseDate: string | null, sourceName: string | null): string {
  if (!canMove.value) return t('invoices.organizer.startBlockedClosed')
  if (purchaseDate === null && sourceName === null) return t('invoices.organizer.startBlockedBoth')
  if (purchaseDate === null) return t('invoices.organizer.startBlockedDate')
  if (sourceName === null) return t('invoices.organizer.startBlockedSource')
  return handoffProblem([item], true)
}

/**
 * 卡片上的「开始填表」：**唯一**一条进填写页的路（2026-12-13）。
 * 只送这一张，不动用户已经勾上的其它内容。
 */
async function startOne(item: IntakeItem, purchaseDate: string | null, sourceName: string | null) {
  if (!batch.value || handing.value || moving.value) return
  const problem = startProblem(item, purchaseDate, sourceName)
  if (problem) { conflict.value = problem; return }
  handing.value = true
  notice.value = ''
  try {
    const result = await startIntakeForms(
      batch.value.id, [{ id: item.id, version: item.version }],
      { purchase_date: purchaseDate!, source_name: sourceName! })
    conflict.value = ''
    error.value = ''
    lastMove.value = null
    selection.value = selection.value.filter((picked) => picked.id !== item.id)
    notice.value = result.created
      ? t('invoices.organizer.draftReadyOne')
      : t('invoices.organizer.draftReadyMany')
    await refresh()
    // 一张卡片对一张单据；拿不到 id 就留在整理页，别把人送去空页。
    if (result.invoice_ids.length) emit('review', result.invoice_ids[0])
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
  closeCardMenu()
  if (item.review_invoice_id === null) {
    conflict.value = t('invoices.organizer.draftMissing')
    return
  }
  emit('review', item.review_invoice_id)
}

/** Asks first: withdrawing throws away what was typed into that draft. */
function askWithdraw(items: IntakeItem[]) {
  closeCardMenu()
  const editing = items.filter((item) => isHandedOff(item) && item.review_status !== 'completed')
  if (!editing.length) {
    conflict.value = items.some(isHandedOff)
      ? t('invoices.organizer.withdrawNothingDone')
      : t('invoices.organizer.withdrawNothing')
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
    const done = t('invoices.organizer.withdrawDone', {
      n: result.item_ids.length, lines: result.cleared_lines
    })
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
    notice.value = t('invoices.organizer.deleteManyDone', { n: result.item_ids.length })
      + (result.removed_file_count
        ? t('invoices.organizer.deleteManyDoneFiles', { n: result.removed_file_count })
        : t('invoices.organizer.deleteManyDoneEnd'))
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
  closeCardMenu()
  if (item.review_status !== 'completed') {
    conflict.value = t('invoices.organizer.refillNotDone')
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
    emit('review', result.invoice_id)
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
  closeCardMenu()
  panel.value = {
    items, step: 'date', showOtherSources: false,
    dateMode: 'pick', date: '', typedDate: '', sourceMode: null, source: '', typedSource: ''
  }
}

function panelDate(): string | null {
  const open = panel.value
  if (!open) return null
  const chosen = open.dateMode === 'type' ? open.typedDate.trim() : open.date
  return isIsoDate(chosen) ? chosen : null
}

/** `null` means 供应商待填 — a deliberate choice, not a missing answer. */
function panelSource(): string | null {
  const open = panel.value
  if (!open || open.sourceMode === 'unknown') return null
  const name = open.sourceMode === 'new' ? open.typedSource.trim() : open.source
  return name.length ? name : null
}

const panelProblem = computed(() => {
  const open = panel.value
  if (!open) return ''
  if (open.dateMode === 'pick' && !open.date) return t('invoices.organizer.panelNeedDate')
  if (!panelDate()) return t('invoices.organizer.panelBadDate')
  if (open.step === 'date') return ''
  if (open.sourceMode === null) return t('invoices.organizer.panelNeedSource')
  if (open.sourceMode === 'new' && !open.typedSource.trim()) return t('invoices.organizer.panelNeedSourceName')
  if (open.sourceMode === 'pick' && !open.source) return t('invoices.organizer.panelPickOneSource')
  return ''
})

const panelSourcesForDate = computed(() => {
  const date = panelDate()
  return board.value.dated.find((section) => section.purchaseDate === date)?.groups
    .map((group) => group.sourceName).filter((name): name is string => !!name) ?? []
})
const panelOtherSources = computed(() =>
  knownSources.value.filter((name) => !panelSourcesForDate.value.some((onDate) => sameSource(onDate, name))))

function pickPanelDate(value: string) {
  if (!panel.value) return
  panel.value.dateMode = 'pick'
  panel.value.date = value
  panel.value.step = 'source'
  panel.value.sourceMode = null
  panel.value.source = ''
  panel.value.showOtherSources = false
}

function nextPanelStep() {
  if (panel.value && panelDate()) {
    panel.value.step = 'source'
    panel.value.sourceMode = null
    panel.value.source = ''
    panel.value.showOtherSources = false
  }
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

function sendToPending(items: IntakeItem[]) {
  closeCardMenu()
  dispatchToPending(items)
}

function openPreview(item: IntakeItem) {
  closeCardMenu()
  preview.value = item
}

/** 卡片菜单上的「改日期 / 改供应商」先把菜单收掉，再弹补填那张面板。 */
function editDateOf(item: IntakeItem) {
  closeCardMenu()
  recognition.openDateEdit(item)
}

function editSourceOf(item: IntakeItem) {
  closeCardMenu()
  recognition.openSourceEdit(item)
}

/** 补填面板上的「这张不是进货单」走卡片菜单那条同一条归档路。 */
const archiveFix = () => recognition.archiveFix((item) => archiveItem(item, true))

/**
 * 板子上三处卡片共用的接线（待整理、日期组、缺日期组）。
 * `BoardCards.vue` 只认这一个对象，所以三处不会各自漂走。
 */
const cardActions: CardActions = {
  toggle, preview: openPreview, menu: openCardMenu, drag: beginDrag,
  confirmDate: confirmSuggestedDate, resume: resumeForm,
  withdraw: (item) => askWithdraw([item]), refill: askRefill,
  archive: (item) => { void archiveItem(item, true) },
  start: (item, purchaseDate, sourceName) => { void startOne(item, purchaseDate, sourceName) },
  editSource: editSourceOf, editDate: editDateOf, startProblem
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
  closeCardMenu()
}

async function menuDelete() {
  const item = cardMenu.value
  if (!item) return
  closeCardMenu()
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

/**
 * 这一页所有浮层的键盘行为（2026-12-19 第 8 次通查，第 3 次拍板留到这一次）。
 *
 * 之前这一页有 10 张浮层，**一张都没有 Esc 关闭、没有焦点锁定、关掉后焦点也不归位**
 * ——用键盘的人被困在一个看不见的弹层后面。第 1 次已经给单据库的删除框做过这一套
 * （`6cbe681`），现在那套写法收进了 `shared/platform/dialogFocus.ts`，这里、单据库
 * 和导出对话框共用它。
 *
 * ⚠️ 不去每一个 `xxx = null` 的地方各挂一次，而是看「现在开着的是哪一张」：
 * 这一页关浮层的写法散在模板的 `@click.self`、`@click` 和十来个函数里，挨个挂必漏。
 * key 是字符串，所以同一张浮层内部的状态变化（正在删除、读到了单据）不会把焦点
 * 重新抢回第一个按钮。
 *
 * ⚠️ 顺序是模板里的**倒序**：真有两张同时开着时，后渲染的那张盖在上面，键盘也该
 * 归它。遮罩（`busy`）不在里面——它是 `role="status"`，没有可点的东西。
 */
const DIALOG_ROOTS: Record<string, { root: string; onEscape: () => void }> = {
  fix: { root: '.overlay .fix-card', onEscape: () => closeFix() },
  preview: { root: '.overlay .preview-card', onEscape: () => { preview.value = null } },
  panel: { root: '.overlay .sheet', onEscape: () => { panel.value = null } },
  deleteSelected: { root: '.overlay .sheet', onEscape: () => closeDeleteSelected() },
  delete: { root: '.overlay .sheet', onEscape: () => closeDelete() },
  cardMenu: { root: '.overlay .sheet', onEscape: () => closeCardMenu() },
  dateDelete: { root: '.overlay .sheet', onEscape: () => { dateToDelete.value = null } },
  refill: { root: '.overlay .sheet', onEscape: () => closeRefill() },
  withdraw: { root: '.overlay .sheet', onEscape: () => closeWithdraw() },
  sourceClash: { root: '.overlay .sheet', onEscape: () => { sourceClash.value = null } },
  groupEdit: { root: '.overlay .sheet', onEscape: () => { groupEdit.value = null } },
}
const openDialogKey = computed<keyof typeof DIALOG_ROOTS | null>(() => {
  if (busy.value) return null
  if (fixShown.value && fixCurrent.value) return 'fix'
  if (preview.value) return 'preview'
  if (panel.value) return 'panel'
  if (deleteSelectedAsk.value) return 'deleteSelected'
  if (deleteAsk.value) return 'delete'
  if (cardMenu.value) return 'cardMenu'
  if (dateToDelete.value) return 'dateDelete'
  if (refillAsk.value) return 'refill'
  if (withdrawAsk.value) return 'withdraw'
  if (sourceClash.value) return 'sourceClash'
  if (groupEdit.value) return 'groupEdit'
  return null
})
const dialogFocus = createDialogFocus()
watch(openDialogKey, (key) => {
  if (key) dialogFocus.open(DIALOG_ROOTS[key]!)
  else dialogFocus.close()
}, { flush: 'post' })

watch(() => props.batchId, (next, previous) => {
  if (next === previous || next === null) return
  reset()
  showNewDate.value = false
  newDate.value = ''
  void boot()
})
watch(() => batch.value?.id, (id) => {
  if (!id) return
  try { stickerOpen.value = uni.getStorageSync(pendingPanelKey(id)) !== false } catch { stickerOpen.value = true }
})
watch(() => props.active, (active) => {
  if (active && batch.value) void refresh()
})
// 组件已经挂着、只是从上传页又按了一次「开始/继续填表」时，`boot` 不会重跑。
watch(() => props.autoRecognize, () => { if (!loading.value) void recognition.autoRecognizeIfAsked() })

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
  stopViewport()
  detachSticker()
  cancelBoardDrag()
  dialogFocus.dispose()
  if (poll) clearInterval(poll)
})
</script>

<template>
  <view class="organizer">
    <view class="ui-card head">
      <!-- 2026-12-13：标题旁边那个「▾」没有了。它唯一的去处是财务表格形式，
           而财务表格已经下架（见本文件顶部 emit 的注记）。 -->
      <!-- ⚠️ 标题上**不写批次号**（第 19 节）。它是 `intake_batches.id`，库里的主键，
           而界面上从来没有「在几个批次里挑一个」这回事：要么是刚传完的这一批，
           要么是侧栏「接着整理」打开的 `/current`。它真正的用处在 URL
           （`?view=organize&batch=2`）、接口和日志里——同第 13 节 ① 删掉「单据 #27」
           的那条理由。`data-batch-id` 留在元素上，浏览器实跑仍认得出是哪一批。 -->
      <view class="title-row" :data-batch-id="batch ? batch.id : undefined">
        <text class="title" role="heading" aria-level="1">{{ t('invoices.organizer.title') }}</text>
      </view>
      <text class="muted">{{ t('invoices.organizer.lede') }}</text>
      <view class="actions">
        <button class="ui-button secondary" @click="emit('upload')">{{ t('invoices.organizer.backToUpload') }}</button>
        <button v-if="batch" class="ui-button secondary" :disabled="loading || moving" @click="refresh(true)">{{ t('invoices.organizer.refresh') }}</button>
        <!-- 没有失败项时这个按钮什么也做不了，所以干脆不出现（第 18 节 ①）。 -->
        <button v-if="failedCount > 0" class="ui-button secondary" :disabled="!batch || recognizing || processing"
          @click="recognize(true)">{{ t('invoices.organizer.retryFailed', { n: failedCount }) }}</button>
        <!-- 点了「先不补了」之后，补填队列从这里回来（没有队列时不出现，同第 18 节 ①）。 -->
        <button v-if="fixQueue.length && !fixOpen" class="ui-button secondary" :disabled="!canMove"
          @click="openFix">{{ t('invoices.organizer.openFix', { n: fixQueue.length }) }}</button>
      </view>
      <text v-if="batch" class="muted counts">
        {{ t('invoices.organizer.counts', { pending: board.pendingCount, grouped: groupedTotal }) }}<text
          v-if="suggestedTotal">{{ t('invoices.organizer.countsSuggested', { n: suggestedTotal }) }}</text><text
          v-if="archived.length">{{ t('invoices.organizer.countsArchived', { n: archived.length }) }}</text>
      </text>
      <text v-if="batch && !canMove" class="warn-text">{{ t('invoices.organizer.readOnly') }}</text>
      <text v-if="failedCountError && !error" class="warn-text" role="alert">{{ failedCountError }}</text>
      <!-- 后台还在读时，这一行是唯一的说法：人已经可以动手了，所以它要说「可以照常
           干活」，而不是「请等待」（2026-12-02 反馈）。 -->
      <text v-if="recognizing" class="muted" role="status">
        {{ t('invoices.organizer.backgroundRecognizing', { n: recognizedCount }) }}
      </text>
    </view>

    <view v-if="unsettledFiles.length" class="ui-card notice">
      <text class="notice-title">{{ t('invoices.organizer.pendingFilesTitle') }}</text>
      <text v-for="file in unsettledFiles" :key="file.id" class="muted">
        {{ t('invoices.organizer.pendingFileRow', {
          name: file.original_name,
          state: t(file.status === 'pending' ? 'invoices.organizer.pendingFileWaiting' : 'invoices.organizer.pendingFileFailed'),
          detail: file.error ? ` · ${file.error.message}` : ''
        }) }}
      </text>
      <button class="ui-button secondary" :disabled="processing" @click="process">{{ t('invoices.organizer.retryProcess') }}</button>
    </view>

    <view v-if="lastMove" class="ui-card notice undo" role="status">
      <text>{{ lastMove.text }}</text>
      <button class="ui-button secondary" :disabled="moving" @click="undoLast">{{ t('invoices.organizer.undoLast') }}</button>
    </view>
    <button v-if="narrow && batch && !stickerOpen" class="ui-card collapsed-sticker" :aria-expanded="false" @click="setStickerOpen(true)">
      {{ t('invoices.organizer.expandPending', { n: board.pendingCount }) }}
    </button>
    <view v-if="conflict" class="ui-card notice conflict" role="alert">
      <text class="conflict-text">{{ conflict }}</text>
      <text class="muted">{{ t('invoices.organizer.refreshedNote') }}</text>
    </view>
    <view v-if="error && batch" class="ui-card notice conflict" role="alert">
      <text class="conflict-text">{{ error }}</text>
      <button v-if="failed" class="ui-button secondary" :disabled="moving" @click="retryFailedMove">{{ t('invoices.organizer.retryMove') }}</button>
    </view>
    <view v-if="archiveError && !archived.length && !error" class="ui-card notice conflict" role="alert">{{ archiveError }}</view>
    <text v-if="notice" class="muted notice-line" role="status">{{ notice }}</text>

      <text v-if="loading" class="muted" role="status">{{ t('invoices.organizer.loading') }}</text>
    <view v-else-if="!batch && error" class="ui-card empty" role="alert">
      <text>{{ error }}</text>
      <button class="ui-button" @click="boot">{{ t('invoices.organizer.loadRetry') }}</button>
    </view>
    <view v-else-if="!batch" class="ui-card empty">
      <text>{{ t('invoices.organizer.noBatch') }}</text>
      <button class="ui-button" @click="emit('upload')">{{ t('invoices.organizer.goUpload') }}</button>
    </view>
    <template v-else>
      <view class="layout" :class="{ narrow, 'pending-empty': board.pendingCount === 0 }">
        <view v-if="!narrow || stickerOpen" ref="stickerPanel" class="ui-card column pending" :class="[zoneClass(PENDING_ZONE), { 'floating-stickers': narrow, 'dragging-origin': narrow && dragging }]"
          :style="narrow ? { left: `${stickerPosition.left}px`, top: `${stickerPosition.top}px` } : undefined"
          :data-drop-key="dropKey(PENDING_ZONE)">
          <view class="column-head">
            <text class="section-title" role="heading" aria-level="2">{{ t('invoices.organizer.pendingTitle', { n: board.pendingCount }) }}</text>
            <view class="pending-head-actions">
              <button v-if="pendingBucket?.items.length" class="ui-button ghost small" @click="selectAllPending">
                {{ t(pendingBucket.items.every(item => selectedIds.has(item.id)) ? 'invoices.organizer.pendingUnselectPage' : 'invoices.organizer.pendingSelectPage') }}
              </button>
              <view v-if="narrow" ref="stickerGrip" class="sticker-grip" :aria-label="t('invoices.organizer.stickerGrip')">{{ t('invoices.organizer.stickerGripText') }}</view>
              <button v-if="narrow" class="ui-button ghost small" @click="setStickerOpen(false)">{{ t('invoices.organizer.stickerCollapse') }}</button>
            </view>
          </view>
          <text v-if="board.pendingCount > 0" class="muted hint">
            {{ t(narrow ? 'invoices.organizer.hintNarrow' : canDrag ? 'invoices.organizer.hintDrag' : 'invoices.organizer.hintClick') }}
          </text>
          <view v-if="pendingBucket?.error" class="warn-text" role="alert">{{ pendingBucket.error }}</view>
          <text v-if="pendingBucket?.loading && !pendingBucket.items.length" class="muted" role="status">{{ t('invoices.organizer.pendingLoading') }}</text>
          <view v-else-if="!pendingBucket?.items.length" class="empty-inline">
            <text v-if="contentTotal === 0">{{ t('invoices.organizer.pendingNothingYet') }}</text>
            <text v-else>{{ t('invoices.organizer.pendingAllSorted') }}</text>
          </view>
          <view v-else class="cards">
            <BoardCards :bucket="pendingBucket" :target="PENDING" :selected-ids="selectedIds"
              :actions="cardActions" :draggable="canDrag && canMove" :confirmable="canMove && !moving"
              :compact="narrow" />
            <button v-if="pendingBucket.items.length < pendingBucket.total" class="ui-button secondary"
              :disabled="pendingBucket.loading" @click="loadBucket(PENDING, true)">
              {{ t('invoices.organizer.pendingMore', { n: pendingBucket.total - pendingBucket.items.length }) }}
            </button>
          </view>
        </view>

        <view class="column groups">
          <view class="new-date" :class="{ editing: showNewDate }">
            <button v-if="!showNewDate" class="ui-button secondary" :disabled="!canMove" @click="showNewDate = true">{{ t('invoices.organizer.newDate') }}</button>
            <template v-else>
              <text class="section-title" role="heading" aria-level="2">{{ t('invoices.organizer.newDate') }}</text>
              <DateFieldInput v-model="newDate" :label="t('invoices.organizer.newDateLabel')" :disabled="dateBusy || !canMove" />
              <button class="ui-button" :disabled="dateBusy || !canMove || !isIsoDate(newDate.trim())" @click="createDateAndClose">{{ t('invoices.organizer.saveDate') }}</button>
              <button class="ui-button ghost" :disabled="dateBusy" @click="cancelNewDate">{{ t('invoices.organizer.cancel') }}</button>
            </template>
          </view>
          <view v-if="!board.dated.length && !board.undated.length" class="ui-card empty empty-drop"
            :class="{ droppable: dragging !== null, over: hoverKey === CREATE_DROP_KEY }"
            :data-drop-key="CREATE_DROP_KEY">
            <text>{{ t('invoices.organizer.noDateGroups') }}</text>
            <text class="muted">{{ t('invoices.organizer.noDateGroupsHint') }}</text>
            <button class="ui-button" :disabled="!selection.length" @click="openPanel([...selection])">{{ t('invoices.organizer.moveTo') }}</button>
          </view>
          <!-- ⚠️ 整块都是「只定这一天」的投放区（第 17 节 ②），不只是标题那一条：
               用户说的「拖到 Day1 里面」指的就是这一整块。里面的供应商组各有自己的
               `data-drop-key`，`closest()` 取最近的那个，所以放到某一家头上仍然是
               「日期和供应商一起定」。 -->
          <BoardDateSection v-for="section in board.dated" :key="section.purchaseDate"
            :section="section" :buckets="buckets" :expanded-keys="expanded" :selected-ids="selectedIds"
            :selection-count="selection.length" :can-move="canMove" :can-drag="canDrag"
            :moving="moving" :loading-group-edit="loadingGroupEdit" :date-busy="dateBusy"
            :dragging="dragging !== null" :hover-key="hoverKey" :actions="cardActions"
            @toggle-expanded="toggleExpanded" @load-more="loadBucket($event, true)"
            @edit-date="(targets, value, count) => openGroupEdit('date', targets, value, count)"
            @edit-source="(target, value, count) => openGroupEdit('source', [target], value, count)"
            @move-selected="moveSelected" @delete-date="dateToDelete = $event" />

          <view v-if="board.undated.length" class="ui-card section">
            <view class="section-head plain">
              <view class="section-title-wrap">
                <text class="date-label">{{ t('invoices.organizer.sourceOnlyTitle') }}</text>
                <text class="muted">{{ t('invoices.organizer.sourceOnlyHint') }}</text>
              </view>
            </view>
            <view v-for="group in board.undated" :key="group.sourceName ?? 'unknown'" class="group">
              <view class="group-head">
                <!-- 2026-12-15：和 `BoardDateSection.vue` 的组头一样，「修改供应商」贴着标题，
                     用「铅笔 + 文字」的带框小按钮。同一页上只能有一种「可以改」的样子。
                     ⚠️ 同样**只有这一组不止 1 张时才给**（同日用户拍板）：1 张时它和卡片上的
                     「改供应商」做的是完全同一件事，两个名字只差一个字，员工分不清点哪个。
                     判据与 `BoardDateSection.vue` 里那两处相同，改一处要三处一起看。 -->
                <view class="title-line">
                  <text class="group-name">{{ t('invoices.organizer.groupName', { name: group.sourceName ?? '', n: group.itemCount }) }}</text>
                  <button v-if="group.itemCount > 1" class="ui-button edit-chip"
                    :disabled="loadingGroupEdit || moving || !canMove"
                    :aria-label="t('invoices.organizer.editSourceLabel', { name: group.sourceName ?? '' })"
                    @click="openGroupEdit('source', [group], group.sourceName ?? '', group.itemCount)">
                    <svg class="edit-chip-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"
                      stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                      <path d="M18.5 2.5a2.12 2.12 0 0 1 3 3L7 20l-4 1 1-4Z" />
                      <path d="m15 5 4 4" />
                    </svg>
                    <text class="edit-chip-text">{{ t('invoices.organizer.editSourceText') }}</text>
                  </button>
                </view>
                <button class="ui-button ghost small" @click="toggleExpanded(group)">
                  {{ t(isExpanded(group) ? 'invoices.organizer.collapse' : 'invoices.organizer.expand') }}
                </button>
              </view>
              <view v-if="isExpanded(group)" class="cards">
                <BoardCards :bucket="buckets[bucketKey(group)] ?? null" :target="group"
                  :selected-ids="selectedIds" :actions="cardActions"
                  :draggable="canDrag && canMove" :confirmable="canMove && !moving" />
              </view>
            </view>
          </view>
          <!-- U01a：归档成「不是进货单」的那几页。它们不在任何一组里，所以单独
               列在这里——归档是可撤销的，撤不回来的归档就是删除。 -->
          <view v-if="archived.length" class="ui-card archived">
            <view class="archived-head">
              <text class="archived-title">{{ t('invoices.organizer.archivedTitle', { n: archived.length }) }}</text>
              <button class="ui-button ghost small" @click="archivedOpen = !archivedOpen">
                {{ t(archivedOpen ? 'invoices.organizer.archivedHide' : 'invoices.organizer.archivedShow') }}
              </button>
            </view>
            <text class="muted small">{{ t('invoices.organizer.archivedNote') }}</text>
            <view v-if="archivedOpen" class="archived-rows">
              <view v-for="item in archived" :key="item.id" class="archived-row">
                <text class="archived-name">{{ t('invoices.organizer.archivedRow', { name: item.original_name, where: cardLocation(item) }) }}</text>
                <view class="archived-actions">
                  <button class="ui-button ghost small" @click="openPreview(item)">{{ t('invoices.organizer.viewOriginal') }}</button>
                  <button class="ui-button secondary small" :disabled="!canMove || archiveBusy"
                    @click="archiveItem(item, false)">{{ t('invoices.organizer.unarchive') }}</button>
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
              <text v-else class="muted finish-note">{{ t('invoices.organizer.finishNote', { n: itemCount ?? 0 }) }}</text>
              <button class="ui-button finish-all" :disabled="!!finishBlocked || finishing"
                :title="finishBlocked || undefined" @click="finishBatch">{{ t('invoices.organizer.finish') }}</button>
            </view>
            <text v-if="finishError" class="conflict-text" role="alert">{{ finishError }}</text>
          </view>
        </view>
      </view>
    </template>

    <view v-if="selection.length" class="select-bar">
      <text class="select-count">{{ t('invoices.organizer.selectedCount', { n: selection.length }) }}</text>
      <view class="select-actions">
        <button class="ui-button" :disabled="moving || !canMove" @click="openPanel([...selection])">{{ t('invoices.organizer.moveTo') }}</button>
        <button class="ui-button secondary" :disabled="moving || !canMove" @click="sendToPending([...selection])">{{ t('invoices.organizer.sendToPending') }}</button>
        <button v-if="selection.some((item) => isHandedOff(item) && item.review_status !== 'completed')"
          class="ui-button secondary" :disabled="withdrawing" @click="askWithdraw([...selection])">
          {{ t('invoices.organizer.withdrawSelected', { n: selection.filter((item) => isHandedOff(item) && item.review_status !== 'completed').length }) }}
        </button>
        <!--
          U07 挑着删几页。⚠️ 选中项里有已经开始填表的就暗着，并把原因写在按钮的
          `title` 上与它旁边——按钮自己解释，而不是点下去才被拒（第 13 节 ⑥）。
        -->
        <button class="ui-button danger" :disabled="!!deleteSelectedBlocked || deletingSelected"
          :title="deleteSelectedBlocked || undefined" @click="askDeleteSelected">
          {{ t('invoices.organizer.deleteSelected', { n: selection.length }) }}
        </button>
        <button class="ui-button secondary" @click="clearSelection">{{ t('invoices.organizer.clearSelection') }}</button>
      </view>
      <text v-if="deleteSelectedBlocked" class="select-note">{{ deleteSelectedBlocked }}</text>
    </view>

    <view v-if="groupEdit" class="overlay" @click.self="groupEdit = null">
      <!-- `role="dialog"` / `aria-modal` 是 2026-12-19 第 8 次通查补的：这一页其余
           七张浮层本来就有，只有这张和原件预览漏了，读屏软件把它念成页面的一截。 -->
      <view class="ui-card sheet" role="dialog" aria-modal="true" :aria-label="t('invoices.organizer.groupEditLabel')">
        <text class="sheet-title">
          {{ t(groupEdit.kind === 'date' ? 'invoices.organizer.groupEditTitleDate' : 'invoices.organizer.groupEditTitleSource', { n: groupEdit.items.length }) }}
        </text>
        <text class="muted">{{ t('invoices.organizer.groupEditNote') }}</text>
        <DateFieldInput v-if="groupEdit.kind === 'date'" v-model="groupEdit.value" :label="t('invoices.organizer.groupEditDateLabel')" />
        <input v-else v-model="groupEdit.value" class="ui-input" :placeholder="t('invoices.organizer.groupEditSourcePlaceholder')" :aria-label="t('invoices.organizer.groupEditSourceLabel')" />
        <view class="sheet-actions">
          <button class="ui-button" @click="saveGroupEdit">{{ t('invoices.organizer.groupEditSave') }}</button>
          <button class="ui-button secondary" @click="groupEdit = null">{{ t('invoices.organizer.cancel') }}</button>
        </view>
      </view>
    </view>

    <view v-if="sourceClash" class="overlay" @click.self="sourceClash = null">
      <view class="ui-card sheet" role="dialog" aria-modal="true" :aria-label="t('invoices.organizer.clashLabel')">
        <text class="sheet-title">{{ t('invoices.organizer.clashTitle', { n: sourceClash.items.length }) }}</text>
        <text class="muted">
          {{ t('invoices.organizer.clashText', { target: sourceClash.target, names: sourceClash.names.join(', ') }) }}
        </text>
        <text class="muted">{{ t('invoices.organizer.clashHint') }}</text>
        <view class="sheet-actions">
          <button class="ui-button" :disabled="moving" @click="resolveSourceClash(true)">{{ t('invoices.organizer.clashKeepSource') }}</button>
          <button class="ui-button secondary" :disabled="moving" @click="resolveSourceClash(false)">
            {{ t('invoices.organizer.clashChange', { target: sourceClash.target }) }}
          </button>
          <button class="ui-button ghost" @click="sourceClash = null">{{ t('invoices.organizer.cancel') }}</button>
        </view>
      </view>
    </view>

    <view v-if="withdrawAsk" class="overlay" @click.self="closeWithdraw">
      <view v-if="withdrawResult" class="ui-card sheet" role="dialog" aria-modal="true" :aria-label="t('invoices.organizer.withdrawResultLabel')">
        <text class="sheet-title">{{ t(withdrawResult.ok ? 'invoices.organizer.withdrawOk' : 'invoices.organizer.withdrawFailed') }}</text>
        <text :class="withdrawResult.ok ? 'muted' : 'conflict-text'" role="status">{{ withdrawResult.text }}</text>
        <view class="sheet-actions"><button class="ui-button" @click="closeWithdraw">{{ t('invoices.organizer.withdrawClose') }}</button></view>
      </view>
      <view v-else class="ui-card sheet" role="dialog" aria-modal="true" :aria-label="t('invoices.organizer.withdrawAskLabel')">
        <text class="sheet-title">{{ t('invoices.organizer.withdrawAskTitle', { n: withdrawAsk.length }) }}</text>
        <text class="muted">
          {{ t(withdrawAsk.length > 1 ? 'invoices.organizer.withdrawAskTextMany' : 'invoices.organizer.withdrawAskTextOne') }}
        </text>
        <text class="muted">
          {{ t('invoices.organizer.withdrawAskNote') }}
        </text>
        <view class="sheet-actions">
          <button class="ui-button" :disabled="withdrawing" @click="confirmWithdraw">{{ t('invoices.organizer.withdrawConfirm') }}</button>
          <button class="ui-button secondary" :disabled="withdrawing" @click="closeWithdraw">{{ t('invoices.organizer.cancel') }}</button>
        </view>
      </view>
    </view>

    <view v-if="refillAsk" class="overlay" @click.self="closeRefill">
      <view class="ui-card sheet" role="dialog" aria-modal="true" :aria-label="t('invoices.organizer.refillLabel')">
        <text class="sheet-title">{{ t('invoices.organizer.refillTitle') }}</text>
        <!-- 标题已经问了一遍「要不要重新填写」，原来这里还有一句「确认清空数据，
             重新填写吗？」，是同一句话说两遍（2026-12-16 删）。留下的这一段说的是
             点下去会丢什么，那才是人做这个决定要看的东西。 -->
        <text class="muted">
          {{ t('invoices.organizer.refillText') }}
        </text>
        <text v-if="refillError" class="conflict-text" role="alert">{{ refillError }}</text>
        <view class="sheet-actions">
          <!-- ⚠️ 这一下是**红底实心**（2026-12-16 用户拍板，Q2a）。卡片上的主次不动：
               主按钮仍是蓝色的「重新填写」（2026-11-24 的决定保留）。但按原来的写法，
               这个对话框里真正执行清空的那一下用的是绿色主按钮——绿色在这个产品里
               表示「确认 / 主操作」，而它撤销的是已经入库的采购记录，按
               DESIGN.md「红色只给删除」和「轻重跟着邻居走」，对话框那一排的主操作
               就是它，所以红底实心。 -->
          <button class="ui-button danger" :disabled="refilling" @click="confirmRefill">
            {{ t(refilling ? 'invoices.organizer.refillBusy' : 'invoices.organizer.refillConfirm') }}
          </button>
          <button class="ui-button secondary" :disabled="refilling" @click="closeRefill">{{ t('invoices.organizer.cancel') }}</button>
        </view>
      </view>
    </view>

    <view v-if="dateToDelete" class="overlay" @click.self="dateToDelete = null">
      <view class="ui-card sheet" role="dialog" aria-modal="true" :aria-label="t('invoices.organizer.deleteDateLabel')">
        <text class="sheet-title">{{ t('invoices.organizer.deleteDateTitle', { date: monthDayLabel(dateToDelete) }) }}</text>
        <text class="muted">{{ t('invoices.organizer.deleteDateText') }}</text>
        <view class="sheet-actions">
          <button class="ui-button" :disabled="dateBusy" @click="removeDateGroup">{{ t('invoices.organizer.deleteDateConfirm') }}</button>
          <button class="ui-button secondary" @click="dateToDelete = null">{{ t('invoices.organizer.cancel') }}</button>
        </view>
      </view>
    </view>

    <view v-if="cardMenu" class="overlay" @click.self="cardMenu = null">
      <view class="ui-card sheet" role="dialog" aria-modal="true" :aria-label="t('invoices.organizer.cardMenuLabel', { name: cardMenu.original_name })">
        <text class="sheet-title">{{ cardMenu.original_name }}</text>
        <text class="muted">{{ cardLocation(cardMenu) }}</text>
        <button class="ui-button secondary" @click="menuPreview">{{ t('invoices.organizer.viewOriginal') }}</button>
        <template v-if="isHandedOff(cardMenu)">
          <!-- 有草稿的卡片只有两条路：回到那张草稿，或者撤回填表。撤回填表 2026-11-24
               起是卡片上的红按钮（第 13 节 ②），这里不再重复一遍；已完成的「重新填写」
               同理只在卡片上（第 20 节），菜单里只留看那张单据。 -->
          <button class="ui-button" @click="resumeForm(cardMenu)">
            {{ t(cardMenu.review_status === 'completed' ? 'invoices.organizer.menuOpenInvoice' : 'invoices.organizer.menuKeepFilling') }}
          </button>
        </template>
        <template v-else>
          <button class="ui-button" :disabled="!canMove" @click="menuPanel">{{ t('invoices.organizer.menuMove') }}</button>
          <button class="ui-button secondary" :disabled="!canMove" @click="menuPending">{{ t('invoices.organizer.menuToPending') }}</button>
        </template>
        <button class="ui-button secondary" @click="menuToggle">
          {{ t(selectedIds.has(cardMenu.id) ? 'invoices.organizer.menuUnselect' : 'invoices.organizer.menuSelect') }}
        </button>
        <button class="ui-button danger" :disabled="!canMove && cardMenu.review_invoice_id === null"
          @click="menuDelete">{{ t('invoices.organizer.menuDelete') }}</button>
        <button class="ui-button ghost" @click="cardMenu = null">{{ t('invoices.organizer.menuClose') }}</button>
      </view>
    </view>

    <view v-if="deleteAsk" class="overlay" @click.self="closeDelete">
      <view class="ui-card sheet" role="dialog" aria-modal="true" :aria-label="t('invoices.organizer.deleteOneLabel')">
        <text class="sheet-title">{{ t(deleteAsk.review_invoice_id !== null ? 'invoices.organizer.deleteOneTitleInvoice' : 'invoices.organizer.deleteOneTitleItem') }}</text>
        <text class="muted">{{ t('invoices.organizer.deleteOneMeta', { name: deleteAsk.original_name, where: cardLocation(deleteAsk) }) }}</text>
        <text v-if="deleteLoading" class="muted">{{ t('invoices.organizer.deleteOneChecking') }}</text>
        <template v-else-if="deleteAsk.review_invoice_id !== null && deleteInvoice">
          <text class="muted">{{ t('invoices.organizer.deleteOneInvoiceText', { n: deleteInvoice.intake_sources.length }) }}</text>
          <text v-if="deleteInvoice.lines.some((line) => line.status === 'confirmed')" class="conflict-text">
            {{ t('invoices.organizer.deleteOneBooked', { n: deleteInvoice.lines.filter((line) => line.status === 'confirmed').length }) }}
          </text>
        </template>
        <text v-else-if="deleteAsk.review_invoice_id === null" class="muted">{{ t('invoices.organizer.deleteOneItemText') }}</text>
        <text v-if="deleteError" class="conflict-text" role="alert">{{ deleteError }}</text>
        <view class="sheet-actions">
          <button class="ui-button danger" :disabled="deleting || deleteLoading || (deleteAsk.review_invoice_id !== null && !deleteInvoice)"
            @click="confirmDelete">{{ t(deleting ? 'invoices.organizer.deleteBusy' : 'invoices.organizer.deleteConfirm') }}</button>
          <button class="ui-button secondary" :disabled="deleting" @click="closeDelete">{{ t('invoices.organizer.cancel') }}</button>
        </view>
      </view>
    </view>

    <view v-if="deleteSelectedAsk" class="overlay" @click.self="closeDeleteSelected">
      <view class="ui-card sheet" role="dialog" aria-modal="true" :aria-label="t('invoices.organizer.deleteManyLabel')">
        <text class="sheet-title">{{ t('invoices.organizer.deleteManyTitle', { n: deleteSelectedAsk.length }) }}</text>
        <text class="muted">{{ t('invoices.organizer.deleteManyText') }}</text>
        <text class="muted">{{ t('invoices.organizer.deleteManyNote') }}</text>
        <text v-if="deleteSelectedError" class="conflict-text" role="alert">{{ deleteSelectedError }}</text>
        <view class="sheet-actions">
          <button class="ui-button danger" :disabled="deletingSelected" @click="confirmDeleteSelected">
            {{ t(deletingSelected ? 'invoices.organizer.deleteBusy' : 'invoices.organizer.deleteConfirm') }}
          </button>
          <button class="ui-button secondary" :disabled="deletingSelected" @click="closeDeleteSelected">{{ t('invoices.organizer.cancel') }}</button>
        </view>
      </view>
    </view>

    <view v-if="panel" class="overlay" @click.self="panel = null">
      <view class="ui-card sheet wide" role="dialog" aria-modal="true" :aria-label="t('invoices.organizer.panelLabel')">
        <text class="sheet-title">{{ t(panel.step === 'date' ? 'invoices.organizer.panelTitleDate' : 'invoices.organizer.panelTitleSource') }}</text>
        <view class="move-selection">
          <text class="field-label">{{ t('invoices.organizer.panelPicked', { n: panel.items.length }) }}</text>
          <text v-for="item in panel.items.slice(0, 3)" :key="item.id" class="muted move-item">
            {{ t('invoices.organizer.panelPickedRow', { name: item.original_name, where: cardLocation(item) }) }}
          </text>
          <text v-if="panel.items.length > 3" class="muted">{{ t('invoices.organizer.panelPickedMore', { n: panel.items.length - 3 }) }}</text>
        </view>
        <template v-if="panel.step === 'date'">
          <text class="field-label">{{ t('invoices.organizer.panelPickDate') }}</text>
          <view class="choices">
            <button v-for="section in board.dated" :key="section.purchaseDate" class="choice"
              @click="pickPanelDate(section.purchaseDate)">{{ fullDateLabel(section.purchaseDate) }}</button>
            <button class="choice" :class="{ active: panel.dateMode === 'type' }" @click="panel.dateMode = 'type'">
              {{ t('invoices.organizer.panelOtherDate') }}
            </button>
          </view>
          <DateFieldInput v-if="panel.dateMode === 'type'" v-model="panel.typedDate" :label="t('invoices.organizer.panelDateLabel')" />
          <view class="sheet-actions">
            <button v-if="panel.dateMode === 'type'" class="ui-button" :disabled="!panelDate()" @click="nextPanelStep">{{ t('invoices.organizer.panelNextStep') }}</button>
            <button class="ui-button secondary" @click="panel = null">{{ t('invoices.organizer.cancel') }}</button>
          </view>
        </template>
        <template v-else>
          <view class="move-date">
            <text>{{ t('invoices.organizer.panelDateChosen', { date: fullDateLabel(panelDate()) }) }}</text>
            <button class="ui-button ghost" @click="panel.step = 'date'">{{ t('invoices.organizer.panelEditDate') }}</button>
          </view>
          <text class="field-label">{{ t('invoices.organizer.panelPickSource') }}</text>
          <view class="choices">
            <button class="choice" :class="{ active: panel.sourceMode === 'unknown' }" @click="pickPanelSource('unknown')">
              {{ t('invoices.organizer.panelSourceBlank') }}
            </button>
            <button v-for="name in panelSourcesForDate" :key="name" class="choice"
              :class="{ active: panel.sourceMode === 'pick' && sameSource(panel.source, name) }"
              @click="pickPanelSource('pick', name)">{{ name }}</button>
            <button v-if="panelOtherSources.length" class="choice" @click="panel.showOtherSources = !panel.showOtherSources">
              {{ t(panel.showOtherSources ? 'invoices.organizer.panelOtherSourcesClose' : 'invoices.organizer.panelOtherSourcesOpen') }}
            </button>
          </view>
          <view v-if="panel.showOtherSources" class="choices">
            <button v-for="name in panelOtherSources" :key="name" class="choice"
              :class="{ active: panel.sourceMode === 'pick' && sameSource(panel.source, name) }"
              @click="pickPanelSource('pick', name)">{{ name }}</button>
          </view>
          <!-- ⚠️ 它自己也要包一层 `.choices`：`.choice` 在 flex 行里才是一个按钮的宽度，
               直接摆在 sheet 这根竖列里会被拉满整行，看着比上面三个选项重一级。 -->
          <view class="choices">
            <button class="choice" :class="{ active: panel.sourceMode === 'new' }" @click="pickPanelSource('new')">{{ t('invoices.organizer.panelNewSource') }}</button>
          </view>
          <input v-if="panel.sourceMode === 'new'" v-model="panel.typedSource" class="ui-input" :placeholder="t('invoices.organizer.panelNewSourcePlaceholder')"
            :aria-label="t('invoices.organizer.panelNewSourceLabel')" />
          <!-- 刚进这一步什么都还没选，这不是错误：用灰字说下一步做什么，待核黄留给
               真填错的那一种（选了「新的供应商」却没写名字）。 -->
          <text v-if="panel.sourceMode === null" class="muted">{{ t('invoices.organizer.panelSourceHint') }}</text>
          <text v-else-if="panelProblem" class="warn-text">{{ panelProblem }}</text>
          <text v-else class="muted">{{ t('invoices.organizer.panelWillMove', { date: fullDateLabel(panelDate()), source: panelSource() ?? t('invoices.list.vendorBlank') }) }}</text>
          <view class="sheet-actions">
            <button class="ui-button" :disabled="!!panelProblem || moving" @click="submitPanel">{{ t('invoices.organizer.panelSubmit') }}</button>
            <button class="ui-button secondary" @click="panel = null">{{ t('invoices.organizer.cancel') }}</button>
          </view>
        </template>
      </view>
    </view>

    <view v-if="preview" class="overlay" @click.self="preview = null">
      <view class="ui-card preview-card" role="dialog" aria-modal="true" :aria-label="t('invoices.organizer.previewLabel')">
        <view class="preview-head">
          <view class="preview-text">
            <text class="sheet-title">{{ t('invoices.organizer.deleteOneMeta', { name: preview.original_name, where: cardLocation(preview) }) }}</text>
            <text v-if="preview.decided_purchase_date || preview.decided_source_name" class="muted">
              {{ t('invoices.organizer.previewDecided', {
                date: preview.decided_purchase_date ? monthDayLabel(preview.decided_purchase_date) : t('invoices.organizer.previewDateBlank'),
                source: preview.decided_source_name ?? t('invoices.list.vendorBlank')
              }) }}
            </text>
            <text v-for="chip in suggestionsOf(preview)" :key="chip.id" class="muted">
              {{ t('invoices.organizer.previewSuggest', { text: chip.text, basis: chip.basis }) }}
            </text>
            <text v-if="recognitionNote(preview)" class="muted">{{ recognitionNote(preview) }}</text>
          </view>
          <button class="ui-button secondary" @click="preview = null">{{ t('invoices.organizer.previewClose') }}</button>
        </view>
        <OriginalDocumentViewer class="preview-viewer" :files="[]" :sources="previewSource" :eyebrow="t('invoices.organizer.previewEyebrow')"
          :is-fake="preview.recognition.is_fake === true" :focus="null" :visible="true" />
      </view>
    </view>

    <!--
      补填面板。盖住板子是故意的：手里这一张纸填完才看得清下一张（2026-12-02）。
      后台还在读别的页，所以这里只管「这一张读不出来的」，不打断识别。

      ⚠️ 这一页上**只有两样东西**：原图，和下面要填的那一格（2026-12-02 反馈）。
      原来还有文件名、页号、识别失败原因、「供应商已读出」、一句「填好的值算人工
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
            : t('invoices.organizer.fixLeft', { n: fixQueue.length }) }}</text>
        </view>
        <OriginalDocumentViewer class="fix-viewer" :files="[]" :sources="fixSource" :eyebrow="t('invoices.organizer.fixEyebrow')"
          :is-fake="fixCurrent.recognition.is_fake === true" :focus="null" :visible="true" />
        <!-- 这行大字挨着格子，不在页顶（2026-12-02 反馈）：要填什么和在哪儿填是
             同一件事，隔着一整张原图就又要人自己把两头连起来。 -->
        <text class="fix-ask">{{ fixAsk }}</text>
        <view class="fix-fill">
          <DateFieldInput v-if="fixMissing.includes('purchase_date')" class="fix-date"
            v-model="fixDraft.date" :label="t('invoices.organizer.fixDateLabel')" :disabled="fixSaving" />
          <input v-if="fixMissing.includes('source_name')" v-model="fixDraft.source"
            class="ui-input fix-source" :placeholder="t('invoices.organizer.fixSourcePlaceholder')" :aria-label="t('invoices.organizer.fixSourceLabel')" :disabled="fixSaving" />
          <button class="ui-button fix-save" :disabled="!fixReady || fixSaving || moving" @click="saveFix">
            {{ t(fixSaving ? 'invoices.organizer.fixSaving' : !fixPick && fixQueue.length > 1 ? 'invoices.organizer.fixSaveNext' : 'invoices.organizer.fixSave') }}
          </button>
        </view>
        <!-- 供应商靠点的比打字快，所以这几个名字留着；只在真缺供应商时出现。 -->
        <view v-if="fixMissing.includes('source_name') && fixChoices.length" class="choices fix-choices">
          <button v-for="name in fixChoices" :key="name" class="choice"
            :class="{ active: sameSource(fixDraft.source, name) }"
            @click="fixDraft.source = name">{{ name }}</button>
        </view>
        <!-- 归档失败时错误要写在这张面板上：那一折（`archived-card`）此刻在遮罩底下。 -->
        <text v-if="archiveError" class="conflict-text fix-archive-error" role="alert">{{ archiveError }}</text>
        <!-- 自己挑的那一张没有队列可跳，所以只给一个「取消」。
             「这张不是进货单」靠右：左边两个是「这张先放着」，它是**对这张纸的决定**。

             ⚠️ 它**只在补填队列这条路上出现**（2026-12-15 第 3 次用户反馈）：队列是自己
             弹出来的，人没点过任何卡片，卡片这时还压在遮罩底下，所以 R06 这种废油回收单
             必须能在这儿就地处理掉。而点卡片上「改日期 / 改供应商」进来的那条路
             （`fixPick`），人刚刚才从那张卡片上过来，同一个出口就在卡片上，这里再放一个
             就是同一件事问两遍。 -->
        <view class="fix-later">
          <button v-if="!fixPick" class="ui-button secondary" :disabled="fixSaving" @click="skipFix">{{ t('invoices.organizer.fixSkip') }}</button>
          <button class="ui-button ghost" :disabled="fixSaving" @click="closeFix">
            {{ t(fixPick ? 'invoices.organizer.fixCancel' : 'invoices.organizer.fixStop') }}
          </button>
          <button v-if="!fixPick" class="ui-button warning fix-archive" :disabled="fixSaving || archiveBusy" @click="archiveFix">
            {{ t(archiveBusy ? 'invoices.organizer.fixArchiving' : 'invoices.organizer.fixArchive') }}
          </button>
        </view>
      </view>
    </view>

    <view v-if="dragging" class="drag-ghost" :style="{ left: `${dragging.x}px`, top: `${dragging.y}px` }">
      <text>{{ hoverKey === CREATE_DROP_KEY ? t('invoices.organizer.dropHere') : t('invoices.organizer.dragCount', { n: dragging.count }) }}</text>
    </view>

    <!-- 识别一页十几秒，这段时间里右边的分组自己在变。整页先停住，转着的那圈和
         「已读取 N 项」说明它在做什么。**没有百分比**：后端给的是一项一项的结果，
         拿它编一条进度条就是编数字（同 F05 识别任务卡的口径）。 -->
    <view v-if="busy" class="overlay busy" role="status" aria-live="polite" aria-busy="true"
      :aria-label="t('invoices.organizer.autoLabel')">
      <view class="ui-card busy-card">
        <view class="spinner" aria-hidden="true"><view class="ring"></view></view>
        <text class="sheet-title">{{ t(splitting ? 'invoices.organizer.autoSplitting' : 'invoices.organizer.autoOrganizing') }}</text>
        <text class="muted">
          {{ splitting
            ? t('invoices.organizer.autoSplitText')
            : t('invoices.organizer.autoReadText', { n: RECOGNIZE_CHUNK }) }}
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
.muted { color: var(--muted); font-size: 14px; line-height: 1.6; }
.counts { font-size: 14px; font-weight: 650; }
.actions { display: flex; flex-wrap: wrap; gap: 10px; }
.warn-text { color: var(--warning); font-size: 14px; }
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
.empty-inline { padding: 8px 0; color: var(--muted); font-size: 14px; line-height: 1.6; }
.layout { display: grid; grid-template-columns: minmax(300px, 360px) 1fr; gap: 12px; align-items: start; }
.layout.pending-empty { grid-template-columns: 200px minmax(0, 1fr); }
.layout.narrow { grid-template-columns: 1fr; }
.column { min-width: 0; }
.pending { position: sticky; top: 12px; max-height: calc(100vh - 24px); overflow-y: auto; display: flex; flex-direction: column; gap: 10px; padding: 16px; }
.column-head { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 8px; }
.pending-head-actions { display: flex; flex-wrap: wrap; align-items: center; gap: 4px; }
.collapsed-sticker { align-self: flex-start; min-height: 44px; margin: 0; padding: 10px 16px; border: 1px solid var(--green); border-radius: 9px; background: #eef6ef; color: var(--green); font-size: 14px; font-weight: 700; cursor: pointer; }
.collapsed-sticker::after { border: 0; }
.sticker-grip { min-height: 44px; display: flex; align-items: center; padding: 6px 10px; border: 1px dashed var(--green); border-radius: 8px; color: var(--green); font-size: 14px; font-weight: 650; cursor: grab; touch-action: none; user-select: none; }
.section-title { font-size: 16px; font-weight: 650; }
.hint { font-size: 14px; }
.cards { display: flex; flex-direction: column; gap: 8px; }
.groups { display: flex; flex-direction: column; gap: 12px; }
.new-date { display: flex; flex-wrap: wrap; align-items: center; gap: 10px; }
.new-date.editing { padding: 14px 16px; border: 1px solid var(--line); border-radius: 10px; background: #fff; }
.section { display: flex; flex-direction: column; gap: 8px; padding: 14px 16px; }
.section-head { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 10px; padding: 8px; border: 1px dashed transparent; border-radius: 8px; }
.section-title-wrap { min-width: 0; display: flex; flex-direction: column; gap: 2px; }
.date-label { font-size: 18px; font-weight: 700; }
.group { display: flex; flex-direction: column; gap: 8px; padding: 10px; border: 1px solid var(--line); border-radius: 8px; }
.group-head { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 8px; }
.group-name { font-size: 16px; font-weight: 650; overflow-wrap: anywhere; }
.group-name.unknown { color: var(--warning); }
.group-actions { display: flex; flex-wrap: wrap; gap: 8px; }
.ui-button.small { min-height: 44px; padding: 6px 10px; font-size: 14px; font-weight: 500; }
/* ⚠️ `.title-line` 和 `.edit-chip*` 这几条在 `BoardDateSection.vue` 里**逐字相同**，
   改一边要两边一起改。 */
.title-line { display: flex; flex-wrap: wrap; align-items: center; gap: 10px; min-width: 0; }
.ui-button.edit-chip { gap: 6px; min-height: 44px; padding: 7px 12px; border-color: var(--line); background: #fff; color: var(--green); }
.ui-button.edit-chip:hover { border-color: var(--green); background: #edf5ef; }
.ui-button.edit-chip:active { background: #e6f1e9; }
.edit-chip-icon { flex: none; width: 18px; height: 18px; }
.edit-chip-text { font-size: 15px; font-weight: 600; line-height: 1.25; }
/* A drop zone only announces itself while something is being dragged. */
.droppable { border: 1px dashed var(--green); background: #f6faf6; }
.over { border: 2px solid var(--green); background: #e6f1e9; }
/* ⚠️ `padding` 不能省：`.ui-card` 自己不带（`tokens.css`），漏了这一行，页尾那段话和
   「完成上传任务」就直接贴在卡片边框上。取值与下面的 `.archived` 一致。
   （2026-12-15 改动后 critique，检测器报 cramped-padding；这是旧漏，不是这一轮改出来的。） */
.finish { display: flex; flex-direction: column; gap: 8px; padding: 14px 18px; }
.finish-row { display: flex; flex-wrap: wrap; align-items: center; justify-content: flex-end; gap: 12px; }
.finish-note { flex: 1 1 220px; text-align: right; }
/* U01a 的「已归档」那一折。灰调，不抢收口按钮的注意力——它是一摞处理完的纸。
   ⚠️ `.ui-card` 自己不带 padding（`tokens.css`），每处自己给：漏了这一行，
   标题和文件名就直接贴在卡片边框上。值与 `.notice` 取齐。 */
.archived { gap: 8px; padding: 14px 18px; }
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
.select-note { flex: 1 1 100%; color: var(--muted); font-size: 14px; line-height: 1.5; }
@media (max-width: 899px), (max-width: 1199px) and (orientation: portrait), (max-width: 1199px) and (pointer: coarse) {
  .select-bar { bottom: calc(66px + env(safe-area-inset-bottom)); padding-bottom: 12px; }
}
.overlay { position: fixed; inset: 0; z-index: 20; display: flex; align-items: center; justify-content: center; padding: 16px; background: var(--dialog-scrim); }
.sheet { width: min(100%, 420px); max-height: 86vh; overflow-y: auto; display: flex; flex-direction: column; gap: 10px; padding: 20px; }
.sheet.wide { width: min(100%, 520px); }
.sheet-title { font-size: 18px; font-weight: 700; overflow-wrap: anywhere; }
.sheet-actions { display: flex; flex-wrap: wrap; gap: 10px; margin-top: 4px; }
.field-label { margin-top: 6px; font-size: 14px; font-weight: 650; }
.move-selection { display: flex; flex-direction: column; gap: 2px; padding-bottom: 10px; border-bottom: 1px solid var(--line); }
.move-item { overflow-wrap: anywhere; }
.move-date { display: flex; align-items: center; justify-content: space-between; gap: 10px; font-size: 16px; font-weight: 650; }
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
.drag-ghost { position: fixed; z-index: 30; margin: 8px 0 0 8px; padding: 6px 12px; border-radius: 8px; background: var(--green); color: #fff; font-size: 14px; font-weight: 700; pointer-events: none; box-shadow: 3px 3px 0 0 rgba(23, 59, 46, .35), 6px 6px 0 0 rgba(23, 59, 46, .18); }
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
  .floating-stickers .pending-head-actions .ui-button { min-height: 44px; }
}
</style>
