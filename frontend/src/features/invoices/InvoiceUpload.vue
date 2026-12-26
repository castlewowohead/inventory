<script setup lang="ts">
/**
 * File selection and upload for one invoice (F05).
 *
 * `mode="create"` builds a new invoice from the selected pages; `mode="append"`
 * adds pages to an invoice that already exists (a page that failed half way, or
 * one that was missed). The request order and the reason for it live in
 * `uploadQueue.ts`; this component only shows what is happening.
 */
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { formatBytes } from '../../shared/format'
import {
  PickerUnavailableError, hasSeparateCameraEntry, isCancelledPick, pickDocuments, pickPhotos,
  type PickedFile
} from '../../shared/platform/filePicker'
import { registerLeaveGuard } from '../../shared/platform/leaveGuard'
import {
  MAX_FILES_PER_INVOICE, useUploadQueue, type ItemState, type RunOutcome
} from './uploadQueue'
import { t, type DictKey } from '../../shared/i18n'

const props = withDefaults(defineProps<{
  mode: 'create' | 'append'
  invoiceId?: number | null
  existingFiles?: number
  initialFiles?: PickedFile[]
  autoStart?: boolean
}>(), { invoiceId: null, existingFiles: 0, initialFiles: () => [], autoStart: false })

const emit = defineEmits<{
  /** A new invoice is ready to open (create mode). */
  uploaded: [invoiceId: number]
  /** Files were added to the invoice being viewed (append mode). */
  stored: []
  openExisting: [invoiceId: number]
  openBatch: []
  close: []
}>()

const {
  items, running, invoiceId, hasInvalid, hasHeic, doneCount, remainingCount,
  add, remove, move, run, cancel, reset
} = useUploadQueue()

const notice = ref('')
const outcome = ref<RunOutcome | null>(null)
/**
 * ⚠️ 拍照按钮要看**设备有没有相机**，不是看屏幕多宽（F05，2026-12-14 订正）。
 *
 * 这一页原来无条件画两个按钮，hasSeparateCameraEntry() 从来没被调用过——而单据库
 * 顶部和上传任务页都在用它。结果是：桌面浏览器正因为被判定「没有单独的相机入口」
 * 才会路由到这一页，页面却照样摆一个「拍照」，那个按钮在这里必然按不出东西来
 * （2026-12-14 实测 1440 / 1280 均可见）。
 */
const canShoot = ref(false)
function syncCameraEntry() { canShoot.value = hasSeparateCameraEntry() }

const slotsLeft = computed(() =>
  Math.max(0, MAX_FILES_PER_INVOICE - props.existingFiles - items.value.length))
const canStart = computed(() => !running.value && remainingCount.value > 0 && !hasInvalid.value)
const startLabel = computed(() => {
  if (running.value) return t('invoices.upload.running')
  const count = remainingCount.value
  // 一个文件都没选的时候，原来写的是「上传 0 个文件并识别」——一句谁也读不懂的话，
  // 挂在一个灰着的绿按钮上。这时候该说的是下一步做什么。
  if (count === 0) return t('invoices.upload.pickFirst')
  if (doneCount.value > 0) return t('invoices.upload.startRest', { n: count })
  return props.mode === 'create'
    ? t('invoices.upload.startAndRead', { n: count })
    : t('invoices.upload.startOnly', { n: count })
})
const STATE_KEY: Record<ItemState, DictKey> = {
  ready: 'invoices.upload.stateReady', invalid: 'invoices.upload.stateInvalid',
  uploading: 'invoices.upload.stateUploading', done: 'invoices.upload.stateDone',
  failed: 'invoices.upload.stateFailed'
}

const stopGuard = registerLeaveGuard(
  () => {
    if (running.value) return t('invoices.upload.leaveRunning')
    if (doneCount.value > 0 && remainingCount.value > 0) {
      return t('invoices.upload.leavePartial', { n: remainingCount.value })
    }
    if (remainingCount.value > 0) return t('invoices.upload.leaveUnsent')
    return null
  },
  () => {
    // The user chose to leave: stop sending bytes and drop the selection, so a
    // panel that stays mounted does not ask about it again.
    cancel()
    reset()
    outcome.value = null
  }
)
onUnmounted(() => {
  stopGuard()
  // #ifdef H5
  window.removeEventListener('resize', syncCameraEntry)
  // #endif
})

function take(files: PickedFile[]) {
  outcome.value = null
  notice.value = add(files, props.existingFiles) ?? ''
}

function reportPickFailure(reason: unknown) {
  if (isCancelledPick(reason)) return
  notice.value = reason instanceof PickerUnavailableError
    ? reason.message
    : t('invoices.upload.pickerFailed')
}

/** Pickers run straight from the click handler: H5 needs the user gesture. */
/**
 * 现拍一张。手机浏览器会直接开相机。
 *
 * 「从相册选」没有单独的按钮：文件选择器本来就收图片，而手机浏览器的文件选择
 * 第一项就是照片图库。两个按钮都写着「图片」只会让人以为它们挑的不是一回事。
 */
function choosePhotos(from: 'camera' | 'album') {
  pickPhotos(from, Math.max(1, slotsLeft.value)).then(take).catch(reportPickFailure)
}

function chooseDocuments() {
  pickDocuments(Math.max(1, slotsLeft.value)).then(take).catch(reportPickFailure)
}

async function start() {
  notice.value = ''
  const result = await run({
    invoiceId: props.mode === 'append' ? props.invoiceId ?? null : invoiceId.value,
    startExtractionWhenDone: props.mode === 'create'
  })
  outcome.value = result
  if (props.mode === 'append' && result.uploaded > 0) emit('stored')
  if (result.failed || result.invoiceId === null) return
  if (props.mode === 'create') emit('uploaded', result.invoiceId)
  reset()
}

function close() {
  if (running.value) return
  reset()
  outcome.value = null
  notice.value = ''
  emit('close')
}

function openPartial() {
  const id = outcome.value?.invoiceId
  if (!id) return
  // Asking "you have unsaved files" right after the user asked to open the
  // invoice would be noise: the remaining pages are uploaded there instead.
  reset()
  outcome.value = null
  emit('uploaded', id)
}

function openExisting() {
  const id = outcome.value?.existingInvoiceId
  if (!id) return
  reset()
  outcome.value = null
  emit('openExisting', id)
}

onMounted(() => {
  syncCameraEntry()
  // #ifdef H5
  window.addEventListener('resize', syncCameraEntry, { passive: true })
  // #endif
  // #ifndef H5
  // App：相机是唯一跑得通的入口，和上传任务页同一个判断。
  canShoot.value = true
  // #endif
  if (!props.initialFiles.length) return
  take(props.initialFiles)
  if (props.autoStart && canStart.value) void start()
})
</script>

<template>
  <view class="ui-card upload-panel" :class="props.mode">
    <view class="panel-head">
      <text class="section-title">{{ t(props.mode === 'create' ? 'invoices.upload.titleCreate' : 'invoices.upload.titleAppend') }}</text>
      <button v-if="props.mode === 'create'" class="ui-button ghost" :disabled="running" @click="close">{{ t('invoices.upload.close') }}</button>
    </view>

    <!-- 两个按钮还是一个，由设备判据说了算，和单据库顶部、上传任务页同一个判断。 -->
    <view class="entries">
      <button v-if="canShoot" class="ui-button secondary" :disabled="running || slotsLeft === 0" @click="choosePhotos('camera')">{{ t('invoices.upload.shoot') }}</button>
      <button class="ui-button secondary" :disabled="running || slotsLeft === 0" @click="chooseDocuments">{{ t('invoices.upload.choose') }}</button>
    </view>
    <text class="muted hint">
      {{ t('invoices.upload.slots', { n: slotsLeft }) }}
    </text>
    <text class="muted hint">{{ t('invoices.upload.samePaper') }}</text>
    <button v-if="props.mode === 'create'" class="ui-button ghost" :disabled="running" @click="emit('openBatch')">{{ t('invoices.upload.toBatch') }}</button>

    <text v-if="notice" class="field-error" role="alert">{{ notice }}</text>
    <text v-if="hasHeic" class="history-note">
      {{ t('invoices.upload.heicNote') }}
    </text>

    <view v-if="items.length" class="queue">
      <view v-for="(item, index) in items" :key="item.key" class="queue-row" :class="item.state">
        <text class="order">{{ t('invoices.upload.pageOrder', { n: props.existingFiles + index + 1 }) }}</text>
        <view class="file-main">
          <text class="file-name">{{ item.file.name }}</text>
          <text class="muted">{{ formatBytes(item.file.size) }} · {{ t(STATE_KEY[item.state]) }}</text>
          <view v-if="item.state === 'uploading'" class="progress" role="progressbar" :aria-valuenow="item.progress" aria-valuemin="0" aria-valuemax="100">
            <view class="progress-fill" :style="{ width: item.progress + '%' }"></view>
          </view>
          <text v-if="item.state === 'uploading'" class="muted">{{ item.progress }}%</text>
          <text v-if="item.message" class="field-error">{{ item.message }}</text>
        </view>
        <view class="row-actions">
          <button class="ui-button ghost" :disabled="running || index === 0 || item.state === 'done'" @click="move(item.key, -1)">{{ t('invoices.upload.moveUp') }}</button>
          <button class="ui-button ghost" :disabled="running || index === items.length - 1 || item.state === 'done'" @click="move(item.key, 1)">{{ t('invoices.upload.moveDown') }}</button>
          <button class="ui-button ghost" :disabled="running || item.state === 'done'" :aria-label="t('invoices.upload.dropOneLabel', { name: item.file.name })" @click="remove(item.key)">{{ t('invoices.upload.dropOne') }}</button>
        </view>
      </view>
      <text class="muted hint">{{ t('invoices.upload.orderNote') }}</text>
    </view>

    <view v-if="outcome" class="outcome" role="status" aria-live="polite">
      <template v-if="outcome.failed">
        <text class="field-error">{{ outcome.message }}</text>
        <!-- 单据号是库里的主键，界面上回答不了任何问题（README 第 3 行）。 -->
        <text v-if="outcome.uploaded > 0 && outcome.invoiceId" class="history-note">
          {{ t('invoices.upload.partialNote', { n: outcome.uploaded }) }}
        </text>
        <view class="outcome-actions">
          <button v-if="canStart" class="ui-button" @click="start">{{ t('invoices.upload.retryRest') }}</button>
          <button v-if="outcome.existingInvoiceId" class="ui-button secondary" @click="openExisting">{{ t('invoices.upload.openExisting') }}</button>
          <button v-if="outcome.invoiceId && props.mode === 'create'" class="ui-button secondary" @click="openPartial">{{ t('invoices.upload.openPartial') }}</button>
        </view>
      </template>
      <template v-else>
        <text v-if="outcome.extraction === 'failed'" class="field-error">{{ outcome.message }}</text>
        <text v-else class="muted">{{ t(outcome.extraction === 'started' ? 'invoices.upload.savedReading' : 'invoices.upload.saved', { n: outcome.uploaded }) }}</text>
      </template>
    </view>

    <view class="panel-actions">
      <button class="ui-button" :disabled="!canStart" @click="start">{{ startLabel }}</button>
      <button v-if="running" class="ui-button secondary" @click="cancel">{{ t('invoices.upload.stop') }}</button>
      <button v-else-if="props.mode === 'append' && items.length" class="ui-button secondary" @click="reset">{{ t('invoices.upload.clear') }}</button>
    </view>
  </view>
</template>

<style scoped>
.upload-panel { display: flex; flex-direction: column; gap: 14px; padding: 22px; }
.upload-panel.append { border-style: dashed; }
.upload-panel > .ui-button.ghost { align-self: flex-start; padding-left: 0; }
.panel-head { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
.section-title { font-size: 18px; font-weight: 650; }
.entries { display: flex; flex-wrap: wrap; gap: 10px; }
.hint { font-size: 14px; line-height: 1.55; }
.field-error { color: var(--error); font-size: 14px; line-height: 1.55; }
.history-note { padding: 12px; border-radius: 6px; background: #fff5e9; color: #704007; font-size: 14px; line-height: 1.55; }
.queue { display: flex; flex-direction: column; gap: 10px; }
.queue-row { display: flex; align-items: flex-start; gap: 12px; padding: 12px; border: 1px solid var(--line); border-radius: 8px; }
.queue-row.failed, .queue-row.invalid { border-color: var(--error); }
.queue-row.done { border-color: var(--green); }
.order { flex: none; color: var(--muted); font-size: 14px; }
.file-main { min-width: 0; flex: 1; display: flex; flex-direction: column; gap: 6px; }
.file-name { overflow-wrap: anywhere; font-size: 15px; }
.progress { height: 8px; width: 100%; border-radius: 4px; background: #e6ece7; overflow: hidden; }
.progress-fill { height: 8px; background: var(--green); }
/* 2px 的间距让三个按钮挤成一团，13px 又低于下限——都提回来。 */
.row-actions { flex: none; display: flex; flex-wrap: wrap; gap: 8px; }
.row-actions .ui-button { padding: 8px 12px; }
.outcome { display: flex; flex-direction: column; gap: 10px; }
.outcome-actions, .panel-actions { display: flex; flex-wrap: wrap; gap: 10px; }
@media (max-width: 899px) {
  .upload-panel { padding: 16px; }
  .entries .ui-button { flex: 1 1 auto; }
  .queue-row { flex-direction: column; }
  .row-actions { width: 100%; justify-content: flex-start; }
}
</style>
