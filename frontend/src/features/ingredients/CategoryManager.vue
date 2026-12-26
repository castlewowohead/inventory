<script setup lang="ts">
import { computed, ref } from 'vue'
import { ApiError, createCategory, deleteCategory, errorMessage, updateCategory } from '../../shared/api'
import type { Category, CategoryKind } from '../../shared/api'
import { displayName, t } from '../../shared/i18n'

defineProps<{ categories: Category[] }>()
const emit = defineEmits<{ changed: []; close: [] }>()

// 顶层类型。采购清单导出的「类别」那一列取的就是它，所以建分类时必须选一次：
// 把清洁用品算成食材，导出的食材小计会悄悄偏高。
const KINDS: CategoryKind[] = ['food', 'supplies']
const kindLabel = (kind: CategoryKind): string =>
  t(kind === 'food' ? 'ingredients.category.kindFood' : 'ingredients.category.kindSupplies')
const KIND_LABELS = computed<Record<CategoryKind, string>>(
  () => ({ food: kindLabel('food'), supplies: kindLabel('supplies') }))

const newName = ref('')
const newNameZh = ref('')
const newKind = ref<CategoryKind>('food')
const editingId = ref<number | null>(null)
const editName = ref('')
const editNameZh = ref('')
const editKind = ref<CategoryKind>('food')
const confirmDeleteId = ref<number | null>(null)
const busy = ref(false)
const notice = ref('')
const nameError = ref('')
const otherError = ref('')
const rowError = ref<Record<number, string>>({})

function startEdit(category: Category) {
  editingId.value = category.id
  editName.value = category.name
  editNameZh.value = category.name_zh ?? ''
  editKind.value = category.kind
  confirmDeleteId.value = null
  delete rowError.value[category.id]
}

function failure(error: unknown, id?: number) {
  const message = errorMessage(error)
  if (id !== undefined) rowError.value = { ...rowError.value, [id]: message }
  else if (error instanceof ApiError && error.details?.field === 'name') nameError.value = message
  else otherError.value = message
}

async function add() {
  nameError.value = ''
  otherError.value = ''
  notice.value = ''
  if (!newName.value.trim()) {
    nameError.value = t('ingredients.category.nameRequired')
    return
  }
  if (busy.value) return
  busy.value = true
  try {
    await createCategory({
      name: newName.value.trim(),
      name_zh: newNameZh.value.trim() || null,
      kind: newKind.value,
    })
    newName.value = ''
    newNameZh.value = ''
    newKind.value = 'food'
    notice.value = t('ingredients.category.added')
    emit('changed')
  } catch (error) {
    failure(error)
  } finally {
    busy.value = false
  }
}

async function saveEdit() {
  const id = editingId.value
  if (id === null || busy.value) return
  if (!editName.value.trim()) {
    rowError.value = { ...rowError.value, [id]: t('ingredients.category.nameRequired') }
    return
  }
  busy.value = true
  delete rowError.value[id]
  try {
    await updateCategory(id, {
      name: editName.value.trim(),
      name_zh: editNameZh.value.trim() || null,
      kind: editKind.value,
    })
    editingId.value = null
    notice.value = t('ingredients.category.updated')
    emit('changed')
  } catch (error) {
    failure(error, id)
  } finally {
    busy.value = false
  }
}

async function remove(id: number) {
  if (busy.value) return
  busy.value = true
  delete rowError.value[id]
  notice.value = ''
  try {
    await deleteCategory(id)
    confirmDeleteId.value = null
    notice.value = t('ingredients.category.deleted')
    emit('changed')
  } catch (error) {
    if (error instanceof ApiError && error.status === 409) {
      const count = error.details?.food_item_count
      rowError.value = { ...rowError.value, [id]: typeof count === 'number'
        ? t('ingredients.category.inUse', { n: count })
        : error.message }
    } else failure(error, id)
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <view class="manager">
    <view class="manager-head"><text class="manager-title">{{ t('ingredients.category.title') }}</text><button class="text-button" @click="emit('close')">{{ t('ingredients.category.close') }}</button></view>
    <view class="add-card ui-card">
      <text class="section-label">{{ t('ingredients.category.addTitle') }}</text>
      <view class="field"><text>{{ t('ingredients.category.nameLabel') }}</text><input v-model="newName" class="ui-input" :aria-label="t('ingredients.category.newNameAria')" :placeholder="t('ingredients.category.namePlaceholder')" /><text v-if="nameError" class="field-error" role="alert">{{ nameError }}</text></view>
      <view class="field"><text>{{ t('ingredients.category.nameZhLabel') }}</text><input v-model="newNameZh" class="ui-input" :aria-label="t('ingredients.category.newNameZhAria')" :placeholder="t('ingredients.category.optional')" /></view>
      <view class="field">
        <text>{{ t('ingredients.category.kindLabel') }}</text>
        <select v-model="newKind" class="ui-input" :aria-label="t('ingredients.category.newKindAria')"><option v-for="kind in KINDS" :key="kind" :value="kind">{{ KIND_LABELS[kind] }}</option></select>
        <text class="muted">{{ t('ingredients.category.kindHelp') }}</text>
      </view>
      <text v-if="otherError" class="field-error" role="alert">{{ otherError }}</text>
      <button class="ui-button" :disabled="busy" @click="add">{{ t('ingredients.category.add') }}</button>
    </view>
    <text v-if="notice" class="notice" role="status">{{ notice }}</text>
    <view v-for="category in categories" :key="category.id" class="category-row ui-card">
      <template v-if="editingId === category.id">
        <view class="field"><text>{{ t('ingredients.category.nameLabel') }}</text><input v-model="editName" class="ui-input" :aria-label="t('ingredients.category.editNameAria', { name: category.name })" /></view>
        <view class="field"><text>{{ t('ingredients.category.nameZhLabel') }}</text><input v-model="editNameZh" class="ui-input" :aria-label="t('ingredients.category.editNameZhAria', { name: category.name })" /></view>
        <view class="field">
          <text>{{ t('ingredients.category.kindLabel') }}</text>
          <select v-model="editKind" class="ui-input" :aria-label="t('ingredients.category.editKindAria', { name: category.name })"><option v-for="kind in KINDS" :key="kind" :value="kind">{{ KIND_LABELS[kind] }}</option></select>
          <text class="muted">{{ t('ingredients.category.kindChangeHelp') }}</text>
        </view>
        <view class="row-actions"><button class="ui-button secondary" :disabled="busy" @click="editingId = null">{{ t('ingredients.category.cancel') }}</button><button class="ui-button" :disabled="busy" @click="saveEdit">{{ t('ingredients.category.save') }}</button></view>
      </template>
      <template v-else>
        <view class="category-name"><text>{{ displayName(category) }}<text class="kind-tag" :class="category.kind">{{ KIND_LABELS[category.kind] }}</text></text><text v-if="category.name_zh" class="muted">{{ category.name }}</text></view>
        <view class="row-actions"><button class="ui-button secondary" :disabled="busy" @click="startEdit(category)">{{ t('ingredients.category.rename') }}</button><button class="ui-button ghost danger" :disabled="busy" @click="confirmDeleteId = category.id">{{ t('ingredients.category.delete') }}</button></view>
      </template>
      <text v-if="rowError[category.id]" class="field-error" role="alert">{{ rowError[category.id] }}</text>
      <view v-if="confirmDeleteId === category.id" class="delete-check">
        <text>{{ t('ingredients.category.deleteAsk', { name: displayName(category) }) }}</text>
        <view class="row-actions"><button class="ui-button secondary" @click="confirmDeleteId = null">{{ t('ingredients.category.cancel') }}</button><button class="ui-button danger-solid" :disabled="busy" @click="remove(category.id)">{{ t('ingredients.category.deleteConfirm') }}</button></view>
      </view>
    </view>
  </view>
</template>

<style scoped>
.manager { display: flex; flex-direction: column; gap: 12px; }
.manager-head { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
.manager-title { font-size: 22px; font-weight: 700; }
.add-card, .category-row { display: flex; flex-direction: column; gap: 12px; padding: 16px; }
.section-label { font-weight: 700; }
.field { display: flex; flex-direction: column; gap: 6px; font-size: 14px; }
.field-error { color: var(--error); font-size: 14px; line-height: 1.45; }
.notice { color: var(--green); font-size: 14px; }
.category-name { display: flex; flex-direction: column; gap: 4px; font-weight: 650; }
.category-name .muted { font-size: 14px; font-weight: 400; }
.field .muted { font-size: 14px; line-height: 1.45; color: var(--muted, #6b7280); }
.kind-tag { margin-left: 8px; padding: 2px 8px; border-radius: 999px; font-size: 14px; font-weight: 600; }
.kind-tag.food { background: #e7f6ec; color: #1b6b3a; }
.kind-tag.supplies { background: #eef2ff; color: #3730a3; }
.row-actions { display: flex; flex-wrap: wrap; gap: 8px; }
.row-actions .ui-button { min-height: 44px; padding: 8px 12px; font-size: 14px; }
.delete-check { display: flex; flex-direction: column; gap: 10px; padding: 12px; border-radius: 8px; background: #fff4e6; font-size: 14px; }
.danger { color: var(--error); }
.danger-solid { background: var(--error); border-color: var(--error); }
.text-button { min-height: 44px; padding: 8px; margin: 0; border: 0; background: transparent; color: var(--green); cursor: pointer; }
.text-button::after { border: 0; }
</style>
