<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import IngredientPicker from '../ingredients/IngredientPicker.vue'
import PriceAnalytics from './PriceAnalytics.vue'
import PriceAlertsPanel from './PriceAlertsPanel.vue'
import PackSpecConfirm from '../ingredients/PackSpecConfirm.vue'
import { exclusionMessages } from './priceCopy'
import {
  canBeBaseUnit, loadUnitCatalog, resetUnitCatalog, unitLabel, unitPriceText
} from '../ingredients/unitCatalog'
import { ApiError, correctPurchasePackSpec, errorMessage, getFoodItem, getPriceHistory } from '../../shared/api'
import type { DisplayUnit, FoodItem, PackDecision, PriceHistory, PriceUnits } from '../../shared/api'
import { displayName, locale, t } from '../../shared/i18n'

const props = defineProps<{ foodItemId: number | null }>()
const emit = defineEmits<{ select: [id: number | null]; back: [] }>()
const item = ref<FoodItem | null>(null)
const pickerOpen = ref(false)
const history = ref<PriceHistory | null>(null)
const currency = ref<string | null>(null)
const availableCurrencies = ref<string[]>([])
const busy = ref(false)
const errorText = ref('')
const activeTab = ref<'average' | 'history' | 'sources' | 'alerts'>('average')
const averagePeriod = ref<'weekly' | 'monthly'>('weekly')
const revision = ref(0)
const correctionId = ref<number | null>(null)
const correctionDecision = ref<PackDecision | null>(null)
const correctionPending = ref(false)
const correctionReason = ref('')
const correctionError = ref('')
const correcting = ref(false)
/**
 * 单位目录。**这一页原先根本没读它**，于是价格旁边印的是 `ml`、`lb`、`case` 这种
 * 库里的写法——食材库那张表 2026-12-17 已经改成印中文了，这一页当时漏了。
 */
const unitCatalog = ref<PriceUnits | null>(null)
const unitsError = ref('')

async function loadUnits() {
  unitsError.value = ''
  try {
    unitCatalog.value = await loadUnitCatalog()
  } catch (reason) {
    // ⚠️ 读不到目录**不拦住这一页**：价格本身是对的，顶多单位名字退回成 token。
    unitsError.value = errorMessage(reason)
  }
}
function retryUnits() { resetUnitCatalog(); unitCatalog.value = null; void loadUnits() }

/** 单位的显示名；目录还没到就先用 token，不留空。英文模式下不看目录（见 `unitLabel`）。 */
function unitText(token: string | null | undefined): string {
  return unitLabel(unitCatalog.value, token) || token || ''
}

/**
 * 「1 袋 = 5 磅」这句话。
 *
 * ⚠️ 服务端给的 `display_unit.text` 是**拼好的中文**，英文模式下不能用它
 * （`backend/.../prices.py::display_unit_for`）。英文这一支按 token 和 `per_base`
 * 重拼一遍——两个成分都是数据，不是文案，所以重拼不会和服务端算的数对不上。
 */
function displayUnitText(unit: DisplayUnit): string {
  if (locale.value !== 'en') return unit.text
  return `1 ${unitText(unit.unit)} = ${unit.per_base} ${unitText(unit.base_unit)}`
}

/** 主显名：英文模式印 `name`，缺英文名才回退中文名（「已定的决定」第 4 条）。 */
const primaryName = computed(() => displayName(item.value) || t('prices.workspace.pickPrompt'))
/** 副显名：另一种语言的那个名字，和主显重复时不印。 */
const secondaryName = computed(() => {
  const current = item.value
  if (!current) return ''
  const other = locale.value === 'en' ? current.name_zh : current.name
  return other && other !== displayName(current) ? other : ''
})

/**
 * 「$1.20/瓶（$0.0034/毫升）」——主显人话单位，副显可比单位（U24，2026-12-17）。
 *
 * ⚠️ 两个数都是服务端算好的。自己拿 `per_base` 乘会和后端的舍入差一分钱
 * （实测 `$0.0034 × 355 = $1.207`，真值 `$1.20`），而差的那一下正好在主数字上。
 */
function priceText(
  base: string | null, display: string | null, currency: string | null,
): string {
  return unitPriceText(unitCatalog.value, {
    base, baseUnit: history.value?.base_unit ?? item.value?.base_unit ?? '',
    display, displayUnit: history.value?.display_unit ?? null,
    currencySymbol: currencySymbol(currency),
  })
}

/**
 * 这条食材的「价格按什么单位算」还停在计件单位上——U21 期间建的旧数据。
 *
 * ⚠️ 这一句要摆在价格**旁边**，不是埋在 `notes` 里：那个口径下的价格看起来和别的
 * 一样正常，而它抓不到换包装的涨价。后端在 `notes` 里也说了一遍，两处都要有。
 */
const legacyBaseUnit = computed(() =>
  Boolean(item.value?.base_unit)
  && Boolean(unitCatalog.value)
  && !canBeBaseUnit(unitCatalog.value, item.value?.base_unit))

let requestId = 0

function showPrice(value: string | null): string {
  // The API already returns a decimal string rounded to up to four places.
  // Preserve it, including 0 and very small values such as 0.0052.
  return value === null ? '—' : value
}

function currencySymbol(code: string | null): string {
  return code === 'USD' ? '$' : code === 'CNY' ? '¥' : code ? `${code} ` : ''
}

async function loadSelected(offset = 0) {
  const id = props.foodItemId
  if (!id) { item.value = null; history.value = null; availableCurrencies.value = []; return }
  const current = ++requestId
  busy.value = true
  errorText.value = ''
  if (item.value?.id !== id) { item.value = null; history.value = null }
  try {
    const food = await getFoodItem(id)
    if (current !== requestId) return
    item.value = food
    const page = await getPriceHistory(id, currency.value, offset)
    if (current !== requestId) return
    history.value = page
    availableCurrencies.value = page.available_currencies
    // No automatic choice when several currencies exist. A single currency is
    // merely reported by the server; it is not sent as a filter.
  } catch (error) {
    if (current !== requestId) return
    if (error instanceof ApiError && error.status === 400 && Array.isArray(error.details?.available)) {
      availableCurrencies.value = error.details.available.filter((value): value is string => typeof value === 'string')
      errorText.value = t('prices.workspace.currencyRequired')
    } else {
      errorText.value = errorMessage(error)
    }
    history.value = null
  } finally {
    if (current === requestId) busy.value = false
  }
}

function updateCurrencies(codes: string[]) {
  availableCurrencies.value = codes
}

function selectFromAlert(id: number) {
  selectItem(id)
  activeTab.value = 'average'
  averagePeriod.value = 'weekly'
}

function selectItem(id: number) {
  pickerOpen.value = false
  currency.value = null
  emit('select', id)
}

function selectCurrency(value: string) {
  currency.value = value || null
  void loadSelected(0)
}

function openCorrection(id: number) {
  correctionId.value = correctionId.value === id ? null : id
  correctionDecision.value = null
  correctionReason.value = ''
  correctionError.value = ''
}

async function saveCorrection(id: number) {
  if (!correctionDecision.value || correctionPending.value || !correctionReason.value.trim()) {
    correctionError.value = t('prices.workspace.correctionIncomplete')
    return
  }
  correcting.value = true
  correctionError.value = ''
  try {
    await correctPurchasePackSpec(id, correctionDecision.value, correctionReason.value.trim())
    correctionId.value = null
    revision.value++
    await loadSelected(history.value?.offset ?? 0)
  } catch (cause) { correctionError.value = errorMessage(cause) }
  finally { correcting.value = false }
}

watch(() => props.foodItemId, () => { currency.value = null; availableCurrencies.value = []; void loadSelected(0) })
onMounted(() => { void loadUnits(); void loadSelected() })
</script>

<template>
  <view class="price-workspace">
    <button class="back-ingredients" @click="emit('back')">{{ t('prices.workspace.back') }}</button>
    <view class="heading">
      <view><text class="eyebrow">{{ t('prices.workspace.eyebrow') }}</text><text class="title" role="heading" aria-level="1">{{ primaryName }}</text><text v-if="secondaryName" class="muted">{{ secondaryName }}</text></view>
      <button v-if="foodItemId !== null" class="ui-button secondary" @click="pickerOpen = true">{{ t('prices.workspace.switchItem') }}</button>
    </view>
    <view v-if="pickerOpen" class="ui-card picker"><IngredientPicker mode="suggest" @select="selectItem" @close="pickerOpen = false" /></view>
    <text v-if="errorText && activeTab === 'history'" class="error" role="alert">{{ errorText }}</text>

    <view class="price-tabs" role="tablist" :aria-label="t('prices.workspace.tablist')">
      <button v-for="tab in ([['average', 'prices.workspace.tabAverage'], ['history', 'prices.workspace.tabHistory'], ['sources', 'prices.workspace.tabSources'], ['alerts', 'prices.workspace.tabAlerts']] as const)" :key="tab[0]" class="price-tab" :class="{ selected: activeTab === tab[0] }" role="tab" :aria-selected="activeTab === tab[0]" @click="activeTab = tab[0]">{{ t(tab[1]) }}</button>
    </view>
    <PriceAlertsPanel v-if="activeTab === 'alerts'" @select="selectFromAlert" />

    <template v-if="item && activeTab !== 'alerts'">
      <view class="toolbar ui-card">
        <view>
          <text class="section-title" role="heading" aria-level="2">{{ t('prices.workspace.sectionTitle') }}</text>
          <!--
            ⚠️ 2026-12-17：原来这里印的是 `item.base_unit` 的原值（`ml` / `lb` / `case`）。
            现在印中文，而且有「平时怎么数」那个单位时**以它为主**（U24）：
            「按每瓶比较（库里按毫升存）」。
          -->
          <text class="muted">{{ t('prices.workspace.comparedPer', { unit: unitText(history?.display_unit?.unit ?? item.base_unit) }) }}<template
            v-if="history?.display_unit">{{ t('prices.workspace.comparedPerNote', { base: unitText(item.base_unit), display: unitText(history.display_unit.unit) }) }}</template></text>
          <text v-if="history?.display_unit" class="muted">{{ t('prices.workspace.displayUnit', { text: displayUnitText(history.display_unit) }) }}</text>
          <text v-if="legacyBaseUnit" class="warning" role="alert">{{ t('prices.workspace.legacyBaseUnit', { unit: unitText(item.base_unit) }) }}</text>
          <text v-if="unitsError" class="muted">{{ t('prices.workspace.unitsUnavailable', { message: unitsError }) }}<button class="ui-button secondary" @click="retryUnits">{{ t('shared.action.retry') }}</button></text>
        </view>
        <view v-if="availableCurrencies.length > 1" class="currency-control">
          <label for="price-currency">{{ t('prices.workspace.currencyLabel') }}</label>
          <select id="price-currency" class="ui-input" :value="currency || ''" @change="selectCurrency(($event.target as HTMLSelectElement).value)">
            <option value="">{{ t('prices.workspace.currencyAll') }}</option>
            <option v-for="code in availableCurrencies" :key="code" :value="code">{{ code }}</option>
          </select>
          <text class="muted">{{ t('prices.workspace.currencyHint') }}</text>
        </view>
      </view>
      <PriceAnalytics v-if="activeTab === 'average' || activeTab === 'sources'" :food-item-id="item.id" :currency="currency" :mode="activeTab === 'average' ? averagePeriod : 'sources'" :revision="revision" @currencies="updateCurrencies" @period-change="averagePeriod = $event" />
      <text v-if="busy && activeTab === 'history'" role="status">{{ t('prices.workspace.loadingHistory') }}</text>
      <template v-if="history && !busy && activeTab === 'history'">
        <view class="summary ui-card">
          <text>{{ t('prices.workspace.totalPurchases', { n: history.total }) }}</text>
          <view v-if="exclusionMessages(history.excluded).length" class="notices"><text v-for="message in exclusionMessages(history.excluded)" :key="message">{{ message }}</text></view>
        </view>
        <view v-if="history.items.length === 0" class="empty ui-card">{{ t('prices.workspace.historyEmpty') }}</view>
        <view v-for="row in history.items" :key="row.purchase.id" class="history-row ui-card">
          <view class="row-head"><text class="section-title">{{ row.purchase.purchase_date || t('prices.workspace.dateMissing') }}<template v-if="row.purchase.source_name"> · {{ row.purchase.source_name }}</template></text></view>
          <text v-if="row.purchase.original_description" class="description">{{ row.purchase.original_description }}</text>
          <text>{{ t('prices.workspace.bought', { quantity: row.purchase.quantity ?? '—', unit: row.purchase.purchase_unit || '', amount: `${currencySymbol(row.purchase.currency)}${row.purchase.line_amount ?? '—'}` }) }}</text>
          <text v-if="row.purchase.pack_size" class="muted">{{ t('prices.workspace.packContent', { unit: unitText(row.purchase.purchase_unit), size: row.purchase.pack_size, packUnit: unitText(row.purchase.pack_unit) }) }}{{ row.purchase.pack_spec_provenance === 'legacy_inferred' ? t('prices.workspace.packLegacy') : '' }}</text>
          <view class="price-line">
            <text v-if="row.conversion.status === 'available'" class="price-value">{{ priceText(showPrice(row.conversion.normalized_unit_price), row.conversion.normalized_unit_price_in_display_unit, row.purchase.currency) }}</text>
            <text v-else class="price-value muted">{{ t('prices.workspace.priceUncomparable') }}</text>
            <text v-if="row.conversion.status === 'pending_pack_spec'" class="warning">{{ t('prices.workspace.pendingPackSpec') }}</text>
            <text v-else-if="row.conversion.status === 'unit_unknown'" class="warning">{{ t('prices.workspace.unitUnknown') }}</text>
            <text v-else-if="row.conversion.status === 'incompatible_unit'" class="warning">{{ t('prices.workspace.incompatibleUnit') }}</text>
          </view>
          <button v-if="row.purchase.pack_size || row.conversion.status === 'pending_pack_spec'"
            class="ui-button secondary" @click="openCorrection(row.purchase.id)">{{ correctionId === row.purchase.id ? t('prices.workspace.correctionClose') : t('prices.workspace.correctionOpen') }}</button>
          <view v-if="correctionId === row.purchase.id" class="correction-form">
            <text class="muted">{{ t('prices.workspace.correctionNote') }}</text>
            <PackSpecConfirm :purchase-unit="row.purchase.purchase_unit" :food-item-id="item.id"
              :base-unit="item.base_unit" :description="row.purchase.original_description"
              :source-name="row.purchase.source_name" :ready="true"
              @decision="correctionDecision = $event" @pending="correctionPending = $event" />
            <input v-model="correctionReason" class="ui-input" :aria-label="t('prices.workspace.correctionReason')" :placeholder="t('prices.workspace.correctionReasonHint')" />
            <text v-if="correctionError" class="error" role="alert">{{ correctionError }}</text>
            <button class="ui-button" :disabled="correcting" @click="saveCorrection(row.purchase.id)">{{ t('prices.workspace.correctionSave') }}</button>
          </view>
        </view>
        <view v-if="history.total > history.limit" class="pager"><button class="ui-button secondary" :disabled="history.offset === 0" @click="loadSelected(Math.max(0, history.offset - history.limit))">{{ t('shared.action.prevPage') }}</button><text>{{ history.offset + 1 }}–{{ Math.min(history.offset + history.items.length, history.total) }} / {{ history.total }}</text><button class="ui-button secondary" :disabled="history.offset + history.limit >= history.total" @click="loadSelected(history.offset + history.limit)">{{ t('shared.action.nextPage') }}</button></view>
      </template>

    </template>
    <button v-else-if="foodItemId === null && !pickerOpen && activeTab !== 'alerts'" class="ui-button select-ingredient" @click="pickerOpen = true">{{ t('prices.workspace.pickItem') }}</button>
  </view>
</template>

<style scoped>
.price-workspace { display: flex; flex-direction: column; gap: 16px; min-width: 0; }
.back-ingredients { align-self: flex-start; width: auto; min-height: 40px; margin: 0; padding: 4px 0; border: 0; background: transparent; color: var(--green); font-size: 15px; cursor: pointer; }
.back-ingredients::after { border: 0; }
.price-tabs { display:grid; grid-template-columns:repeat(4,minmax(0,1fr)); gap:6px; min-width:0; }
.price-tab { min-width:0; margin:0; padding:10px 4px; font-size:14px; white-space:normal; line-height:1.3; background:#fff; border:1px solid var(--line); color:var(--green); }
.price-tab.selected { background:var(--green); color:#fff; }
.price-tab::after { border:0; }
.heading, .row-head, .toolbar { display: flex; align-items: flex-start; justify-content: space-between; gap: 14px; }
.heading > view:first-child, .toolbar > view:first-child { display: flex; flex-direction: column; gap: 5px; min-width: 0; }
.title { display: block; font-size: 28px; font-weight: 700; line-height: 1.3; }
.section-title { display: block; font-size: 16px; font-weight: 700; }
.picker, .toolbar, .summary, .history-row, .empty { padding: 18px; min-width: 0; }
.history-row, .summary { display: flex; flex-direction: column; gap: 12px; }
.history-row { overflow-wrap: anywhere; }
.correction-form { display: flex; flex-direction: column; gap: 8px; }
.description { font-weight: 600; }
.price-line, .notices { display: flex; flex-direction: column; gap: 5px; }
.price-value { font-size: 18px; font-weight: 700; }
.warning { color: #704007; line-height: 1.45; }
.muted { color: var(--muted); font-size: 14px; line-height: 1.4; overflow-wrap: anywhere; }
.error { color: var(--error); line-height: 1.5; }
.heading > button { flex: none; }
.select-ingredient { width: 100%; min-height: 76px; font-size: 20px; }
.pager { display: flex; align-items: center; gap: 8px; }
.pager { justify-content: center; flex-wrap: wrap; }
.currency-control { display: flex; flex-direction: column; gap: 4px; min-width: 180px; }
@media (max-width: 650px) {
  .heading, .toolbar { flex-direction: column; }
  .heading > button { width: 100%; }
  .title { font-size: 23px; }
  .picker, .toolbar, .summary, .history-row, .empty { padding: 14px; }
}
</style>
