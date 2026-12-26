<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import {
  errorMessage, getPackSpecContext, previewPackChain,
  type PackChainPreview, type PackDecision, type PackLevel, type PackSpecContext, type PriceUnits
} from '../../shared/api'
import UnitPicker from './UnitPicker.vue'
import { canBeBaseUnit, isPackageUnit, loadUnitCatalog, resetUnitCatalog, unitLabel, unitsInterchangeable } from './unitCatalog'
import { locale, t } from '../../shared/i18n'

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

type DraftLevel = { size: string; unit: string }

const context = ref<PackSpecContext | null>(null)
const catalog = ref<PriceUnits | null>(null)
const loading = ref(false)
const failure = ref('')
const levels = ref<DraftLevel[]>([{ size: '', unit: '' }])
const evidence = ref('')
const reason = ref('')
const error = ref('')
const chosen = ref<PackDecision | null>(null)
const chosenText = ref('')
const editing = ref(false)
const preview = ref<PackChainPreview | null>(null)
/** 预览里的 `reason` 是不是 `errorMessage()` 来的（那一支已经是当前语言，别再翻）。 */
const previewFromError = ref(false)
let requestSerial = 0
let previewSerial = 0

const packaging = computed(() => context.value?.is_packaging ?? false)
const maxLevels = computed(() => context.value?.max_levels ?? 4)
function label(token: string | null | undefined): string {
  return unitLabel(catalog.value, token) || t('ingredients.pack.someUnit')
}
const purchaseLabel = computed(() => {
  const raw = props.purchaseUnit?.trim()
  const token = context.value?.purchase_unit
  return raw && raw.toLowerCase() !== token?.toLowerCase() ? raw : label(token)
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

/** 这一级之前已经填好的那个单位，也就是「1 个它 = ?」里的那个「它」。 */
function outerOf(index: number): string {
  if (index === 0) return context.value?.purchase_unit || ''
  return levels.value[index - 1]?.unit || ''
}

/** 这一级的下拉里不该出现的 token：链子上游出现过的全部排掉，防止循环定义。 */
function excludeAt(index: number): string[] {
  const used = [context.value?.purchase_unit || '']
  for (let i = 0; i < index; i += 1) used.push(levels.value[i]?.unit || '')
  return used.filter(Boolean)
}

/** 填满了的那几级，按顺序；中间断了就只取到断开为止。 */
const filledLevels = computed<PackLevel[]>(() => {
  const out: PackLevel[] = []
  for (const level of levels.value) {
    if (!level.size.trim() || !level.unit) break
    out.push({ pack_size: level.size.trim(), pack_unit: level.unit })
  }
  return out
})
const legacyPackageBase = computed(() =>
  context.value?.is_packaging && isPackageUnit(catalog.value, context.value.base_unit))
const previewBaseUnit = computed(() => {
  if (!legacyPackageBase.value) return context.value?.base_unit
  const inner = filledLevels.value[filledLevels.value.length - 1]?.pack_unit
  return canBeBaseUnit(catalog.value, inner) ? inner : null
})

/**
 * 还能不能再加一级：最后填好的那一级停在一个按件计数的单位上，就还差一步。
 *
 * ⚠️ 这里**只看单位是哪一类，不做乘除**。乘出来多少、够不够得着价格单位，由服务端
 * 的预览回答（`previewPackChain`）——界面自己算一遍就会有两个可能不一致的答案。
 */
const canAddLevel = computed(() => {
  if (levels.value.length >= maxLevels.value) return false
  const last = filledLevels.value[filledLevels.value.length - 1]
  if (!last || filledLevels.value.length !== levels.value.length) return false
  return isPackageUnit(catalog.value, last.pack_unit)
    && !unitsInterchangeable(catalog.value, last.pack_unit, context.value?.base_unit)
})

async function load() {
  const serial = ++requestSerial
  context.value = null
  chosen.value = null
  chosenText.value = ''
  preview.value = null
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
      loadUnitCatalog()
    ])
    if (serial !== requestSerial) return
    context.value = next
    emit('pending', next.needs_confirmation)
    catalog.value = nextCatalog
    // 预填优先级：以前记过的整条链 → 原件读出来的那一级 → 以前记过的那一级 → 空。
    if (next.existing_levels?.length) {
      levels.value = next.existing_levels.map(level => ({ size: level.pack_size, unit: level.pack_unit }))
    } else if (next.candidate) {
      levels.value = [{ size: next.candidate.pack_size, unit: next.candidate.pack_unit }]
    } else if (next.existing) {
      levels.value = [{ size: next.existing.pack_size, unit: next.existing.pack_unit }]
    } else {
      levels.value = [{ size: '', unit: '' }]
    }
    evidence.value = next.candidate?.spec_text ?? ''
    void refreshPreview()
  } catch (cause) {
    if (serial === requestSerial) { failure.value = errorMessage(cause); emit('pending', true) }
  } finally {
    if (serial === requestSerial) loading.value = false
  }
}
watch(() => [props.purchaseUnit, props.foodItemId, props.baseUnit, props.description, props.sourceName, props.ready], load, { immediate: true })

/**
 * 把填到一半的链交给服务端折一次，只为拿那句写给人看的话。
 *
 * ⚠️ **乘法不在这里做**（`lineDraft.ts` 的契约：数值全程是字符串、前端不做乘除）。
 * 界面上写着「= 8520 毫升」而入库冻结的是别的数，这种错不会报错，也没有人会去对。
 */
async function refreshPreview() {
  const serial = ++previewSerial
  const unit = context.value?.purchase_unit
  const base = previewBaseUnit.value
  if (!unit || !base || !filledLevels.value.length) { preview.value = null; return }
  try {
    const next = await previewPackChain({ purchase_unit: unit, base_unit: base, levels: filledLevels.value })
    if (serial === previewSerial) { preview.value = next; previewFromError.value = false }
  } catch (cause) {
    if (serial === previewSerial) {
      previewFromError.value = true
      preview.value = { ok: false, text: null, pack_size: null, pack_unit: null,
        reason: errorMessage(cause), needs_more_levels: false, max_levels: maxLevels.value }
    }
  }
}

/**
 * 服务端折出来的那句话（`1 箱 = 24 瓶 × 355 毫升/瓶 = 8520 毫升`）。
 *
 * ⚠️ 服务端的 `text` 是**拼好的中文**（`describe_pack_chain`），英文模式下不能用。
 * 这里按同样的形状重拼：每一级的数字是人自己填进去的，乘积 `pack_size` 取服务端算的
 * 那个值——**前端一次乘除都不做**（`lineDraft.ts` 的契约）。
 */
const previewText = computed(() => {
  const shown = preview.value
  if (!shown?.ok || !shown.text) return ''
  const chain = filledLevels.value
  if (locale.value !== 'en' || !chain.length) return shown.text
  const head = `${chain[0].pack_size} ${label(chain[0].pack_unit)}`
  const middle = chain.slice(1)
    .map((level, i) => ` × ${level.pack_size} ${label(level.pack_unit)}/${label(chain[i].pack_unit)}`)
    .join('')
  const tail = chain.length > 1 ? ` = ${shown.pack_size} ${label(shown.pack_unit)}` : ''
  return t('ingredients.pack.chainText', { unit: purchaseLabel.value, text: head + middle + tail })
})

/**
 * 「还差一级」那句话。
 *
 * ⚠️ 服务端的 `reason` 也是中文，而且**不带 code**——预览接口只回 `reason` 和
 * `needs_more_levels`，`details` 没出来。界面自己的两道闸（`excludeAt()` 排掉链子上游的
 * token、`canAddLevel` 只在包装单位后面放行）把「循环定义」和「这一级多余」挡在外面，
 * 所以这个接口在界面上**走得到的只有两种**：差一级、换不过来。按 `needs_more_levels` 分。
 */
const previewReason = computed(() => {
  const shown = preview.value
  if (!shown || shown.ok || !shown.reason) return ''
  const last = filledLevels.value[filledLevels.value.length - 1]?.pack_unit
  if (locale.value !== 'en' || previewFromError.value || !last || !previewBaseUnit.value) {
    return shown.reason
  }
  return t(shown.needs_more_levels ? 'ingredients.pack.needsMoreLevels' : 'ingredients.pack.incompatible',
    { from: label(last), to: label(previewBaseUnit.value) })
})

function setLevelUnit(index: number, unit: string) {
  levels.value[index].unit = unit
  // 换了这一级的单位，下面几级的「1 个它 =」就换了主语，留着只会对不上。
  levels.value = levels.value.slice(0, index + 1)
  error.value = ''
  void refreshPreview()
}

function addLevel() {
  if (!canAddLevel.value) return
  levels.value = [...levels.value, { size: '', unit: '' }]
  preview.value = null
}

function dropLevel(index: number) {
  levels.value = levels.value.slice(0, index)
  if (!levels.value.length) levels.value = [{ size: '', unit: '' }]
  error.value = ''
  void refreshPreview()
}

function select(value: PackDecision, text = '') {
  chosen.value = value
  chosenText.value = text
  emit('decision', value)
  emit('pending', false)
  editing.value = false
  error.value = ''
}

function confirm() {
  if (!context.value?.purchase_unit) return
  for (const [index, level] of levels.value.entries()) {
    if (!/^\d+(?:\.\d{1,4})?$/.test(level.size.trim()) || Number(level.size) <= 0) {
      error.value = t('ingredients.pack.badNumber', { n: index + 1 })
      return
    }
    if (!level.unit) {
      error.value = t('ingredients.pack.noUnitAt', { n: index + 1, unit: label(outerOf(index)) })
      return
    }
  }
  if (!preview.value?.ok) {
    error.value = previewReason.value || t('ingredients.pack.cannotCollapse')
    return
  }
  select({ mode: 'confirmed', purchase_unit: context.value.purchase_unit,
    levels: filledLevels.value,
    spec_text: evidence.value.trim() || null,
    change_kind: 'product_change', reason: reason.value.trim() || null, remember: true },
    previewText.value)
}

function unknown() { select({ mode: 'unknown', purchase_unit: context.value?.purchase_unit || props.purchaseUnit || '' }) }
function useExisting() { select({ mode: 'existing', purchase_unit: context.value?.purchase_unit || '' }) }
function retryUnits() { resetUnitCatalog(); void load() }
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

    ⚠️ **2026-12-17（第 7 次）把一行变成一条链**。原来只有一行「1 箱 = ⬜ ▾」，
    于是可乐这种按箱买、按毫升比价的货填不出来：纸面上写得出的是「一箱 24 瓶」，
    而「一瓶 355 毫升」没地方写，老板得自己乘 24 × 355 = 8520 再填进去。现在可以
    「再加一级」，**乘法在服务端做**（`POST /api/prices/pack-chain/preview`，和入库
    冻结用的是同一个函数），界面只负责把每一级的原始数字摆出来。
  -->
  <view class="pack-spec">
    <!-- 标题跟着分支走：成箱成包的货问「一箱里有多少」，不是的就只说价格按什么算。 -->
    <text class="pack-title">{{ !context || packaging ? (purchaseUnit?.trim() ? t('ingredients.pack.titleUnit', { unit: purchaseLabel }) : t('ingredients.pack.titleGeneric')) : t('ingredients.pack.titleBaseUnit') }}</text>
    <text v-if="!ready || !purchaseUnit?.trim()" class="pack-muted">{{ t('ingredients.pack.needPurchaseUnit') }}</text>
    <text v-else-if="!foodItemId && !baseUnit" class="pack-muted">{{ t('ingredients.pack.needBaseUnit', { unit: purchaseLabel }) }}</text>
    <text v-else-if="loading" class="pack-muted">{{ t('ingredients.pack.loading') }}</text>
    <view v-else-if="failure" class="pack-error" role="alert">{{ failure }} <button class="pack-link" @click="load">{{ t('ingredients.pack.retry') }}</button></view>
    <template v-else-if="context">
      <text v-if="!context.purchase_unit" class="pack-muted">{{ t('ingredients.pack.unknownUnit') }}</text>
      <text v-else-if="!packaging && samePurchaseAndBase" class="pack-muted">{{ t('ingredients.pack.sameUnit', { unit: purchaseLabel, base: label(context.base_unit) }) }}</text>
      <text v-else-if="!packaging" class="pack-muted">{{ t('ingredients.pack.notPackaging', { unit: purchaseLabel, base: label(context.base_unit) }) }}</text>
      <template v-else>
        <text v-if="legacyPackageBase" class="pack-muted">{{ t('ingredients.pack.legacyBase', { unit: purchaseLabel }) }}</text>
        <text v-else class="pack-muted">{{ t('ingredients.pack.lede', { unit: purchaseLabel, base: label(context.base_unit) }) }}</text>
        <text v-if="context.existing" class="pack-muted">{{ t('ingredients.pack.existing', { unit: purchaseLabel, size: context.existing.pack_size, packUnit: label(context.existing.pack_unit), source: context.existing.source_name ? t('ingredients.pack.existingSource', { name: context.existing.source_name }) : '' }) }}</text>
        <text v-if="context.candidate" class="pack-muted">{{ t('ingredients.pack.candidate', { text: context.candidate.spec_text, unit: purchaseLabel, size: context.candidate.pack_size, packUnit: label(context.candidate.pack_unit) }) }}</text>
        <text v-if="chosen?.mode === 'confirmed'" class="pack-success" role="status">{{ t('ingredients.pack.chosenConfirmed', { text: chosenText || t('ingredients.pack.chosenFallback') }) }}</text>
        <text v-else-if="chosen?.mode === 'unknown'" class="pack-muted" role="status">{{ t('ingredients.pack.chosenUnknown', { unit: purchaseLabel, what: legacyPackageBase ? t('ingredients.pack.chosenUnknownLegacy') : t('ingredients.pack.chosenUnknownPerBase', { base: label(context.base_unit) }) }) }}</text>
        <text v-else-if="chosen?.mode === 'existing'" class="pack-success" role="status">{{ t('ingredients.pack.chosenExisting') }}</text>
        <text v-else-if="context.existing && !context.needs_confirmation" class="pack-success">{{ t('ingredients.pack.keptExisting') }}</text>
        <template v-if="(context.needs_confirmation && !chosen) || editing">
          <view v-for="(level, index) in levels" :key="index" class="pack-level">
            <view class="pack-row">
              <text class="pack-lead">{{ t('ingredients.pack.levelLead', { unit: index === 0 ? purchaseLabel : label(outerOf(index)) }) }}</text>
              <input v-model="level.size" class="ui-input pack-number" :aria-label="t('ingredients.pack.levelAria', { unit: index === 0 ? purchaseLabel : label(outerOf(index)) })"
                inputmode="decimal" :placeholder="t('ingredients.pack.levelPlaceholder')" @blur="refreshPreview" @confirm="refreshPreview" />
              <text class="pack-chosen-unit">{{ level.unit ? label(level.unit) : t('ingredients.pack.levelNoUnit') }}</text>
              <button v-if="index > 0" class="pack-link pack-drop" @click="dropLevel(index)">{{ t('ingredients.pack.dropLevel') }}</button>
            </view>
            <UnitPicker :model-value="level.unit" :catalog="catalog"
              :label="t('ingredients.pack.levelPickerLabel', { unit: index === 0 ? purchaseLabel : label(outerOf(index)) })"
              :exclude="excludeAt(index)" :failure="failure || null"
              @update:model-value="value => setLevelUnit(index, value)" @retry="retryUnits" />
          </view>
          <!--
            服务端折出来的那句话。⚠️ 填到一半时后端回的是 200 + ok:false + 人话原因，
            不是错误——人正一级一级地填，填到一半当然还换不出来。
          -->
          <text v-if="preview?.ok" class="pack-success" role="status">{{ previewText }}</text>
          <view v-else-if="preview && preview.reason" class="pack-hint" role="status">
            {{ previewReason }}
            <button v-if="preview.needs_more_levels && canAddLevel" class="pack-link" @click="addLevel">{{ t('ingredients.pack.addLevel') }}</button>
          </view>
          <button v-if="canAddLevel && !(preview && !preview.ok && preview.needs_more_levels)" class="pack-link" @click="addLevel">
            {{ t('ingredients.pack.addLevelLong', { unit: label(filledLevels[filledLevels.length - 1]?.pack_unit) }) }}
          </button>
          <input v-model="evidence" class="ui-input" :aria-label="t('ingredients.pack.evidenceAria')" :placeholder="t('ingredients.pack.evidencePlaceholder')" />
          <input v-if="context.change_suspected" v-model="reason" class="ui-input" :aria-label="t('ingredients.pack.reasonAria')" :placeholder="t('ingredients.pack.reasonPlaceholder')" />
          <text v-if="error" class="pack-error" role="alert">{{ error }}</text>
          <view class="pack-actions">
            <button class="ui-button" @click="confirm">{{ t('ingredients.pack.confirm') }}</button>
            <button v-if="context.existing" class="ui-button secondary" @click="useExisting">{{ t('ingredients.pack.useExisting') }}</button>
            <!-- ⚠️「不知道，稍后补」一个字不改：`FoodItemIntakePage` 的两句拦截提示
                 («请确认包装规格，或选择「不知道，稍后补」») 引的就是这个按钮名。 -->
            <button class="ui-button secondary" @click="unknown">{{ t('ingredients.pack.unknown') }}</button>
          </view>
        </template>
        <button v-else-if="context.existing" class="pack-link" @click="editing = true">{{ t('ingredients.pack.editExisting') }}</button>
        <button v-if="chosen && !editing" class="pack-link" @click="editing = true">{{ t('ingredients.pack.editChosen') }}</button>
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
.pack-success { color: #176b4d; font-size: 15px; font-weight: 650; line-height: 1.55; }
/* 「还差一级」不是错误，所以不是红的，用待核黄那一族（DESIGN.md 状态色）。 */
.pack-hint { padding: 8px 10px; border: 1px solid #e8d3ae; border-radius: 7px; background: #fff5e9; color: #704007; font-size: 15px; line-height: 1.55; }
.pack-compare-unit { font-weight: 700; text-decoration: underline; text-underline-offset: 3px; }
.pack-error { color: var(--error); font-size: 15px; line-height: 1.55; }
.pack-level { display: flex; flex-direction: column; gap: 8px; padding: 10px; border: 1px solid #dbe6dd; border-radius: 8px; background: #fff; }
.pack-row, .pack-actions { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.pack-lead { font-size: 16px; font-weight: 650; }
.pack-number { width: 150px; }
.pack-chosen-unit { font-size: 16px; font-weight: 650; }
.pack-drop { margin-left: auto; }
/* 点击区 ≥44px（PRODUCT.md 硬要求）：原来这个文字按钮没有任何最小高度。 */
.pack-link { align-self: flex-start; width: auto; min-height: 44px; margin: 0; padding: 10px 0; border: 0; background: transparent; color: var(--green); font-size: 15px; text-align: left; text-decoration: underline; cursor: pointer; }
.pack-link::after { border: 0; }
</style>
