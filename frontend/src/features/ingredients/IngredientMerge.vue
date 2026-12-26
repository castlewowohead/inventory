<script setup lang="ts">
import { computed, onUnmounted, ref } from 'vue'
import { errorMessage, getFoodItems, mergeFoodItems, previewFoodItemMerge } from '../../shared/api'
import type { FoodItem, MergePlan } from '../../shared/api'
import { displayName, locale, t } from '../../shared/i18n'

const props = defineProps<{ target: FoodItem }>()
const emit = defineEmits<{ close: []; merged: [plan: MergePlan] }>()
const MAX_SOURCES = 10
const search = ref('')
const results = ref<FoodItem[]>([])
const total = ref(0)
const offset = ref(0)
const searching = ref(false)
const searchError = ref('')
const selected = ref<FoodItem[]>([])
const selectError = ref('')
const preview = ref<MergePlan | null>(null)
const previewError = ref('')
const previewing = ref(false)
const merging = ref(false)
const mergeError = ref('')
const completed = ref<MergePlan | null>(null)
let searchGeneration = 0
let previewGeneration = 0
let disposed = false

const hasMore = computed(() => offset.value < total.value)
const selectedIds = computed(() => selected.value.map(item => item.id))

function noteText(value: string) {
  return value.replace(/\*\*/g, '')
}

function sourceName(foodItemId: unknown): string {
  const item = preview.value?.sources.find(source => source.food_item.id === foodItemId)?.food_item
  return displayName(item) || t('ingredients.merge.blockAtItem')
}

/**
 * 拦路冲突那句话。
 *
 * ⚠️ 服务端的 `blocker.message` 是**中文**，但 `code` 是闭集，而且 `merging.py` 自己写着
 * 「界面按 code 决定怎么说，不去解析 message」——英文模式正是按 code 重说一遍，
 * 用的是服务端一并给的 `details`（`food_item_id` / `from_unit` / `to_unit`）。
 */
function blockerText(blocker: MergePlan['blockers'][number]) {
  if (locale.value !== 'en') return blocker.message
  const d = blocker.details
  if (blocker.code === 'self_merge') return t('ingredients.merge.blockSelf')
  if (blocker.code === 'pack_spec_conflict') return t('ingredients.merge.blockPackSpec')
  if (blocker.code === 'incompatible_base_unit') {
    return t('ingredients.merge.blockUnit', {
      from_name: sourceName(d.food_item_id), from: String(d.from_unit),
      to_name: displayName(preview.value?.target), to: String(d.to_unit),
    })
  }
  return blocker.message
}

function blockerLocation(blocker: MergePlan['blockers'][number]) {
  const d = blocker.details
  const name = sourceName(d.food_item_id)
  if (blocker.code === 'pack_spec_conflict') {
    return t('ingredients.merge.blockAtPackSpec', { name })
  }
  if (blocker.code === 'incompatible_base_unit') {
    return t('ingredients.merge.blockAtUnit', { name, from: String(d.from_unit), to: String(d.to_unit) })
  }
  return d.food_item_id ? name : ''
}

/**
 * 预览里那几条说明。
 *
 * ⚠️ 服务端的 `notes` 是**中文，而且不带 code**（三条：合并不可逆、两边有一模一样的箱规、
 * 比价单位要换）。英文模式不去解析那几句话，而是**按结构化字段重新派生**：
 * 「不可逆」永远有，所以单独摆在确认按钮旁边；「箱规重复」看
 * `duplicate_pack_spec_count`；「换比价单位」比 `base_unit`（不同类的那一支会先变成
 * 拦路冲突，不会同时出说明，所以这里把已拦住的那条排掉）。
 */
const planNotes = computed<string[]>(() => {
  const plan = preview.value
  if (!plan) return []
  if (locale.value !== 'en') {
    return plan.notes.filter(note => !note.includes('无法撤销')).map(noteText)
  }
  const out: string[] = []
  if (plan.sources.some(source => source.duplicate_pack_spec_count > 0)) {
    out.push(t('ingredients.merge.noteDuplicateSpecs'))
  }
  for (const source of plan.sources) {
    if (source.food_item.base_unit === plan.target.base_unit) continue
    const blocked = plan.blockers.some(blocker => blocker.code === 'incompatible_base_unit'
      && blocker.details.food_item_id === source.food_item.id)
    if (blocked) continue
    out.push(t('ingredients.merge.noteUnitChange', {
      name: displayName(source.food_item),
      from: source.food_item.base_unit, to: plan.target.base_unit,
    }))
  }
  return out
})

/** 「合并后无法撤销」那一句。服务端固定带一条，英文模式直接用字典里的。 */
const irreversibleNote = computed(() => {
  const plan = preview.value
  if (!plan) return ''
  if (locale.value === 'en') return t('ingredients.merge.noteIrreversible')
  return noteText(plan.notes.find(note => note.includes('无法撤销'))
    || t('ingredients.merge.noteIrreversible'))
})

function invalidatePreview() {
  ++previewGeneration
  preview.value = null
  previewError.value = ''
  mergeError.value = ''
}

function toggle(item: FoodItem) {
  if (item.id === props.target.id || merging.value || completed.value) return
  const existing = selected.value.findIndex(source => source.id === item.id)
  if (existing >= 0) selected.value.splice(existing, 1)
  else if (selected.value.length >= MAX_SOURCES) {
    selectError.value = t('ingredients.merge.tooMany', { max: MAX_SOURCES })
    return
  } else selected.value.push(item)
  selectError.value = ''
  invalidatePreview()
}

async function load(reset: boolean) {
  const generation = ++searchGeneration
  const currentOffset = reset ? 0 : offset.value
  searching.value = true
  searchError.value = ''
  if (reset) {
    results.value = []
    offset.value = 0
    total.value = 0
  }
  const params = new URLSearchParams({ limit: '20', offset: String(currentOffset) })
  if (search.value.trim()) params.set('q', search.value.trim())
  try {
    const page = await getFoodItems(`?${params}`)
    if (disposed || generation !== searchGeneration) return
    results.value = reset ? page.items : [...results.value, ...page.items]
    offset.value = page.offset + page.items.length
    total.value = page.total
  } catch (error) {
    if (!disposed && generation === searchGeneration) searchError.value = errorMessage(error)
  } finally {
    if (!disposed && generation === searchGeneration) searching.value = false
  }
}

async function requestPreview() {
  if (!selected.value.length || previewing.value || merging.value) return
  const generation = ++previewGeneration
  previewing.value = true
  preview.value = null
  previewError.value = ''
  try {
    const plan = await previewFoodItemMerge(props.target.id, [...selectedIds.value])
    if (!disposed && generation === previewGeneration) preview.value = plan
  } catch (error) {
    if (!disposed && generation === previewGeneration) previewError.value = errorMessage(error)
  } finally {
    if (!disposed && generation === previewGeneration) previewing.value = false
  }
}

async function executeMerge() {
  if (!preview.value?.can_merge || merging.value) return
  merging.value = true
  mergeError.value = ''
  try {
    const plan = await mergeFoodItems(props.target.id, [...selectedIds.value])
    completed.value = plan
    emit('merged', plan)
  } catch (error) {
    // Another edit may have changed the server plan since the preview.
    invalidatePreview()
    mergeError.value = errorMessage(error)
  } finally {
    merging.value = false
  }
}

onUnmounted(() => {
  disposed = true
  ++searchGeneration
  ++previewGeneration
})
void load(true)
</script>

<template>
  <view class="merge-panel">
    <view class="merge-head"><text class="merge-title">{{ t('ingredients.merge.title') }}</text><button class="text-button" @click="emit('close')">{{ t('ingredients.merge.close') }}</button></view>
    <text>{{ t('ingredients.merge.ledeBefore') }} <strong>{{ displayName(target) }}</strong>{{ t('ingredients.merge.ledeAfter', { unit: target.base_unit }) }}</text>
    <template v-if="!completed">
      <view class="search-row">
        <input v-model="search" class="ui-input" :placeholder="t('ingredients.merge.searchPlaceholder')" :aria-label="t('ingredients.merge.searchAria')" @confirm="load(true)" />
        <button class="ui-button secondary" :disabled="searching" @click="load(true)">{{ t('ingredients.merge.search') }}</button>
      </view>
      <text v-if="searchError" class="error-state" role="alert">{{ searchError }}</text>
      <view v-if="results.length" class="results" :aria-label="t('ingredients.merge.resultsAria')">
        <button v-for="item in results" :key="item.id" class="source-choice" :disabled="item.id === target.id" :aria-pressed="selectedIds.includes(item.id)" @click="toggle(item)">
          <text>{{ selectedIds.includes(item.id) ? '☑' : '□' }} {{ displayName(item) }} · {{ item.base_unit }}</text>
          <text v-if="item.id === target.id">{{ t('ingredients.merge.keeper') }}</text>
        </button>
      </view>
      <text v-if="searching" role="status">{{ t('ingredients.merge.loading') }}</text>
      <button v-if="hasMore" class="text-button" :disabled="searching" @click="load(false)">{{ t('ingredients.merge.loadMore') }}</button>
      <text v-if="selectError" class="error-state" role="alert">{{ selectError }}</text>
      <view v-if="selected.length" class="selected-list">
        <text>{{ t('ingredients.merge.selected', { name: displayName(target), n: selected.length, max: MAX_SOURCES }) }}</text>
        <button v-for="item in selected" :key="item.id" class="selected-chip" @click="toggle(item)">{{ displayName(item) }} ×</button>
      </view>
      <button class="ui-button secondary" :disabled="!selected.length || previewing || merging" @click="requestPreview">{{ previewing ? t('ingredients.merge.previewing') : t('ingredients.merge.preview') }}</button>
      <text v-if="previewError" class="error-state" role="alert">{{ previewError }}</text>
      <view v-if="preview" class="plan" role="status">
        <text class="plan-title">{{ preview.can_merge ? t('ingredients.merge.planTitle') : t('ingredients.merge.planBlocked') }}</text>
        <text>{{ t('ingredients.merge.planCounts', { purchases: preview.moved_purchase_count, lines: preview.moved_invoice_line_count }) }}</text>
        <text v-for="source in preview.sources" :key="source.food_item.id">{{ t('ingredients.merge.planSource', { name: displayName(source.food_item), purchases: source.purchase_count, lines: source.invoice_line_count }) }}</text>
        <view v-for="(blocker, index) in preview.blockers" :key="index" class="blocker" role="alert">
          <text>{{ blockerText(blocker) }}</text><text v-if="blockerLocation(blocker)">{{ blockerLocation(blocker) }}</text>
        </view>
        <text v-for="(note, index) in planNotes" :key="index">{{ note }}</text>
        <view class="confirm-area">
          <text class="irreversible">{{ irreversibleNote }}</text>
          <button class="ui-button" :disabled="!preview.can_merge || merging" @click="executeMerge">{{ merging ? t('ingredients.merge.merging') : t('ingredients.merge.confirm') }}</button>
        </view>
      </view>
      <text v-if="mergeError" class="error-state" role="alert">{{ t('ingredients.merge.failed', { message: mergeError }) }}</text>
    </template>
    <view v-else class="success" role="status">
      <text class="plan-title">{{ t('ingredients.merge.doneTitle', { name: displayName(completed.target) }) }}</text>
      <text>{{ t('ingredients.merge.doneCounts', { purchases: completed.moved_purchase_count, lines: completed.moved_invoice_line_count }) }}</text>
      <button class="ui-button" @click="emit('close')">{{ t('ingredients.merge.done') }}</button>
    </view>
  </view>
</template>

<style scoped>
.merge-panel, .plan, .success, .selected-list { display: flex; flex-direction: column; gap: 12px; }
.merge-head, .search-row { display: flex; align-items: center; gap: 12px; }
.merge-head { justify-content: space-between; }
.merge-title, .plan-title { font-size: 21px; font-weight: 700; }
.search-row .ui-input { min-width: 0; flex: 1; }
.results { max-height: 240px; overflow-y: auto; border: 1px solid var(--line); border-radius: 8px; }
.source-choice { display: flex; justify-content: space-between; width: 100%; min-height: 44px; padding: 10px; margin: 0; border: 0; border-bottom: 1px solid var(--line); border-radius: 0; background: white; text-align: left; color: var(--ink); }
.source-choice::after, .selected-chip::after { border: 0; }
.source-choice[aria-pressed='true'] { background: #edf3eb; }
.selected-chip { align-self: flex-start; min-height: 44px; margin: 0; padding: 8px 12px; border: 1px solid var(--line); border-radius: 8px; background: #edf3eb; color: var(--ink); }
.plan { padding: 16px; border: 1px solid var(--line); border-radius: 8px; }
.blocker { display: flex; flex-direction: column; gap: 4px; padding: 10px; border: 1px solid var(--error); border-radius: 8px; color: var(--error); }
.confirm-area { display: flex; flex-direction: column; align-items: flex-start; gap: 12px; padding-top: 12px; border-top: 1px solid var(--line); }
.irreversible { color: var(--error); font-weight: 600; }
@media (max-width: 600px) { .search-row { flex-wrap: wrap; } .search-row .ui-input { flex-basis: 100%; } }
</style>
