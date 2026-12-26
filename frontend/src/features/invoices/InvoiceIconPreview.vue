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
import { t } from '../../shared/i18n'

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
/**
 * 这一页读不出来时，缩略图位置上写什么。缩略图位小，话要短。
 *
 * ⚠️ **只管「读不出来」**：还在读的时候画的是骨架块，不是一句字（2026-12-19 第 8 次
 * 通查）。原来两种情况共用这一行字，于是「已完成」首屏一打开是 15 句「正在读取
 * 原件…」排成三行——看上去像十五张都坏了。骨架块和单据库加载态用的是同一块
 * （`.skeleton-face`），「在等」这件事全站长一个样。
 */
const loadingPreview = computed(() => state.value === 'loading' || state.value === 'waiting')
const fallbackText = computed(() => (isThumb.value ? t('invoices.icon.thumbUnreadable') : failure.value || t('invoices.icon.unreadable')))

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
      // ⚠️ 180px → 800px（2026-12-19 第 8 次通查）。180px 只够首屏下面小半张卡：
      // 实测「已完成」首屏 17 张里有 15 张停在「正在读取原件…」，人一边往下滚一边
      // 等图，而每一张都要取原件、解 PDF、裁一遍——边滚边起步是最慢的那种。
      // 800px 约等于提前两行卡片开始读，滚到的时候图已经在了。
      // 仍然不是「全部一上来就读」：一页几十张单据，那是几十次取原件。
    }, { rootMargin: '800px' })
    observer.observe(element)
    return
  }
  // #endif
  void load()
})
onUnmounted(() => { alive = false; observer?.disconnect(); rendered?.release() })
</script>

<template>
  <view ref="host" class="document" :class="{ thumb: isThumb }" :aria-label="t('invoices.icon.thumbLabel', { name: isThumb ? name : typeLabel })">
    <view v-if="!isThumb" class="document-top"><text class="document-type">{{ typeLabel }}</text></view>
    <view class="document-window">
      <image v-if="state === 'ready' && imageUrl" class="document-image" :src="imageUrl" mode="aspectFill" :alt="t('invoices.icon.fullLabel', { name })" />
      <view v-else-if="state === 'ready' && tableRows.length" class="sheet-preview" aria-hidden="true">
        <view v-for="(row, index) in tableRows" :key="index" class="sheet-row"><text v-for="(cell, column) in row" :key="column" class="sheet-cell">{{ cell }}</text></view>
      </view>
      <!-- 骨架块本身对读屏软件没有意义，所以「正在读取原件」写成一句看不见的
           状态播报，屏幕上只留那块灰。 -->
      <view v-else-if="loadingPreview" class="skeleton-face" role="status" aria-busy="true">
        <text class="visually-hidden">{{ t('invoices.icon.loading') }}</text>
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
/* 单据库加载态那块骨架（`InvoiceList.vue` 的 `.skeleton-face`）同款，撑满这个窗口。 */
.skeleton-face { align-self: stretch; width: 100%; height: 100%; border-radius: 5px; background: #eef1ed; }
.sheet-preview { align-self: stretch; width: 100%; overflow: hidden; padding: 8px; background: repeating-linear-gradient(#fff, #fff 35px, #e5eee8 36px); }
.sheet-row { display: flex; height: 36px; border-bottom: 1px solid #dce9df; }
/* 14px 下限（PRODUCT.md）：行高跟着放大，两列就够——这是认出「哦是那张表」用的，
   不是让人在这儿读数。 */
.sheet-cell { flex: 1; min-width: 0; overflow: hidden; white-space: nowrap; text-overflow: clip; padding: 8px 6px; border-right: 1px solid #dce9df; color: #3d5449; font-size: 14px; }
</style>
