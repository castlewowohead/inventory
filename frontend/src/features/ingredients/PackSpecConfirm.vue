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
/**
 * 买的单位和算价格的单位是不是同一个。
 *
 * ⚠️ 实跑撞到的：原件写 `CS`，归一成 `case`，而这个食材的基础单位也是 `case`。
 * 于是同一个框里一边写「按 CS 买」、一边写「价格按箱算」——同一件事用两个写法说，
 * 读起来像两个不同的单位。分出这一支，直接说「买的和算价的是同一个单位」。
 */
const samePurchaseAndBase = computed(() =>
  !!context.value?.purchase_unit && context.value.purchase_unit === context.value.base_unit)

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
    error.value = '这一格要填一个大于 0 的数字，最多四位小数。'
    return
  }
  if (!units.value.includes(innerUnit.value) || innerUnit.value === context.value.purchase_unit) {
    error.value = `请选一个和「${purchaseLabel.value}」不一样的单位，例如克、毫升或瓶。`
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
  <!--
    ⚠️ 这一块 2026-12-16 把说法整个换了一遍（第 5 次网页端 UX）。原来的标题是
    「包装规格与价格单位」，正文里同时出现「比价单位」「内容量」「基础单位」
    「原文候选」「本次采用」——一个巴掌大的框里六个系统侧的词，而看它的人是
    45 岁上下、电脑水平初高中的员工（PRODUCT.md 产品原则 3「说大白话」）。
    改法是**描述，不另起名字**：不新造界面术语（术语表里没有的说法要先问用户），
    只把同一件事用他自己会说的话写出来。每一个分支、每一个值都原样保留。

    ⚠️ 话里**不预设「这张单」「这一行」**：这个组件三处在用——入库前的食材页、食材库
    的新建表单、价格页的「更正本笔包装规格」，中间那一处根本没有单据。
  -->
  <view class="pack-spec">
    <!-- 标题跟着分支走：成箱成包的货问「一箱里有多少」，不是的就只说价格按什么算。 -->
    <text class="pack-title">{{ !context || packaging ? (purchaseUnit?.trim() ? `一${purchaseLabel}里有多少？` : '一箱、一包里有多少？') : '价格按什么单位算' }}</text>
    <text v-if="!ready || !purchaseUnit?.trim()" class="pack-muted">先把采购单位填完（箱、包、瓶……），再来说一箱里装多少。</text>
    <text v-else-if="!foodItemId && !baseUnit" class="pack-muted">先给这个食材定下价格按什么单位算，再来说一{{ purchaseLabel }}里装多少。</text>
    <text v-else-if="loading" class="pack-muted">正在读以前记过的规格…</text>
    <view v-else-if="failure" class="pack-error" role="alert">{{ failure }} <button class="pack-link" @click="load">重试</button></view>
    <template v-else-if="context">
      <text v-if="!context.purchase_unit" class="pack-muted">这个采购单位系统认不出来，请核对原件上写的是什么。</text>
      <text v-else-if="!packaging && samePurchaseAndBase" class="pack-muted">按 {{ purchaseLabel }} 买，价格就按 <strong class="pack-compare-unit">{{ unitLabel(context.base_unit) }}</strong> 算——买的和算价的是同一个单位，这里不用再填。要改成按重量比价，先把这个食材的单位改成克或千克。</text>
      <text v-else-if="!packaging" class="pack-muted">按 {{ purchaseLabel }} 买，价格按 <strong class="pack-compare-unit">{{ unitLabel(context.base_unit) }}</strong> 算，这里不用再填。要改成按重量比价，先把这个食材的单位改成克或千克。</text>
      <template v-else>
        <text class="pack-muted">按 <strong>{{ purchaseLabel }}</strong> 买，每 {{ purchaseLabel }} 多少钱照原样记着。要和别家比价，还得知道一 {{ purchaseLabel }} 里有多少 <strong class="pack-compare-unit">{{ unitLabel(context.base_unit) }}</strong>。</text>
        <text v-if="context.existing" class="pack-muted">以前记过：1 {{ purchaseLabel }} = {{ context.existing.pack_size }} {{ unitLabel(context.existing.pack_unit) }}{{ context.existing.source_name ? `（${context.existing.source_name}）` : '' }}。</text>
        <text v-if="context.candidate" class="pack-muted">原件上写着「{{ context.candidate.spec_text }}」，看着是 1 {{ purchaseLabel }} = {{ context.candidate.pack_size }} {{ unitLabel(context.candidate.pack_unit) }}。请你确认一下。</text>
        <text v-if="chosen?.mode === 'confirmed'" class="pack-success" role="status">这一笔按 1 {{ purchaseLabel }} = {{ chosen.pack_size }} {{ unitLabel(chosen.pack_unit) }} 记。</text>
        <text v-else-if="chosen?.mode === 'unknown'" class="pack-muted" role="status">这一笔先不填一{{ purchaseLabel }}里有多少。照样能入库，只是暂时算不出每 {{ unitLabel(context.base_unit) }} 多少钱。</text>
        <text v-else-if="chosen?.mode === 'existing'" class="pack-success" role="status">这一笔按以前记过的规格记。</text>
        <text v-else-if="context.existing && !context.needs_confirmation" class="pack-success">这一笔沿用以前记过的规格，不用再确认。</text>
        <text v-if="incompatibleChoice" class="pack-error" role="status">一 {{ purchaseLabel }} 里装的是{{ unitLabel(chosen?.pack_unit) }}，而价格要按{{ unitLabel(context.base_unit) }}算，这两个换算不过来；入库照常，只是暂时算不出每{{ unitLabel(context.base_unit) }}多少钱。请看看是这一格填错了，还是这个食材的单位要改。</text>
        <template v-if="(context.needs_confirmation && !chosen) || editing">
          <view class="pack-row">
            <text>1 {{ purchaseLabel }} =</text>
            <input v-model="size" class="ui-input pack-number" :aria-label="`一${purchaseLabel}里有多少`" inputmode="decimal" placeholder="例如 600" />
            <select v-model="innerUnit" class="ui-input pack-select" aria-label="里面装的是什么单位">
              <option value="">选择单位</option>
              <option v-for="unit in units.filter(value => value !== context?.purchase_unit)" :key="unit" :value="unit">{{ unitLabel(unit) }}</option>
            </select>
          </view>
          <input v-model="evidence" class="ui-input" aria-label="原件上写的规格" placeholder="原件上写的规格，可不填" />
          <input v-if="context.change_suspected" v-model="reason" class="ui-input" aria-label="规格变化说明" placeholder="例如供应商换成 500g 包装" />
          <text v-if="error" class="pack-error" role="alert">{{ error }}</text>
          <view class="pack-actions">
            <button class="ui-button" @click="confirm">这一笔就按这个记</button>
            <button v-if="context.existing" class="ui-button secondary" @click="useExisting">还是用以前那个规格</button>
            <!-- ⚠️「不知道，稍后补」一个字不改：`FoodItemIntakePage` 的两句拦截提示
                 («请确认包装规格，或选择「不知道，稍后补」») 引的就是这个按钮名。 -->
            <button class="ui-button secondary" @click="unknown">不知道，稍后补</button>
          </view>
        </template>
        <button v-else-if="context.existing" class="pack-link" @click="editing = true">这一次的包装不一样？改一下</button>
        <button v-if="chosen && !editing" class="pack-link" @click="editing = true">改一下刚才填的</button>
      </template>
    </template>
  </view>
</template>

<style scoped>
.pack-spec { display: flex; flex-direction: column; gap: 8px; padding: 12px; border: 1px solid #c8d8cb; border-radius: 8px; background: #f6faf6; }
.pack-title { font-size: 16px; font-weight: 700; }
/* 13px → 15px：PRODUCT.md 的硬要求是任何文字 ≥14px，而这一块整段都是说明文字，
   15px 比压在下限上好读（DESIGN.md Secondary 14px 是**下限**，不是目标值）。 */
.pack-muted { color: var(--muted); font-size: 15px; line-height: 1.55; }
.pack-success { color: #176b4d; font-size: 15px; line-height: 1.55; }
.pack-compare-unit { font-weight: 700; text-decoration: underline; text-underline-offset: 3px; }
.pack-error { color: var(--error); font-size: 15px; line-height: 1.55; }
.pack-row, .pack-actions { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.pack-number { width: 120px; }.pack-select { width: 140px; }
/* 点击区 ≥44px（PRODUCT.md 硬要求）：原来这个文字按钮没有任何最小高度。 */
.pack-link { align-self: flex-start; width: auto; min-height: 44px; margin: 0; padding: 10px 0; border: 0; background: transparent; color: var(--green); font-size: 15px; text-align: left; text-decoration: underline; cursor: pointer; }
.pack-link::after { border: 0; }
</style>
