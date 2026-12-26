<script setup lang="ts">
/**
 * The original document pane (F06).
 *
 * It shows the stored bytes of one uploaded file — never a re-encoded or
 * "enhanced" copy: this pane is the evidence the user checks the draft against,
 * so `GET .../files/{id}/content` returns the file byte for byte and the page
 * only scales it.
 *
 * File reading, HEIC probing and PDF rendering all live in
 * `shared/platform/documentPreview.ts`; this component holds no browser API.
 *
 * View state (file, page, zoom, scroll offset) is component state on purpose.
 * The parent swaps this pane in and out when the narrow layout toggles
 * 原件 / 填写, and a pane that forgot its page would send the user back to
 * hunting for the row they were reading.
 */
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { errorMessage, getIntakeItemOriginal, getInvoiceFileContent, type IntakeSource, type InvoiceFile } from '../../shared/api'
import {
  classifyDocument, isHeic, openPdf, renderImage,
  PreviewUnavailableError,
  type DocumentKind, type PdfDocument, type RenderedPage
} from '../../shared/platform/documentPreview'
import { formatBytes } from '../../shared/format'
import { downloadAttachment } from '../../shared/platform/download'
import { t } from '../../shared/i18n'

const props = withDefaults(defineProps<{
  /** Null when the pane shows batch contents instead of an invoice (M10). */
  invoiceId?: number | null
  files: InvoiceFile[]
  sources?: IntakeSource[]
  isFake: boolean
  /** Overridden by the intake board, where the bytes are not an invoice yet. */
  eyebrow?: string
  /** Where the selected line's evidence says to look. */
  focus: { fileId: number | null; page: number | null } | null
  /** False while the narrow layout shows the form instead. */
  visible: boolean
  /**
   * 整张铺开，不在自己这一格里滚动。
   *
   * 填写页要的是**固定高度**：原件和表单并排，原件自己滚，表单不动。已完成的
   * 回执没有表单可对照，那一格里再滚一遍就是白滚——人要的是一眼看完整张单。
   */
  fitContent?: boolean
}>(), { invoiceId: null, eyebrow: '', fitContent: false })
/** 没传 `eyebrow` 时用「单据原件」，但那个默认值得跟着界面语言走。 */
const eyebrowText = computed(() => props.eyebrow || t('invoices.original.eyebrow'))

/**
 * Only an invoice file is read through the invoice endpoint; a batch content
 * carries its own `intake` reference. Asking for one without an invoice is a
 * programming error, so it says so instead of sending `/api/invoices/0/...`.
 */
function invoiceIdOrFail(): number {
  if (props.invoiceId === null) throw new Error(t('invoices.original.notOnInvoice'))
  return props.invoiceId
}

const ZOOM_STEPS = [1, 1.5, 2, 3, 4] as const
/** How sharp a rendered PDF page is, in device pixels across. */
const PDF_BASE_WIDTH = 1600
const PDF_MAX_WIDTH = 4000

type PreviewFile = InvoiceFile & { intake?: IntakeSource }
const ordered = computed<PreviewFile[]>(() => [
  ...props.files,
  ...(props.sources ?? []).map((source, index) => ({
    id: -source.item_id, original_name: source.original_name,
    size: 0, sha256: '', content_type: source.content_type ?? 'application/octet-stream',
    page_order: props.files.length + index + 1, created_at: '', intake: source
  }))
].sort((a, b) => a.page_order - b.page_order))
const fileKey = computed(() => ordered.value.map((file) => file.id).join(','))
const currentFileId = ref<number | null>(null)
const current = computed(() =>
  ordered.value.find((file) => file.id === currentFileId.value) ?? ordered.value[0] ?? null)
const kind = computed<DocumentKind>(() =>
  current.value ? classifyDocument(current.value.original_name, current.value.content_type) : 'unknown')

const page = ref(1)
const pageCount = ref(1)
/** Review may link only selected pages of a larger PDF. */
const reviewPages = computed<number[] | null>(() => {
  const source = current.value?.intake
  if (props.invoiceId === null || !source || source.kind !== 'page') return null
  return [...new Set((props.sources ?? [])
    .filter((entry) => entry.batch_file_id === source.batch_file_id && entry.page_no !== null)
    .map((entry) => entry.page_no as number))].sort((a, b) => a - b)
})
const canPreviousPage = computed(() => reviewPages.value
  ? reviewPages.value.some((value) => value < page.value) : page.value > 1)
const canNextPage = computed(() => reviewPages.value
  ? reviewPages.value.some((value) => value > page.value) : page.value < pageCount.value)
const zoomIndex = ref(0)
const fitPage = ref(false)
const rotation = ref(0)
const zoom = computed(() => ZOOM_STEPS[zoomIndex.value])
const rendered = ref<RenderedPage | null>(null)
const state = ref<'empty' | 'loading' | 'ready' | 'unavailable' | 'error'>('empty')
const failure = ref('')
/** Restore target for the scroll container; see `restoreScroll`. */
const scrollTop = ref(0)
const scrollLeft = ref(0)
const canvasRef = ref<HTMLElement | { $el?: HTMLElement } | null>(null)
let canvasNode: HTMLElement | null = null

const bytesCache = new Map<number, ArrayBuffer>()
let pdf: PdfDocument | null = null
let pdfFileId: number | null = null
let renderSequence = 0
let lastTop = 0
let lastLeft = 0
let drag: { x: number; y: number; top: number; left: number; pointerId: number } | null = null

function releaseRendered() {
  rendered.value?.release()
  rendered.value = null
}

function closePdf() {
  pdf?.close()
  pdf = null
  pdfFileId = null
}

async function bytesFor(file: PreviewFile): Promise<ArrayBuffer> {
  const cached = bytesCache.get(file.id)
  if (cached) return cached
  const response = file.intake
    ? await getIntakeItemOriginal(file.intake.batch_id, file.intake.item_id)
    : await getInvoiceFileContent(invoiceIdOrFail(), file.id)
  bytesCache.set(file.id, response.bytes)
  return response.bytes
}

async function render() {
  const sequence = (renderSequence += 1)
  const file = current.value
  releaseRendered()
  if (!file) {
    state.value = 'empty'
    return
  }
  state.value = 'loading'
  failure.value = ''
  try {
    if (kind.value === 'unknown') {
      state.value = 'unavailable'
      failure.value = t('invoices.original.previewFailed', { name: file.original_name })
      return
    }
    const bytes = await bytesFor(file)
    if (sequence !== renderSequence) return
    if (kind.value === 'pdf') {
      if (pdfFileId !== file.id) {
        closePdf()
        pdf = await openPdf(bytes)
        pdfFileId = file.id
        if (sequence !== renderSequence) return
      }
      pageCount.value = pdf?.pageCount ?? 1
      if (reviewPages.value?.length) {
        if (!reviewPages.value.includes(page.value)) page.value = reviewPages.value[0]
      } else if (page.value > pageCount.value) page.value = 1
      const target = Math.min(PDF_MAX_WIDTH, Math.round(PDF_BASE_WIDTH * Math.min(zoom.value, 2.5)))
      const result = await pdf!.renderPage(page.value, target)
      if (sequence !== renderSequence) {
        result.release()
        return
      }
      rendered.value = result
    } else {
      pageCount.value = 1
      page.value = 1
      const result = await renderImage(bytes, current.value.content_type, file.original_name)
      if (sequence !== renderSequence) {
        result.release()
        return
      }
      rendered.value = result
    }
    state.value = 'ready'
  } catch (error) {
    if (sequence !== renderSequence) return
    releaseRendered()
    if (error instanceof PreviewUnavailableError) {
      state.value = 'unavailable'
      failure.value = error.message
    } else {
      state.value = 'error'
      failure.value = errorMessage(error)
    }
  }
}

function rememberScroll(event: { detail: { scrollTop: number; scrollLeft: number } }) {
  lastTop = event.detail.scrollTop
  lastLeft = event.detail.scrollLeft
}

function startDrag(event: PointerEvent) {
  if (event.pointerType !== 'mouse' || event.button !== 0 || zoom.value === 1
    || fitPage.value || props.fitContent || !rendered.value) return
  drag = { x: event.clientX, y: event.clientY, top: lastTop, left: lastLeft, pointerId: event.pointerId }
  const canvas = event.currentTarget as HTMLElement
  canvas.setPointerCapture(event.pointerId)
  event.preventDefault()
}

function moveDrag(event: PointerEvent) {
  if (!drag || drag.pointerId !== event.pointerId) return
  scrollTop.value = Math.max(0, drag.top - (event.clientY - drag.y))
  scrollLeft.value = Math.max(0, drag.left - (event.clientX - drag.x))
}

function endDrag(event: PointerEvent) {
  if (drag?.pointerId === event.pointerId) drag = null
}

// uni-app's scroll-view forwards scroll but not pointer events from the template.
// Bind the mouse gesture to its rendered H5 element after mount.
onMounted(async () => {
  if (typeof HTMLElement === 'undefined') return
  await nextTick()
  const target = canvasRef.value
  const node = target instanceof HTMLElement ? target : target?.$el
  if (!node) return
  canvasNode = node
  node.addEventListener('pointerdown', startDrag)
  node.addEventListener('pointermove', moveDrag)
  node.addEventListener('pointerup', endDrag)
  node.addEventListener('pointercancel', endDrag)
})

/**
 * Puts the scroll container back where the user left it.
 *
 * ⚠️ The nudge through 0 is needed, not decorative: a hidden pane's DOM scroll
 * offset is reset to 0 by the browser, while the bound prop still holds the old
 * value — so assigning that same value again changes nothing and the user lands
 * at the top of the page they were reading.
 */
async function restoreScroll() {
  if (lastTop === 0 && lastLeft === 0) return
  scrollTop.value = 0
  scrollLeft.value = 0
  await new Promise((resolve) => setTimeout(resolve, 0))
  scrollTop.value = lastTop
  scrollLeft.value = lastLeft
}

function resetScroll() {
  lastTop = 0
  lastLeft = 0
  scrollTop.value = 0
  scrollLeft.value = 0
}

function selectFile(fileId: number) {
  if (currentFileId.value === fileId) return
  currentFileId.value = fileId
  page.value = ordered.value.find((file) => file.id === fileId)?.intake?.page_no ?? 1
  resetScroll()
  void render()
}

function changePage(delta: number) {
  const pages = reviewPages.value
  const next = pages
    ? pages[pages.indexOf(page.value) + delta]
    : page.value + delta
  if (next === undefined) return
  if (next < 1 || next > pageCount.value) return
  page.value = next
  resetScroll()
  void render()
}

function changeZoom(delta: number) {
  const next = zoomIndex.value + delta
  if (next < 0 || next >= ZOOM_STEPS.length) return
  zoomIndex.value = next
  fitPage.value = false
  // An image is scaled by CSS, so only a PDF needs re-rendering to stay sharp.
  if (kind.value === 'pdf') void render()
}

function rotatePage() {
  rotation.value = (rotation.value + 90) % 360
  fitPage.value = false
  resetScroll()
}

async function downloadCurrent() {
  const file = current.value
  if (!file) return
  try {
    const response = file.intake
      ? await getIntakeItemOriginal(file.intake.batch_id, file.intake.item_id)
      : await getInvoiceFileContent(invoiceIdOrFail(), file.id)
    downloadAttachment(response, file.original_name)
  } catch (error) { failure.value = errorMessage(error) }
}

// A re-read of the invoice hands over a new array with the same files; only an
// actual change of the file set may touch the selection.
watch(fileKey, () => {
  if (!ordered.value.some((file) => file.id === currentFileId.value)) {
    currentFileId.value = ordered.value[0]?.id ?? null
    page.value = ordered.value[0]?.intake?.page_no ?? 1
    resetScroll()
  }
  void render()
}, { immediate: true })

// Selecting a line jumps to the page its evidence points at. A line without a
// recorded file or page leaves the pane where it is — there is nothing to jump to.
watch(() => props.focus, (focus) => {
  if (!focus) return
  let moved = false
  if (focus.fileId !== null && ordered.value.some((file) => file.id === focus.fileId)
    && focus.fileId !== currentFileId.value) {
    currentFileId.value = focus.fileId
    moved = true
  }
  if (focus.page !== null && focus.page >= 1 && focus.page !== page.value
    && (!reviewPages.value || reviewPages.value.includes(focus.page))) {
    page.value = focus.page
    moved = true
  }
  if (moved) {
    resetScroll()
    void render()
  }
}, { deep: true })

watch(() => props.visible, (visible) => { if (visible) void restoreScroll() })

onUnmounted(() => {
  canvasNode?.removeEventListener('pointerdown', startDrag)
  canvasNode?.removeEventListener('pointermove', moveDrag)
  canvasNode?.removeEventListener('pointerup', endDrag)
  canvasNode?.removeEventListener('pointercancel', endDrag)
  renderSequence += 1
  releaseRendered()
  closePdf()
  bytesCache.clear()
})

defineExpose({ reload: render })
</script>

<template>
  <view class="viewer" :class="{ fit: fitContent }">
    <view class="viewer-head">
      <view class="head-text">
        <text class="eyebrow">{{ eyebrowText }}</text>
        <text class="viewer-title">{{ current ? current.original_name : t('invoices.original.none') }}</text>
        <text v-if="current" class="muted meta">
          <template v-if="current.intake">{{ t('invoices.original.fromOrganize', { where: current.intake.kind === 'page' ? t('invoices.original.wherePage', { n: current.intake.page_no ?? '' }) : t('invoices.original.whereRow', { n: current.intake.row_no ?? '' }) }) }}</template>
          <template v-else>{{ t('invoices.original.fileMeta', { n: current.page_order, size: formatBytes(current.size) }) }}</template>
          <template v-if="kind === 'pdf'">{{ reviewPages ? t('invoices.original.pickedPages', { n: reviewPages.length }) : t('invoices.original.pdfPages', { n: pageCount }) }}</template>
        </text>
      </view>
      <text v-if="isFake" class="demo-tag">{{ t('invoices.original.demoTag') }}</text>
    </view>

    <view v-if="ordered.length > 1" class="file-tabs" :aria-label="t('invoices.original.pickFile')">
      <button v-for="file in ordered" :key="file.id" class="file-tab"
        :class="{ active: current?.id === file.id }"
        :aria-current="current?.id === file.id ? 'true' : undefined"
        @click="selectFile(file.id)">
        {{ file.intake ? (file.intake.kind === 'page' ? t('invoices.original.wherePage', { n: file.intake.page_no ?? '' }) : t('invoices.original.whereRow', { n: file.intake.row_no ?? '' })) : t('invoices.original.tabPage', { n: file.page_order }) }} · {{ file.original_name }}
      </button>
    </view>

    <view class="toolbar">
      <view v-if="kind === 'pdf'" class="toolbar-group">
        <button class="ui-button secondary small" :disabled="!canPreviousPage" @click="changePage(-1)">{{ t('invoices.original.prevPage') }}</button>
        <text class="toolbar-text">{{ reviewPages ? t('invoices.original.pageOfPicked', { page, total: reviewPages.length }) : t('invoices.original.pageOfTotal', { page, total: pageCount }) }}</text>
        <button class="ui-button secondary small" :disabled="!canNextPage" @click="changePage(1)">{{ t('invoices.original.nextPage') }}</button>
      </view>
      <view class="toolbar-group">
        <button class="ui-button secondary small" :disabled="zoomIndex === 0 && !fitPage" @click="changeZoom(-1)">{{ t('invoices.original.zoomOut') }}</button>
        <text class="toolbar-text">{{ fitPage ? t('invoices.original.fitPage') : zoom === 1 ? t('invoices.original.fitWidth') : t('invoices.original.zoomTimes', { n: zoom }) }}</text>
        <button class="ui-button secondary small" :disabled="zoomIndex >= ZOOM_STEPS.length - 1" @click="changeZoom(1)">{{ t('invoices.original.zoomIn') }}</button>
        <button v-if="!fitContent" class="ui-button secondary small" :aria-label="fitPage ? t('invoices.original.toWidthLabel') : t('invoices.original.toPageLabel')" :aria-pressed="fitPage" @click="fitPage = !fitPage">{{ fitPage ? t('invoices.original.toWidth') : t('invoices.original.fitPage') }}</button>
        <button v-if="!fitContent && kind === 'image'" class="ui-button secondary small" @click="rotatePage">{{ t('invoices.original.rotate') }}</button>
      </view>
      <button v-if="current && (!reviewPages || reviewPages.length === pageCount)" class="ui-button secondary small" @click="downloadCurrent">{{ t('invoices.original.download') }}</button>
      <slot name="actions" />
    </view>

    <scroll-view ref="canvasRef" class="canvas" :class="{ fit: fitContent, 'fit-page': fitPage, draggable: zoom > 1 && !fitPage && !fitContent }" scroll-x :scroll-y="!fitContent && !fitPage" tabindex="-1"
      :scroll-top="scrollTop" :scroll-left="scrollLeft"
      :scroll-with-animation="false" @scroll="rememberScroll">
      <view v-if="state === 'loading'" class="canvas-state" role="status" aria-live="polite">{{ t('invoices.original.loading') }}</view>
      <view v-else-if="state === 'empty'" class="canvas-state">{{ t('invoices.original.empty') }}</view>
      <view v-else-if="state === 'unavailable'" class="canvas-state">
        <text class="unavailable-title">{{ t('invoices.original.unavailableTitle') }}</text>
        <text class="placeholder">{{ failure }}</text>
        <text v-if="current && isHeic(current.original_name, current.content_type)" class="placeholder">
          {{ t('invoices.original.unavailableBody') }}
        </text>
      </view>
      <view v-else-if="state === 'error'" class="canvas-state" role="alert">
        <text class="unavailable-title">{{ t('invoices.original.readFailedTitle') }}</text>
        <text class="placeholder">{{ failure }}</text>
        <button class="ui-button secondary" @click="render">{{ t('invoices.original.retryRead') }}</button>
      </view>
      <image v-else-if="rendered && fitPage" class="paper-fit" :src="rendered.url" mode="aspectFit"
        :aria-label="t('invoices.original.canvasLabel', { name: current?.original_name ?? t('invoices.original.fallbackName'), page })" />
      <view v-else-if="rendered" class="paper-frame" :style="{
        width: `${zoom * 100}%`,
        aspectRatio: rotation % 180 === 0 ? `${rendered.width} / ${rendered.height}` : `${rendered.height} / ${rendered.width}`
      }">
        <image class="paper" :src="rendered.url" mode="widthFix" :style="{
          width: rotation % 180 === 0 ? '100%' : `${rendered.width / rendered.height * 100}%`,
          transform: `translate(-50%, -50%) rotate(${rotation}deg)`
        }" :aria-label="t('invoices.original.canvasLabel', { name: current?.original_name ?? t('invoices.original.fallbackName'), page })" />
      </view>
    </scroll-view>
  </view>
</template>

<style scoped>
.viewer { min-width: 0; height: 100%; display: flex; flex-direction: column; }
.viewer-head { display: flex; align-items: start; justify-content: space-between; gap: 12px; padding: 18px 20px 12px; }
.head-text { min-width: 0; }
.viewer-title { display: block; margin-top: 6px; color: var(--muted); font-size: 14px; font-weight: 400; overflow-wrap: anywhere; }
.meta { display: block; margin-top: 4px; font-size: 14px; }
.demo-tag { flex: none; padding: 4px 8px; border-radius: 5px; background: #fff5e9; color: #704007; font-size: 14px; font-weight: 700; }
.file-tabs { display: flex; flex-wrap: wrap; gap: 8px; padding: 0 20px 12px; }
.file-tab { max-width: 100%; min-height: 44px; margin: 0; padding: 7px 10px; border: 1px solid var(--line); border-radius: 7px; background: #fff; color: var(--muted); font-size: 14px; text-align: left; cursor: pointer; overflow-wrap: anywhere; }
.file-tab::after { border: 0; }
.file-tab.active { border-color: var(--green); background: #eef4ec; color: var(--ink); font-weight: 700; }
.toolbar { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 20px; padding: 0 20px 12px; }
.toolbar-group { display: flex; align-items: center; flex-wrap: wrap; gap: 6px; max-width: 100%; }
.toolbar-text { color: var(--muted); font-size: 14px; min-width: 58px; text-align: center; }
/* Still 44px tall: the toolbar lives next to the original on a phone, where the
   plan sets 44×44 as the tap-target goal. Only the type and padding shrink. */
.ui-button.small { min-height: 44px; min-width: 64px; padding: 6px 10px; font-size: 14px; font-weight: 500; }
.canvas { flex: 1; min-height: 320px; background: #eaece6; border-top: 1px solid var(--line); }
.canvas.draggable { cursor: grab; }
.canvas.draggable:active { cursor: grabbing; }
.canvas.fit-page { height: 100%; }
/* 整张铺开：自己不再是一个定高的滚动格子，由它撑开外面那一块。
   `height` 盖掉 uni-scroll-view 自带的 `height: 100%`——父级没有确定高度时，
   那条规则会让它塌成 0。 */
.viewer.fit { height: auto; }
.canvas.fit { flex: none; height: auto; min-height: 0; }
.canvas-state { min-height: 320px; display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 12px; padding: 28px; text-align: center; }
.unavailable-title { font-size: 15px; font-weight: 650; }
.paper-frame { position: relative; }
.paper { position: absolute; top: 50%; left: 50%; display: block; transform-origin: center; user-select: none; -webkit-user-drag: none; }
.paper-fit { display: block; width: 100%; height: 100%; }
@media (max-width: 899px) {
  .viewer-head { padding: 14px 16px 10px; }
  .file-tabs, .toolbar { padding-left: 16px; padding-right: 16px; }
  .canvas { min-height: 420px; }
}
</style>
