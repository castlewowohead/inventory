<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { ApiError, createFoodItemWithPackSpec, errorMessage, updateFoodItem } from '../../shared/api'
import type { Category, FoodItem, PackDecision, PriceUnits } from '../../shared/api'
import PackSpecConfirm from './PackSpecConfirm.vue'
import UnitPicker from './UnitPicker.vue'
import { canBeBaseUnit, loadUnitCatalog, resetUnitCatalog, unitDisplayLabel, unitLabel } from './unitCatalog'
import { displayName, t } from '../../shared/i18n'

const props = defineProps<{ item?: FoodItem | null; categories: Category[]; existingActionLabel?: string }>()
const emit = defineEmits<{ saved: [item: FoodItem]; cancel: []; openExisting: [id: number] }>()
const catalog = ref<PriceUnits | null>(null)
const unitsLoading = ref(true)
const unitsError = ref('')
const name = ref(props.item?.name ?? '')
const nameZh = ref(props.item?.name_zh ?? '')
const specification = ref(props.item?.specification ?? '')
const categoryId = ref(props.item?.category.id ?? 0)
const baseUnit = ref(props.item?.base_unit ?? '')
const purchaseUnit = ref('')
const sourceName = ref('')
const packDecision = ref<PackDecision | null>(null)
const packPending = ref(false)
const showMore = ref(Boolean(props.item?.name_zh || props.item?.specification))
const showPackaging = ref(false)
const openMenu = ref<'category' | null>(null)
const saving = ref(false)
const formError = ref('')
const fieldErrors = ref<Record<string, string>>({})
const existing = ref<{ id: number; name: string; name_zh: string | null } | null>(null)
const chosenCategory = computed(() => props.categories.find(category => category.id === categoryId.value) ?? null)
/** 分类名：英文模式印 `name`，缺英文名才回退中文名（「已定的决定」第 4 条）。 */
const categoryLabel = computed(() =>
  displayName(chosenCategory.value) || t('ingredients.form.categoryPlaceholder'))
const baseUnitLabel = computed(() => unitDisplayLabel(catalog.value, baseUnit.value))
const retiredLabel = computed(() => unitLabel(catalog.value, retiredBaseUnit.value))

/**
 * 这条食材原来的单位已经当不了基础单位了——U21 期间建下的旧数据（U24，2026-12-17）。
 *
 * ⚠️ 这个状态必须说出来，不能只是让网格里什么都不亮。库里有 15 条这样的食材
 * （2026-12-17 清点），打开编辑表单时 `baseUnit` 是 `case`，而网格里没有「箱」这个
 * 格子——人看到的就是一格都没选中，而他明明记得这条食材是按箱记的。
 *
 * ⚠️ **原来那个值留在 `baseUnit` 里不清掉**，因为它正是人需要的线索：
 * 知道原先按「箱」记，他才知道接下来要填的是「1 箱 = 多少」。
 */
const retiredBaseUnit = ref('')

async function loadUnits() {
  unitsLoading.value = true
  unitsError.value = ''
  try {
    catalog.value = await loadUnitCatalog()
    // 目录回来之后才判断得了原来那个单位还能不能用。
    retiredBaseUnit.value =
      baseUnit.value && !canBeBaseUnit(catalog.value, baseUnit.value) ? baseUnit.value : ''
  } catch (error) {
    unitsError.value = errorMessage(error)
  } finally {
    unitsLoading.value = false
  }
}
onMounted(() => void loadUnits())
function retryUnits() { resetUnitCatalog(); void loadUnits() }

function toggleMenu(menu: 'category') {
  openMenu.value = openMenu.value === menu ? null : menu
}

function selectCategory(id: number) {
  categoryId.value = id
  openMenu.value = null
  delete fieldErrors.value.category_id
}

function selectUnit(unit: string) {
  baseUnit.value = unit
  retiredBaseUnit.value = ''
  delete fieldErrors.value.base_unit
}

function selectPurchaseUnit(unit: string) {
  purchaseUnit.value = purchaseUnit.value === unit ? '' : unit
}

function validate() {
  const errors: Record<string, string> = {}
  if (!name.value.trim()) errors.name = t('ingredients.form.nameRequired')
  if (!categoryId.value) errors.category_id = t('ingredients.form.categoryRequired')
  if (!canBeBaseUnit(catalog.value, baseUnit.value)) errors.base_unit = t('ingredients.form.baseUnitRequired')
  fieldErrors.value = errors
  return Object.keys(errors).length === 0
}

async function save() {
  formError.value = ''
  existing.value = null
  if (!validate() || saving.value) return
  if (packPending.value) { formError.value = t('ingredients.form.packPending'); return }
  saving.value = true
  try {
    const data = {
      name: name.value.trim(),
      category_id: categoryId.value,
      base_unit: baseUnit.value,
      name_zh: nameZh.value.trim() || null,
      specification: specification.value.trim() || null
    }
    const saved = props.item
      ? await updateFoodItem(props.item.id, data)
      : await createFoodItemWithPackSpec(data, packDecision.value
          ? { ...packDecision.value, source_name: sourceName.value.trim() || null }
          : null)
    emit('saved', saved)
  } catch (error) {
    if (error instanceof ApiError) {
      const field = error.details?.field
      if (typeof field === 'string' && ['name', 'name_zh', 'category_id', 'base_unit', 'specification'].includes(field)) {
        fieldErrors.value = { ...fieldErrors.value, [field]: error.message }
      } else {
        formError.value = error.message
      }
      const candidate = error.details?.existing
      if (error.status === 409 && candidate && typeof candidate === 'object' && 'id' in candidate && typeof candidate.id === 'number') {
        existing.value = {
          id: candidate.id,
          name: 'name' in candidate && typeof candidate.name === 'string' ? candidate.name : `#${candidate.id}`,
          name_zh: 'name_zh' in candidate && typeof candidate.name_zh === 'string' ? candidate.name_zh : null
        }
      }
    } else {
      formError.value = errorMessage(error)
    }
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <view class="form-fields">
    <text class="form-title">{{ item ? t('ingredients.form.titleEdit') : t('ingredients.form.titleCreate') }}</text>
    <view class="field">
      <text class="field-label">{{ t('ingredients.form.nameLabel') }}</text>
      <input v-model="name" class="ui-input" :aria-label="t('ingredients.form.nameAria')" :placeholder="t('ingredients.form.namePlaceholder')" />
      <text v-if="fieldErrors.name" class="field-error" role="alert">{{ fieldErrors.name }}</text>
    </view>
    <view class="field">
      <text class="field-label">{{ t('ingredients.form.categoryLabel') }}</text>
      <button class="ui-input select-button" :aria-label="t('ingredients.form.categoryAria')" :aria-expanded="openMenu === 'category'" @click="toggleMenu('category')">{{ categoryLabel }} <text aria-hidden="true">⌄</text></button>
      <view v-if="openMenu === 'category'" class="option-list ui-card">
        <button v-for="category in categories" :key="category.id" class="option" @click="selectCategory(category.id)">{{ displayName(category) }}</button>
      </view>
      <text v-if="fieldErrors.category_id" class="field-error" role="alert">{{ fieldErrors.category_id }}</text>
    </view>
    <!--
      ⚠️ 2026-12-17（第 7 次网页端 UX）这一格改了三件事：
      ① 标签从「基础单位」改成「价格按什么单位算」——用户拍板「描述，不另起名字」，
         和 `PackSpecConfirm` 那一块现在的标题完全一致。「基础单位」是系统词，
         第 5 次就点出来过，这次两处（这里和入库前新建食材）一起换。
      ② 下拉滚动列表换成分组按钮网格（`UnitPicker.vue`），一屏看完。
      ③ **箱 / 瓶 / 袋这一组从这一格撤掉**（U24，用户第 4 条：「把[袋]作为食材的
         基本单位是有问题的，如果填了[袋]那必须填袋跟基本单位的换算」）。
         撤掉之后这一格只剩 12 个能互相比较的单位，一行半就排完了。
    -->
    <view class="field">
      <text class="field-label">{{ t('ingredients.form.baseUnitLabel') }}</text>
      <text class="field-help">{{ t('ingredients.form.baseUnitHelp') }}</text>
      <text v-if="retiredBaseUnit" class="field-retired" role="alert">
        {{ t('ingredients.form.retired', { unit: retiredLabel }) }}
      </text>
      <UnitPicker :model-value="baseUnit" :catalog="catalog" :label="t('ingredients.form.baseUnitAria')"
        :only-base-units="true" :loading="unitsLoading" :failure="unitsError || null"
        @update:model-value="selectUnit" @retry="retryUnits" />
      <text v-if="baseUnit && !retiredBaseUnit" class="field-chosen" role="status">{{ t('ingredients.form.chosen', { unit: baseUnitLabel }) }}</text>
      <text v-if="fieldErrors.base_unit" class="field-error" role="alert">{{ fieldErrors.base_unit }}</text>
    </view>
    <template v-if="!item">
      <!--
        ⚠️ 这一格只列**按件计数**那一组（箱 / 包 / 袋 / 瓶……）。包装规格这张表本来
        就只给包装单位用（后端 `_require_packaging_unit`），把「磅」摆在这里是个点了
        之后一定走不通的死路。
      -->
      <button class="more-button" :aria-expanded="showPackaging" @click="showPackaging = !showPackaging">
        {{ showPackaging ? t('ingredients.form.packToggleOpen') : t('ingredients.form.packToggleClosed') }}
      </button>
      <template v-if="showPackaging">
        <view class="field">
          <text class="field-label">{{ t('ingredients.form.purchaseUnitLabel') }}</text>
          <UnitPicker :model-value="purchaseUnit" :catalog="catalog" :label="t('ingredients.form.purchaseUnitLabel')"
            :only-groups="['package']" :loading="unitsLoading" :failure="unitsError || null"
            @update:model-value="selectPurchaseUnit" @retry="retryUnits" />
        </view>
        <view v-if="purchaseUnit" class="field">
          <text class="field-label">{{ t('ingredients.form.sourceLabel') }}</text>
          <input v-model="sourceName" class="ui-input" :aria-label="t('ingredients.form.sourceAria')" :placeholder="t('ingredients.form.sourcePlaceholder')" />
          <PackSpecConfirm :purchase-unit="purchaseUnit" :base-unit="baseUnit"
            :source-name="sourceName" :description="specification || name" :ready="true"
            @decision="packDecision = $event" @pending="packPending = $event" />
        </view>
      </template>
    </template>
    <button class="more-button" :aria-expanded="showMore" @click="showMore = !showMore">{{ showMore ? t('ingredients.form.moreOpen') : t('ingredients.form.moreClosed') }}</button>
    <template v-if="showMore">
      <view class="field">
        <text class="field-label">{{ t('ingredients.form.nameZhLabel') }}</text>
        <input v-model="nameZh" class="ui-input" :aria-label="t('ingredients.form.nameZhAria')" :placeholder="t('ingredients.form.optional')" />
        <text v-if="fieldErrors.name_zh" class="field-error" role="alert">{{ fieldErrors.name_zh }}</text>
      </view>
      <view class="field">
        <text class="field-label">{{ t('ingredients.form.noteLabel') }}</text>
        <input v-model="specification" class="ui-input" :aria-label="t('ingredients.form.noteAria')" :placeholder="t('ingredients.form.optional')" />
        <text v-if="fieldErrors.specification" class="field-error" role="alert">{{ fieldErrors.specification }}</text>
      </view>
    </template>
    <text v-if="formError" class="field-error" role="alert">{{ formError }}</text>
    <view v-if="existing" class="existing-card" role="status">
      <text>{{ t('ingredients.form.existing', { name: displayName(existing) }) }}</text>
      <button class="ui-button secondary" @click="emit('openExisting', existing.id)">{{ existingActionLabel || t('ingredients.form.openExisting') }}</button>
    </view>
    <view class="form-actions">
      <button class="ui-button secondary" :disabled="saving" @click="emit('cancel')">{{ t('ingredients.form.cancel') }}</button>
      <button class="ui-button" :disabled="saving" @click="save">{{ saving ? t('ingredients.form.saving') : t('ingredients.form.save') }}</button>
    </view>
  </view>
</template>

<style scoped>
.form-fields { display: flex; flex-direction: column; gap: 16px; }
.form-title { font-size: 22px; font-weight: 700; }
.field { position: relative; display: flex; flex-direction: column; gap: 6px; }
/* 14px → 16px：`PRODUCT.md` 的硬要求是正文 ≥16px，字段标签是这一页的正文。 */
.field-label { font-size: 16px; font-weight: 650; }
.field-help { color: var(--muted); font-size: 15px; line-height: 1.55; }
.field-chosen { color: #176b4d; font-size: 15px; font-weight: 650; }
/* 13px → 15px：任何文字 ≥14px，错误提示尤其不该是最小的那一号字。 */
.field-error { color: var(--error); font-size: 15px; line-height: 1.5; }
/* 「原来那个单位作废了」不是填错，是旧数据，所以用待核黄那一族（DESIGN.md 状态色）。 */
.field-retired { padding: 8px 10px; border: 1px solid #e8d3ae; border-radius: 7px; background: #fff5e9; color: #704007; font-size: 15px; line-height: 1.55; }
.select-button { display: flex; align-items: center; justify-content: space-between; margin: 0; text-align: left; font-weight: 400; cursor: pointer; }
.select-button::after, .option::after, .more-button::after { border: 0; }
.option-list { position: absolute; z-index: 12; top: 76px; left: 0; right: 0; max-height: 220px; overflow-y: auto; padding: 4px; box-shadow: 0 8px 22px #173b2e26; }
.option { display: block; width: 100%; min-height: 44px; margin: 0; padding: 9px 12px; border: 0; border-radius: 6px; background: #fff; color: var(--ink); text-align: left; cursor: pointer; }
.option:hover { background: #edf3eb; }
.more-button { align-self: start; min-height: 44px; margin: 0; padding: 8px 0; border: 0; background: transparent; color: var(--green); font-size: 15px; text-align: left; cursor: pointer; }
.existing-card { display: flex; flex-direction: column; align-items: start; gap: 8px; padding: 12px; border: 1px solid #c9dccb; border-radius: 8px; background: #edf3eb; font-size: 15px; }
.form-actions { display: flex; justify-content: flex-end; gap: 10px; }
</style>
