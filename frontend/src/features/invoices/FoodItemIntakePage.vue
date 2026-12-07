<script setup lang="ts">
/**
 * U03：入库前的食材页。
 *
 * **它解决的是导师第 1 条最本质的那一半。** 原来食材是确认一行的**前置条件**
 * （`LineEditor.vue` 的「食材库没有这个商品。首次入账前请选择分类。」），于是员工
 * 在逐行核对数字的中途被要求做一件完全不同的事：给一个新食材挑分类。现在那件事
 * 搬到了入库前的这一页。
 *
 * 三条这一页存在的理由，都要在界面上看得见：
 *
 * 1. **只列初次入库的。** 判据是采购历史上的精确命中——命中过的描述人不需要做
 *    任何决定。所以这一页**随使用次数单调递减**：一个月后同一家供应商的单基本
 *    全部命中，待确认汇总不显示，员工直接点入库。
 * 2. **按规范化描述去重，整批一页。** 同一句话在三张单上出现五次，这里只问一次，
 *    点一下把五行一起挂上；页内保留选中的卡片，再点选中项可撤销。
 * 3. **不阻断。** 底部那一下入库的是「数据定稿、食材已知」的行；还在等食材的
 *    留在原地，不进价格历史。所以按钮上写的是具体行数，不是「完成」。
 *
 * ⚠️ 系统**可能已经挂了一条食材**（10.C 按关键词自动建的）。那不是人确认过的
 * 事实，所以这一页把它当作**预填**摆出来，并写明来历；人点「就用它」才算数。
 */
import { computed, onMounted, ref, watch } from 'vue'
import {
  assignFoodItemIntake, bookFoodItemIntake, createCategory, createFoodItem, errorMessage,
  getCategories, getFoodItemIntake, unassignFoodItemIntake,
  type Category, type FoodItem, type FoodItemIntake, type FoodItemIntakeEntry
} from '../../shared/api'
import IngredientPicker from '../ingredients/IngredientPicker.vue'

const props = defineProps<{ batchId?: number; invoiceId?: number }>()
const emit = defineEmits<{
  back: []
  /**
   * 入库跑完了。`waiting` 是**入完之后还剩几行在等食材**（人可以只挂一部分就走，
   * U03「不阻断」）。父组件据此决定能不能顺势收口——它不该再 book 一次去问，
   * 那只会拿到一个 409。
   */
  booked: [outcome: { booked: number; waiting: number }]
}>()

const target = computed(() => props.batchId !== undefined
  ? { batchId: props.batchId } : { invoiceId: props.invoiceId })

const intake = ref<FoodItemIntake | null>(null)
const state = ref<'loading' | 'ready' | 'error'>('loading')
const failure = ref('')
const busy = ref(false)
const actionError = ref('')
const actionNote = ref('')
/** 保留进入页面时的卡片：assign 后服务端会从待确认列表移除它，界面仍需显示选中态。 */
const displayedEntries = ref<FoodItemIntakeEntry[]>([])
const selectedFoodItems = ref<Record<string, { id: number; name: string }>>({})
const pickingFor = ref<FoodItemIntakeEntry | null>(null)
const creatingFor = ref<string | null>(null)
const categories = ref<Category[]>([])
const newName = ref('')
const newNameZh = ref('')
const newCategoryId = ref<number | null>(null)
const newBaseUnit = ref('')

const entries = computed(() => intake.value?.entries ?? [])
const readyCount = computed(() => intake.value?.ready_line_count ?? 0)

function isSelected(entry: FoodItemIntakeEntry, foodItemId: number) {
  return selectedFoodItems.value[entry.description_normalized]?.id === foodItemId
}

function hasListedSelection(entry: FoodItemIntakeEntry) {
  const selected = selectedFoodItems.value[entry.description_normalized]
  return !selected || (entry.food_item_match?.reason !== 'intake_page'
    && entry.food_item?.id === selected.id)
    || entry.candidates.some((candidate) => candidate.food_item.id === selected.id)
}

/** 这条食材是哪来的。10.C 记在 `food_item_match.reason` 里。 */
const MATCH_REASON: Record<string, string> = {
  description_exact: '以前这句描述确认成过它',
  keyword_exact: '按商品名在食材库里找到的',
  keyword_created: '系统按商品名新建的，请核对分类',
  needs_base_unit: '单位认不出来，系统没有建——请在这里建一条',
  intake_page: '你刚在这一页上挂的'
}

function matchNote(entry: FoodItemIntakeEntry) {
  const reason = entry.food_item_match?.reason
  return reason ? MATCH_REASON[reason] ?? reason : ''
}

async function load() {
  state.value = 'loading'
  try {
    intake.value = await getFoodItemIntake(target.value)
    const selectedEntries = intake.value.selected_entries ?? []
    const unresolved = new Set(intake.value.entries.map((entry) => entry.description_normalized))
    displayedEntries.value = [...intake.value.entries,
      ...selectedEntries.filter((entry) => !unresolved.has(entry.description_normalized))]
    selectedFoodItems.value = Object.fromEntries(selectedEntries
      .filter((entry) => entry.food_item !== null)
      .map((entry) => [entry.description_normalized, {
        id: entry.food_item!.id,
        name: entry.food_item!.name_zh || entry.food_item!.name
      }]))
    state.value = 'ready'
  } catch (reason) {
    failure.value = errorMessage(reason)
    state.value = 'error'
  }
}

onMounted(load)
watch(() => [props.batchId, props.invoiceId], load)

async function loadCategories() {
  if (categories.value.length) return
  try {
    categories.value = (await getCategories()).items
  } catch (reason) { actionError.value = errorMessage(reason) }
}

async function applyAssignment(entry: FoodItemIntakeEntry, foodItemId: number, name: string) {
  intake.value = await assignFoodItemIntake(
    target.value, entry.description_normalized, foodItemId)
  selectedFoodItems.value = {
    ...selectedFoodItems.value,
    [entry.description_normalized]: { id: foodItemId, name }
  }
  actionNote.value = ''
  creatingFor.value = null
}

async function assign(entry: FoodItemIntakeEntry, foodItemId: number, name: string): Promise<boolean> {
  if (busy.value) return false
  if (isSelected(entry, foodItemId)) return true
  busy.value = true
  actionError.value = ''
  try {
    await applyAssignment(entry, foodItemId, name)
    return true
  } catch (reason) {
    actionError.value = errorMessage(reason)
    return false
  } finally { busy.value = false }
}

async function unassign(entry: FoodItemIntakeEntry) {
  if (busy.value || !selectedFoodItems.value[entry.description_normalized]) return
  busy.value = true
  actionError.value = ''
  try {
    intake.value = await unassignFoodItemIntake(target.value, entry.description_normalized)
    const remaining = { ...selectedFoodItems.value }
    delete remaining[entry.description_normalized]
    selectedFoodItems.value = remaining
    actionNote.value = ''
  } catch (reason) {
    actionError.value = errorMessage(reason)
  } finally { busy.value = false }
}

async function toggleChoice(entry: FoodItemIntakeEntry, foodItemId: number, name: string) {
  if (isSelected(entry, foodItemId)) await unassign(entry)
  else await assign(entry, foodItemId, name)
}

async function chooseFromPicker(foodItemId: number, foodItem: FoodItem) {
  const entry = pickingFor.value
  if (entry && await assign(entry, foodItemId, foodItem.name_zh || foodItem.name)) {
    pickingFor.value = null
  }
}

function openCreate(entry: FoodItemIntakeEntry) {
  creatingFor.value = entry.description_normalized
  // 模型读出来的描述**只当预填用**（U03）：R01 那种「本邨枯萍某邨3斗」让人改文字
  // 没意义，他也不知道该打什么；真正的动作是选择已有候选，或者在这里起个名字。
  newName.value = entry.description
  newNameZh.value = ''
  newCategoryId.value = null
  newBaseUnit.value = entry.purchase_unit ?? ''
  void loadCategories()
}

async function createAndAssign(entry: FoodItemIntakeEntry) {
  if (busy.value) return
  if (!newName.value.trim() || newCategoryId.value === null || !newBaseUnit.value.trim()) {
    actionError.value = '新建食材要填名称、分类和基础单位。'
    return
  }
  busy.value = true
  actionError.value = ''
  try {
    const created = await createFoodItem({
      name: newName.value.trim(),
      name_zh: newNameZh.value.trim() || null,
      category_id: newCategoryId.value,
      base_unit: newBaseUnit.value.trim(),
      specification: null
    })
    await applyAssignment(entry, created.id, created.name_zh || created.name)
  } catch (reason) {
    actionError.value = errorMessage(reason)
  } finally { busy.value = false }
}

async function book() {
  if (busy.value || readyCount.value === 0) return
  busy.value = true
  actionError.value = ''
  try {
    const outcome = await bookFoodItemIntake(target.value)
    intake.value = outcome.intake
    actionNote.value = outcome.failed
      ? `已入库 ${outcome.booked} 行，${outcome.failed} 行没能入库，请看下面的提示。`
      : `已入库 ${outcome.booked} 行。`
    if (outcome.failed) {
      actionError.value = outcome.results
        .filter((row) => !row.ok)
        .map((row) => row.error?.message ?? '这一行暂时入不了库。')
        .join('；')
    }
    emit('booked', {
      booked: outcome.booked,
      waiting: outcome.intake.needs_food_item_line_count
    })
  } catch (reason) {
    actionError.value = errorMessage(reason)
  } finally { busy.value = false }
}
</script>

<template>
  <view class="intake-page">
    <view class="page-head">
      <button class="back-link" @click="emit('back')">← 返回</button>
      <text class="page-title">入库前：确认食材</text>
    </view>

    <view v-if="state === 'loading'" class="state-card" role="status">正在读取…</view>
    <view v-else-if="state === 'error'" class="state-card" role="alert">
      <text>读取失败：{{ failure }}</text>
      <button class="ui-button secondary" @click="load">重试</button>
    </view>

    <template v-else-if="intake">
      <view v-if="entries.length" class="ui-card summary" role="status">
        <text class="summary-title">{{ entries.length }} 个商品待确认</text>
        <text v-if="intake.incomplete_line_count" class="muted small">
          另有 {{ intake.incomplete_line_count }} 行尚未填齐，暂不能入库。
        </text>
      </view>

      <text v-if="actionError" class="field-error" role="alert">{{ actionError }}</text>
      <text v-if="actionNote" class="history-note" role="status">{{ actionNote }}</text>

      <view v-for="entry in displayedEntries" :key="entry.description_normalized" class="ui-card entry">
        <view class="entry-head">
          <text class="entry-name">{{ entry.description || '（这一格没读出商品名）' }}</text>
        </view>

        <view v-if="entry.food_item && entry.food_item_match?.reason !== 'intake_page'" class="prefilled">
          <text class="prefilled-name">
            {{ entry.food_item.name_zh ? `${entry.food_item.name_zh} / ` : '' }}{{ entry.food_item.name }}
            <text class="muted small">· {{ entry.food_item.category.name_zh || entry.food_item.category.name }}</text>
          </text>
          <text v-if="matchNote(entry)" class="muted small">{{ matchNote(entry) }}</text>
          <button class="ui-button" :class="{ selected: isSelected(entry, entry.food_item.id) }"
            :aria-pressed="isSelected(entry, entry.food_item.id)" :disabled="busy"
            @click="toggleChoice(entry, entry.food_item.id, entry.food_item.name_zh || entry.food_item.name)">
            {{ isSelected(entry, entry.food_item.id) ? '✓ 已选定' : '就用它' }}
          </button>
        </view>

        <view class="choice-row">
          <view v-if="entry.candidates.length" class="candidates">
            <button v-for="candidate in entry.candidates" :key="candidate.food_item.id"
              class="ui-button secondary candidate-button" :class="{ selected: isSelected(entry, candidate.food_item.id) }"
              :aria-pressed="isSelected(entry, candidate.food_item.id)" :disabled="busy"
              @click="toggleChoice(entry, candidate.food_item.id, candidate.food_item.name_zh || candidate.food_item.name)">
              <text v-if="isSelected(entry, candidate.food_item.id)">✓ 已选定 · </text>
              {{ candidate.food_item.name_zh || candidate.food_item.name }}
              <text class="candidate-count">（买过 {{ candidate.purchase_count }} 次）</text>
            </button>
          </view>
          <button class="ui-button secondary browse-button" :disabled="busy" @click="pickingFor = entry">
            查看其他已创建食材
          </button>
        </view>

        <button v-if="selectedFoodItems[entry.description_normalized] && !hasListedSelection(entry)"
          class="ui-button candidate-button selected" aria-pressed="true" :disabled="busy"
          @click="unassign(entry)">
          ✓ 已选定 · {{ selectedFoodItems[entry.description_normalized].name }}
        </button>

        <view class="entry-actions">
          <button class="ui-button secondary" :disabled="busy" @click="openCreate(entry)">建一个新食材</button>
        </view>

        <view v-if="creatingFor === entry.description_normalized" class="create-form">
          <view class="field">
            <text class="field-label">名称</text>
            <input v-model="newName" class="ui-input" aria-label="食材名称" />
          </view>
          <view class="field">
            <text class="field-label">中文名（可不填）</text>
            <input v-model="newNameZh" class="ui-input" aria-label="食材中文名" />
          </view>
          <view class="field">
            <text class="field-label">分类</text>
            <picker :range="categories.map((item) => item.name_zh || item.name)"
              @change="newCategoryId = categories[Number(($event as any).detail.value)]?.id ?? null">
              <view class="ui-input picker-face">
                {{ categories.find((item) => item.id === newCategoryId)?.name_zh
                  || categories.find((item) => item.id === newCategoryId)?.name || '请选择分类' }}
              </view>
            </picker>
          </view>
          <view class="field">
            <text class="field-label">基础单位</text>
            <input v-model="newBaseUnit" class="ui-input" aria-label="基础单位" placeholder="例如 lb、kg、each" />
          </view>
          <view class="entry-actions">
            <button class="ui-button" :disabled="busy" @click="createAndAssign(entry)">建好并挂上</button>
            <button class="ui-button ghost" :disabled="busy" @click="creatingFor = null">取消</button>
          </view>
        </view>
      </view>

      <!-- ⚠️ 这一页不阻断：按钮上写的是**可以入库的行数**，不是「完成」。 -->
      <view class="ui-card book">
        <button class="ui-button book-all" :disabled="busy || readyCount === 0" @click="book">
          {{ readyCount ? `入库这 ${readyCount} 行` : '没有可以入库的行' }}
        </button>
      </view>
    </template>

    <view v-if="pickingFor" class="picker-overlay" @click.self="pickingFor = null">
      <view class="ui-card picker-dialog" role="dialog" aria-modal="true" aria-label="查看其他已创建食材">
        <IngredientPicker mode="library" @select="chooseFromPicker" @close="pickingFor = null" />
        <text v-if="actionError" class="field-error" role="alert">{{ actionError }}</text>
      </view>
    </view>
  </view>
</template>

<style scoped>
.intake-page { display: flex; flex-direction: column; gap: 14px; padding: 16px; }
.page-head { display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap; }
.page-title { font-size: 20px; font-weight: 600; }
.back-link { min-height: 44px; margin: 0; background: none; border: 0; padding: 0; color: var(--green); font-size: 15px; }
.state-card { display: flex; flex-direction: column; gap: 10px; padding: 16px; }
.summary { display: flex; flex-direction: column; gap: 6px; }
.summary-title { font-size: 17px; font-weight: 600; }
.entry { display: flex; flex-direction: column; gap: 10px; }
.entry-head { display: flex; flex-direction: column; gap: 4px; }
.entry-name { font-size: 16px; font-weight: 600; overflow-wrap: anywhere; }
.prefilled { display: flex; flex-direction: column; gap: 6px; padding: 10px;
  border: 1px solid var(--line); border-radius: 8px; }
.prefilled-name { font-size: 15px; }
.choice-row { display: flex; align-items: flex-start; gap: 10px; flex-wrap: wrap; }
.candidates { display: flex; flex: 1 1 440px; min-width: 0; flex-direction: column; gap: 6px; }
.candidate-button { width: 100%; }
.candidate-count { margin-left: 4px; font-size: 13px; }
.ui-button.selected { border-color: var(--green-dark); background: var(--green-dark); color: #fff; }
.ui-button.selected .candidate-count { color: #e4f1e8; }
.browse-button { flex: 0 1 230px; margin-left: auto; }
.entry-actions { display: flex; gap: 10px; flex-wrap: wrap; }
.picker-overlay { position: fixed; inset: 0; z-index: 60; display: flex; align-items: center;
  justify-content: center; padding: 16px; background: var(--dialog-scrim); }
.picker-dialog { width: min(680px, 100%); max-height: 86vh; overflow: auto; padding: 20px; }
.create-form { display: flex; flex-direction: column; gap: 10px;
  border-top: 1px solid var(--line); padding-top: 10px; }
.field { display: flex; flex-direction: column; gap: 4px; }
.field-label { font-size: 13px; color: var(--muted); }
.picker-face { min-height: 44px; display: flex; align-items: center; }
.book { display: flex; flex-direction: column; gap: 10px; }
.book-all { align-self: flex-start; }
.muted { color: var(--muted); font-size: 14px; line-height: 1.6; }
.small { font-size: 13px; }
.field-error { color: var(--error); font-size: 14px; }
.history-note { padding: 12px; border-radius: 6px; background: #fff5e9; color: #704007;
  font-size: 13px; line-height: 1.5; }
@media (max-width: 600px) { .browse-button { flex: 1 1 100%; } }
</style>
