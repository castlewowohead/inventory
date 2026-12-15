<script setup lang="ts">
/**
 * 卡片上的原件缩略图。
 *
 * 两种用法：
 * - `invoice`：单据卡上的那张大图（`variant` 默认 `card`，自带类型行）。
 * - `item`：文件夹卡上的一页原件（`variant="thumb"`，只画图，跟着容器高度）。
 *   文件夹卡一次最多放两张——它要回答的是「这叠是哪一叠」，不是把纸铺开
 *   （`docs/multifiles.md` 第 12 节）。
 */
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { errorMessage, getIntakeItemOriginal, getInvoiceFileContent, type Invoice } from '../../shared/api'
import { cropReadablePreview, openPdf, renderImage, type RenderedPage } from '../../shared/platform/documentPreview'
import { invoiceIconKind, invoiceIconLabel } from './invoiceIcon'

const props = defineProps<{
  invoice?: Invoice
  /** 一页原件的出处。给了它就不走单据那条路。 */
  item?: { batchId: number; itemId: number; name: string; pageNo: number | null }
  variant?: 'card' | 'thumb'
}>()
const host = ref<unknown>(null)
const imageUrl = ref('')
const state = ref<'waiting' | 'loading' | 'ready' | 'unavailable'>('waiting')
const failure = ref('')
const source = computed(() => props.invoice?.intake_sources[0] ?? null)
const file = computed(() => props.invoice?.files[0] ?? null)
const name = computed(() => props.item?.name ?? source.value?.original_name ?? file.value?.original_name ?? '')
/** 一页原件只可能是 PDF 的一页或一张照片；表格行没有图可画。 */
const kind = computed(() => {
  if (!props.item) return props.invoice ? invoiceIconKind(props.invoice) : 'other'
  return props.item.name.split('.').pop()?.toLowerCase() === 'pdf' ? 'pdf' : 'photo'
})
const typeLabel = computed(() => (props.invoice ? invoiceIconLabel(props.invoice) : ''))
const isThumb = computed(() => props.variant === 'thumb')
/** 这一页读不出来时，缩略图位置上写什么。缩略图位小，话要短。 */
const fallbackText = computed(() => {
  if (state.value === 'loading' || state.value === 'waiting') return '正在读取原件…'
  if (isThumb.value) return '这一页读不出来'
  return failure.value || '这张原件读不出来'
})

/** Spreadsheet lines keep the source cells in raw_fields; edits to draft values do not alter them. */
const tableRows = computed(() => (props.invoice?.lines ?? []).slice(0, 7).map((line) => {
  const cells = line.raw_fields?.cells
  if (!cells || typeof cells !== 'object') return []
  return Object.entries(cells as Record<string, { raw_text?: string }>)
    .sort(([a], [b]) => a.localeCompare(b, undefined, { numeric: true }))
    .slice(0, 2).map(([, cell]) => String(cell?.raw_text ?? ''))
}).filter((row) => row.length))

let rendered: RenderedPage | null = null
let observer: IntersectionObserver | null = null
let alive = true

async function load() {
  if (state.value !== 'waiting') return
  state.value = 'loading'
  if (!props.item) {
    if (kind.value === 'table') {
      state.value = tableRows.value.length ? 'ready' : 'unavailable'
      return
    }
    if (kind.value === 'other' || (!source.value && !file.value)) {
      state.value = 'unavailable'
      return
    }
  }
  try {
    const response = props.item
      ? await getIntakeItemOriginal(props.item.batchId, props.item.itemId)
      : source.value
        ? await getIntakeItemOriginal(source.value.batch_id, source.value.item_id)
        : await getInvoiceFileContent(props.invoice!.id, file.value!.id)
    if (!alive) return
    if (kind.value === 'pdf') {
      const pdf = await openPdf(response.bytes)
      try {
        const pageNo = props.item ? props.item.pageNo : source.value?.page_no
        const page = Math.min(Math.max(pageNo ?? 1, 1), pdf.pageCount)
        const pageImage = await pdf.renderPage(page, 1100)
        try { rendered = await cropReadablePreview(pageImage) }
        finally { pageImage.release() }
      } finally { pdf.close() }
    } else {
      const pageImage = await renderImage(response.bytes, response.mediaType, name.value)
      try { rendered = await cropReadablePreview(pageImage) }
      finally { pageImage.release() }
    }
    if (!alive) { rendered?.release(); rendered = null; return }
    imageUrl.value = rendered.url
    state.value = 'ready'
  } catch (error) {
    if (alive) { failure.value = errorMessage(error); state.value = 'unavailable' }
  }
}

onMounted(() => {
  // #ifdef H5
  // uni-app may expose a view as its component proxy rather than the DOM node.
  const element = host.value instanceof Element ? host.value
    : (host.value as { $el?: Element } | null)?.$el
  if (typeof IntersectionObserver !== 'undefined' && element) {
    observer = new IntersectionObserver((entries) => {
      if (entries.some((entry) => entry.isIntersecting)) { observer?.disconnect(); void load() }
    }, { rootMargin: '180px' })
    observer.observe(element)
    return
  }
  // #endif
  void load()
})
onUnmounted(() => { alive = false; observer?.disconnect(); rendered?.release() })
</script>

<template>
  <view ref="host" class="document" :class="{ thumb: isThumb }" :aria-label="isThumb ? `${name} 原件缩略图` : `${typeLabel} 原件缩略图`">
    <view v-if="!isThumb" class="document-top"><text class="document-type">{{ typeLabel }}</text></view>
    <view class="document-window">
      <image v-if="state === 'ready' && imageUrl" class="document-image" :src="imageUrl" mode="aspectFill" :alt="`${name} 原件放大预览`" />
      <view v-else-if="state === 'ready' && tableRows.length" class="sheet-preview" aria-hidden="true">
        <view v-for="(row, index) in tableRows" :key="index" class="sheet-row"><text v-for="(cell, column) in row" :key="column" class="sheet-cell">{{ cell }}</text></view>
      </view>
      <text v-else class="preview-fallback">{{ fallbackText }}</text>
    </view>
  </view>
</template>

<style scoped>
.document { height: 324px; overflow: hidden; box-sizing: border-box; }
/* 文件夹卡里的小图：没有类型行，高度交给外面的格子。 */
.document.thumb { height: 100%; }
.document-top { height: 30px; display: flex; align-items: center; justify-content: space-between; color: inherit; font-size: 14px; font-weight: 700; letter-spacing: .04em; }
.document-window { height: calc(100% - 30px); display: flex; align-items: center; justify-content: center; overflow: hidden; border-radius: 5px; background: #fff; }
.document.thumb .document-window { height: 100%; }
.document-image { display: block; width: 100%; height: 100%; border: 0; border-radius: 0; background: #fff; }
.preview-fallback { padding: 10px; color: var(--muted); font-size: 14px; line-height: 1.5; text-align: center; }
.sheet-preview { align-self: stretch; width: 100%; overflow: hidden; padding: 8px; background: repeating-linear-gradient(#fff, #fff 35px, #e5eee8 36px); }
.sheet-row { display: flex; height: 36px; border-bottom: 1px solid #dce9df; }
/* 14px 下限（PRODUCT.md）：行高跟着放大，两列就够——这是认出「哦是那张表」用的，
   不是让人在这儿读数。 */
.sheet-cell { flex: 1; min-width: 0; overflow: hidden; white-space: nowrap; text-overflow: clip; padding: 8px 6px; border-right: 1px solid #dce9df; color: #3d5449; font-size: 14px; }
</style>
