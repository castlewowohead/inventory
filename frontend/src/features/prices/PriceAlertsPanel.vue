<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { errorMessage, getAlertSettings, getPriceAlerts, putAlertSettings } from '../../shared/api'
import type { AlertSettings, PriceAlerts, PricePeriod } from '../../shared/api'
import { exclusionMessages } from './priceCopy'
import { loadUnitCatalog, unitPriceText } from '../ingredients/unitCatalog'
import type { DisplayUnit, PriceUnits } from '../../shared/api'
import { displayName, t, type DictKey } from '../../shared/i18n'

const emit = defineEmits<{ select: [id: number] }>()
const settings = ref<AlertSettings | null>(null)
const report = ref<PriceAlerts | null>(null)
const enabled = ref(true)
const savedThreshold = ref('10')
const temporaryThreshold = ref('')
const period = ref<'week' | 'month'>('week')
const loading = ref(false)
const saving = ref(false)
/** 单位目录。读不到不拦住这一页——涨幅本身是对的，顶多单位名字退回成 token。 */
const unitCatalog = ref<PriceUnits | null>(null)
void loadUnitCatalog().then(catalog => { unitCatalog.value = catalog }).catch(() => {})

/**
 * 「$1.20/瓶（$0.0034/毫升）」——主显人话单位，副显可比单位（U24，2026-12-17）。
 *
 * ⚠️ 这一页原先直接印 `{{ price }}/{{ base_unit }}`：既没有币种符号，单位也是
 * `ml` 这种库里的写法。
 */
function priceText(
  base: string | null, display: string | null, baseUnit: string,
  displayUnit: DisplayUnit | null, code: string,
): string {
  const symbol = code === 'USD' ? '$' : code === 'CNY' ? '¥' : `${code} `
  return unitPriceText(unitCatalog.value, {
    base, baseUnit, display, displayUnit, currencySymbol: symbol,
  }) || '—'
}
const errorText = ref('')
const resultText = ref('')
let sequence = 0

const skippedRows = computed(() => Object.entries(report.value?.skipped ?? {}).filter(([, count]) => count > 0))
const statusKeys: Record<string, DictKey> = {
  no_base_data: 'prices.alerts.skippedNoBase',
  no_current_data: 'prices.alerts.skippedNoCurrent',
  base_price_is_zero: 'prices.alerts.skippedBaseZero'
}
function statusLabel(reason: string): string {
  return t(statusKeys[reason] ?? 'prices.alerts.skippedOther')
}
/** ⚠️ **日期不本地化**，只换「至 / 天」这类字样。 */
function periodText(period: PricePeriod): string {
  return t('prices.analytics.period', { from: period.date_from, to: period.date_to, days: period.days })
}
function validThreshold(value: string): boolean {
  return /^(?:0|[1-9]\d*)(?:\.\d{1,2})?$/.test(value) && Number(value) <= 1000
}
function onEnabledChange(event: { detail: { value: string[] } }) {
  enabled.value = event.detail.value.includes('enabled')
}
async function load() {
  const current = ++sequence
  loading.value = true
  errorText.value = ''
  try {
    // Both endpoints lazily create the singleton settings row in a fresh DB.
    // Read settings first so the two requests cannot race to insert it.
    const nextSettings = await getAlertSettings()
    const nextReport = await getPriceAlerts(null, period.value)
    if (current !== sequence) return
    settings.value = nextSettings
    enabled.value = nextSettings.enabled
    savedThreshold.value = nextSettings.threshold_percent
    report.value = nextReport
  } catch (error) { if (current === sequence) errorText.value = errorMessage(error) }
  finally { if (current === sequence) loading.value = false }
}
async function save() {
  if (saving.value) return
  errorText.value = ''
  resultText.value = ''
  if (!validThreshold(savedThreshold.value)) { errorText.value = t('prices.alerts.thresholdInvalid'); return }
  saving.value = true
  try {
    const next = await putAlertSettings({ enabled: enabled.value, threshold_percent: savedThreshold.value })
    settings.value = next
    savedThreshold.value = next.threshold_percent
    resultText.value = t('prices.alerts.saved')
    report.value = await getPriceAlerts(null, period.value)
  } catch (error) { errorText.value = errorMessage(error) }
  finally { saving.value = false }
}
async function preview() {
  errorText.value = ''
  resultText.value = ''
  if (!validThreshold(temporaryThreshold.value)) { errorText.value = t('prices.alerts.thresholdInvalid'); return }
  loading.value = true
  try {
    report.value = await getPriceAlerts(temporaryThreshold.value, period.value)
    resultText.value = t('prices.alerts.previewNotice', { percent: report.value.threshold_percent })
  } catch (error) { errorText.value = errorMessage(error) }
  finally { loading.value = false }
}
watch(() => settings.value, value => { if (value) enabled.value = value.enabled })
watch(period, () => { void load() })
void load()
</script>

<template>
  <view class="alerts-panel ui-card">
    <text class="section-title">{{ t('prices.alerts.title') }}</text>
    <text class="muted">{{ t('prices.alerts.intro') }}</text>
    <label class="period-control">{{ t('prices.alerts.compareBy') }} <select v-model="period" class="ui-input"><option value="week">{{ t('prices.alerts.byWeek') }}</option><option value="month">{{ t('prices.alerts.byMonth') }}</option></select></label>
    <text v-if="loading" role="status">{{ t('prices.alerts.loading') }}</text>
    <text v-if="errorText" class="error" role="alert">{{ errorText }} <button class="link-button" @click="load">{{ t('shared.action.retry') }}</button></text>
    <text v-if="resultText" class="notice" role="status">{{ resultText }}</text>
    <template v-if="settings">
      <view class="controls">
        <checkbox-group class="toggle" @change="onEnabledChange"><label><checkbox value="enabled" :checked="enabled" /> {{ t('prices.alerts.enable') }}</label></checkbox-group>
        <label>{{ t('prices.alerts.threshold') }}<input v-model="savedThreshold" class="ui-input" inputmode="decimal" type="text" /></label>
        <button class="ui-button" :disabled="saving" @click="save">{{ saving ? t('prices.alerts.saving') : t('prices.alerts.save') }}</button>
      </view>
      <view class="controls preview"><label>{{ t('prices.alerts.previewLabel') }}<input v-model="temporaryThreshold" class="ui-input" inputmode="decimal" type="text" :placeholder="t('prices.alerts.previewPlaceholder')" /></label><button class="ui-button secondary" :disabled="loading" @click="preview">{{ t('prices.alerts.previewShow') }}</button><button class="ui-button secondary" :disabled="loading" @click="load">{{ t('prices.alerts.restore') }}</button></view>
    </template>
    <template v-if="report && !loading">
      <text class="muted">{{ t(report.settings.enabled ? 'prices.alerts.settingsLineOn' : 'prices.alerts.settingsLineOff', { percent: report.threshold_percent }) }}</text>
      <text class="muted">{{ t(period === 'week' ? 'prices.alerts.periodsWeek' : 'prices.alerts.periodsMonth', { current: periodText(report.current_period), base: periodText(report.base_period) }) }}</text>
      <view class="alert-results">
        <view><text class="section-title">{{ t('prices.alerts.resultsTitle', { n: report.alerts.length }) }}</text></view>
        <text v-if="report.alerts.length === 0">{{ t('prices.alerts.none') }}</text>
        <button v-for="row in report.alerts" :key="`${row.food_item.id}-${row.currency}`" class="alert-row" @click="emit('select', row.food_item.id)">
          <text class="section-title">{{ t('prices.alerts.rowTitle', { name: displayName(row.food_item), currency: row.currency, percent: row.comparison.change_percent ?? '' }) }}</text>
          <text>{{ t(period === 'week' ? 'prices.alerts.rowPricesWeek' : 'prices.alerts.rowPricesMonth', { current: priceText(row.comparison.current.weighted_average_unit_price, row.comparison.current.weighted_average_unit_price_in_display_unit, row.base_unit, row.display_unit, row.currency), base: priceText(row.comparison.base.weighted_average_unit_price, row.comparison.base.weighted_average_unit_price_in_display_unit, row.base_unit, row.display_unit, row.currency) }) }}</text>
        </button>
      </view>
      <view v-if="skippedRows.length" class="skipped"><text class="section-title">{{ t('prices.alerts.skippedTitle') }}</text><text v-for="[reason, count] in skippedRows" :key="reason">{{ t('prices.alerts.skippedRow', { reason: statusLabel(reason), count }) }}</text></view>
      <view v-if="exclusionMessages(report.excluded).length" class="footnotes"><text v-for="message in exclusionMessages(report.excluded)" :key="message">{{ message }}</text></view>
    </template>
  </view>
</template>

<style scoped>
.alerts-panel, .alert-results, .skipped, .footnotes { display:flex; flex-direction:column; gap:12px; min-width:0; }
.alerts-panel { padding:18px; overflow-wrap:anywhere; }
.section-title { font-size:16px; font-weight:700; }
.muted { color:var(--muted); font-size:14px; }
.error { color:var(--error); }
.notice { color:var(--green); }
.controls { display:flex; gap:12px; align-items:end; flex-wrap:wrap; }
.controls label { display:flex; flex-direction:column; gap:5px; font-size:14px; }
.controls .toggle { flex-direction:row; align-items:center; min-height:44px; }
.controls input[type=text] { max-width:150px; }
/* ⚠️ `white-space:nowrap` 是 2026-12-26 英译时加的，修的是一处**真断**：英文
   「Compare by」被断成 `Compa / re by`（词中间断行）。原因是 `.ui-input` 带着
   `width:100%`，在这个 shrink-to-fit 的 label 里把宽度抢光，再加上 `.alerts-panel`
   的 `overflow-wrap:anywhere` 允许从词中间断。只放宽这一处的宽度，版面没有动。
   ⚠️ 中文这一侧跟着从「比较 / 方式」两行变成一行——同一条宽度规则两种语言共用，
   这是已知的连带变化，不是另外改中文版面。 */
.period-control { display:flex; align-items:center; gap:8px; align-self:flex-start; white-space:nowrap; }
.preview { padding-top:10px; border-top:1px solid var(--line); }
.alert-results, .skipped, .footnotes { padding-top:12px; border-top:1px solid var(--line); }
.alert-row { display:flex; flex-direction:column; align-items:flex-start; gap:5px; padding:12px; text-align:left; background:#f2f7f2; border:1px solid var(--line); border-radius:6px; white-space:normal; }
.alert-row::after, .link-button::after { border:0; }
.link-button { border:0; background:none; color:var(--green); }
@media (max-width:650px) { .alerts-panel { padding:14px; } .controls { align-items:stretch; } .controls label, .controls button { width:100%; } .controls input[type=text] { max-width:none; } }
</style>
