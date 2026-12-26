<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { ApiError, deleteFoodItem, errorMessage, getCategories, getFoodItem, getFoodItems } from '../../shared/api'
import type { Category, CategoryRef, FoodItem, MergePlan } from '../../shared/api'
import IngredientForm from './IngredientForm.vue'
import CategoryManager from './CategoryManager.vue'
import PackSpecEditor from './PackSpecEditor.vue'
import IngredientMerge from './IngredientMerge.vue'
import { loadUnitCatalog, unitLabel } from './unitCatalog'
import type { DisplayUnit, PriceUnits } from '../../shared/api'
import { displayName, locale, t } from '../../shared/i18n'

const emit = defineEmits<{ openPrices: [] }>()

/**
 * 这一列**写中文，不写 token**（2026-12-17，第 7 次网页端 UX）。
 *
 * ⚠️ 改之前这张表直接印 `base_unit` 的原值：`lb`、`case`、`each`。那是数据库里的
 * 写法，不是员工的说法（`PRODUCT.md` 产品原则 3「说大白话」，界面上不出现系统内部
 * 用语）。同一张目录在表单那边早就有中文名了（`UNIT_LABELS`，服务端给），这一列
 * 只是没去查它。读不到目录时退回原值——有总比空着强。
 */
const unitCatalog = ref<PriceUnits | null>(null)
function unitText(token: string | null | undefined): string {
  return unitLabel(unitCatalog.value, token) || (token ?? '')
}

const PAGE_SIZE = 20
const categories = ref<Category[]>([])
const categoryState = ref<'loading' | 'ready' | 'error'>('loading')
const categoryError = ref('')
const keyword = ref('')
const appliedKeyword = ref('')
const categoryId = ref<number | null>(null)
const neverPurchased = ref(false)
const showCategoryChoices = ref(false)
const items = ref<FoodItem[]>([])
const total = ref(0)
const nextOffset = ref(0)
const listState = ref<'loading' | 'ready' | 'error'>('loading')
const listError = ref('')
const loadingMore = ref(false)
const moreError = ref('')
const selectedId = ref<number | null>(null)
const detail = ref<FoodItem | null>(null)
const detailState = ref<'idle' | 'loading' | 'ready' | 'error'>('idle')
const detailError = ref('')
const panel = ref<'create' | 'edit' | 'categories' | 'merge' | null>(null)
const mergeResult = ref('')
const confirmDelete = ref(false)
const deleting = ref(false)
const deleteError = ref('')
let searchTimer: ReturnType<typeof setTimeout> | null = null
let listGeneration = 0
let detailGeneration = 0
let disposed = false

const selectedCategoryName = computed(() =>
  displayName(categories.value.find(category => category.id === categoryId.value))
  || t('ingredients.list.categoryAll'))
const hasMore = computed(() => nextOffset.value < total.value)

/** 分类名：英文模式印 `name`，缺英文名才回退中文名（「已定的决定」第 4 条）。 */
function categoryDisplay(category: CategoryRef) {
  if (locale.value === 'en') return displayName(category)
  return category.name_zh ? `${category.name_zh} / ${category.name}` : category.name
}

/**
 * 「1 罐 = 355 毫升」这句话。
 *
 * ⚠️ 服务端给的 `display_unit.text` 是**拼好的中文**，英文模式下不能用它。英文这一支
 * 按 token 和 `per_base` 重拼——两个成分都是数据，不是文案，所以重拼不会和服务端
 * 算的数对不上（价格页第 1 次用的是同一招）。
 */
function displayUnitText(unit: DisplayUnit): string {
  if (locale.value !== 'en') return unit.text
  return `1 ${unitText(unit.unit)} = ${unit.per_base} ${unitText(unit.base_unit)}`
}

async function loadCategories() {
  categoryState.value = 'loading'
  categoryError.value = ''
  try {
    categories.value = (await getCategories()).items
    if (!disposed) categoryState.value = 'ready'
  } catch (error) {
    if (!disposed) {
      categoryState.value = 'error'
      categoryError.value = errorMessage(error)
    }
  }
}

async function refreshCategories() {
  await loadCategories()
  if (categoryId.value !== null && !categories.value.some(category => category.id === categoryId.value)) {
    categoryId.value = null
  }
  void loadFirstPage()
}

function queryFor(offset: number) {
  const params = new URLSearchParams()
  if (appliedKeyword.value.trim()) params.set('q', appliedKeyword.value.trim())
  if (categoryId.value !== null) params.set('category_id', String(categoryId.value))
  if (neverPurchased.value) params.set('never_purchased', 'true')
  params.set('limit', String(PAGE_SIZE))
  params.set('offset', String(offset))
  return `?${params.toString()}`
}

async function loadFirstPage() {
  const generation = ++listGeneration
  items.value = []
  total.value = 0
  nextOffset.value = 0
  listError.value = ''
  moreError.value = ''
  loadingMore.value = false
  listState.value = 'loading'
  try {
    const page = await getFoodItems(queryFor(0))
    if (disposed || generation !== listGeneration) return
    items.value = page.items
    total.value = page.total
    nextOffset.value = page.offset + page.items.length
    listState.value = 'ready'
  } catch (error) {
    if (disposed || generation !== listGeneration) return
    listError.value = errorMessage(error)
    listState.value = 'error'
  }
}

async function loadMore() {
  if (loadingMore.value || listState.value !== 'ready' || !hasMore.value) return
  const generation = listGeneration
  const offset = nextOffset.value
  loadingMore.value = true
  moreError.value = ''
  try {
    const page = await getFoodItems(queryFor(offset))
    if (disposed || generation !== listGeneration) return
    const known = new Set(items.value.map(item => item.id))
    items.value = [...items.value, ...page.items.filter(item => !known.has(item.id))]
    total.value = page.total
    nextOffset.value = page.offset + page.items.length
    if (page.items.length === 0) nextOffset.value = total.value
  } catch (error) {
    if (!disposed && generation === listGeneration) moreError.value = errorMessage(error)
  } finally {
    if (!disposed && generation === listGeneration) loadingMore.value = false
  }
}

function onKeywordInput(event: Event) {
  const inputEvent = event as Event & { detail?: { value: string } }
  keyword.value = inputEvent.detail?.value ?? (event.target as HTMLInputElement | null)?.value ?? ''
  if (searchTimer) clearTimeout(searchTimer)
  searchTimer = setTimeout(() => {
    appliedKeyword.value = keyword.value
    void loadFirstPage()
  }, 300)
}

function chooseCategory(id: number | null) {
  showCategoryChoices.value = false
  if (categoryId.value === id) return
  categoryId.value = id
  if (searchTimer) {
    clearTimeout(searchTimer)
    searchTimer = null
  }
  appliedKeyword.value = keyword.value
  void loadFirstPage()
}

function toggleNeverPurchased() {
  neverPurchased.value = !neverPurchased.value
  void loadFirstPage()
}

async function openDetail(id: number) {
  const generation = ++detailGeneration
  selectedId.value = id
  detail.value = null
  detailError.value = ''
  detailState.value = 'loading'
  confirmDelete.value = false
  deleteError.value = ''
  try {
    const response = await getFoodItem(id)
    if (disposed || generation !== detailGeneration) return
    detail.value = response
    detailState.value = 'ready'
  } catch (error) {
    if (disposed || generation !== detailGeneration) return
    detailError.value = errorMessage(error)
    detailState.value = 'error'
  }
}

function closeDetail() {
  ++detailGeneration
  selectedId.value = null
  detail.value = null
  detailState.value = 'idle'
}

function openPanel(next: 'create' | 'edit' | 'categories' | 'merge') {
  panel.value = next
  showCategoryChoices.value = false
}

function onMerged(plan: MergePlan) {
  mergeResult.value = t('ingredients.list.merged',
    { purchases: plan.moved_purchase_count, lines: plan.moved_invoice_line_count })
  void loadFirstPage()
}

function closePanel() {
  const wasMerge = panel.value === 'merge'
  panel.value = null
  if (wasMerge && detail.value) void openDetail(detail.value.id)
}

function onSaved(saved: FoodItem) {
  panel.value = null
  void openDetail(saved.id)
  void loadFirstPage()
}

function onOpenExisting(id: number) {
  panel.value = null
  void openDetail(id)
}

async function removeDetail() {
  if (!detail.value || deleting.value) return
  deleting.value = true
  deleteError.value = ''
  try {
    await deleteFoodItem(detail.value.id)
    closeDetail()
    void loadFirstPage()
  } catch (error) {
    deleteError.value = error instanceof ApiError && error.status === 409
      ? blockedDeleteMessage(error)
      : errorMessage(error)
    confirmDelete.value = false
  } finally {
    deleting.value = false
  }
}

function blockedDeleteMessage(error: ApiError): string {
  const details = error.details
  const confirmed = details?.confirmed_invoice_lines
  const linked = details?.invoice_linked_purchases
  if (typeof confirmed === 'number' && confirmed > 0) return t('ingredients.list.deleteBlockedLines', { n: confirmed })
  if (typeof linked === 'number' && linked > 0) return t('ingredients.list.deleteBlockedBooked')
  return t('ingredients.list.deleteBlocked')
}

onMounted(() => {
  void loadCategories()
  void loadFirstPage()
  // 读不到就保持原值，不拦住整张表：单位的中文名是锦上添花，列表本身要先出来。
  void loadUnitCatalog().then(catalog => { unitCatalog.value = catalog }).catch(() => {})
})
onUnmounted(() => {
  disposed = true
  ++listGeneration
  ++detailGeneration
  if (searchTimer) clearTimeout(searchTimer)
})
</script>

<template>
  <view class="ingredients-layout">
    <view class="page-heading">
      <view>
        <text class="eyebrow">{{ t('ingredients.list.eyebrow') }}</text>
        <text class="page-title" role="heading" aria-level="1">{{ t('ingredients.list.title') }}</text>
        <text class="muted heading-note">{{ t('ingredients.list.caption') }}</text>
      </view>
      <button class="ui-button" :disabled="categoryState !== 'ready'" @click="openPanel('create')">{{ t('ingredients.list.create') }}</button>
    </view>

    <view class="filters ui-card">
      <view class="filter-field">
        <text class="filter-label">{{ t('ingredients.list.searchLabel') }}</text>
        <input class="ui-input" :value="keyword" :placeholder="t('ingredients.list.searchPlaceholder')" :aria-label="t('ingredients.list.searchLabel')" @input="onKeywordInput" />
      </view>
      <view class="filter-field category-field">
        <text class="filter-label">{{ t('ingredients.list.categoryLabel') }}</text>
        <button class="ui-input picker-value" :disabled="categoryState !== 'ready'" :aria-expanded="showCategoryChoices" :aria-label="t('ingredients.list.categoryFilterLabel')" @click="showCategoryChoices = !showCategoryChoices">{{ selectedCategoryName }} <text aria-hidden="true">⌄</text></button>
        <view v-if="showCategoryChoices" class="category-options ui-card">
          <button class="category-option" :aria-current="categoryId === null ? 'true' : undefined" @click="chooseCategory(null)">{{ t('ingredients.list.categoryAll') }}</button>
          <button v-for="category in categories" :key="category.id" class="category-option" :aria-current="category.id === categoryId ? 'true' : undefined" @click="chooseCategory(category.id)">{{ displayName(category) }}</button>
        </view>
      </view>
      <button class="never-filter" :aria-pressed="neverPurchased" @click="toggleNeverPurchased">{{ neverPurchased ? '☑' : '□' }} {{ t('ingredients.list.neverPurchased') }}</button>
    </view>
    <text class="filter-help">{{ t('ingredients.list.filterHelp') }}</text>
    <view v-if="mergeResult" class="selection-note" role="status">{{ mergeResult }}</view>
    <view v-if="categoryState === 'loading'" class="minor-status" role="status">{{ t('ingredients.list.categoryLoading') }}</view>
    <view v-else-if="categoryState === 'error'" class="minor-status error-state" role="alert">
      {{ t('ingredients.list.categoryFailed', { message: categoryError }) }} <button class="text-button" @click="loadCategories">{{ t('ingredients.list.categoryRetry') }}</button>
    </view>
    <view class="local-actions">
      <button class="text-button" :disabled="categoryState !== 'ready'" @click="openPanel('categories')">{{ t('ingredients.list.manageCategories') }}</button>
      <button class="text-button" @click="emit('openPrices')">{{ t('ingredients.list.prices') }}</button>
    </view>

    <view class="ui-card list-card">
      <view class="list-head"><text>{{ t('ingredients.list.headName') }}</text><text>{{ t('ingredients.list.headCategory') }}</text><text>{{ t('ingredients.list.headBaseUnit') }}</text></view>
      <view v-if="listState === 'loading'" class="state-panel" role="status">{{ t('ingredients.list.loading') }}</view>
      <view v-else-if="listState === 'error'" class="state-panel error-state" role="alert">
        <text>{{ t('ingredients.list.failed', { message: listError }) }}</text>
        <button class="ui-button secondary" @click="loadFirstPage">{{ t('ingredients.list.retry') }}</button>
      </view>
      <view v-else-if="items.length === 0" class="state-panel" role="status">{{ t('ingredients.list.empty') }}</view>
      <template v-else>
        <button v-for="item in items" :key="item.id" class="list-row" :aria-label="t('ingredients.list.rowLabel', { name: displayName(item) })" @click="openDetail(item.id)">
          <view class="name-cell">
            <text class="item-title">{{ item.name }}</text>
            <text v-if="item.name_zh" class="item-secondary">{{ item.name_zh }}</text>
            <text v-if="item.specification" class="item-secondary">{{ t('ingredients.list.rowNote', { text: item.specification }) }}</text>
          </view>
          <text class="cell-text"><text class="mobile-label">{{ t('ingredients.list.headCategory') }} · </text>{{ categoryDisplay(item.category) }}</text>
          <text class="cell-text"><text class="mobile-label">{{ t('ingredients.list.headBaseUnit') }} · </text>{{ unitText(item.base_unit) }}</text>
        </button>
      </template>
    </view>

    <view v-if="listState === 'ready' && items.length" class="pagination" role="status">
      <text>{{ t('ingredients.list.shown', { n: items.length, total }) }}</text>
      <button v-if="hasMore" class="ui-button secondary" :disabled="loadingMore" @click="loadMore">{{ loadingMore ? t('ingredients.list.loadingMore') : t('ingredients.list.loadMore') }}</button>
      <view v-if="moreError" class="error-state" role="alert">{{ t('ingredients.list.moreFailed', { message: moreError }) }}</view>
    </view>

    <view v-if="selectedId !== null" class="detail-overlay" @click.self="closeDetail">
      <view class="detail-panel ui-card" role="dialog" aria-modal="true" :aria-label="t('ingredients.list.detailLabel')">
        <view class="detail-top"><text class="eyebrow">{{ t('ingredients.list.detailEyebrow') }}</text><button class="text-button" @click="closeDetail">{{ t('ingredients.list.close') }}</button></view>
        <view v-if="detailState === 'loading'" role="status">{{ t('ingredients.list.detailLoading') }}</view>
        <view v-else-if="detailState === 'error'" class="error-state" role="alert">
          <text>{{ t('ingredients.list.detailFailed', { message: detailError }) }}</text>
          <button class="ui-button secondary" @click="openDetail(selectedId)">{{ t('ingredients.list.retry') }}</button>
        </view>
        <view v-else-if="detail" class="detail-fields">
          <text class="detail-name">{{ displayName(detail) }}</text>
          <view><text class="detail-label">{{ locale === 'en' ? t('ingredients.list.labelNameZh') : t('ingredients.list.labelNameEn') }}</text><text>{{ (locale === 'en' ? detail.name_zh : detail.name) || t('ingredients.list.blank') }}</text></view>
          <view><text class="detail-label">{{ t('ingredients.list.labelCategory') }}</text><text>{{ categoryDisplay(detail.category) }}</text></view>
          <view><text class="detail-label">{{ t('ingredients.list.labelBaseUnit') }}</text><text>{{ unitText(detail.base_unit) }}</text></view>
          <!--
            ⚠️ 「平时怎么数」（U24，2026-12-17）：库里按毫升存，人数的是罐。
            这一行从包装规格里派生，没有规格时整行不出现——按磅买的肉不需要这一层。
            只有**单条详情**带这个字段，列表里是 `null`（逐行派生就是 N 次查询）。
          -->
          <view v-if="detail.display_unit"><text class="detail-label">{{ t('ingredients.list.labelDisplayUnit') }}</text><text>{{ displayUnitText(detail.display_unit) }}</text></view>
          <view><text class="detail-label">{{ t('ingredients.list.labelNote') }}</text><text>{{ detail.specification || t('ingredients.list.blank') }}</text></view>
          <!--
            ⚠️ 「改过去定下的规格」就在这儿，**不用退出去再找**（用户 2026-12-17 Q9：
            「必须退出去，前往食材详情页改，太麻烦了」）。改完只影响以后的采购，
            那句话印在保存按钮旁边。
          -->
          <PackSpecEditor :key="detail.id" :food-item-id="detail.id" :base-unit="detail.base_unit" />
          <view class="detail-actions">
            <button class="ui-button secondary" @click="openPanel('edit')">{{ t('ingredients.list.edit') }}</button>
            <button class="ui-button secondary" @click="openPanel('merge')">{{ t('ingredients.list.merge') }}</button>
            <button class="ui-button ghost danger" @click="confirmDelete = true">{{ t('ingredients.list.delete') }}</button>
          </view>
          <text v-if="deleteError" class="error-state" role="alert">{{ deleteError }}</text>
          <view v-if="confirmDelete" class="delete-check">
            <text>{{ t('ingredients.list.deleteAsk', { name: displayName(detail) }) }}</text>
            <view class="detail-actions"><button class="ui-button secondary" @click="confirmDelete = false">{{ t('ingredients.list.cancel') }}</button><button class="ui-button danger-solid" :disabled="deleting" @click="removeDetail">{{ deleting ? t('ingredients.list.deleting') : t('ingredients.list.deleteConfirm') }}</button></view>
          </view>
        </view>
      </view>
    </view>

    <view v-if="panel" class="detail-overlay" @click.self="closePanel">
      <view class="detail-panel ui-card" :class="{ 'merge-dialog': panel === 'merge' }" role="dialog" aria-modal="true" :aria-label="panel === 'categories' ? t('ingredients.list.manageCategories') : panel === 'merge' ? t('ingredients.list.merge') : t('ingredients.list.formLabel')">
        <IngredientForm v-if="panel === 'create'" :categories="categories" @saved="onSaved" @cancel="panel = null" @open-existing="onOpenExisting" />
        <IngredientForm v-else-if="panel === 'edit' && detail" :key="detail.id" :item="detail" :categories="categories" @saved="onSaved" @cancel="panel = null" @open-existing="onOpenExisting" />
        <CategoryManager v-else-if="panel === 'categories'" :categories="categories" @changed="refreshCategories" @close="panel = null" />
        <IngredientMerge v-else-if="panel === 'merge' && detail" :target="detail" @merged="onMerged" @close="closePanel" />
      </view>
    </view>
  </view>
</template>

<style scoped>
.ingredients-layout { display: flex; flex-direction: column; gap: 24px; }
.page-heading { display: flex; align-items: end; justify-content: space-between; gap: 20px; }
.page-title { display: block; margin: 8px 0 6px; font-size: 30px; font-weight: 700; line-height: 1.2; }
.heading-note { display: block; font-size: 14px; }
.filters { display: flex; gap: 16px; padding: 20px; }
.never-filter { align-self: end; min-height: 44px; margin: 0; padding: 8px 12px; border: 1px solid var(--line); border-radius: 8px; background: white; color: var(--ink); white-space: nowrap; }
.never-filter::after { border: 0; }
.never-filter[aria-pressed='true'] { background: #edf3eb; border-color: var(--green); }
.filter-help { margin-top: -18px; font-size: 14px; color: var(--muted); }
.filter-field { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 8px; }
.category-field { flex: 0 0 200px; position: relative; }
.filter-label { font-size: 14px; font-weight: 600; }
.picker-value { display: flex; justify-content: space-between; align-items: center; margin: 0; font-weight: 400; text-align: left; cursor: pointer; }
.picker-value::after, .category-option::after { border: 0; }
.category-options { position: absolute; z-index: 10; top: 76px; left: 0; right: 0; max-height: 320px; overflow-y: auto; padding: 4px; box-shadow: 0 8px 22px #173b2e26; }
.category-option { display: block; width: 100%; min-height: 44px; margin: 0; padding: 10px 12px; border: 0; border-radius: 6px; background: #fff; color: var(--ink); text-align: left; cursor: pointer; }
.category-option[aria-current="true"], .category-option:hover { background: #edf3eb; }
.minor-status { margin-top: -16px; font-size: 14px; }
.local-actions { display: flex; flex-wrap: wrap; gap: 12px; margin-top: -18px; }
.selection-note { margin-top: -14px; padding: 10px 12px; border: 1px solid #c9dccb; border-radius: 8px; background: #edf3eb; font-size: 14px; }
.list-card { overflow: hidden; }
.list-head, .list-row { display: grid; grid-template-columns: minmax(0, 2fr) minmax(0, 1fr) minmax(0, .7fr); align-items: center; gap: 16px; padding: 16px 20px; }
.list-head { background: #f3f6f0; color: var(--muted); font-size: 14px; font-weight: 700; }
.list-row { width: 100%; min-height: 90px; margin: 0; border: 0; border-top: 1px solid var(--line); border-radius: 0; background: #fff; color: var(--ink); text-align: left; cursor: pointer; }
.list-row::after { border: 0; }
.list-row:hover { background: #f6f8f4; }
.list-row:focus-visible, .text-button:focus-visible { outline: 3px solid var(--focus); outline-offset: -3px; }
.name-cell { min-width: 0; display: flex; flex-direction: column; gap: 4px; }
.item-title { font-size: 16px; font-weight: 650; }
.item-secondary, .cell-text { font-size: 14px; line-height: 1.45; }
.item-secondary { color: var(--muted); }
.mobile-label { display: none; }
.state-panel { min-height: 124px; display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 12px; padding: 24px; text-align: center; }
.error-state { color: var(--error); }
.pagination { display: flex; flex-wrap: wrap; align-items: center; gap: 12px; font-size: 14px; color: var(--muted); }
.text-button { display: inline-flex; min-height: 44px; align-items: center; padding: 8px; margin: 0; border: 0; background: transparent; color: var(--green); cursor: pointer; }
.text-button::after { border: 0; }
.detail-overlay { position: fixed; z-index: 30; inset: 0; display: flex; align-items: center; justify-content: center; padding: 24px; background: var(--dialog-scrim); }
.detail-panel { width: min(100%, 480px); max-height: 90vh; overflow: auto; padding: 24px; }
.merge-dialog { width: min(100%, 680px); }
.detail-top { display: flex; justify-content: space-between; align-items: center; }
.detail-name { display: block; font-size: 24px; font-weight: 700; }
.detail-fields { display: flex; flex-direction: column; gap: 16px; }
.detail-fields > view { display: flex; flex-direction: column; gap: 4px; padding-bottom: 12px; border-bottom: 1px solid var(--line); }
.detail-label { color: var(--muted); font-size: 14px; }
.detail-actions { display: flex; flex-wrap: wrap; gap: 10px; }
.detail-fields > .detail-actions { flex-direction: row; }
.delete-check { display: flex; flex-direction: column; gap: 10px; padding: 12px; border-radius: 8px; background: #fff4e6; font-size: 14px; }
.danger { color: var(--error); }
.danger-solid { background: var(--error); border-color: var(--error); }
@media (max-width: 899px) {
  .ingredients-layout { gap: 18px; }
  .page-title { font-size: 26px; }
  .page-heading .ui-button { flex: none; max-width: 105px; padding: 8px; font-size: 14px; }
  .filters { flex-direction: column; padding: 16px; }
  .category-field { flex: 1; }
  .list-head { display: none; }
  .list-row { display: flex; align-items: start; flex-direction: column; gap: 8px; padding: 18px; }
  .mobile-label { display: inline; color: var(--muted); }
  .detail-overlay { align-items: end; padding: 0; }
  .detail-panel { max-height: 85vh; width: 100%; border-radius: 16px 16px 0 0; padding-bottom: calc(24px + env(safe-area-inset-bottom)); }
}
</style>
