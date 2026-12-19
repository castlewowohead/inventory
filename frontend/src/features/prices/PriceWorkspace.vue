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
import type { FoodItem, PackDecision, PriceHistory, PriceUnits } from '../../shared/api'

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

/** 单位的中文名；目录还没到就先用 token，不留空。 */
function unitText(token: string | null | undefined): string {
  return unitLabel(unitCatalog.value, token) || token || ''
}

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
      errorText.value = '请选择一种币种查看价格。'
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
    correctionError.value = '请选择本笔采用的规格，并填写更正原因。'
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
    <button class="back-ingredients" @click="emit('back')">← 返回食材</button>
    <view class="heading">
      <view><text class="eyebrow">价格历史</text><text class="title" role="heading" aria-level="1">{{ item?.name_zh || item?.name || '选择一条食材' }}</text><text v-if="item?.name_zh" class="muted">{{ item.name }}</text></view>
      <button v-if="foodItemId !== null" class="ui-button secondary" @click="pickerOpen = true">切换食材</button>
    </view>
    <view v-if="pickerOpen" class="ui-card picker"><IngredientPicker mode="suggest" @select="selectItem" @close="pickerOpen = false" /></view>
    <text v-if="errorText && activeTab === 'history'" class="error" role="alert">{{ errorText }}</text>

    <view class="price-tabs" role="tablist" aria-label="价格视图">
      <button v-for="tab in ([['average', '均价'], ['history', '采购历史'], ['sources', '来源比价'], ['alerts', '涨价提醒']] as const)" :key="tab[0]" class="price-tab" :class="{ selected: activeTab === tab[0] }" role="tab" :aria-selected="activeTab === tab[0]" @click="activeTab = tab[0]">{{ tab[1] }}</button>
    </view>
    <PriceAlertsPanel v-if="activeTab === 'alerts'" @select="selectFromAlert" />

    <template v-if="item && activeTab !== 'alerts'">
      <view class="toolbar ui-card">
        <view>
          <text class="section-title" role="heading" aria-level="2">采购价格</text>
          <!--
            ⚠️ 2026-12-17：原来这里印的是 `item.base_unit` 的原值（`ml` / `lb` / `case`）。
            现在印中文，而且有「平时怎么数」那个单位时**以它为主**（U24）：
            「按每瓶比较（库里按毫升存）」。
          -->
          <text class="muted">
            按每{{ unitText(history?.display_unit?.unit ?? item.base_unit) }}比较<template
              v-if="history?.display_unit">（库里按{{ unitText(item.base_unit) }}存，换别家的{{ unitText(history.display_unit.unit) }}大小不一样时按{{ unitText(item.base_unit) }}比）</template>
          </text>
          <text v-if="history?.display_unit" class="muted">平时怎么数：{{ history.display_unit.text }}</text>
          <text v-if="legacyBaseUnit" class="warning" role="alert">
            这条食材的「价格按什么单位算」还停在「{{ unitText(item.base_unit) }}」，这个口径已经作废：{{ unitText(item.base_unit) }}有大有小，供应商装少一点，单价看起来一分都不会涨。请到食材库把它改成克 / 毫升 / 个之类能比较的单位，并填一条换算。
          </text>
          <text v-if="unitsError" class="muted">单位名称没读到（{{ unitsError }}），下面先按系统写法显示。<button class="ui-button secondary" @click="retryUnits">重试</button></text>
        </view>
        <view v-if="availableCurrencies.length > 1" class="currency-control">
          <label for="price-currency">币种</label>
          <select id="price-currency" class="ui-input" :value="currency || ''" @change="selectCurrency(($event.target as HTMLSelectElement).value)">
            <option value="">全部币种（逐条查看）</option>
            <option v-for="code in availableCurrencies" :key="code" :value="code">{{ code }}</option>
          </select>
          <text class="muted">查看均价或来源比价时，请选择一种币种。</text>
        </view>
      </view>
      <PriceAnalytics v-if="activeTab === 'average' || activeTab === 'sources'" :food-item-id="item.id" :currency="currency" :mode="activeTab === 'average' ? averagePeriod : 'sources'" :revision="revision" @currencies="updateCurrencies" @period-change="averagePeriod = $event" />
      <text v-if="busy && activeTab === 'history'" role="status">正在加载价格历史…</text>
      <template v-if="history && !busy && activeTab === 'history'">
        <view class="summary ui-card">
          <text>共 {{ history.total }} 笔采购</text>
          <view v-if="exclusionMessages(history.excluded).length" class="notices"><text v-for="message in exclusionMessages(history.excluded)" :key="message">{{ message }}</text></view>
        </view>
        <view v-if="history.items.length === 0" class="empty ui-card">暂无采购价格记录。</view>
        <view v-for="row in history.items" :key="row.purchase.id" class="history-row ui-card">
          <view class="row-head"><text class="section-title">{{ row.purchase.purchase_date || '日期未填' }}<template v-if="row.purchase.source_name"> · {{ row.purchase.source_name }}</template></text></view>
          <text v-if="row.purchase.original_description" class="description">{{ row.purchase.original_description }}</text>
          <text>购买 {{ row.purchase.quantity ?? '—' }} {{ row.purchase.purchase_unit || '' }} · 共 {{ currencySymbol(row.purchase.currency) }}{{ row.purchase.line_amount ?? '—' }}</text>
          <text v-if="row.purchase.pack_size" class="muted">本笔内容量：1 {{ unitText(row.purchase.purchase_unit) }} = {{ row.purchase.pack_size }} {{ unitText(row.purchase.pack_unit) }}{{ row.purchase.pack_spec_provenance === 'legacy_inferred' ? '（旧数据按迁移时常用规格推定，待核实）' : '' }}</text>
          <view class="price-line">
            <text v-if="row.conversion.status === 'available'" class="price-value">{{ priceText(showPrice(row.conversion.normalized_unit_price), row.conversion.normalized_unit_price_in_display_unit, row.purchase.currency) }}</text>
            <text v-else class="price-value muted">暂不能比较单价</text>
            <text v-if="row.conversion.status === 'pending_pack_spec'" class="warning">本笔包装内容量待补，暂不生成标准化价格。</text>
            <text v-else-if="row.conversion.status === 'unit_unknown'" class="warning">采购单位无法识别，请检查采购记录。</text>
            <text v-else-if="row.conversion.status === 'incompatible_unit'" class="warning">采购单位与食材单位不一致，请检查采购记录。</text>
          </view>
          <button v-if="row.purchase.pack_size || row.conversion.status === 'pending_pack_spec'"
            class="ui-button secondary" @click="openCorrection(row.purchase.id)">{{ correctionId === row.purchase.id ? '收起规格更正' : '更正本笔包装规格' }}</button>
          <view v-if="correctionId === row.purchase.id" class="correction-form">
            <text class="muted">更正只修改这笔采购并写入修改日志；供应商换包装请在下一笔采购确认新规格。</text>
            <PackSpecConfirm :purchase-unit="row.purchase.purchase_unit" :food-item-id="item.id"
              :base-unit="item.base_unit" :description="row.purchase.original_description"
              :source-name="row.purchase.source_name" :ready="true"
              @decision="correctionDecision = $event" @pending="correctionPending = $event" />
            <input v-model="correctionReason" class="ui-input" aria-label="更正原因" placeholder="更正原因，例如核对原包装标签" />
            <text v-if="correctionError" class="error" role="alert">{{ correctionError }}</text>
            <button class="ui-button" :disabled="correcting" @click="saveCorrection(row.purchase.id)">保存本笔更正</button>
          </view>
        </view>
        <view v-if="history.total > history.limit" class="pager"><button class="ui-button secondary" :disabled="history.offset === 0" @click="loadSelected(Math.max(0, history.offset - history.limit))">上一页</button><text>{{ history.offset + 1 }}–{{ Math.min(history.offset + history.items.length, history.total) }} / {{ history.total }}</text><button class="ui-button secondary" :disabled="history.offset + history.limit >= history.total" @click="loadSelected(history.offset + history.limit)">下一页</button></view>
      </template>

    </template>
    <button v-else-if="foodItemId === null && !pickerOpen && activeTab !== 'alerts'" class="ui-button select-ingredient" @click="pickerOpen = true">选择食材</button>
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
