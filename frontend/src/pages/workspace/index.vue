<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import InvoiceList from '../../features/invoices/InvoiceList.vue'
import InvoiceUpload from '../../features/invoices/InvoiceUpload.vue'
import InvoiceDetail from '../../features/invoices/InvoiceDetail.vue'
import IntakeBatchUpload from '../../features/invoices/IntakeBatchUpload.vue'
import IntakeOrganizer from '../../features/invoices/IntakeOrganizer.vue'
import IntakeLedger from '../../features/invoices/IntakeLedger.vue'
import IngredientList from '../../features/ingredients/IngredientList.vue'
import PriceWorkspace from '../../features/prices/PriceWorkspace.vue'
import { ApiError, errorMessage, getCategories, getCurrentIntakeBatch, getHealth, getIntakeBatch, reopenIntakeBatch } from '../../shared/api'
import { confirmLeave, pendingLeaveReason, watchPageUnload } from '../../shared/platform/leaveGuard'
import {
  hasSeparateCameraEntry, isCameraCaptureAvailable, isCancelledPick, pickIntakeFiles,
  pickPhotos, type PickedFile
} from '../../shared/platform/filePicker'
import { countLocalPages } from '../../shared/platform/documentPreview'
import {
  onWorkspaceHistoryChange,
  readWorkspaceLocation,
  writeWorkspaceLocation,
  type WorkspaceLocation
} from '../../shared/platform/workspaceNavigation'

const location = ref<WorkspaceLocation>(readWorkspaceLocation())
const boardRoutePending = ref(location.value.view === 'organize' || location.value.view === 'ledger')
const seenOrganize = ref(location.value.view === 'organize')
const seenLedger = ref(location.value.view === 'ledger')
watch(() => location.value.view, (view) => {
  if (view === 'organize') seenOrganize.value = true
  if (view === 'ledger') seenLedger.value = true
  if (view === 'home') void readCurrentBatch()
})
const isReview = computed(() => location.value.view === 'review')
const serviceState = ref<'checking' | 'ready' | 'error'>('checking')
const serviceText = ref('正在连接…')
const serviceError = ref('')
const invoiceList = ref<{ refresh: () => Promise<void>; showCompleted: () => void } | null>(null)
const uploadFiles = ref<PickedFile[]>([])
const batchFiles = ref<PickedFile[]>([])
const currentBatchId = ref<number | null>(null)
const reviewQueue = ref<number[]>([])
/**
 * Where the fill page was entered from while its source batch is still open.
 *
 * 第 11 节 ⑤: the whole batch should be finishable from the organizing board,
 * so a draft opened from it must not drop the user in the invoice database on
 * the way out.
 */
const reviewOrigin = ref<'invoices' | 'organize' | 'ledger'>('invoices')
/**
 * 上传页按一次「开始/继续填表」就加一，整理页据此自动开始识别（2026-12-02 反馈：
 * 那个按钮要做的事就是「开始识别」，不该让人进了整理页再点一次）。
 * 从单据库「前往撤销」和直接打开 `?view=organize` **不**加——那两条路是回看或撤销，
 * 不应因为打开页面就触发可能收费的 OCR 调用。
 */
const organizeAutoRecognize = ref(0)
const uploadPickError = ref('')
const batchOpenError = ref('')
/**
 * U08：能拍照的设备上，上传入口是**两个并排的按钮**而不是一个。读一次就定下来，
 * 和批次页的「再拍一张」用的是同一个判据（`hasSeparateCameraEntry()`）。
 */
const cameraEntry = ref(false)
let stopHistory = () => {}
let stopUnload = () => {}

function go(next: WorkspaceLocation) {
  location.value = next
  writeWorkspaceLocation(next)
}

/** A finished batch is historical evidence; its classification board is no longer a destination. */
async function openBatchId(batchId: number | null | undefined): Promise<number | null> {
  if (batchId == null) return null
  try { return (await getIntakeBatch(batchId)).status === 'open' ? batchId : null }
  catch { return null }
}

function replaceClosedBoard() {
  const next: WorkspaceLocation = { view: 'invoices', invoiceId: null }
  location.value = next
  writeWorkspaceLocation(next, true)
  void invoiceList.value?.refresh()
}

async function verifyInitialBoard() {
  const initial = location.value
  if (initial.view !== 'organize' && initial.view !== 'ledger') return
  const openId = await openBatchId(initial.batchId)
  if (location.value === initial && openId === null) replaceClosedBoard()
  boardRoutePending.value = false
}

/** Every view switch asks the components first; unsaved input is theirs to keep. */
async function navigate(view: 'invoices' | 'ingredients') {
  if (!await confirmLeave()) return
  batchOpenError.value = ''
  if (location.value.view === 'upload') uploadFiles.value = []
  if (location.value.view === 'batch') batchFiles.value = []
  go({ view, invoiceId: null, ingredientTab: 'catalog' })
  if (view === 'invoices') void invoiceList.value?.refresh()
}

/**
 * 上传单据：**one** entry for everything (`docs/multifiles.md` 第 11 节 ①).
 *
 * H5 uses the system file chooser directly. On a touch device that chooser also
 * offers the camera, so every selection enters the batch and can be followed by
 * more photos. Desktop keeps the single-invoice shortcut for one document.
 * App has no file chooser adapter yet, so its entry opens the camera directly.
 *
 * ⚠️ U08：能拍照的设备上这个按钮叫「选择文件」，相机由 `shootPhoto()` 的那个
 * 按钮直达——**一个入口照收仍然成立**，两个按钮都进批次、都用同一条上传队列，
 * 只是不再要求人先在系统选择器里替它分一次类。
 *
 * ⚠️ An unreadable or unknown page count routes to the **batch**, never to the
 * single path: the board can handle one item, while the single path would
 * silently turn a stack of invoices into one.
 */
function openDocumentUpload() {
  uploadPickError.value = ''
  // #ifdef H5
  chooseExistingFiles()
  // #endif
  // #ifndef H5
  shootPhoto()
  // #endif
}

/** ⚠️ 必须由点击直接调用：H5 的文件对话框只认用户手势，前面不能有 `await`。 */
function chooseExistingFiles() {
  uploadPickError.value = ''
  pickIntakeFiles().then(async (files) => {
    if (!files.length) return
    if (!await confirmLeave()) return
    if (!isCameraCaptureAvailable() && await isSingleDocument(files)) {
      uploadFiles.value = files
      go({ view: 'upload', invoiceId: null })
      return
    }
    batchFiles.value = files
    go({ view: 'batch', invoiceId: null, batchId: null })
  }).catch((error) => {
    if (!isCancelledPick(error)) uploadPickError.value = errorMessage(error)
  })
}

/**
 * 现拍一张。App 没有可用的混合文件选择器，所以它的唯一入口就是这个；U08 起
 * **能拍照的 H5 设备**（首页与单据库顶部那个「拍照」）也直接走它。
 *
 * ⚠️ 必须由点击直接调用：`uni.chooseImage` 在 H5 下也是建一个隐藏 input 再 click，
 * 前面不能有 `await`。
 *
 * 拍完**一律进批次页**，不走「一份单据直接进填写页」那条捷径：下一张还在手上，
 * 把人丢进填表页就等于让他为每一张纸走一遍首页。只拍了一张也不多一步——批次页
 * 上「开始填表」就在那里，整理页处理一份文件没有问题（第 11 节 ①）。
 */
function shootPhoto() {
  uploadPickError.value = ''
  pickPhotos('camera', 1).then(async (files) => {
    if (!files.length) return
    if (!await confirmLeave()) return
    batchFiles.value = files
    go({ view: 'batch', invoiceId: null, batchId: null })
  }).catch((error) => {
    if (!isCancelledPick(error)) uploadPickError.value = errorMessage(error)
  })
}

async function isSingleDocument(files: PickedFile[]): Promise<boolean> {
  if (files.length !== 1) return false
  const file = files[0]
  // A spreadsheet is rows, not a document: it needs column mapping and grouping.
  if (/\.(csv|xlsx)$/i.test(file.name)) return false
  return await countLocalPages(file.source, file.name, file.contentType) === 1
}

async function openBatchFromLegacy() {
  if (!await confirmLeave()) return
  uploadFiles.value = []
  batchFiles.value = []
  go({ view: 'batch', invoiceId: null, batchId: currentBatchId.value })
}

function batchOpened(id: number) {
  currentBatchId.value = id
  const view = location.value.view
  if ((view === 'batch' || view === 'organize' || view === 'ledger') && location.value.batchId !== id) {
    const next: WorkspaceLocation = { view, invoiceId: null, batchId: id }
    location.value = next
    writeWorkspaceLocation(next, true)
  }
}

/** 上传页 → 整理页。Asks first: the upload queue is local, not on the server. */
async function openOrganize(id: number) {
  if (!await confirmLeave()) return
  batchFiles.value = []
  if (await openBatchId(id) === null) { go({ view: 'invoices', invoiceId: null }); return }
  organizeAutoRecognize.value += 1
  go({ view: 'organize', invoiceId: null, batchId: id })
}

/**
 * U10：单据库里点开一张**文件夹卡片**，落点是那个任务的**上传页**（它的文件都在
 * 那儿），再从「开始填表」进整理页。
 *
 * ⚠️ 落点是上传页不是整理页，因为这张卡回答的是「这次传了什么、还有什么没处理完」；
 * 删一份文件的入口本来就在上传页每一行上，而文件夹卡片上只有「删整个任务」。
 * 已收口的任务先 `reopen` 再进去——收口是「不再收新文件」，不是「不许动」。
 */
async function openUnfinishedBatch(id: number, view: 'batch' | 'organize' = 'batch') {
  if (!await confirmLeave()) return
  batchOpenError.value = ''
  try {
    const batch = await getIntakeBatch(id)
    if (batch.status === 'closed') await reopenIntakeBatch(id)
    else if (batch.status !== 'open') throw new Error('这批单据已作废，无法继续整理。')
    batchFiles.value = []
    go({ view, invoiceId: null, batchId: id })
  } catch (error) { batchOpenError.value = errorMessage(error) }
}

/**
 * 「前往撤销」：删不了的那一批里有人正在填表，这一下把人送到整理页——
 * 「撤回填表」就在那张卡片上。⚠️ **不触发自动识别**：这条路要做的是撤销，
 * 不是接着读纸。
 */
const undoInBatch = (id: number) => openUnfinishedBatch(id, 'organize')

async function switchIntakeView(view: 'organize' | 'ledger') {
  const batchId = await openBatchId(location.value.batchId ?? currentBatchId.value)
  if (batchId === null) { go({ view: 'invoices', invoiceId: null }); return }
  go({ view, invoiceId: null, batchId })
}

async function backToBatchUpload() {
  if (!await confirmLeave()) return
  go({ view: 'batch', invoiceId: null, batchId: currentBatchId.value })
}

async function readCurrentBatch() {
  try { currentBatchId.value = (await getCurrentIntakeBatch()).id }
  catch (reason) { if (reason instanceof ApiError && reason.status === 404) currentBatchId.value = null }
}

function finishedUpload(id: number) {
  uploadFiles.value = []
  const review: WorkspaceLocation = { view: 'review', invoiceId: id }
  location.value = review
  writeWorkspaceLocation(review, true)
  void invoiceList.value?.refresh()
}

function selectPriceFoodItem(id: number | null) {
  go({ view: 'ingredients', invoiceId: null, foodItemId: id, ingredientTab: 'prices' })
}

async function selectIngredientTab(tab: 'catalog' | 'prices') {
  if (!await confirmLeave()) return
  go({ view: 'ingredients', invoiceId: null, foodItemId: tab === 'prices' ? location.value.foodItemId : null, ingredientTab: tab })
}

async function openReview(id: number, origin: 'invoices' | 'organize' | 'ledger' = 'invoices') {
  if (!await confirmLeave()) return
  reviewQueue.value = [id]
  reviewOrigin.value = origin
  go({ view: 'review', invoiceId: id })
}

async function openReviewSelection(ids: number[]) {
  if (!ids.length || !await confirmLeave()) return
  reviewQueue.value = ids
  reviewOrigin.value = 'organize'
  go({ view: 'review', invoiceId: ids[0] })
}

async function switchReview(id: number) {
  if (location.value.invoiceId === id || !await confirmLeave()) return
  go({ view: 'review', invoiceId: id })
}

async function backToInvoices(batchId: number | null) {
  if (!await confirmLeave()) return
  const openId = await openBatchId(batchId)
  if (openId !== null) {
    go({ view: reviewOrigin.value === 'ledger' ? 'ledger' : 'organize', invoiceId: null, batchId: openId })
    return
  }
  go({ view: 'invoices', invoiceId: null })
  void invoiceList.value?.refresh()
}

/**
 * 一张填完了。`batchId` 是**这张单据自己**的出处（`intake_sources`）。
 *
 * ⚠️ 不能只看 `reviewOrigin`：它是内存里的一个 ref，刷新一下就回到默认的
 * 「单据库」，从单据库点进来接着填的那一张也一样。于是填完一张就被丢回单据库，
 * 而第 11 节 ⑤ 说好的是整批在整理页里走完（2026-11-24 反馈，第 22 节）。
 * 批次是否仍开放以服务端状态为准；已经收口的批次回单据库。
 */
async function completedInvoice(batchId: number | null) {
  const currentIndex = reviewQueue.value.indexOf(location.value.invoiceId ?? -1)
  if (currentIndex >= 0 && currentIndex + 1 < reviewQueue.value.length) {
    go({ view: 'review', invoiceId: reviewQueue.value[currentIndex + 1] })
    return
  }
  reviewQueue.value = []
  const openId = await openBatchId(batchId)
  if (openId !== null) {
    go({ view: reviewOrigin.value === 'ledger' ? 'ledger' : 'organize', invoiceId: null, batchId: openId })
    return
  }
  go({ view: 'invoices', invoiceId: null })
  invoiceList.value?.showCompleted()
}

/**
 * 整理页底下那个「确认完成所有填写」：此次多文件填表结束（第 22 节）。
 *
 * 落在单据库的「已完成」：刚填完的那几张都在那里。重新读一次 `/current` 是给
 * 「返回上传页」那条路留一个落点，**不再是为了给侧栏改名**——U06 之后侧栏第二项
 * 固定叫「接着整理」，终点是清单。
 */
async function finishedOrganizing() {
  reviewQueue.value = []
  batchFiles.value = []
  await readCurrentBatch()
  go({ view: 'invoices', invoiceId: null })
  invoiceList.value?.showCompleted()
}

/**
 * Browser back / forward. The URL already changed when this runs, so a user who
 * decides to stay gets the previous view pushed back on.
 */
async function syncHistory() {
  const next = readWorkspaceLocation()
  const current = location.value
  if (next.view === current.view && next.invoiceId === current.invoiceId && (next.batchId ?? null) === (current.batchId ?? null) && (next.foodItemId ?? null) === (current.foodItemId ?? null) && (next.ingredientTab ?? 'catalog') === (current.ingredientTab ?? 'catalog')) return
  if (pendingLeaveReason() && !await confirmLeave()) {
    writeWorkspaceLocation(current)
    return
  }
  if ((next.view === 'organize' || next.view === 'ledger') && await openBatchId(next.batchId) === null) {
    replaceClosedBoard()
    return
  }
  if (current.view === 'batch' && next.view !== 'batch') batchFiles.value = []
  location.value = next
  if (next.view === 'invoices') void invoiceList.value?.refresh()
}

async function checkConnection() {
  serviceState.value = 'checking'
  serviceError.value = ''
  const [health, categories] = await Promise.allSettled([getHealth(), getCategories()])
  const failures: string[] = []
  if (health.status === 'rejected') failures.push(errorMessage(health.reason))
  if (categories.status === 'rejected') failures.push(errorMessage(categories.reason))
  if (failures.length) {
    serviceState.value = 'error'
    serviceText.value = '连接中断'
    serviceError.value = [...new Set(failures)].join('；')
  } else if (categories.status === 'fulfilled') {
    serviceState.value = 'ready'
    serviceText.value = `已连接 · ${categories.value.items.length} 个分类`
  }
}

onMounted(() => {
  location.value = readWorkspaceLocation()
  boardRoutePending.value = location.value.view === 'organize' || location.value.view === 'ledger'
  stopHistory = onWorkspaceHistoryChange(() => { void syncHistory() })
  stopUnload = watchPageUnload()
  cameraEntry.value = hasSeparateCameraEntry()
  void checkConnection()
  void readCurrentBatch()
  void verifyInitialBoard()
})
onUnmounted(() => { stopHistory(); stopUnload() })
</script>

<template>
  <view class="shell" :class="{ 'review-shell': isReview }">
    <view id="workspace-sidebar" class="sidebar" role="navigation" aria-label="工作台导航">
      <text class="sidebar-brand">Inventory</text>
      <text class="sidebar-caption">采购单据工作台</text>
      <!-- U10：**侧栏没有「接着整理」了**。没做完的上传任务是单据库「待处理」里的
           文件夹卡片，上传页与整理页都从那张卡进去——「没做完的东西」只有一个地方
           找，而不是横幅在这儿、清单在那儿。 -->
      <button class="sidebar-link" :class="{ active: location.view === 'invoices' || location.view === 'review' || location.view === 'upload' || location.view === 'batch' || location.view === 'organize' || location.view === 'ledger' }" :aria-current="location.view === 'invoices' ? 'page' : undefined" @click="navigate('invoices')">单据库</button>
      <button class="sidebar-link" :class="{ active: location.view === 'ingredients' }" :aria-current="location.view === 'ingredients' ? 'page' : undefined" @click="navigate('ingredients')">食材</button>
    </view>
    <view class="main-area">
      <view class="content-wrap">
        <view v-if="serviceState !== 'ready' || location.view === 'home' || !isReview" class="connection-line" role="status" aria-live="polite">
          <text class="connection-dot" :class="serviceState" aria-hidden="true"></text>
          <text>{{ serviceText }}</text>
          <button v-if="serviceState === 'error'" class="retry" @click="checkConnection">重试</button>
        </view>
        <text v-if="serviceError" class="service-error" role="alert">{{ serviceError }}</text>
        <text v-if="uploadPickError && location.view !== 'home'" class="upload-pick-error" role="alert">{{ uploadPickError }}</text>
        <!-- U10：打不开那个任务（作废了、服务不通）要说在单据库这一页上，卡片就在下面。 -->
        <text v-if="batchOpenError" class="upload-pick-error" role="alert">{{ batchOpenError }}</text>

        <view v-if="location.view === 'home'" class="home">
          <text class="home-brand">Inventory</text>
          <text class="home-subtitle">采购单据工作台</text>
          <view class="home-actions">
            <!-- U08：能拍照的设备上两个**并排**的按钮——相机直达相机、文件直达文件，
                 谁都不先问一句。点哪个都是一次点击，都进同一个批次（第 11 节 ①）。
                 桌面仍只有一个「上传单据」，不多摆一个按不动的相机。 -->
            <view v-if="cameraEntry" class="home-pair">
              <button class="home-action primary camera" @click="shootPhoto"><text class="home-action-title">拍照</text><text class="home-action-description">直接开相机，拍完接着拍下一张</text></button>
              <button class="home-action" @click="openDocumentUpload"><text class="home-action-title">选择文件</text><text class="home-action-description">图片、PDF、CSV 或 XLSX</text></button>
            </view>
            <button v-else class="home-action primary" @click="openDocumentUpload"><text class="home-action-title">上传单据</text><text class="home-action-description">选择图片、PDF、CSV 或 XLSX；手机拍照后可继续上传</text></button>
            <!-- U10：没做完的上传任务在单据库「待处理」里，不再单设一个入口。 -->
            <button class="home-action" @click="navigate('invoices')"><text class="home-action-title">单据库</text><text class="home-action-description">待处理、已完成，还没整理完的上传任务也在这里</text></button>
            <button class="home-action" @click="navigate('ingredients')"><text class="home-action-title">食材</text><text class="home-action-description">维护食材与查看价格</text></button>
          </view>
          <text v-if="uploadPickError" class="upload-pick-error" role="alert">{{ uploadPickError }}</text>
        </view>
        <InvoiceUpload v-if="location.view === 'upload'" mode="create" :initial-files="uploadFiles" :auto-start="true" @uploaded="finishedUpload" @open-existing="finishedUpload" @open-batch="openBatchFromLegacy" @close="navigate('invoices')" />
        <IntakeBatchUpload v-if="location.view === 'batch'" :batch-id="location.batchId" :initial-files="batchFiles" @opened="batchOpened" @list="navigate('invoices')" @organize="openOrganize" />
        <view v-if="!boardRoutePending && (location.view === 'organize' || location.view === 'ledger')" class="intake-views">
          <IntakeOrganizer v-if="seenOrganize" v-show="location.view === 'organize'" :active="location.view === 'organize'" :batch-id="location.batchId" :auto-recognize="organizeAutoRecognize" @opened="batchOpened" @upload="backToBatchUpload" @ledger="switchIntakeView('ledger')" @review="openReviewSelection" @finished="finishedOrganizing" />
          <IntakeLedger v-if="seenLedger" v-show="location.view === 'ledger'" :active="location.view === 'ledger'" :batch-id="location.batchId" @opened="batchOpened" @upload="backToBatchUpload" @cards="switchIntakeView('organize')" @review="openReview($event, 'ledger')" />
        </view>
        <InvoiceList v-show="location.view === 'invoices'" ref="invoiceList" @open="openReview" @open-batch="openUnfinishedBatch" @open-organize="undoInBatch" @upload="openDocumentUpload" @shoot="shootPhoto" />
        <view v-if="location.view === 'review' && reviewQueue.length > 1" class="review-queue">
          <text>本次选中 {{ reviewQueue.length }} 张单据，分别填表</text>
          <button v-for="(id, index) in reviewQueue" :key="id" class="ui-button secondary"
            :class="{ active: location.invoiceId === id }" @click="switchReview(id)">
            第 {{ index + 1 }} 张 · 单据 #{{ id }}
          </button>
        </view>
        <InvoiceDetail v-if="location.view === 'review'" :invoice-id="location.invoiceId" @back="backToInvoices" @saved="invoiceList?.refresh()" @completed="completedInvoice" @open-existing="openReview" />
        <view v-if="location.view === 'ingredients'" class="ingredients-workspace">
          <IngredientList v-if="location.ingredientTab !== 'prices'" @open-prices="selectIngredientTab('prices')" />
          <PriceWorkspace v-else :food-item-id="location.foodItemId ?? null" @select="selectPriceFoodItem" @back="selectIngredientTab('catalog')" />
        </view>
      </view>
    </view>
  </view>
</template>

<style scoped>
.shell { display: flex; min-height: 100vh; background: var(--canvas); }
.sidebar { position: sticky; top: 0; display: flex; flex: 0 0 216px; flex-direction: column; align-self: flex-start; gap: 6px; min-height: 100vh; padding: 29px 16px; background: var(--green); }
.sidebar-brand { margin: 0 12px; color: #fff; font-size: 25px; font-weight: 750; }
.sidebar-caption { margin: 0 12px 30px; color: #d8eee3; font-size: 12px; }
.sidebar-link { display: block; width: 100%; min-height: 48px; margin: 0; padding: 10px 13px; border: 0; border-radius: 9px; background: transparent; color: #fff; font-size: 16px; font-weight: 600; text-align: left; cursor: pointer; }
.sidebar-link::after { border: 0; }
.sidebar-link.active { background: #f0f7f2; color: var(--green); }
.sidebar-link:hover:not(:disabled):not(.active), .sidebar-link:focus-visible:not(.active) { background: #ffffff24; }
.sidebar-link.active:hover, .sidebar-link.active:focus-visible { background: #fff; }
.sidebar-link:disabled { opacity: .45; cursor: not-allowed; }
.main-area { min-width: 0; flex: 1; }
.content-wrap { max-width: 1440px; margin: 0 auto; padding: 24px 32px 48px; }
.review-shell .content-wrap { max-width: none; padding: 12px 20px 24px; }

.review-queue { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; margin-bottom: 12px; }
.review-queue .active { border-color: var(--green); color: var(--green); font-weight: 700; }
.home { min-height: min(78vh, 720px); display: flex; flex-direction: column; align-items: center; justify-content: center; padding: 32px 0 80px; text-align: center; }
.home-brand { color: var(--ink); font-size: clamp(36px, 6vw, 64px); font-weight: 750; }
.home-subtitle { margin-top: 8px; color: var(--muted); font-size: 18px; }
.home-actions { width: min(100%, 480px); display: flex; flex-direction: column; gap: 18px; margin-top: 50px; }
.home-action { min-height: 110px; display: flex; flex-direction: column; align-items: flex-start; justify-content: center; gap: 8px; margin: 0; padding: 22px 28px; border: 1px solid var(--line); border-radius: 12px; background: #fff; color: var(--ink); text-align: left; cursor: pointer; }
.home-action.primary { border-color: var(--green); background: var(--green); color: #fff; }
/* 两个按钮一行并排；相机那个占宽一些，它是「大的」那一个。 */
.home-pair { display: flex; gap: 14px; }
.home-pair .home-action { flex: 1 1 0; min-width: 0; }
.home-pair .home-action.camera { flex: 1.45 1 0; }
.home-action-title { font-size: 22px; font-weight: 700; }
.home-action-description { font-size: 13px; opacity: .8; }
.upload-pick-error { margin-top: 20px; color: var(--error); font-size: 14px; }
.connection-line { min-height: 28px; display: flex; align-items: center; justify-content: flex-end; gap: 8px; margin-bottom: 16px; color: var(--muted); font-size: 12px; }
.connection-dot { width: 8px; height: 8px; flex: none; border-radius: 50%; background: #889c8e; }
.connection-dot.ready { background: var(--green); }
.connection-dot.error { background: var(--error); }
.retry { min-height: 44px; min-width: 44px; margin: 0 0 0 4px; padding: 8px; border: 0; background: transparent; color: var(--green); font-size: 12px; cursor: pointer; }
.retry::after { border: 0; }
.service-error { display: block; margin: -8px 0 16px; color: var(--error); font-size: 13px; text-align: right; }
@media (max-width: 899px), (max-width: 1199px) and (orientation: portrait), (max-width: 1199px) and (pointer: coarse) {
  .shell { display: block; }
  .sidebar { position: fixed; z-index: 13; top: auto; right: 0; bottom: 0; left: 0; width: auto; min-height: 0; display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); align-items: stretch; gap: 4px; padding: 7px 8px calc(7px + env(safe-area-inset-bottom)); box-shadow: 0 -4px 18px #153b2b24; }
  .sidebar-brand, .sidebar-caption { display: none; }
  .sidebar-link { min-width: 0; min-height: 52px; display: flex; align-items: center; justify-content: center; padding: 6px 4px; font-size: clamp(11px, 3vw, 14px); line-height: 1.25; text-align: center; }
  .content-wrap { padding: 12px 16px calc(92px + env(safe-area-inset-bottom)); }
  .review-shell .content-wrap { padding: 12px 16px calc(92px + env(safe-area-inset-bottom)); }
  .connection-line { justify-content: flex-start; min-height: 24px; margin-bottom: 12px; }
  .service-error { margin: -4px 0 12px; text-align: left; }
  .home { min-height: 75vh; padding: 20px 0 60px; }
  .home-actions { margin-top: 32px; }
}
</style>
