<script setup lang="ts">
/**
 * 「改过去定下的规格」——就地改，不用离开这一页（2026-12-17 用户拍板，Q9）。
 *
 * ⚠️ **为什么要有这个东西**：用户第 6 条的原话是「只要用户第二次买可乐，可以直接
 * 用上一次填过的规格，也可以在这个页面修改过去定下的规格」。而改之前，
 * **界面上根本没有这个入口**：
 *
 * - 价格页的「更正本笔包装规格」只改**那一笔**，不动常用规格；
 * - 编辑食材表单里压根没有包装规格这一块（`IngredientForm` 的那块是 `v-if="!item"`，
 *   只在新建时出现）；
 * - `GET /api/prices/pack-specs` 和 `DELETE /api/prices/pack-specs/{id}` 这两个端点
 *   一直都在，**前端一次都没调过**。
 *
 * 于是人想改一条记错的规格，只能等下一次买同样东西时顺手改——而他拍板时明确说
 * 「必须退出去，前往食材详情页改，太麻烦了」。
 *
 * ⚠️ **改这里只影响以后的采购**。已入库的那些记录冻结的是当时乘出来的那个数，
 * 这里改不动它们——那正是 `pack_specs`「每笔采购保存当时确认的规格快照」的原意，
 * 也是这个应用能看出「换包装 = 涨价」的根据。这句话必须印在界面上：不说的话，
 * 人会以为改完历史价格也跟着变，然后发现没变，再也不敢信这个数。
 *
 * ⚠️ **链子一级一级显示，不合并成一个乘积**。库里是「1 箱 = 24 瓶」+「1 瓶 = 355
 * 毫升」两行，印成「1 箱 = 8520 毫升」人就不知道该改哪一个数了——而他想改的
 * 通常只是「一箱几瓶」那一级（换包装），不是「一瓶几毫升」。
 */
import { computed, ref, watch } from 'vue'
import {
  errorMessage, getPackSpecs, previewPackChain, savePackSpecChain,
  type PackChainPreview, type PackLevel, type PackSpec, type PriceUnits,
} from '../../shared/api'
import UnitPicker from './UnitPicker.vue'
import { isPackageUnit, loadUnitCatalog, resetUnitCatalog, unitLabel } from './unitCatalog'
import { locale, t } from '../../shared/i18n'

const props = defineProps<{ foodItemId: number; baseUnit: string }>()

type DraftLevel = { size: string; unit: string }
/** 一条链：最外层那个包装单位 + 它底下的每一级。 */
type Chain = { purchaseUnit: string; sourceName: string | null; levels: PackSpec[] }

const specs = ref<PackSpec[]>([])
const catalog = ref<PriceUnits | null>(null)
const loading = ref(false)
const failure = ref('')
/** 正在改的是哪一条链（按最外层那个包装单位认），`null` = 没在改。 */
const editingUnit = ref<string | null>(null)
const draft = ref<DraftLevel[]>([])
const preview = ref<PackChainPreview | null>(null)
const saving = ref(false)
const saveError = ref('')
const saved = ref('')
/** 预览里的 `reason` 是不是 `errorMessage()` 来的（那一支已经是当前语言，别再翻）。 */
const previewFromError = ref(false)
let previewSerial = 0

function label(token: string | null | undefined): string {
  return unitLabel(catalog.value, token) || token || ''
}

/**
 * 把一堆散装的 `pack_specs` 行拼回几条链。
 *
 * 规则和服务端 `PackSpecRepository.chain_for_purchase()` 一致：从一个计件单位出发，
 * 顺着 `pack_unit` 往里走，走到计量单位或者走不动为止。
 *
 * ⚠️ **链头是「没有别人指向它」的那些行**。「1 瓶 = 355 毫升」这一行既是可乐那条链
 * 的第二级，本身也是一条合法的规格；把它也当链头列出来，同一条链就会显示两遍。
 */
const chains = computed<Chain[]>(() => {
  const byUnit = new Map<string, PackSpec>()
  for (const spec of specs.value) byUnit.set(spec.purchase_unit, spec)
  const pointedAt = new Set(specs.value.map(spec => spec.pack_unit))
  const out: Chain[] = []
  for (const spec of specs.value) {
    if (pointedAt.has(spec.purchase_unit)) continue
    const levels: PackSpec[] = []
    const seen = new Set<string>([spec.purchase_unit])
    let current: PackSpec | undefined = spec
    while (current && levels.length < 4) {
      levels.push(current)
      if (seen.has(current.pack_unit)) break
      seen.add(current.pack_unit)
      if (!isPackageUnit(catalog.value, current.pack_unit)) break
      current = byUnit.get(current.pack_unit)
    }
    out.push({ purchaseUnit: spec.purchase_unit, sourceName: spec.source_name, levels })
  }
  return out
})

/** 一条链写成人话：「1 箱 = 24 瓶 × 355 毫升/瓶」。乘积不在这里算（前端不做乘除）。 */
function chainText(chain: Chain): string {
  const head = `1 ${label(chain.purchaseUnit)} = ${chain.levels[0].pack_size} ${label(chain.levels[0].pack_unit)}`
  const rest = chain.levels.slice(1)
    .map(level => ` × ${level.pack_size} ${label(level.pack_unit)}/${label(level.purchase_unit)}`)
    .join('')
  return head + rest
}

/** 这条链有没有一路走到能比价的单位。没走到的话这条食材算不出价格。 */
function chainReaches(chain: Chain): boolean {
  return !isPackageUnit(catalog.value, chain.levels[chain.levels.length - 1].pack_unit)
}

const filledLevels = computed<PackLevel[]>(() => {
  const out: PackLevel[] = []
  for (const level of draft.value) {
    if (!level.size.trim() || !level.unit) break
    out.push({ pack_size: level.size.trim(), pack_unit: level.unit })
  }
  return out
})

/** 这一级之前那个单位，也就是「1 个它 = ?」里的那个「它」。 */
function outerOf(index: number): string {
  return index === 0 ? (editingUnit.value ?? '') : (draft.value[index - 1]?.unit ?? '')
}

/** 这一级不该出现的 token：链子上游出现过的全排掉，防止循环定义。 */
function excludeAt(index: number): string[] {
  const used = [editingUnit.value ?? '']
  for (let i = 0; i < index; i += 1) used.push(draft.value[i]?.unit ?? '')
  return used.filter(Boolean)
}

/** 还能不能再加一级：最后填好的那一级停在计件单位上，就还差一步。 */
const canAddLevel = computed(() => {
  if (draft.value.length >= 4) return false
  const last = filledLevels.value[filledLevels.value.length - 1]
  if (!last || filledLevels.value.length !== draft.value.length) return false
  return isPackageUnit(catalog.value, last.pack_unit)
})

async function load() {
  loading.value = true
  failure.value = ''
  try {
    const [page, nextCatalog] = await Promise.all([
      getPackSpecs(props.foodItemId), loadUnitCatalog(),
    ])
    specs.value = page.items
    catalog.value = nextCatalog
  } catch (cause) {
    failure.value = errorMessage(cause)
  } finally {
    loading.value = false
  }
}
watch(() => props.foodItemId, load, { immediate: true })

function startEdit(chain: Chain) {
  editingUnit.value = chain.purchaseUnit
  draft.value = chain.levels.map(level => ({ size: level.pack_size, unit: level.pack_unit }))
  preview.value = null
  saveError.value = ''
  saved.value = ''
  void refreshPreview()
}

function cancelEdit() {
  editingUnit.value = null
  draft.value = []
  preview.value = null
  saveError.value = ''
}

/**
 * 把填到一半的链交给服务端折一次，只为拿那句写给人看的话。
 *
 * ⚠️ **乘法不在这里做**（`lineDraft.ts` 的契约：前端不做乘除）。预览和真正存进去
 * 走的是同一个服务端函数，所以界面上写的和库里存的不会是两个数。
 */
async function refreshPreview() {
  const serial = ++previewSerial
  if (!editingUnit.value || !filledLevels.value.length) { preview.value = null; return }
  try {
    const next = await previewPackChain({
      purchase_unit: editingUnit.value, base_unit: props.baseUnit, levels: filledLevels.value,
    })
    if (serial === previewSerial) { preview.value = next; previewFromError.value = false }
  } catch (cause) {
    if (serial === previewSerial) {
      previewFromError.value = true
      preview.value = { ok: false, text: null, pack_size: null, pack_unit: null,
        reason: errorMessage(cause), needs_more_levels: false, max_levels: 4 }
    }
  }
}

/**
 * 服务端折出来的那句话。
 *
 * ⚠️ 服务端的 `text` 是**拼好的中文**，英文模式按同样的形状重拼：每一级的数字是人填的，
 * 乘积取服务端算的 `pack_size`——前端一次乘除都不做。和 `chainText()` 同一个形状，
 * 区别只是这一个多一个 `= 乘积` 的尾巴。
 */
const previewText = computed(() => {
  const shown = preview.value
  if (!shown?.ok || !shown.text) return ''
  const chain = filledLevels.value
  if (locale.value !== 'en' || !chain.length || !editingUnit.value) return shown.text
  const head = `${chain[0].pack_size} ${label(chain[0].pack_unit)}`
  const middle = chain.slice(1)
    .map((level, i) => ` × ${level.pack_size} ${label(level.pack_unit)}/${label(chain[i].pack_unit)}`)
    .join('')
  const tail = chain.length > 1 ? ` = ${shown.pack_size} ${label(shown.pack_unit)}` : ''
  return t('ingredients.pack.chainText', { unit: label(editingUnit.value), text: head + middle + tail })
})

/**
 * 「还差一级」那句话。理由同 `PackSpecConfirm.vue`：预览接口只回 `reason` 和
 * `needs_more_levels`，不带 code，而界面自己的两道闸让它只走得到这两种。
 */
const previewReason = computed(() => {
  const shown = preview.value
  if (!shown || shown.ok || !shown.reason) return ''
  const last = filledLevels.value[filledLevels.value.length - 1]?.pack_unit
  if (locale.value !== 'en' || previewFromError.value || !last) return shown.reason
  return t(shown.needs_more_levels ? 'ingredients.pack.needsMoreLevels' : 'ingredients.pack.incompatible',
    { from: label(last), to: label(props.baseUnit) })
})

function setLevelUnit(index: number, unit: string) {
  draft.value[index].unit = unit
  // 换了这一级的单位，下面几级的「1 个它 =」就换了主语，留着只会对不上。
  draft.value = draft.value.slice(0, index + 1)
  saveError.value = ''
  void refreshPreview()
}

function addLevel() {
  if (!canAddLevel.value) return
  draft.value = [...draft.value, { size: '', unit: '' }]
  preview.value = null
}

function dropLevel(index: number) {
  draft.value = draft.value.slice(0, index)
  if (!draft.value.length) draft.value = [{ size: '', unit: '' }]
  saveError.value = ''
  void refreshPreview()
}

async function save() {
  if (!editingUnit.value || saving.value) return
  saveError.value = ''
  for (const [index, level] of draft.value.entries()) {
    if (!/^\d+(?:\.\d{1,4})?$/.test(level.size.trim()) || Number(level.size) <= 0) {
      saveError.value = t('ingredients.specEditor.badNumber', { n: index + 1 })
      return
    }
    if (!level.unit) {
      saveError.value = t('ingredients.specEditor.noUnitAt', { n: index + 1, unit: label(outerOf(index)) })
      return
    }
  }
  if (!preview.value?.ok) {
    saveError.value = previewReason.value || t('ingredients.specEditor.cannotCollapse')
    return
  }
  saving.value = true
  const unit = editingUnit.value
  try {
    await savePackSpecChain({
      food_item_id: props.foodItemId, purchase_unit: unit, levels: filledLevels.value,
    })
    saved.value = t('ingredients.specEditor.saved', { text: previewText.value, unit: label(unit) })
    cancelEdit()
    await load()
  } catch (cause) {
    saveError.value = errorMessage(cause)
  } finally {
    saving.value = false
  }
}

function retryUnits() { resetUnitCatalog(); catalog.value = null; void load() }
</script>

<template>
  <view class="spec-editor">
    <text class="spec-title">{{ t('ingredients.specEditor.title') }}</text>
    <text v-if="loading" class="spec-muted" role="status">{{ t('ingredients.specEditor.loading') }}</text>
    <view v-else-if="failure" class="spec-error" role="alert">
      {{ failure }} <button class="spec-link" @click="load">{{ t('ingredients.specEditor.retry') }}</button>
    </view>
    <template v-else>
      <text v-if="saved" class="spec-success" role="status">{{ saved }}</text>
      <text v-if="!chains.length" class="spec-muted">
        {{ t('ingredients.specEditor.empty') }}
      </text>
      <view v-for="chain in chains" :key="chain.purchaseUnit" class="spec-row">
        <template v-if="editingUnit !== chain.purchaseUnit">
          <view class="spec-head">
            <text class="spec-value">{{ chainText(chain) }}</text>
            <button class="ui-button secondary" @click="startEdit(chain)">{{ t('ingredients.specEditor.edit') }}</button>
          </view>
          <text v-if="chain.sourceName" class="spec-muted">{{ t('ingredients.specEditor.forSource', { name: chain.sourceName }) }}</text>
          <text v-else class="spec-muted">{{ t('ingredients.specEditor.anySource') }}</text>
          <!-- 链子没走到能比价的单位 = 这条食材算不出价格，这句话要说死。 -->
          <text v-if="!chainReaches(chain)" class="spec-warn" role="alert">
            {{ t('ingredients.specEditor.notReaching', { last: label(chain.levels[chain.levels.length - 1].pack_unit), base: label(baseUnit), unit: label(chain.purchaseUnit) }) }}
          </text>
        </template>
        <template v-else>
          <text class="spec-value">{{ t('ingredients.specEditor.editingHead', { unit: label(chain.purchaseUnit) }) }}</text>
          <view v-for="(level, index) in draft" :key="index" class="spec-level">
            <view class="spec-line">
              <text class="spec-lead">{{ t('ingredients.specEditor.levelLead', { unit: label(outerOf(index)) }) }}</text>
              <input v-model="level.size" class="ui-input spec-number" :aria-label="t('ingredients.specEditor.levelAria', { unit: label(outerOf(index)) })"
                inputmode="decimal" :placeholder="t('ingredients.specEditor.levelPlaceholder')" @blur="refreshPreview" @confirm="refreshPreview" />
              <text class="spec-unit">{{ level.unit ? label(level.unit) : t('ingredients.specEditor.levelNoUnit') }}</text>
              <button v-if="index > 0" class="spec-link spec-drop" @click="dropLevel(index)">{{ t('ingredients.specEditor.dropLevel') }}</button>
            </view>
            <UnitPicker :model-value="level.unit" :catalog="catalog"
              :label="t('ingredients.specEditor.levelPickerLabel', { unit: label(outerOf(index)) })" :exclude="excludeAt(index)"
              :failure="failure || null" @update:model-value="value => setLevelUnit(index, value)"
              @retry="retryUnits" />
          </view>
          <!-- 服务端折出来的那句话。填到一半时它回的是「还差一级」，不是错误。 -->
          <text v-if="preview?.ok" class="spec-success" role="status">{{ previewText }}</text>
          <view v-else-if="preview?.reason" class="spec-warn" role="status">
            {{ previewReason }}
            <button v-if="preview.needs_more_levels && canAddLevel" class="spec-link" @click="addLevel">{{ t('ingredients.specEditor.addLevel') }}</button>
          </view>
          <button v-if="canAddLevel && !(preview && !preview.ok && preview.needs_more_levels)"
            class="spec-link" @click="addLevel">
            {{ t('ingredients.specEditor.addLevelLong', { unit: label(filledLevels[filledLevels.length - 1]?.pack_unit) }) }}
          </button>
          <!--
            ⚠️ 这句话必须在**保存按钮旁边**，不是存完之后才说：人按下去之前就该知道
            这一下动的是什么、不动什么。
          -->
          <text class="spec-muted">{{ t('ingredients.specEditor.scopeNote') }}</text>
          <text v-if="saveError" class="spec-error" role="alert">{{ saveError }}</text>
          <view class="spec-actions">
            <button class="ui-button" :disabled="saving" @click="save">{{ saving ? t('ingredients.specEditor.saving') : t('ingredients.specEditor.save') }}</button>
            <button class="ui-button secondary" :disabled="saving" @click="cancelEdit">{{ t('ingredients.specEditor.cancel') }}</button>
          </view>
        </template>
      </view>
    </template>
  </view>
</template>

<style scoped>
.spec-editor { display: flex; flex-direction: column; gap: 10px; padding: 12px; border: 1px solid #c8d8cb; border-radius: 8px; background: #f6faf6; }
.spec-title { font-size: 16px; font-weight: 700; }
/* 说明文字 15px：`PRODUCT.md` 的下限是 14px，整段要读的话 15px 更好读。 */
.spec-muted { color: var(--muted); font-size: 15px; line-height: 1.55; }
.spec-value { font-size: 16px; font-weight: 650; line-height: 1.5; }
.spec-success { color: #176b4d; font-size: 15px; font-weight: 650; line-height: 1.55; }
/* 「还差一级」不是错误，用待核黄那一族（DESIGN.md 状态色）。 */
.spec-warn { padding: 8px 10px; border: 1px solid #e8d3ae; border-radius: 7px; background: #fff5e9; color: #704007; font-size: 15px; line-height: 1.55; }
.spec-error { color: var(--error); font-size: 15px; line-height: 1.55; }
.spec-row { display: flex; flex-direction: column; gap: 8px; padding: 10px; border: 1px solid #dbe6dd; border-radius: 8px; background: #fff; }
.spec-head { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 8px; }
.spec-level { display: flex; flex-direction: column; gap: 8px; }
.spec-line, .spec-actions { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.spec-lead { font-size: 16px; font-weight: 650; }
.spec-number { width: 150px; }
.spec-unit { font-size: 16px; font-weight: 650; }
.spec-drop { margin-left: auto; }
/* 点击区 ≥44px（`PRODUCT.md` 硬要求）。 */
.spec-link { align-self: flex-start; width: auto; min-height: 44px; margin: 0; padding: 10px 0; border: 0; background: transparent; color: var(--green); font-size: 15px; text-align: left; text-decoration: underline; cursor: pointer; }
.spec-link::after { border: 0; }
</style>
