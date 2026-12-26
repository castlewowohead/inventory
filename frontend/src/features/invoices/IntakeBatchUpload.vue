<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import {
  ApiError, createIntakeBatch, discardIntakeBatchFile, errorMessage, getCurrentIntakeBatch,
  getIntakeBatch, getIntakeItems, processIntakeBatch,
  type IntakeBatch, type IntakeBatchFile, type IntakeSource
} from '../../shared/api'
import { formatBytes, formatLocalClock } from '../../shared/format'
import {
  hasSeparateCameraEntry, isCancelledPick, pickIntakeFiles, pickPhotos, type PickedFile
} from '../../shared/platform/filePicker'
import { registerLeaveGuard } from '../../shared/platform/leaveGuard'
import { uploadOne, type UploadHandle } from '../../shared/platform/upload'
import { DEFAULT_MAX_BYTES, extensionOf } from './uploadQueue'
import SpreadsheetImport from './SpreadsheetImport.vue'
import CameraSession from './CameraSession.vue'
import InvoiceIconPreview from './InvoiceIconPreview.vue'
import OriginalDocumentViewer from './OriginalDocumentViewer.vue'
import { t } from '../../shared/i18n'

const props = withDefaults(defineProps<{ batchId?: number | null; initialFiles?: PickedFile[] }>(), {
  batchId: null, initialFiles: () => []
})
const emit = defineEmits<{ opened: [id: number]; list: []; organize: [id: number] }>()
type LocalItem = { key: number; file: PickedFile; state: 'ready' | 'invalid' | 'uploading' | 'done' | 'failed'; progress: number; message: string }
/** 一份文件的第一页，用来画缩略图和放大看。 */
type PagePreview = {
  batchId: number; fileId: number; itemId: number; version: number
  name: string; kind: 'page' | 'row'; pageNo: number | null; rowNo: number | null; isFake: boolean
}
const batch = ref<IntakeBatch | null>(null)
const queue = ref<LocalItem[]>([])
const loading = ref(true)
/**
 * ⚠️ 「没问到」和「没有」是两回事，必须分开。
 *
 * 2026-12-14 实测：后端停掉之后打开这一页，它显示「当前没有正在整理的批次。」外加
 * 一个绿色「新建一批」——而服务器上那 8 份文件好好躺着。员工按下那个按钮就会多出
 * 第二个上传任务，把同一次进货劈成两半。
 *
 * 所以只有**服务器明确答了 404**（`/current` 说现在没有正在进行的）才算「没有」；
 * 其它任何失败都只能说「连接不上」，并且在那之前不给任何会写数据的按钮。
 */
const loadFailed = ref(false)
const noBatch = ref(false)
const running = ref(false)
const processing = ref(false)
const error = ref('')
const tableKey = ref<number | null>(null)
const askRemove = ref<IntakeBatchFile | null>(null)
const removing = ref(false)
const removeFailed = ref('')
const notice = ref('')
const cameraOpen = ref(false)
const preview = ref<PagePreview | null>(null)
/** 每份文件的首页，`batch_file_id` → 那一页。读不到就是没有，不报错。 */
const firstPages = ref<Record<number, PagePreview>>({})
let previewKey = ''
let nextKey = 0
let stopped = false
/** 人按了「中断上传」：当前这一份停掉，后面排队的也不再开始。 */
let aborting = false
let active: UploadHandle<unknown> | null = null
let poll: ReturnType<typeof setInterval> | null = null
const tableItem = computed(() => queue.value.find((item) => item.key === tableKey.value) ?? null)
const pendingCount = computed(() => queue.value.filter((item) => item.state === 'ready' || item.state === 'failed').length)
/**
 * 「这次要传的文件」里还该露面的几行：**传上去了的就从这儿消失**。它们已经出现在
 * 上面的「已保存的文件」里，留在这儿就是同一份文件在一页上写两遍——2026-12-14
 * 用户实测：传 2 份文件，页面看着像 4 份。
 *
 * ⚠️ 表格那一行是例外：「导入表格」面板还开着的时候（`tableKey`）它得留着，
 * 面板关掉之前不能让人手底下的那一行凭空没了。
 */
const chosenRows = computed(() => queue.value.filter((item) => item.state !== 'done' || item.key === tableKey.value))
const canUpload = computed(() => batch.value?.status === 'open')
const canStartFilling = computed(() => !!batch.value?.files.length
  && !running.value && tableKey.value === null && !removing.value)
/** 已经有页进了填表，那就不是「开始」而是「继续」。 */
const fillingStarted = computed(() => (batch.value?.files ?? []).some((file) => file.handed_off_item_count > 0))
const uploadTotal = computed(() => queue.value.filter((item) => item.state !== 'invalid').length)
const uploadDone = computed(() => queue.value.filter((item) => item.state === 'done' || item.state === 'failed').length)
/**
 * 右上角那个绿按钮的副标题。
 *
 * ⚠️ 这里是**唯一**写得下「还要等多久」的地方。原来整页只有每一行自己的百分比，
 * 传 8 份的时候没有一处回答「还剩几份」（2026-12-14 实测，限速到 60KB/s 复现）。
 */
const primaryHint = computed(() => {
  if (running.value) return t('invoices.batch.hintUploading', {
    done: Math.min(uploadDone.value + 1, uploadTotal.value), total: uploadTotal.value
  })
  if (processing.value) return t('invoices.batch.hintProcessing')
  if (!batch.value?.files.length) return t('invoices.batch.hintEmpty')
  return t('invoices.batch.hintReady', { n: batch.value.files.length })
})
const previewSource = computed<IntakeSource[]>(() => preview.value ? [{
  batch_id: preview.value.batchId, item_id: preview.value.itemId,
  batch_file_id: preview.value.fileId, version: preview.value.version,
  kind: preview.value.kind, page_no: preview.value.pageNo, row_no: preview.value.rowNo,
  original_name: preview.value.name, content_type: null
}] : [])

function startFilling() {
  if (!canStartFilling.value || !batch.value) return
  emit('organize', batch.value.id)
}

function checkFile(file: PickedFile): string | null {
  const ext = extensionOf(file.name)
  if (!['jpg', 'jpeg', 'png', 'pdf', 'heic', 'csv', 'xlsx'].includes(ext)) return t('invoices.batch.badType')
  if (file.size <= 0) return t('invoices.batch.emptyFile')
  if (file.size > DEFAULT_MAX_BYTES) return t('invoices.batch.tooBig', { size: formatBytes(file.size) })
  return null
}
function add(files: PickedFile[]) {
  for (const file of files) {
    const problem = checkFile(file)
    queue.value.push({ key: ++nextKey, file, state: problem ? 'invalid' : 'ready', progress: 0, message: problem ?? '' })
  }
}
function choose() {
  notice.value = ''
  // Keep the picker in the click gesture; a batch can contain more than one invoice.
  pickIntakeFiles().then((files) => { add(files); if (batch.value && !running.value && tableKey.value === null) void run() })
    .catch((reason) => { if (!isCancelledPick(reason)) error.value = errorMessage(reason) })
}
/**
 * 「再拍一张」与「继续选择文件」。
 *
 * H5 相机按钮与单据库共用设备判据和应用内连续拍照页。结束后把已确认照片交给
 * 当前批次的上传队列；App 仍使用系统相机逐张补拍。
 *
 * App 仍然只有相机——它没有可用的混合文件选择器（`pickIntakeFiles` 在那里直接
 * reject），所以「继续选择文件」在那边收起来。
 */
const canShoot = ref(false)
const canChooseFiles = ref(true)
function syncCameraEntry() { canShoot.value = hasSeparateCameraEntry() }
function shoot() {
  notice.value = ''
  // #ifdef H5
  cameraOpen.value = true
  // #endif
  // #ifndef H5
  pickPhotos('camera', 1).then((files) => { add(files); if (batch.value && !running.value && tableKey.value === null) void run() })
    .catch((reason) => { if (!isCancelledPick(reason)) error.value = errorMessage(reason) })
  // #endif
}
function cameraFinished(files: PickedFile[]) {
  cameraOpen.value = false
  if (!files.length) return
  add(files)
  if (batch.value && !running.value && tableKey.value === null) void run()
}
async function refresh() {
  if (!batch.value) return
  try { batch.value = await getIntakeBatch(batch.value.id); error.value = '' }
  // 一次轮询没成功不改版面——卡片还在，上面挂一行红字就够了。版面要不要整个换成
  // 「连接不上」，只由 `boot()` 决定（那时页面上本来就什么都没有）。
  catch { error.value = t('invoices.batch.offline') }
}
/**
 * 每份文件的首页缩略图（2026-12-15 用户拍板）。
 *
 * ⚠️ 不是每次轮询都拉：只有「已读出来的文件」这一组变了才重拉一次。原件是整份
 * 下载再在前端裁剪的，每 2.5 秒来一遍会把带宽和主线程吃光。真正的下载仍然由
 * `InvoiceIconPreview` 滚到可见范围才发起。
 */
async function loadFirstPages() {
  const current = batch.value
  if (!current) return
  const key = current.files.filter((file) => file.status === 'ready').map((file) => file.id).join(',')
  if (key === previewKey) return
  previewKey = key
  if (!key) { firstPages.value = {}; return }
  try {
    const page = await getIntakeItems(current.id, 100, 0, { notPurchase: 'all' })
    const map: Record<number, PagePreview> = {}
    for (const item of page.items) {
      const order = item.page_no ?? item.row_no ?? 0
      const seen = map[item.batch_file_id]
      if (seen && (seen.pageNo ?? seen.rowNo ?? 0) <= order) continue
      map[item.batch_file_id] = {
        batchId: current.id, fileId: item.batch_file_id, itemId: item.id, version: item.version,
        name: item.original_name, kind: item.kind, pageNo: item.page_no, rowNo: item.row_no,
        isFake: item.recognition.is_fake === true
      }
    }
    firstPages.value = map
  } catch {
    // 缩略图是锦上添花，读不到就还是那一行字，不在卡上再多说一句。
    previewKey = ''
  }
}
function pageOf(file: IntakeBatchFile): PagePreview | null {
  const found = firstPages.value[file.id]
  return found && found.kind === 'page' ? found : null
}
/** 画不出图的那一格里写什么。格子小，话要短。 */
function thumbNote(file: IntakeBatchFile): string {
  if (file.status === 'pending') return t('invoices.batch.thumbReading')
  if (file.status === 'failed') return t('invoices.batch.thumbUnreadable')
  if (firstPages.value[file.id]?.kind === 'row') return t('invoices.batch.thumbTable')
  return t(['csv', 'xlsx'].includes(extensionOf(file.original_name))
    ? 'invoices.batch.thumbTable' : 'invoices.batch.thumbNoImage')
}
/** 这份文件读出了几页，或者几行——表格不该说「页」。 */
function fileLine(file: IntakeBatchFile): string {
  const unit = t(['csv', 'xlsx'].includes(extensionOf(file.original_name))
    ? 'invoices.batch.unitRow' : 'invoices.batch.unitPage')
  const state = file.status === 'pending' ? t('invoices.batch.fileReading')
    : file.status === 'ready' ? t('invoices.batch.fileRead', { n: file.item_count ?? 0, unit })
      : file.status === 'failed' ? t('invoices.batch.fileFailed') : t('invoices.batch.fileDeleted')
  return t('invoices.batch.fileMeta', {
    size: formatBytes(file.size), state, clock: formatLocalClock(file.created_at)
  })
}
async function process(retryFailed = false) {
  if (!batch.value || processing.value) return
  processing.value = true
  try { batch.value = (await processIntakeBatch(batch.value.id, retryFailed)).batch; error.value = '' }
  catch (reason) { error.value = errorMessage(reason) }
  finally { processing.value = false }
}
async function boot() {
  loading.value = true
  loadFailed.value = false
  noBatch.value = false
  error.value = ''
  try {
    const opened = props.batchId ? await getIntakeBatch(props.batchId)
      : props.initialFiles.length ? await createIntakeBatch() : await getCurrentIntakeBatch()
    if (stopped) return
    batch.value = opened
    emit('opened', opened.id)
    if (opened.files.some((file) => file.status === 'pending')) void process()
    if (props.initialFiles.length) { add(props.initialFiles); void run() }
  } catch (reason) {
    if (stopped) return
    // 只有服务器亲口说「现在没有正在进行的上传任务」才算没有。
    if (reason instanceof ApiError && reason.status === 404 && props.batchId === null) noBatch.value = true
    else loadFailed.value = true
  } finally { loading.value = false }
}
async function create() {
  loading.value = true
  try {
    const opened = await createIntakeBatch()
    batch.value = opened; noBatch.value = false; loadFailed.value = false
    emit('opened', opened.id); error.value = ''
  }
  catch (reason) { error.value = errorMessage(reason) }
  finally { loading.value = false }
}
function stopUpload() {
  if (!running.value) return
  aborting = true
  active?.abort()
}
async function run(retryFailed = false) {
  if (!canUpload.value || !batch.value || running.value || tableKey.value !== null) return
  running.value = true
  aborting = false
  try {
    for (const item of queue.value) {
      if (stopped || aborting) break
      if (item.state !== 'ready' && !(retryFailed && item.state === 'failed')) continue
      if (['csv', 'xlsx'].includes(extensionOf(item.file.name))) { tableKey.value = item.key; break }
      item.state = 'uploading'; item.progress = 0; item.message = ''
      active = uploadOne(`/api/intake-batches/${batch.value.id}/files`, item.file, {
        fieldName: 'file', context: 'batch', onProgress: (value) => { item.progress = value.progress }
      })
      try {
        const result = await active.response as { file: { status: string; error: { message: string } | null } }
        item.state = result.file.status === 'failed' ? 'failed' : 'done'
        item.message = result.file.error?.message ?? ''
      } catch (reason) {
        if (reason instanceof ApiError && reason.status === 409 && typeof reason.details?.batch_file_id === 'number') {
          item.state = 'done'
          item.message = t('invoices.batch.duplicateFile')
        } else {
          item.state = 'failed'
          item.message = errorMessage(reason)
        }
      }
      finally { active = null }
      if (!stopped) await refresh()
    }
    if (!stopped && !aborting && tableKey.value === null) void process()
  } finally { running.value = false; aborting = false }
}
function tableStored() {
  if (tableItem.value) { tableItem.value.state = 'done'; tableItem.value.message = '' }
  tableKey.value = null
  void refresh().then(() => run())
}
function tableClosed() {
  if (tableItem.value) { tableItem.value.state = 'failed'; tableItem.value.message = t('invoices.batch.tableUnset') }
  tableKey.value = null
  void run()
}
function remove(key: number) { if (!running.value && tableKey.value === null) queue.value = queue.value.filter((item) => item.key !== key) }
/**
 * A file whose pages are already in a draft must stay: the draft is filled against
 * this original. The button says so before it is pressed instead of letting the
 * server answer with a 409 after the click (plan section 14).
 *
 * ⚠️ Since 2026-11-24 removing is a real delete (section 16): the pages and whatever
 * was classified on them go with the file, and re-uploading it starts from scratch.
 * The dialog still says so in as many words, and the confirm button there is still
 * red-filled. 2026-12-15 用户拍板：**行上那个「删除」降成红色文字按钮**——八份文件
 * 八个红块会让整页最重的视觉变成「删」，而该喊话的是按下去之前那一刻。
 */
function blockedReason(file: IntakeBatchFile): string {
  if (!file.handed_off_item_count) return ''
  return t('invoices.batch.deleteBlocked', { n: file.handed_off_item_count })
}
function startRemove(file: IntakeBatchFile) {
  if (!canUpload.value || blockedReason(file)) return
  removeFailed.value = ''
  askRemove.value = file
}
async function confirmRemove() {
  const file = askRemove.value
  if (!file || !batch.value || removing.value) return
  removing.value = true
  try {
    const result = await discardIntakeBatchFile(batch.value.id, file.id)
    // The local list is what the person just chose; keep it in step with the batch.
    queue.value = queue.value.filter((item) => !(item.state === 'done'
      && item.file.name === file.original_name && item.file.size === file.size))
    askRemove.value = null
    notice.value = result.removed_item_count
      ? t('invoices.batch.deletedWithItems', { name: file.original_name, n: result.removed_item_count })
      : t('invoices.batch.deletedPlain', { name: file.original_name })
    await refresh()
  } catch (reason) {
    // Stays in the dialog: the person's finger is here, and the top of the card is not.
    removeFailed.value = errorMessage(reason)
    await refresh()
  } finally { removing.value = false }
}
const stopGuard = registerLeaveGuard(
  () => running.value || tableKey.value !== null ? t('invoices.batch.leaveRunning')
    : queue.value.some((item) => item.state === 'ready' || item.state === 'failed') ? t('invoices.batch.leavePending') : null,
  () => { stopped = true; active?.abort(); queue.value = []; tableKey.value = null }
)
watch(() => batch.value?.files.map((file) => `${file.id}:${file.status}`).join('|') ?? '', () => { void loadFirstPages() })
onMounted(() => {
  syncCameraEntry()
  // #ifdef H5
  window.addEventListener('resize', syncCameraEntry, { passive: true })
  // #endif
  // #ifndef H5
  // App：相机是唯一跑得通的入口（`hasSeparateCameraEntry()` 在那里返回 false，
  // 因为那边只有一个按钮可摆，不是两个并排）。
  canShoot.value = true
  canChooseFiles.value = false
  // #endif
  void boot()
  // 这一页自己每 2.5 秒读一次状态，所以**没有「刷新状态」按钮**：页面在刷的时候
  // 再摆一个手动刷新，等于告诉人这一页信不过（2026-12-15 用户拍板撤掉）。
  poll = setInterval(() => { if (batch.value && !processing.value) void refresh() }, 2500)
})
onUnmounted(() => {
  stopped = true; stopGuard(); active?.abort(); if (poll) clearInterval(poll)
  // #ifdef H5
  window.removeEventListener('resize', syncCameraEntry)
  // #endif
})
</script>

<template>
  <view class="batch-page">
    <!-- 返回键在这一页的**左上角**，不在卡片里面：它是「离开这一页」，与卡片里
         那些「对这一批做点什么」不是同一类动作，摆在一起会被当成其中一个。 -->
    <button class="ui-button ghost back-library" @click="emit('list')">{{ t('invoices.batch.backToList') }}</button>
    <view class="ui-card batch-panel">
      <!--
        标题行吸顶（2026-12-15 用户拍板）。

        下一步那个绿按钮摆在**右上角**，和单据库顶上那个同一个位置、同一副长相。
        原来它挤在一行三个同宽按钮里，只靠颜色和旁边的「继续选择文件」区分——
        正好踩中 DESIGN.md「不能只靠颜色」。放底下也不行：传几十份的时候它会被
        列表顶出屏幕。吸顶是唯一一个「列表多长都按得到」的位置。

        同第 19 节：批次号是库里的主键，界面上回答不了任何问题（这里也从来没有
        「挑一个上传任务」这回事）。它留在 URL、接口和下面这个属性里。
      -->
      <view class="panel-head">
        <view class="head-text">
          <text class="title" role="heading" aria-level="1" :data-batch-id="batch ? batch.id : undefined">{{ t('invoices.batch.title') }}</text>
          <text class="lede">{{ t('invoices.batch.lede') }}</text>
        </view>
        <!-- ⚠️ 读到数据之前这里什么都不给：一个「新建」按钮摆在没问到状态的页面上，
             按下去就会多出第二个上传任务。 -->
        <view v-if="!loading && !loadFailed" class="head-actions">
          <button v-if="noBatch" class="upload-primary" @click="create">
            <text class="upload-primary-title">{{ t('invoices.batch.createTitle') }}</text>
            <text class="upload-primary-hint">{{ t('invoices.batch.createHint') }}</text>
          </button>
          <template v-else-if="batch">
            <!-- 一份文件都还没有：这一格和单据库右上角一字不差（F05：那几处必须长得一样）。 -->
            <template v-if="!batch.files.length && !chosenRows.length">
              <view v-if="canShoot" class="upload-pair">
                <button class="upload-primary" :disabled="!canUpload" @click="shoot">
                  <text class="upload-primary-title">{{ t('invoices.batch.shootTitle') }}</text>
                  <text class="upload-primary-hint">{{ t('invoices.batch.shootHint') }}</text>
                </button>
                <button v-if="canChooseFiles" class="ui-button secondary upload-files" :disabled="!canUpload" @click="choose">{{ t('invoices.batch.chooseFiles') }}</button>
              </view>
              <button v-else class="upload-primary" :disabled="!canUpload" @click="choose">
                <text class="upload-primary-title">{{ t('invoices.batch.uploadTitle') }}</text>
                <text class="upload-primary-hint">{{ t('invoices.batch.uploadHint') }}</text>
              </button>
            </template>
            <!-- 有文件之后，绿色让给下一步；「继续选择文件」退成白色（README 2026-11-24 第 22 节③）。 -->
            <template v-else>
              <button v-if="running" class="ui-button secondary" @click="stopUpload">{{ t('invoices.batch.stopUpload') }}</button>
              <template v-else>
                <button v-if="canShoot" class="ui-button secondary" :disabled="!canUpload || tableKey !== null" @click="shoot">{{ t('invoices.batch.shootMore') }}</button>
                <button v-if="canChooseFiles" class="ui-button secondary" :disabled="!canUpload || tableKey !== null" @click="choose">{{ t('invoices.batch.chooseMore') }}</button>
              </template>
              <button class="upload-primary" :disabled="!canStartFilling" @click="startFilling">
                <text class="upload-primary-title">{{ t(fillingStarted ? 'invoices.batch.keepFilling' : 'invoices.batch.startFilling') }}</text>
                <text class="upload-primary-hint">{{ primaryHint }}</text>
              </button>
            </template>
          </template>
        </view>
      </view>

      <!-- 故障说在最上面。原来它掉在文件列表最底下，传二十份的时候根本在屏幕外。 -->
      <text v-if="error" role="alert" class="error">{{ error }}</text>

      <text v-if="loading" role="status">{{ t('invoices.batch.loading') }}</text>
      <view v-else-if="loadFailed" class="state-card state-error" role="alert">
        <text class="state-title">{{ t('invoices.batch.errorTitle') }}</text>
        <button class="ui-button secondary" @click="boot">{{ t('invoices.batch.errorRetry') }}</button>
      </view>
      <view v-else-if="noBatch" class="state-card" role="status">
        <text class="state-title">{{ t('invoices.batch.emptyTitle') }}</text>
        <text class="muted">{{ t('invoices.batch.emptyHint') }}</text>
      </view>
      <template v-else-if="batch">
        <text v-if="batch.status === 'discarded'" class="muted">{{ t('invoices.batch.discarded') }}</text>
        <text v-else-if="!canUpload" class="muted">{{ t('invoices.batch.closed') }}</text>
        <text class="muted">{{ t('invoices.batch.limits') }}</text>
        <button v-if="batch.files.some(file => file.status === 'pending' || file.status === 'failed')" class="ui-button secondary self-start" :disabled="processing" @click="process(true)">{{ t('invoices.batch.reread') }}</button>
        <view v-if="batch.files.length" class="files saved">
          <text class="section-title" role="heading" aria-level="2">{{ t('invoices.batch.savedFiles', { n: batch.files.length }) }}</text>
          <text v-if="notice" class="muted" role="status">{{ notice }}</text>
          <view v-for="file in batch.files" :key="file.id" class="file-row">
            <!-- 缩略图（2026-12-15 用户拍板）。员工认的是纸，不是
                 `07_Receipt_Lowes_EN__p01.jpg`；手机拍的还会被改名成
                 `photo-20261129-105230.jpg`。点一下放大看第一页。 -->
            <button v-if="pageOf(file)" class="thumb" :aria-label="t('invoices.batch.zoomLabel', { name: file.original_name })" @click="preview = pageOf(file)">
              <InvoiceIconPreview :item="{ batchId: pageOf(file)!.batchId, itemId: pageOf(file)!.itemId, name: pageOf(file)!.name, pageNo: pageOf(file)!.pageNo }" variant="thumb" />
            </button>
            <view v-else class="thumb thumb-blank"><text class="thumb-note">{{ thumbNote(file) }}</text></view>
            <view class="file-main">
              <text class="name">{{ file.original_name }}</text>
              <text class="muted">{{ fileLine(file) }}</text>
              <text v-if="file.error" class="error">{{ file.error.message }}</text>
              <text v-if="blockedReason(file)" class="muted">{{ blockedReason(file) }}</text>
            </view>
            <view class="row-actions">
              <!-- 传错了的文件在这里撤下来。暗着的那一个在同一行里说得出原因，手机上没有悬停也看得见。 -->
              <button v-if="canUpload" class="ui-button danger-text" :disabled="!!blockedReason(file)"
                :aria-label="t('invoices.batch.deleteFileLabel', { name: file.original_name })"
                @click="startRemove(file)">{{ t('invoices.batch.deleteFile') }}</button>
            </view>
          </view>
        </view>
        <view v-if="chosenRows.length" class="files chosen">
          <text class="section-title" role="heading" aria-level="2">{{ t('invoices.batch.queueTitle') }}</text>
          <text v-if="running" class="muted" role="status">{{ primaryHint }}</text>
          <view v-for="item in chosenRows" :key="item.key" class="file-row">
            <view class="file-main">
              <text class="name">{{ item.file.name }}</text>
              <text class="muted">{{ formatBytes(item.file.size) }} · {{ t(item.state === 'invalid' ? 'invoices.upload.stateInvalid' : item.state === 'uploading' ? 'invoices.upload.stateUploading' : item.state === 'done' ? 'invoices.upload.stateDone' : item.state === 'failed' ? 'invoices.upload.stateFailed' : 'invoices.upload.stateReady') }}</text>
              <text v-if="item.message" class="error">{{ item.message }}</text>
              <view v-if="item.state === 'uploading'" class="progress" role="progressbar" :aria-valuenow="item.progress" aria-valuemin="0" aria-valuemax="100"><view :style="{ width: item.progress + '%' }"></view></view>
              <text v-if="item.state === 'uploading'" class="muted">{{ item.progress }}%</text>
            </view>
            <button v-if="item.state !== 'done' && item.state !== 'uploading'" class="ui-button ghost" :aria-label="t('invoices.batch.dropOneLabel', { name: item.file.name })" @click="remove(item.key)">{{ t('invoices.batch.dropOne') }}</button>
          </view>
          <button v-if="pendingCount && tableKey === null" class="ui-button secondary self-start" :disabled="!canUpload || running" @click="run(true)">{{ t('invoices.batch.uploadRest') }}</button>
        </view>
        <SpreadsheetImport v-if="tableItem && batch" :key="tableItem.key" :batch-id="batch.id" :initial-file="tableItem.file" @stored="tableStored" @close="tableClosed" />
        <text v-if="processing" role="status">{{ t('invoices.batch.processing') }}</text>
      </template>

      <view v-if="askRemove" class="overlay" @click.self="askRemove = null">
        <view class="ui-card sheet" role="dialog" aria-modal="true" :aria-label="t('invoices.batch.deleteAskLabel')">
          <text class="sheet-title">{{ t('invoices.batch.deleteAskTitle', { name: askRemove.original_name }) }}</text>
          <!-- 删了就没了，所以让人确认的是**一张看得见的单据**，不是一串文件名。 -->
          <view v-if="pageOf(askRemove)" class="sheet-thumb">
            <InvoiceIconPreview :item="{ batchId: pageOf(askRemove)!.batchId, itemId: pageOf(askRemove)!.itemId, name: pageOf(askRemove)!.name, pageNo: pageOf(askRemove)!.pageNo }" variant="thumb" />
          </view>
          <text class="muted">
            {{ t('invoices.batch.deleteAskText', { n: askRemove.item_count ?? 0 }) }}
          </text>
          <text class="muted">
            {{ t('invoices.batch.deleteAskIrreversible') }}
          </text>
          <text v-if="removeFailed" role="alert" class="error">{{ removeFailed }}</text>
          <!-- 取消排在前面：和单据库那个删除框同一个顺序（2026-12-14 第 1 次定的）。
               从左往右看过去，第一个落在眼里的不该是那个不可恢复的。 -->
          <view class="sheet-actions">
            <button class="ui-button secondary" :disabled="removing" @click="askRemove = null">{{ t('invoices.batch.deleteAskCancel') }}</button>
            <button class="ui-button danger" :disabled="removing" @click="confirmRemove">{{ t(removing ? 'invoices.batch.deleteAskBusy' : 'invoices.batch.deleteAskConfirm') }}</button>
          </view>
        </view>
      </view>

      <!-- 放大看原件：和整理页那一套同一个组件、同一个关法。 -->
      <view v-if="preview" class="overlay" @click.self="preview = null">
        <view class="ui-card preview-card">
          <view class="preview-head">
            <button class="ui-button secondary" @click="preview = null">{{ t('invoices.batch.previewClose') }}</button>
          </view>
          <OriginalDocumentViewer class="viewer" :files="[]" :sources="previewSource" :eyebrow="t('invoices.batch.previewEyebrow')"
            :is-fake="preview.isFake" :focus="null" :visible="true" />
        </view>
      </view>
    </view>
    <CameraSession v-if="cameraOpen" @finish="cameraFinished" />
  </view>
</template>

<style scoped>
.batch-panel,.files { display:flex; flex-direction:column; gap:12px; padding:20px; }
.files { padding:0; }
.title { font-size:21px; font-weight:700; }.section-title { font-size:16px; font-weight:650; }
/* 14px 下限（PRODUCT.md）：原来这两条都是 13px。 */
.muted { color:var(--muted); font-size:14px; line-height:1.55; }
.error { color:var(--error); font-size:14px; line-height:1.55; }
.lede { color:var(--muted); font-size:16px; line-height:1.6; max-width:64ch; }
/* 标题行吸顶，右上角那个按钮才会「列表多长都按得到」。负外边距是为了盖住卡片
   自己的 20px 内边距——不然内容会从它左右两侧露出来。 */
.panel-head { position:sticky; top:0; z-index:3; display:flex; align-items:flex-start; justify-content:space-between; flex-wrap:wrap; gap:16px; margin:-20px -20px 0; padding:20px 20px 14px; border-bottom:1px solid var(--line); border-radius:var(--radius) var(--radius) 0 0; background:var(--surface); }
.head-text { min-width:0; flex:1 1 320px; display:flex; flex-direction:column; gap:6px; }
.head-actions { flex:none; display:flex; align-items:stretch; flex-wrap:wrap; gap:8px; }
/* 和单据库顶上那个按钮同一副长相（`InvoiceList.vue` 的 `.upload-primary`）。 */
.upload-primary { min-width:240px; min-height:82px; display:flex; flex-direction:column; justify-content:center; align-items:flex-start; gap:3px; margin:0; padding:10px 22px; border:0; border-radius:10px; background:var(--green); color:#fff; text-align:left; cursor:pointer; }
.upload-primary::after { border:0; }
.upload-primary:hover:not(:disabled), .upload-primary:focus-visible { background:var(--green-dark); }
.upload-primary:disabled, .head-actions .ui-button:disabled { opacity:.54; cursor:not-allowed; }
.upload-primary-title { font-size:22px; font-weight:750; }
.upload-primary-hint { font-size:14px; color:#e4f1e9; }
.upload-pair { display:flex; align-items:stretch; gap:8px; }
.upload-pair .upload-primary { flex:1.7 1 0; min-width:0; }
.upload-pair .upload-files { flex:1 1 0; min-width:0; margin:0; }
.self-start { align-self:flex-start; }
.file-row { display:flex; align-items:flex-start; justify-content:space-between; gap:12px; padding:12px; border:1px solid var(--line); border-radius:8px; }
.file-main { min-width:0; flex:1; display:flex; flex-direction:column; gap:4px; }.name { overflow-wrap:anywhere; }
/* 缩略图格子：纸的比例，点一下放大。72×96 本身就过了 44px 的点击下限。 */
.thumb { flex:none; width:72px; height:96px; margin:0; padding:0; overflow:hidden; border:1px solid var(--line); border-radius:6px; background:#fff; cursor:pointer; }
.thumb::after { border:0; }
.thumb-blank { display:flex; align-items:center; justify-content:center; background:#f4f6f2; cursor:default; }
.thumb-note { color:var(--muted); font-size:14px; }
.progress { width:100%; height:8px; background:#e6ece7; border-radius:4px; overflow:hidden; }.progress view { height:100%; background:var(--green); }
.batch-page { display:flex; flex-direction:column; gap:10px; }
/* 左上角，贴着内容区的左边：`ghost` 本来就没有边框，再去掉左内边距才真的对齐。 */
.back-library { align-self:flex-start; padding-left:0; }
.row-actions { flex:none; display:flex; flex-wrap:wrap; align-items:center; gap:8px; }
/* 红底只留给确认框里那一下（2026-12-15）。行上这个是红字：它还是红的，但不会让
   整页最重的视觉变成「删」。文字写着「删除」，不是只靠颜色。 */
.ui-button.danger-text { border-color:transparent; background:transparent; color:var(--error); font-weight:650; }
/* ⚠️ 用 `[disabled]` 不是 `:disabled`：uni-app 的 `<button>` 渲染成 `<uni-button>`，
   自定义元素匹配不上 `:disabled` 这个伪类，原来这条**从来没生效过**（2026-12-19 核实）。
   另外要把 `tokens.css` 那条不可用底色挡回去：这是一行里重复出现的文字按钮，
   给它一块灰底就凭空多出一个方块（DESIGN.md「轻重跟着邻居走」）。 */
.ui-button.danger-text[disabled] { background:transparent !important; border-color:transparent !important; color:var(--muted) !important; font-weight:400; }
.ui-button.danger { border-color:var(--error); background:var(--error); color:#fff; }
.state-card { min-height:140px; display:flex; flex-direction:column; align-items:center; justify-content:center; gap:12px; padding:24px; border:1px dashed var(--line); border-radius:9px; text-align:center; }
.state-title { color:var(--ink); font-size:18px; font-weight:700; line-height:1.4; }
.state-error { border:1px solid var(--error); background:#fdeeeb; }
.state-error .state-title { color:var(--error); }
.overlay { position:fixed; inset:0; z-index:20; display:flex; align-items:center; justify-content:center; padding:16px; background:var(--dialog-scrim); }
.sheet { width:min(100%, 420px); max-height:86vh; overflow-y:auto; display:flex; flex-direction:column; gap:10px; padding:20px; }
/* DESIGN.md 的 dialog-title 是 18px，这里原来写了 16px。 */
.sheet-title { font-size:18px; font-weight:700; overflow-wrap:anywhere; }
.sheet-thumb { align-self:flex-start; width:120px; height:160px; display:flex; overflow:hidden; border:1px solid var(--line); border-radius:6px; background:#fff; }
.sheet-thumb :deep(.document) { flex:1; min-width:0; }
.thumb :deep(.document) { width:100%; }
.sheet-actions { display:flex; flex-wrap:wrap; gap:10px; margin-top:4px; }
.preview-card { width:min(100%, 980px); height:min(90vh, 900px); display:flex; flex-direction:column; gap:8px; padding:14px; }
.preview-head { display:flex; align-items:center; justify-content:flex-end; }
.viewer { flex:1; min-height:0; }
@media(max-width:899px) {
  .batch-panel { padding:16px; }
  .panel-head { margin:-16px -16px 0; padding:16px 16px 12px; }
  .head-actions { width:100%; }
  .head-actions .ui-button { flex:1; }
  .upload-primary { flex:1; min-width:0; }
  .upload-pair { flex:1; }
  .file-row { flex-wrap:wrap; }
}
</style>
