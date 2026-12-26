<script setup lang="ts">
import { onMounted, onUnmounted, ref } from 'vue'
import { errorMessage, getFoodItems, getFoodItemSuggestions } from '../../shared/api'
import type { CategoryRef, FoodItem, FoodItemSuggestion, FoodItemSuggestions } from '../../shared/api'
import { displayName, locale, t } from '../../shared/i18n'

const props = withDefaults(defineProps<{ initialQuery?: string; mode?: 'library' | 'suggest' }>(), { initialQuery: '', mode: 'library' })
const emit = defineEmits<{ select: [id: number, item: FoodItem]; close: [] }>()
const query = ref(props.initialQuery)
const appliedQuery = ref(props.initialQuery)
const items = ref<FoodItem[]>([])
const suggestions = ref<FoodItemSuggestions | null>(null)
const total = ref(0)
const nextOffset = ref(0)
const state = ref<'loading' | 'ready' | 'error'>('loading')
const errorText = ref('')
const loadingMore = ref(false)
let generation = 0
let disposed = false
let timer: ReturnType<typeof setTimeout> | null = null

/** 分类名：英文模式印 `name`，缺英文名才回退中文名（「已定的决定」第 4 条）。 */
function categoryDisplay(category: CategoryRef) {
  if (locale.value === 'en') return displayName(category)
  return category.name_zh ? `${category.name_zh} / ${category.name}` : category.name
}

function path(offset: number) {
  const params = new URLSearchParams()
  if (appliedQuery.value.trim()) params.set('q', appliedQuery.value.trim())
  params.set('limit', '20')
  params.set('offset', String(offset))
  return `?${params.toString()}`
}

async function reload() {
  const current = ++generation
  state.value = 'loading'
  errorText.value = ''
  items.value = []
  suggestions.value = null
  total.value = 0
  nextOffset.value = 0
  try {
    if (props.mode === 'suggest') {
      const result = await getFoodItemSuggestions(appliedQuery.value)
      if (disposed || current !== generation) return
      suggestions.value = result
      state.value = 'ready'
      return
    }
    const page = await getFoodItems(path(0))
    if (disposed || current !== generation) return
    items.value = page.items
    total.value = page.total
    nextOffset.value = page.offset + page.items.length
    state.value = 'ready'
  } catch (error) {
    if (disposed || current !== generation) return
    errorText.value = errorMessage(error)
    state.value = 'error'
  }
}

function reasonLabel(item: FoodItemSuggestion): string {
  switch (item.match_reason) {
    case 'exact': return t('ingredients.picker.reasonExact')
    case 'prefix': return t('ingredients.picker.reasonPrefix')
    case 'contains': return t('ingredients.picker.reasonContains')
    case 'fuzzy': return t('ingredients.picker.reasonFuzzy')
    case 'merged_from': return t('ingredients.picker.reasonMerged')
    case 'recent': return t('ingredients.picker.reasonRecent')
    case 'frequent': return t('ingredients.picker.reasonFrequent')
  }
}

async function loadMore() {
  if (state.value !== 'ready' || loadingMore.value || nextOffset.value >= total.value) return
  const current = generation
  loadingMore.value = true
  errorText.value = ''
  try {
    const page = await getFoodItems(path(nextOffset.value))
    if (disposed || current !== generation) return
    const known = new Set(items.value.map(item => item.id))
    items.value = [...items.value, ...page.items.filter(item => !known.has(item.id))]
    total.value = page.total
    nextOffset.value = page.offset + page.items.length
    if (page.items.length === 0) nextOffset.value = total.value
  } catch (error) {
    if (!disposed && current === generation) errorText.value = errorMessage(error)
  } finally {
    if (!disposed && current === generation) loadingMore.value = false
  }
}

function onInput(event: Event) {
  const inputEvent = event as Event & { detail?: { value: string } }
  query.value = inputEvent.detail?.value ?? (event.target as HTMLInputElement | null)?.value ?? ''
  if (props.mode === 'suggest') {
    // An earlier response must not stay selectable while a new name is typed.
    ++generation
    suggestions.value = null
    state.value = 'loading'
  }
  if (timer) clearTimeout(timer)
  timer = setTimeout(() => {
    appliedQuery.value = query.value
    void reload()
  }, 300)
}

/**
 * 服务端回的那几条脚注，按闭集翻过来（英文版开发计划第 4 次）。
 *
 * ⚠️ 「后端来的中文」的一处：`services/catalog/suggestions.py` 回三种形状。
 * **后端一个字没改**，和 `intakeBoard.ts` 的 `dateProblemText()`、第 3 次那六处
 * 同一条做法。形状对不上就原样回显——编一句顶替等于把服务端真正说的话吞掉。
 *
 * ⚠️ 中文模式下这三条查回来的就是后端原话，所以中文界面一个字没变。
 */
function noteText(note: string): string {
  const merged = /^「(.+?)」已经被合并到「(.+?)」/.exec(note)
  if (merged) {
    return locale.value === 'en'
      ? t('ingredients.picker.noteMergedText', { old: merged[1]!, name: merged[2]! })
      : t('ingredients.picker.noteMerged', { raw: note })
  }
  if (note.startsWith('食材较多，搜索建议可能不完整')) {
    return locale.value === 'en'
      ? t('ingredients.picker.noteTooManyText')
      : t('ingredients.picker.noteTooMany', { raw: note })
  }
  const window = /^「常用」只统计 (\S+) 起（最近 (\d+) 天）/.exec(note)
  if (window) {
    return locale.value === 'en'
      ? t('ingredients.picker.noteFrequentWindowText', { since: window[1]!, days: window[2]! })
      : t('ingredients.picker.noteFrequentWindow', { raw: note })
  }
  return note
}

onMounted(() => void reload())
onUnmounted(() => {
  disposed = true
  ++generation
  if (timer) clearTimeout(timer)
})
</script>

<template>
  <view class="picker-body">
    <view class="picker-head"><text class="picker-title">{{ mode === 'suggest' ? t('ingredients.picker.titleSuggest') : t('ingredients.picker.titleLibrary') }}</text><button class="text-button" @click="emit('close')">{{ t('ingredients.picker.close') }}</button></view>
    <text class="picker-note">{{ t('ingredients.picker.note') }}</text>
    <input class="ui-input" :value="query" :aria-label="mode === 'suggest' ? t('ingredients.picker.searchAriaSuggest') : t('ingredients.picker.searchAriaLibrary')" :placeholder="mode === 'suggest' ? t('ingredients.picker.searchPlaceholderSuggest') : t('ingredients.picker.searchPlaceholderLibrary')" @input="onInput" />
    <view v-if="state === 'loading'" class="picker-state" role="status">{{ t('ingredients.picker.loading') }}</view>
    <view v-else-if="state === 'error'" class="picker-state error" role="alert">{{ errorText }}<button class="ui-button secondary" @click="reload">{{ t('ingredients.picker.retry') }}</button></view>
    <template v-else-if="mode === 'suggest' && suggestions">
      <view class="picker-results" role="status" aria-live="polite">
        <view v-for="group in (appliedQuery.trim()
          ? [{ title: t('ingredients.picker.groupMatches'), items: suggestions.matches }]
          : [{ title: t('ingredients.picker.groupRecent'), items: suggestions.recent }, { title: t('ingredients.picker.groupFrequent'), items: suggestions.frequent }])"
          :key="group.title" class="suggest-group">
          <text class="suggest-title">{{ group.title }}</text>
          <text v-if="!group.items.length" class="picker-note">{{ appliedQuery.trim() ? t('ingredients.picker.noMatch') : t('ingredients.picker.noRecords') }}</text>
          <view v-for="item in group.items" :key="`${group.title}-${item.food_item.id}`" class="picker-row">
            <view class="picker-info">
              <text class="picker-name">{{ displayName(item.food_item) }}</text>
              <text v-if="item.food_item.name_zh" class="muted">{{ item.food_item.name_zh }}</text>
              <text class="muted">{{ categoryDisplay(item.food_item.category) }} · {{ item.food_item.base_unit }}</text>
              <text class="muted">{{ reasonLabel(item) }}</text>
              <text v-if="item.match_reason === 'merged_from'" class="merged-note">{{ t('ingredients.picker.mergedNote', { old: item.merged_from ?? '', name: displayName(item.food_item) }) }}</text>
              <text class="muted">{{ t('ingredients.picker.history', { n: item.purchase_count ?? '—', date: item.last_purchase_date ?? '—' }) }}</text>
            </view>
            <button class="ui-button secondary" :aria-label="t('ingredients.picker.selectAria', { name: displayName(item.food_item) })" @click="emit('select', item.food_item.id, item.food_item)">{{ t('ingredients.picker.select') }}</button>
          </view>
        </view>
      </view>
      <view v-if="suggestions.notes.length" class="suggest-notes">
        <text v-for="(note, index) in suggestions.notes" :key="index">{{ noteText(note) }}</text>
      </view>
    </template>
    <view v-else-if="items.length === 0" class="picker-state" role="status">{{ t('ingredients.picker.empty') }}</view>
    <view v-else class="picker-results">
      <view v-for="item in items" :key="item.id" class="picker-row">
        <view class="picker-info"><text class="picker-name">{{ displayName(item) }}</text><text v-if="item.name_zh" class="muted">{{ item.name_zh }}</text><text class="muted">{{ categoryDisplay(item.category) }} · {{ item.base_unit }}</text></view>
        <button class="ui-button secondary" :aria-label="t('ingredients.picker.selectAria', { name: displayName(item) })" @click="emit('select', item.id, item)">{{ t('ingredients.picker.select') }}</button>
      </view>
      <button v-if="nextOffset < total" class="ui-button secondary more" :disabled="loadingMore" @click="loadMore">{{ loadingMore ? t('ingredients.picker.loadingMore') : t('ingredients.picker.loadMore') }}</button>
      <text v-if="errorText" class="error" role="alert">{{ t('ingredients.picker.moreFailed', { message: errorText }) }}</text>
    </view>
  </view>
</template>

<style scoped>
.picker-body { display: flex; flex-direction: column; gap: 14px; }
.picker-head { display: flex; align-items: center; justify-content: space-between; }
.picker-title { font-size: 22px; font-weight: 700; }
.picker-note { color: var(--muted); font-size: 14px; line-height: 1.45; }
.picker-state { min-height: 90px; display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 8px; text-align: center; }
.picker-results { max-height: 50vh; overflow-y: auto; }
.picker-row { display: flex; align-items: center; justify-content: space-between; gap: 12px; padding: 12px 0; border-bottom: 1px solid var(--line); }
.picker-info { min-width: 0; display: flex; flex-direction: column; gap: 4px; font-size: 14px; }
.picker-name { font-weight: 650; }
.picker-info .muted { font-size: 14px; }
.suggest-group { display: flex; flex-direction: column; gap: 6px; padding: 8px 0 14px; }
.suggest-title { font-size: 15px; font-weight: 700; }
.merged-note { color: var(--warning, #704007); font-size: 14px; line-height: 1.5; }
.suggest-notes { display: flex; flex-direction: column; gap: 5px; padding: 10px 12px; border-radius: 6px; background: #fff5e9; color: #704007; font-size: 14px; line-height: 1.5; }
.picker-row .ui-button { flex: none; padding: 8px 12px; }
.more { width: 100%; margin-top: 12px; }
.error { color: var(--error); font-size: 14px; }
.text-button { min-height: 44px; padding: 8px; margin: 0; border: 0; background: transparent; color: var(--green); cursor: pointer; }
.text-button::after { border: 0; }
</style>
