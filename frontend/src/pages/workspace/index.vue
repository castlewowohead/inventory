<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import InvoiceList from '../../features/invoices/InvoiceList.vue'
import InvoiceUpload from '../../features/invoices/InvoiceUpload.vue'
import InvoiceDetail from '../../features/invoices/InvoiceDetail.vue'
import IntakeBatchUpload from '../../features/invoices/IntakeBatchUpload.vue'
import CameraSession from '../../features/invoices/CameraSession.vue'
import IntakeOrganizer from '../../features/invoices/IntakeOrganizer.vue'
import IngredientList from '../../features/ingredients/IngredientList.vue'
import PriceWorkspace from '../../features/prices/PriceWorkspace.vue'
import { ApiError, errorMessage, getCategories, getCurrentIntakeBatch, getHealth, getIntakeBatch, reopenIntakeBatch } from '../../shared/api'
import { confirmLeave } from '../../shared/platform/leaveGuard'
import {
  isCameraCaptureAvailable, isCancelledPick, pickIntakeFiles,
  pickPhotos, type PickedFile
} from '../../shared/platform/filePicker'
import { countLocalPages } from '../../shared/platform/documentPreview'
import { locale, setLocale, syncDocumentLocale, t } from '../../shared/i18n'
import { useWorkspaceRouting, type InvoiceListHandle } from './useWorkspaceRouting'

/**
 * 右上角那一行的三档。
 *
 * ⚠️ 存的是**档位不是文字**（2026-12-26 英译）：原来这里存的是现成的中文串，
 * 切成英文之后那一行会停在上一种语言。档位是 `computed` 出文字的，切语言就跟着变。
 */
const serviceState = ref<'checking' | 'ready' | 'error'>('checking')
const serviceText = computed(() => serviceState.value === 'ready'
  ? t('shared.shell.connected')
  : serviceState.value === 'error'
    ? t('shared.shell.connectionLost')
    : t('shared.shell.connecting'))
const invoiceList = ref<InvoiceListHandle | null>(null)
const uploadFiles = ref<PickedFile[]>([])
const batchFiles = ref<PickedFile[]>([])
const currentBatchId = ref<number | null>(null)
/**
 * 上传页按一次「开始/继续填表」就加一，整理页据此自动开始识别（2026-12-02 反馈：
 * 那个按钮要做的事就是「开始识别」，不该让人进了整理页再点一次）。
 * 从单据库「前往撤销」和直接打开 `?view=organize` **不**加——那两条路是回看或撤销，
 * 不应因为打开页面就触发可能收费的 OCR 调用。
 */
const organizeAutoRecognize = ref(0)
const uploadPickError = ref('')
const batchOpenError = ref('')
const cameraOpen = ref(false)

const { location, boardRoutePending, openBatchId, navigateTo, start, stop } = useWorkspaceRouting({
  list: () => invoiceList.value,
  // 前进后退离开上传批次页：那一摞还没传上去的文件不跟着走。
  onHistoryLeave: (from, to) => { if (from.view === 'batch' && to.view !== 'batch') batchFiles.value = [] }
})
const isReview = computed(() => location.value.view === 'review')

/** 侧栏那两项。离开上传页或批次页时，本地那一摞挑好的文件也就放下了。 */
async function navigate(view: 'invoices' | 'ingredients') {
  if (!await confirmLeave()) return
  batchOpenError.value = ''
  if (location.value.view === 'upload') uploadFiles.value = []
  if (location.value.view === 'batch') batchFiles.value = []
  await navigateTo({ view, invoiceId: null, ingredientTab: 'catalog' }, { confirm: false, list: 'refresh' })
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
      await navigateTo({ view: 'upload', invoiceId: null }, { confirm: false })
      return
    }
    batchFiles.value = files
    await navigateTo({ view: 'batch', invoiceId: null, batchId: null }, { confirm: false })
  }).catch((error) => {
    if (!isCancelledPick(error)) uploadPickError.value = errorMessage(error)
  })
}

/**
 * H5 从这里打开应用内连续拍照；App 仍调用系统相机拍一张。
 *
 * App 的 `uni.chooseImage` 仍在点击回调中直接调用。
 *
 * 结束拍照后**一律进批次页**，不走「一份单据直接进填写页」那条捷径：下一张还在手上，
 * 把人丢进填表页就等于让他为每一张纸走一遍首页。只拍了一张也不多一步——批次页
 * 上「开始填表」就在那里，整理页处理一份文件没有问题（第 11 节 ①）。
 */
function shootPhoto() {
  uploadPickError.value = ''
  // #ifdef H5
  cameraOpen.value = true
  // #endif
  // #ifndef H5
  pickPhotos('camera', 1).then(async (files) => {
    if (!files.length) return
    if (!await confirmLeave()) return
    batchFiles.value = files
    await navigateTo({ view: 'batch', invoiceId: null, batchId: null }, { confirm: false })
  }).catch((error) => {
    if (!isCancelledPick(error)) uploadPickError.value = errorMessage(error)
  })
  // #endif
}

async function cameraFinished(files: PickedFile[]) {
  cameraOpen.value = false
  if (!files.length) return
  batchFiles.value = files
  await navigateTo({ view: 'batch', invoiceId: null, batchId: null }, { confirm: false })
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
  await navigateTo({ view: 'batch', invoiceId: null, batchId: currentBatchId.value }, { confirm: false })
}

/** 服务端给了这一批的号；把它补进地址栏，刷新才回得来。 */
function batchOpened(id: number) {
  currentBatchId.value = id
  const view = location.value.view
  if ((view === 'batch' || view === 'organize') && location.value.batchId !== id) {
    void navigateTo({ view, invoiceId: null, batchId: id }, { confirm: false, replace: true })
  }
}

/**
 * 上传页 → 整理页。Asks first: the upload queue is local, not on the server.
 *
 * ⚠️ 自动识别只在真的落到整理页时才加一次：批次要是已经结束了，这一下是回单据库，
 * 不该给下一次打开整理页留一个「进去就开始读纸」的欠账。
 */
async function openOrganize(id: number) {
  if (!await confirmLeave()) return
  batchFiles.value = []
  if (await openBatchId(id) === null) {
    await navigateTo({ view: 'invoices', invoiceId: null }, { confirm: false })
    return
  }
  organizeAutoRecognize.value += 1
  await navigateTo({ view: 'organize', invoiceId: null, batchId: id }, { confirm: false })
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
    else if (batch.status !== 'open') throw new Error(t('shared.workspace.uploadVoided'))
    batchFiles.value = []
    await navigateTo({ view, invoiceId: null, batchId: id }, { confirm: false })
  } catch (error) { batchOpenError.value = errorMessage(error) }
}

/**
 * 「前往撤销」：删不了的那一批里有人正在填表，这一下把人送到整理页——
 * 「撤回填表」就在那张卡片上。⚠️ **不触发自动识别**：这条路要做的是撤销，
 * 不是接着读纸。
 */
const undoInBatch = (id: number) => openUnfinishedBatch(id, 'organize')

async function backToBatchUpload() {
  await navigateTo({ view: 'batch', invoiceId: null, batchId: currentBatchId.value })
}

async function readCurrentBatch() {
  try { currentBatchId.value = (await getCurrentIntakeBatch()).id }
  catch (reason) { if (reason instanceof ApiError && reason.status === 404) currentBatchId.value = null }
}

/** 传完一份单据就直接进它的填写页，**改写**掉上传页那一条：后退不该回到已经传完的队列。 */
function finishedUpload(id: number) {
  uploadFiles.value = []
  void navigateTo({ view: 'review', invoiceId: id }, { confirm: false, replace: true })
  void invoiceList.value?.refresh()
}

function selectPriceFoodItem(id: number | null) {
  void navigateTo({ view: 'ingredients', invoiceId: null, foodItemId: id, ingredientTab: 'prices' }, { confirm: false })
}

async function selectIngredientTab(tab: 'catalog' | 'prices') {
  await navigateTo({ view: 'ingredients', invoiceId: null, foodItemId: tab === 'prices' ? location.value.foodItemId : null, ingredientTab: tab })
}

/**
 * 一次只开一张（2026-12-13：整批勾选填表那条路已撤下）。
 *
 * `fromBatchId` 是**从哪儿进来的**，不是这张单据的出处：整理页上点卡片进来才有，
 * 单据库里点单据卡进来是 `null`。它写进地址栏（`?view=review&invoice=N&batch=M`），
 * 所以刷新之后返回键仍旧认得路。
 */
async function openReview(id: number, fromBatchId: number | null = null) {
  await navigateTo({ view: 'review', invoiceId: id, batchId: fromBatchId })
}

/**
 * 带着当前这一页记着的入口再开一张。
 *
 * 两个地方用它：整理页上点「开始填表」（入口就是这一批），以及填写页里跳到另一张
 * 已有的单据（入口不变，还是刚才那个）。
 */
const openReviewFromHere = (id: number) => openReview(id, location.value.batchId ?? null)

/**
 * 填写页上的「返回」和「填完一张」共用的去向：**从哪儿进来回哪儿去**。
 *
 * ⚠️ 2026-12-14 改：原先两处都看这张单据的出处（`intake_sources`），于是从单据库
 * 点开一张来自某个未收口批次的单据，返回会把人甩到整理页——用户实测反馈。出处现在
 * 只管「这几页是哪来的」，去向只认入口。入口记在地址栏的 `batch` 上，刷新不丢。
 *
 * 批次是否仍开放以服务端状态为准（`checkBatch`）；已经结束的、以及没有入口的，
 * 都回单据库。
 */
async function backToInvoices(batchId: number | null) {
  await navigateTo({ view: 'organize', invoiceId: null, batchId }, { checkBatch: true, list: 'refresh' })
}

/** 一张填完了，去向同上。 */
async function completedInvoice(batchId: number | null) {
  await navigateTo({ view: 'organize', invoiceId: null, batchId }, { confirm: false, checkBatch: true, list: 'completed' })
}

/**
 * 整理页底下那个「确认完成所有填写」：此次多文件填表结束（第 22 节）。
 *
 * 落在单据库的「已完成」：刚填完的那几张都在那里。重新读一次 `/current` 是给
 * 「返回上传页」那条路留一个落点，**不再是为了给侧栏改名**——U06 之后侧栏第二项
 * 固定叫「接着整理」，终点是清单。
 */
async function finishedOrganizing() {
  batchFiles.value = []
  await readCurrentBatch()
  await navigateTo({ view: 'invoices', invoiceId: null }, { confirm: false, list: 'completed' })
}

/**
 * 右上角那一行「连上了没有」。
 *
 * ⚠️ 2026-12-14 实测：它原来**只在页面打开时探一次**。上传到一半把后端停掉，
 * 页面上红字已经写着传不上去了，这一行还亮着绿点说「已连接」——员工更愿意信
 * 那个绿点。所以改成定时重探，外加浏览器自己的 online / offline 事件。
 *
 * silent：定时那一次不把圆点打回灰色的「正在连接…」，不然每 15 秒闪一下。
 */
async function checkConnection(silent = false) {
  if (!silent) serviceState.value = 'checking'
  const [health, categories] = await Promise.allSettled([getHealth(), getCategories()])
  // 具体是哪一个接口炸了，由各页自己的失败卡片说；这一行只回答「连上了没有」。
  if (health.status === 'rejected' || categories.status === 'rejected') {
    serviceState.value = 'error'
  } else if (categories.status === 'fulfilled') {
    // 分类数是开发期的自检读数，对用着单据库的人没有意义（2026-12-14 用户确认）。
    serviceState.value = 'ready'
  }
}
let connectionTimer: ReturnType<typeof setInterval> | null = null
function connectionLost() { serviceState.value = 'error' }
function recheckConnection() { void checkConnection(true) }

onMounted(() => {
  // ⚠️ uni 挂载时按 `src/pages.json` 的 `navigationBarTitleText`（中文）覆写了一遍
  // `document.title`，所以挂载完再按当前语言设一次（英文版开发计划第 4 次实测）。
  syncDocumentLocale()
  start()
  void checkConnection()
  void readCurrentBatch()
  connectionTimer = setInterval(recheckConnection, 15000)
  // #ifdef H5
  window.addEventListener('offline', connectionLost)
  window.addEventListener('online', recheckConnection)
  window.addEventListener('focus', recheckConnection)
  // #endif
})
onUnmounted(() => {
  stop()
  if (connectionTimer) clearInterval(connectionTimer)
  // #ifdef H5
  window.removeEventListener('offline', connectionLost)
  window.removeEventListener('online', recheckConnection)
  window.removeEventListener('focus', recheckConnection)
  // #endif
})
</script>

<template>
  <view class="shell" :class="{ 'review-shell': isReview }">
    <view id="workspace-sidebar" class="sidebar" role="navigation" :aria-label="t('shared.shell.nav')">
      <text class="sidebar-brand">Inventory</text>
      <text class="sidebar-caption">{{ t('shared.shell.brandCaption') }}</text>
      <!-- U10：**侧栏没有「接着整理」了**。没做完的上传任务是单据库「待处理」里的
           文件夹卡片，上传页与整理页都从那张卡进去——「没做完的东西」只有一个地方
           找，而不是横幅在这儿、清单在那儿。 -->
      <button class="sidebar-link" :class="{ active: location.view === 'invoices' || location.view === 'review' || location.view === 'upload' || location.view === 'batch' || location.view === 'organize' }" :aria-current="location.view === 'invoices' ? 'page' : undefined" @click="navigate('invoices')">{{ t('shared.shell.invoices') }}</button>
      <button class="sidebar-link" :class="{ active: location.view === 'ingredients' }" :aria-current="location.view === 'ingredients' ? 'page' : undefined" @click="navigate('ingredients')">{{ t('shared.shell.ingredients') }}</button>
      <!-- 中英开关（英文版开发计划第 1 次，2026-12-26）。
           ⚠️ 放侧栏**底部**：侧栏是全站唯一每页都在的地方，而语言不是一个栏目，
           不该混进上面那两项里（`margin-top: auto` 把它顶到底）。
           ⚠️ **窄屏（底栏模式）下它不渲染**，和 brand / 副标题一样——底栏只有两格
           是 U10 带日期的版面决定，这一轮不改版面（用户 2026-12-26 拍板）。
           已知代价：只用手机的人切不了语言，留给移动端那一轮。
           ⚠️ 两档都印各自语言的原文（`中文` / `English`），英文界面上那两个中文字
           是给中文用户认路的，不算 CJK 泄漏。 -->
      <view class="sidebar-language" role="group" :aria-label="t('shared.shell.language')">
        <button class="language-option" :class="{ selected: locale === 'zh' }" :aria-pressed="locale === 'zh'" @click="setLocale('zh')">{{ t('shared.shell.languageZh') }}</button>
        <button class="language-option" :class="{ selected: locale === 'en' }" :aria-pressed="locale === 'en'" @click="setLocale('en')">{{ t('shared.shell.languageEn') }}</button>
      </view>
    </view>
    <view class="main-area">
      <view class="content-wrap">
        <view v-if="serviceState !== 'ready' || !isReview" class="connection-line" role="status" aria-live="polite">
          <text class="connection-dot" :class="serviceState" aria-hidden="true"></text>
          <text>{{ serviceText }}</text>
          <!-- ⚠️ 这一行上**没有「重试」按钮**（2026-12-19 第 8 次通查拆掉）。
               断线时页面上原来有两个重试：这一行一个、下面那张失败卡片一个，
               与「一个故障一个重试」不符。第 1 次保留它是因为当时这一行只在打开
               页面时探一次，它是唯一的重探入口；第 2 次改成每 15 秒重探加浏览器的
               online / offline / focus 事件之后，这个理由不成立了——网络一回来
               这一行自己就变绿，不需要人点。真正要人点的那一下（把这一页的内容
               重新读回来）在各页自己的失败卡片上，那才是一个故障对应的那一个重试。 -->
        </view>
        <!-- ⚠️ 这里原来还有一行红字，内容和下面各页自己的失败提示一字不差——
             同一个故障在页面上说三遍、给两个重试按钮（2026-12-14 实跑可见）。
             具体报错移到各页自己的失败卡片里，这儿只留「连上了没有」。 -->
        <text v-if="uploadPickError" class="upload-pick-error" role="alert">{{ uploadPickError }}</text>
        <!-- U10：打不开那个任务（作废了、服务不通）要说在单据库这一页上，卡片就在下面。 -->
        <text v-if="batchOpenError" class="upload-pick-error" role="alert">{{ batchOpenError }}</text>

        <InvoiceUpload v-if="location.view === 'upload'" mode="create" :initial-files="uploadFiles" :auto-start="true" @uploaded="finishedUpload" @open-existing="finishedUpload" @open-batch="openBatchFromLegacy" @close="navigate('invoices')" />
        <IntakeBatchUpload v-if="location.view === 'batch'" :batch-id="location.batchId" :initial-files="batchFiles" @opened="batchOpened" @list="navigate('invoices')" @organize="openOrganize" />
        <IntakeOrganizer v-if="!boardRoutePending && location.view === 'organize'" :active="true" :batch-id="location.batchId" :auto-recognize="organizeAutoRecognize" @opened="batchOpened" @upload="backToBatchUpload" @review="openReviewFromHere" @finished="finishedOrganizing" />
        <InvoiceList v-show="location.view === 'invoices'" ref="invoiceList" @open="openReview" @open-batch="openUnfinishedBatch" @open-organize="undoInBatch" @upload="openDocumentUpload" @shoot="shootPhoto" />
        <InvoiceDetail v-if="location.view === 'review'" :invoice-id="location.invoiceId" :return-batch-id="location.batchId ?? null" @back="backToInvoices" @saved="invoiceList?.refresh()" @completed="completedInvoice" @open-existing="openReviewFromHere" />
        <view v-if="location.view === 'ingredients'" class="ingredients-workspace">
          <IngredientList v-if="location.ingredientTab !== 'prices'" @open-prices="selectIngredientTab('prices')" />
          <PriceWorkspace v-else :food-item-id="location.foodItemId ?? null" @select="selectPriceFoodItem" @back="selectIngredientTab('catalog')" />
        </view>
      </view>
    </view>
    <CameraSession v-if="cameraOpen && location.view === 'invoices'" @finish="cameraFinished" />
  </view>
</template>

<style scoped>
/* 绿色画在 shell 上，侧栏自己仍然只有一屏高并且 sticky：页面一长，左边那条绿色
   不会在 100vh 处断掉，露出一截空白画布（2026-12-14 实跑可见）。 */
.shell { display: flex; min-height: 100vh; background: var(--green); }
.sidebar { position: sticky; top: 0; display: flex; flex: 0 0 216px; flex-direction: column; align-self: flex-start; gap: 6px; min-height: 100vh; padding: 29px 16px; background: var(--green); }
.sidebar-brand { margin: 0 12px; color: #fff; font-size: 25px; font-weight: 750; }
.sidebar-caption { margin: 0 12px 30px; color: #d8eee3; font-size: 14px; }
.sidebar-link { display: block; width: 100%; min-height: 48px; margin: 0; padding: 10px 13px; border: 0; border-radius: 9px; background: transparent; color: #fff; font-size: 16px; font-weight: 600; text-align: left; cursor: pointer; }
.sidebar-link::after { border: 0; }
.sidebar-link.active { background: #f0f7f2; color: var(--green); }
.sidebar-link:hover:not(:disabled):not(.active), .sidebar-link:focus-visible:not(.active) { background: #ffffff24; }
.sidebar-link.active:hover, .sidebar-link.active:focus-visible { background: #fff; }
.sidebar-link:disabled { opacity: .45; cursor: not-allowed; }
/* 中英开关：顶到侧栏底部，上面一条细分隔线。点击区 44px、字号 15px
   （`PRODUCT.md` 的硬性要求：≥44×44px、次要说明 ≥14px）。 */
.sidebar-language { display: flex; gap: 6px; margin: auto 12px 0; padding-top: 14px; border-top: 1px solid #ffffff2e; }
.language-option { flex: 1; min-width: 0; min-height: 44px; margin: 0; padding: 8px 6px; border: 0; border-radius: 8px; background: transparent; color: #d8eee3; font-size: 15px; line-height: 1.25; cursor: pointer; }
.language-option::after { border: 0; }
.language-option.selected { background: #f0f7f2; color: var(--green); font-weight: 600; }
.language-option:hover:not(.selected), .language-option:focus-visible:not(.selected) { background: #ffffff24; color: #fff; }
.main-area { min-width: 0; flex: 1; background: var(--canvas); }
.content-wrap { max-width: 1440px; margin: 0 auto; padding: 24px 32px 48px; }
.review-shell .content-wrap { max-width: none; padding: 12px 20px 24px; }

.upload-pick-error { margin-top: 20px; color: var(--error); font-size: 14px; }
.connection-line { min-height: 28px; display: flex; align-items: center; justify-content: flex-end; gap: 8px; margin-bottom: 16px; color: var(--ink); font-size: 14px; }
.connection-dot { width: 8px; height: 8px; flex: none; border-radius: 50%; background: #889c8e; }
.connection-dot.ready { background: var(--green); }
.connection-dot.error { background: var(--error); }
@media (max-width: 899px), (max-width: 1199px) and (orientation: portrait), (max-width: 1199px) and (pointer: coarse) {
  /* 底栏模式下绿色回到侧栏自己身上，不然 shell 的绿会铺满整页。 */
  .shell { display: block; background: var(--canvas); }
  /* U10 撤掉「接着整理」之后只剩两个栏目，格子也要跟着从 3 收到 2——
     留着三格会空出右边三分之一（2026-12-14 实跑可见）。 */
  .sidebar { position: fixed; z-index: 13; top: auto; right: 0; bottom: 0; left: 0; width: auto; min-height: 0; display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); align-items: stretch; gap: 4px; padding: 7px 8px calc(7px + env(safe-area-inset-bottom)); box-shadow: 0 -4px 18px #153b2b24; }
  /* 底栏模式：brand、副标题和中英开关都收起来。开关收起是 2026-12-26 用户拍板的，
     理由是底栏只有两格（U10）属于带日期的版面决定，英译这一轮不改版面。 */
  .sidebar-brand, .sidebar-caption, .sidebar-language { display: none; }
  .sidebar-link { min-width: 0; min-height: 52px; display: flex; align-items: center; justify-content: center; padding: 6px 4px; font-size: clamp(14px, 3.6vw, 16px); line-height: 1.25; text-align: center; }
  .content-wrap { padding: 12px 16px calc(92px + env(safe-area-inset-bottom)); }
  .review-shell .content-wrap { padding: 12px 16px calc(92px + env(safe-area-inset-bottom)); }
  .connection-line { justify-content: flex-start; min-height: 24px; margin-bottom: 12px; }
}
</style>
