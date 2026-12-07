<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { errorMessage, getPackSpecContext, getPriceUnits, type PackDecision, type PackSpecContext, type PriceUnits } from '../../shared/api'

const props = defineProps<{
  purchaseUnit: string | null
  foodItemId?: number | null
  baseUnit?: string | null
  description?: string | null
  sourceName?: string | null
  /** The caller supplies this only after a typed purchase unit loses focus. */
  ready?: boolean
}>()
const emit = defineEmits<{ decision: [value: PackDecision | null]; pending: [value: boolean] }>()

const context = ref<PackSpecContext | null>(null)
const catalog = ref<PriceUnits | null>(null)
const loading = ref(false)
const failure = ref('')
const size = ref('')
const innerUnit = ref('')
const evidence = ref('')
const reason = ref('')
const error = ref('')
const chosen = ref<PackDecision | null>(null)
const editing = ref(false)
let requestSerial = 0

const units = computed(() => catalog.value?.dimensions.flatMap(group => group.units.map(unit => unit.unit)) ?? [])
const packaging = computed(() => context.value?.is_packaging ?? false)
function unitLabel(token: string | null | undefined): string {
  if (!token) return '所选单位'
  return catalog.value?.dimensions.flatMap(group => group.units).find(unit => unit.unit === token)?.label || token
}
const purchaseLabel = computed(() => {
  const raw = props.purchaseUnit?.trim()
  const token = context.value?.purchase_unit
  return raw && raw.toLowerCase() !== token?.toLowerCase() ? raw : unitLabel(token)
})
const incompatibleChoice = computed(() => {
  if (chosen.value?.mode !== 'confirmed' || !chosen.value.pack_unit || !context.value?.base_unit) return false
  const contents = chosen.value.pack_unit
  const base = context.value.base_unit
  const group = catalog.value?.dimensions.find(item => item.units.some(unit => unit.unit === contents))
  return !group?.units.some(unit => unit.unit === base) || (group.name === 'package' && contents !== base)
})

async function load() {
  const serial = ++requestSerial
  context.value = null
  chosen.value = null
  emit('decision', null)
  emit('pending', Boolean(props.ready && props.purchaseUnit?.trim()))
  failure.value = ''
  error.value = ''
  editing.value = false
  if (!props.ready || !props.purchaseUnit?.trim() || (!props.foodItemId && !props.baseUnit)) return
  loading.value = true
  try {
    const [next, nextCatalog] = await Promise.all([
      getPackSpecContext({
        purchase_unit: props.purchaseUnit,
        food_item_id: props.foodItemId || undefined,
        base_unit: props.baseUnit || undefined,
        description: props.description || undefined,
        source_name: props.sourceName || undefined
      }),
      catalog.value ? Promise.resolve(catalog.value) : getPriceUnits()
    ])
    if (serial !== requestSerial) return
    context.value = next
    emit('pending', next.needs_confirmation)
    catalog.value = nextCatalog
    size.value = next.candidate?.pack_size ?? next.existing?.pack_size ?? ''
    innerUnit.value = next.candidate?.pack_unit ?? next.existing?.pack_unit ?? (props.baseUnit || '')
    evidence.value = next.candidate?.spec_text ?? ''
  } catch (cause) {
    if (serial === requestSerial) { failure.value = errorMessage(cause); emit('pending', true) }
  } finally {
    if (serial === requestSerial) loading.value = false
  }
}
watch(() => [props.purchaseUnit, props.foodItemId, props.baseUnit, props.description, props.sourceName, props.ready], load, { immediate: true })

function select(value: PackDecision) {
  chosen.value = value
  emit('decision', value)
  emit('pending', false)
  editing.value = false
  error.value = ''
}

function confirm() {
  if (!context.value?.purchase_unit) return
  if (!/^\d+(?:\.\d{1,4})?$/.test(size.value.trim()) || Number(size.value) <= 0) {
    error.value = '内容量要填大于 0 的数字，最多四位小数。'
    return
  }
  if (!units.value.includes(innerUnit.value) || innerUnit.value === context.value.purchase_unit) {
    error.value = '请选择与采购包装不同、能用于比价的内容单位。'
    return
  }
  select({ mode: 'confirmed', purchase_unit: context.value.purchase_unit,
    pack_size: size.value.trim(), pack_unit: innerUnit.value,
    spec_text: evidence.value.trim() || null,
    change_kind: 'product_change', reason: reason.value.trim() || null, remember: true })
}

function unknown() { select({ mode: 'unknown', purchase_unit: context.value?.purchase_unit || props.purchaseUnit || '' }) }
function useExisting() { select({ mode: 'existing', purchase_unit: context.value?.purchase_unit || '' }) }
</script>

<template>
  <view class="pack-spec">
    <text class="pack-title">包装规格与价格单位</text>
    <text v-if="!ready || !purchaseUnit?.trim()" class="pack-muted">填完采购单位后，再确认一包或一箱里有多少。</text>
    <text v-else-if="!foodItemId && !baseUnit" class="pack-muted">先确定食材的比价单位，再确认包装内容量。</text>
    <text v-else-if="loading" class="pack-muted">正在读取适用规格…</text>
    <view v-else-if="failure" class="pack-error" role="alert">{{ failure }} <button class="pack-link" @click="load">重试</button></view>
    <template v-else-if="context">
      <text v-if="!context.purchase_unit" class="pack-muted">采购单位尚未被单位目录识别；请核对原文。</text>
      <text v-else-if="!packaging" class="pack-muted">发票按 {{ purchaseLabel }} 买；目前按 <strong class="pack-compare-unit">{{ unitLabel(context.base_unit) }}</strong> 比价。若每包还有重量，先把食材的基础单位选为克或千克，再确认包装内容量。</text>
      <template v-else>
        <text class="pack-muted">发票按 <strong>{{ purchaseLabel }}</strong> 买，保留原始数量和每 {{ purchaseLabel }} 单价；比价单位选的是 <strong class="pack-compare-unit">{{ unitLabel(context.base_unit) }}</strong>。</text>
        <text v-if="context.existing" class="pack-muted">现有适用规格：1 {{ purchaseLabel }} = {{ context.existing.pack_size }} {{ unitLabel(context.existing.pack_unit) }}{{ context.existing.source_name ? `（${context.existing.source_name}）` : '' }}</text>
        <text v-if="context.candidate" class="pack-muted">原文候选：{{ context.candidate.spec_text }} → 1 {{ purchaseLabel }} = {{ context.candidate.pack_size }} {{ unitLabel(context.candidate.pack_unit) }}。需由你确认。</text>
        <text v-if="chosen?.mode === 'confirmed'" class="pack-success" role="status">本次采用：1 {{ purchaseLabel }} = {{ chosen.pack_size }} {{ unitLabel(chosen.pack_unit) }}；保存时写入这笔采购。</text>
        <text v-else-if="chosen?.mode === 'unknown'" class="pack-muted" role="status">本次内容量待补；仍可入库，暂不生成每 {{ unitLabel(context.base_unit) }} 价格。</text>
        <text v-else-if="chosen?.mode === 'existing'" class="pack-success" role="status">本次采用现有规格；保存时写入这笔采购。</text>
        <text v-else-if="context.existing && !context.needs_confirmation" class="pack-success">本次将沿用现有规格，无须重复确认。</text>
        <text v-if="incompatibleChoice" class="pack-error" role="status">内容单位是{{ unitLabel(chosen?.pack_unit) }}，比价单位是{{ unitLabel(context.base_unit) }}；两者不能直接换算，入库后暂不生成每{{ unitLabel(context.base_unit) }}价格。请检查基础单位或本次规格。</text>
        <template v-if="(context.needs_confirmation && !chosen) || editing">
          <view class="pack-row">
            <text>1 {{ purchaseLabel }} =</text>
            <input v-model="size" class="ui-input pack-number" aria-label="每包装内容量" inputmode="decimal" placeholder="例如 600" />
            <select v-model="innerUnit" class="ui-input pack-select" aria-label="包装内容单位">
              <option value="">选择单位</option>
              <option v-for="unit in units.filter(value => value !== context?.purchase_unit)" :key="unit" :value="unit">{{ unitLabel(unit) }}</option>
            </select>
          </view>
          <input v-model="evidence" class="ui-input" aria-label="规格原文" placeholder="原文依据，可不填" />
          <input v-if="context.change_suspected" v-model="reason" class="ui-input" aria-label="规格变化说明" placeholder="例如供应商换成 500g 包装" />
          <text v-if="error" class="pack-error" role="alert">{{ error }}</text>
          <view class="pack-actions">
            <button class="ui-button" @click="confirm">确认本次规格</button>
            <button v-if="context.existing" class="ui-button secondary" @click="useExisting">本次仍用现有规格</button>
            <button class="ui-button secondary" @click="unknown">不知道，稍后补</button>
          </view>
        </template>
        <button v-else-if="context.existing" class="pack-link" @click="editing = true">本次包装不同？改用新规格</button>
        <button v-if="chosen && !editing" class="pack-link" @click="editing = true">修改本次选择</button>
      </template>
    </template>
  </view>
</template>

<style scoped>
.pack-spec { display: flex; flex-direction: column; gap: 8px; padding: 12px; border: 1px solid #c8d8cb; border-radius: 8px; background: #f6faf6; }
.pack-title { font-weight: 700; }
.pack-muted { color: var(--muted); font-size: 13px; line-height: 1.5; }
.pack-success { color: #176b4d; font-size: 13px; }
.pack-compare-unit { font-weight: 700; text-decoration: underline; text-underline-offset: 3px; }
.pack-error { color: var(--error); font-size: 13px; }
.pack-row, .pack-actions { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.pack-number { width: 120px; }.pack-select { width: 140px; }
.pack-link { align-self: flex-start; border: 0; background: transparent; color: var(--green); text-decoration: underline; cursor: pointer; }
</style>
