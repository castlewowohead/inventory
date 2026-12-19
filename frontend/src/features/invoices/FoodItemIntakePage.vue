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
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import {
  assignFoodItemIntake, bookFoodItemIntake, createCategory, errorMessage,
  getCategories, getFoodItem, getFoodItemIntake, getPriceHistory, updateFoodItem, createAndAssignFoodItemIntake,
  unassignFoodItemIntake,
  type Category, type CategoryKind, type FoodItem, type FoodItemIntake, type FoodItemIntakeEntry,
  type PackDecision
} from '../../shared/api'
import IngredientPicker from '../ingredients/IngredientPicker.vue'
import type { PriceUnits } from '../../shared/api'
import PackSpecConfirm from '../ingredients/PackSpecConfirm.vue'
import UnitPicker from '../ingredients/UnitPicker.vue'
import { canBeBaseUnit, loadUnitCatalog, resetUnitCatalog, unitDisplayLabel, unitLabel } from '../ingredients/unitCatalog'

const props = defineProps<{ batchId?: number; invoiceId?: number }>()
const emit = defineEmits<{
  back: []
  /**
   * 入库跑完了。`waiting` 是**入完之后还剩几行在等食材**（人可以只挂一部分就走，
   * U03「不阻断」）。父组件据此决定能不能顺势收口——它不该再 book 一次去问，
   * 那只会拿到一个 409。
   */
  booked: [outcome: { booked: number; waiting: number; priceSummary: string }]
}>()

const target = computed(() => props.batchId !== undefined
  ? { batchId: props.batchId } : { invoiceId: props.invoiceId })

const intake = ref<FoodItemIntake | null>(null)
const state = ref<'loading' | 'ready' | 'error'>('loading')
const failure = ref('')
const busy = ref(false)
/**
 * 选择类的错误**落在出事的那张卡上**，不再堆在页顶（2026-12-16，第 5 次网页端 UX）。
 *
 * ⚠️ 这和 2026-12-07 把 `createError` 从页顶搬到按钮旁边是同一条理由，只是那次漏了
 * 这一个：这一页一个商品一张卡，卡片展开之后页顶早滚出视口了。人点「就用它」或一个
 * 候选，失败的话页顶冒出一行字、而他在屏幕中间什么都没看见，会当成已经选上，接着
 * 去点「入库这 N 行」。按描述归一化的 key 存，一张卡一条。
 */
const entryErrors = ref<Record<string, string>>({})
const bookError = ref('')
const actionNote = ref('')
/** 保留进入页面时的卡片：assign 后服务端会从待确认列表移除它，界面仍需显示选中态。 */
const displayedEntries = ref<FoodItemIntakeEntry[]>([])
const selectedFoodItems = ref<Record<string, { id: number; name: string }>>({})
const pickingFor = ref<FoodItemIntakeEntry | null>(null)
const creatingFor = ref<string | null>(null)
/**
 * 「新建并使用」那一下的错误，**写在那两个按钮旁边**（2026-12-07，用户实跑）。
 *
 * ⚠️ 不能并进页顶：这一页一个商品一张卡，表单展开之后按钮在
 * 屏幕中间，而页顶在视口外面（实测错误框 top = -87，按钮 top = 611）。于是人点下去
 * **什么都没看见**——表单还开着、填的字还在——他当成成功了，接着去点「入库这 N 行」，
 * 结果只进去了另一条。错误要落在他刚点的那一下旁边，和 `LineEditor` 的「错误写在
 * 他刚改的那一格旁边」是同一条。
 */
const createError = ref('')
const categories = ref<Category[]>([])
const newName = ref('')
const newNameZh = ref('')
const newCategoryId = ref<number | null>(null)
const newBaseUnit = ref('')
const createPackDecision = ref<PackDecision | null>(null)
const createPackPending = ref(false)
const linePackDecisions = ref<Record<number, PackDecision>>({})
const pendingPackLines = ref<Record<number, boolean>>({})
const newlyCreatedFor = ref<Record<string, number>>({})
const unitEditorFor = ref<string | null>(null)
const unitEditItem = ref<FoodItem | null>(null)
const unitEditValue = ref('')
const unitEditError = ref('')
const unitSaving = ref(false)
const standalonePackLines = computed(() => (intake.value?.ready_lines ?? []).filter(line =>
  !line.pack_spec_decision && !displayedEntries.value.some(entry => entry.line_ids.includes(line.line_id))))
const savedPrices = ref<string[]>([])

/**
 * 分类下拉**自己画**，不走 `<picker>`（2026-12-07，用户要求）。
 *
 * uni-app 的 `<picker>` 在 H5 上是一块盖住整屏的遮罩面板：人点的是表单里一个
 * 巴掌大的格子，弹出来的东西却把他正在填的那张卡、左边的原件、上面的商品名
 * 全遮住了——他失去了「我在给哪个商品选分类」的全部上下文，而那正是他做这个
 * 决定要看的东西。这里换成**贴着那一格展开**的下拉：页面不动，选完就收。
 *
 * ⚠️ 代价是点外面要自己收。页面上同时只会有一个创建表单（`creatingFor` 是单值），
 * 所以用 `.category-select` 这一个类名判断「点的是不是自己人」就够了，
 * 不用给每个下拉挂 ref。
 */
const openMenu = ref<'category' | null>(null)
/** 顶层类型。采购清单导出的「类别」那一列取的就是它，所以建分类时必须选一次：
 *  把清洁用品算成食材，导出的食材小计会悄悄偏高（与 `CategoryManager` 同一条）。 */
const KIND_LABELS: Record<CategoryKind, string> = { food: '食材', supplies: '杂货' }
const KINDS = Object.keys(KIND_LABELS) as CategoryKind[]
const creatingCategory = ref(false)
const newCategoryName = ref('')
const newCategoryKind = ref<CategoryKind>('food')
const categoryError = ref('')
const categoryBusy = ref(false)

/**
 * 基础单位也从目录里选，**不让人手打**（2026-12-07，验收反馈）。
 *
 * 这一格原先是个自由输入框，而且用原件上的采购单位预填。原件写「箱」，于是表单
 * 带着「箱」开场，人点「新建并使用」——服务端拒绝，因为那时**包装单位不能当基础
 * 单位**。那条解释写得很清楚，却被前端的「这句话像不像内部报错」误伤掉
 * （见 `errors.ts` 的 `USER_FACING_TOKENS`），人只看到一句「暂时无法完成操作」，
 * 对着一个怎么点都不动的按钮。
 *
 * ⚠️ **U21 把那条规则本身改了**：瓶 / 罐 / 箱这类计件单位现在就是合法的基础单位，
 * 所以原件上写「箱」时这一格**预填得上**，那个按钮也点得动了。上面那段历史留着，
 * 因为「不让人手打」这一条没变——它防的是人打出一个服务端不认的写法。
 *
 * 目录仍然是唯一的数据源（和食材库那张表单 `IngredientForm` 同一个
 * `/api/prices/units`）。对不上目录的写法（`件/2` 这种）照旧留空，并在旁边说明
 * 原件上写的是什么、为什么用不了——否则人只会觉得这一格自己空了。
 */
const unitGroups = ref<Array<{
  name: string
  label: string
  units: Array<{ unit: string; label: string; aliases: string[] }>
}>>([])
const packagingUnits = ref<string[]>([])
/** 共享的那一份目录（`features/ingredients/unitCatalog.ts`），给 `UnitPicker` 用。 */
const unitCatalog = ref<PriceUnits | null>(null)
const unitsError = ref('')
/** 原件上的采购单位用不了时记在这儿，用来说明「箱」去哪了。 */
const droppedUnit = ref('')
/**
 * 原件上写的是哪种包装单位（箱 / 袋 / 瓶……）——**认得出来，但当不了基础单位**。
 *
 * ⚠️ 这和 `droppedUnit` 是两回事，提示的话完全不同：
 *
 * - `droppedUnit`（`件/2`、`pacs`）：系统**根本不认识**这个写法，只能请人自己挑。
 * - `paperPackUnit`（`袋`、`箱`）：系统认识，只是价格不能按它算（U24）。
 *   这时要说的是「填表的时候，写的是按「袋」记」——人就知道接下来那一格要填的是
 *   「1 袋 = 多少克」，而不是从头猜一个单位（用户 2026-12-17 第 3 条原话）。
 */
const paperPackUnit = ref('')
const newBaseUnitLabel = computed(() => unitDisplayLabel(unitCatalog.value, newBaseUnit.value))
/**
 * 「填表的时候，写的是按「袋」记。」——用户 2026-12-17 第 3 条逐字点的那句话。
 *
 * ⚠️ **只在入库前这一页出现**。食材库自己新建食材时没有单据，没有「填表的时候」
 * 这回事，所以 `IngredientForm` 不传 `hint`（这也是 `hint` 由调用方给而不是
 * `UnitPicker` 自己编的原因）。
 */
const paperPackHint = computed(() => paperPackUnit.value
  ? `填表的时候，写的是按「${unitLabel(unitCatalog.value, paperPackUnit.value)}」记。`
  : null)

const entries = computed(() => intake.value?.entries ?? [])
const readyCount = computed(() => intake.value?.ready_line_count ?? 0)
type ReadyLine = FoodItemIntake['ready_lines'][number]
function packLinesFor(entry: FoodItemIntakeEntry): ReadyLine[] {
  return (intake.value?.ready_lines ?? []).filter(line =>
    !line.pack_spec_decision && entry.line_ids.includes(line.line_id))
}
function needsPackDecision(entry: FoodItemIntakeEntry): boolean {
  return packLinesFor(entry).some(line => pendingPackLines.value[line.line_id])
}

const chosenCategory = computed(() =>
  categories.value.find((item) => item.id === newCategoryId.value) ?? null)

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
  linePackDecisions.value = {}
  pendingPackLines.value = {}
  unitEditorFor.value = null
  newlyCreatedFor.value = {}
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

function setEntryError(entry: FoodItemIntakeEntry, message: string) {
  entryErrors.value = { ...entryErrors.value, [entry.description_normalized]: message }
}

function clearEntryError(entry: FoodItemIntakeEntry) {
  if (!entryErrors.value[entry.description_normalized]) return
  const rest = { ...entryErrors.value }
  delete rest[entry.description_normalized]
  entryErrors.value = rest
}

/** 只有「建一个新食材」那张表单会调它，所以读不到分类时话写在那张表单里。 */
async function loadCategories() {
  if (categories.value.length) return
  try {
    categories.value = (await getCategories()).items
  } catch (reason) { createError.value = errorMessage(reason) }
}

async function loadUnits() {
  if (unitCatalog.value) return
  unitsError.value = ''
  try {
    const catalog = await loadUnitCatalog()
    unitCatalog.value = catalog
    unitGroups.value = catalog.dimensions
    packagingUnits.value = catalog.packaging_units
  } catch (reason) { unitsError.value = errorMessage(reason) }
}

/** 「重试读单位」要真的重读，所以先把共享缓存丢掉。 */
function retryUnits() {
  resetUnitCatalog()
  unitCatalog.value = null
  unitGroups.value = []
  void loadUnits()
}

/**
 * 目录里认得这个写法吗？认得就返回目录里的那个 token。
 *
 * ⚠️ **要比的是 `aliases`，不只是 token**（U21）。原件上写的是「箱」，而 token 是
 * `case`——只比 token 的话中文写法一个都对不上，这一格永远空着，而那正是 U19
 * 验收时留下的尾巴：规则放开了，界面却仍然填不上。别名由服务端给，所以「什么写法
 * 算同一个单位」不会在前端长出第二份定义。
 */
function catalogUnit(raw: string | null | undefined): string | null {
  const text = (raw ?? '').trim().toLowerCase().replace(/[.。]+$/, '')
  if (!text) return null
  for (const group of unitGroups.value) {
    const hit = group.units.find((item) =>
      item.unit.toLowerCase() === text
      || (item.aliases ?? []).some((alias) => alias.toLowerCase() === text))
    if (hit) return hit.unit
  }
  return null
}

async function applyAssignment(entry: FoodItemIntakeEntry, foodItemId: number, name: string) {
  intake.value = await assignFoodItemIntake(
    target.value, entry.description_normalized, foodItemId)
  selectedFoodItems.value = {
    ...selectedFoodItems.value,
    [entry.description_normalized]: { id: foodItemId, name }
  }
  for (const lineId of entry.line_ids) {
    delete linePackDecisions.value[lineId]
    delete pendingPackLines.value[lineId]
  }
  unitEditorFor.value = null
  delete newlyCreatedFor.value[entry.description_normalized]
  actionNote.value = ''
  creatingFor.value = null
  createError.value = ''
  clearEntryError(entry)
}

async function assign(entry: FoodItemIntakeEntry, foodItemId: number, name: string): Promise<boolean> {
  if (busy.value) return false
  if (isSelected(entry, foodItemId)) return true
  busy.value = true
  clearEntryError(entry)
  try {
    await applyAssignment(entry, foodItemId, name)
    return true
  } catch (reason) {
    setEntryError(entry, errorMessage(reason))
    return false
  } finally { busy.value = false }
}

async function unassign(entry: FoodItemIntakeEntry) {
  if (busy.value || !selectedFoodItems.value[entry.description_normalized]) return
  busy.value = true
  clearEntryError(entry)
  try {
    intake.value = await unassignFoodItemIntake(target.value, entry.description_normalized)
    const remaining = { ...selectedFoodItems.value }
    delete remaining[entry.description_normalized]
    selectedFoodItems.value = remaining
    unitEditorFor.value = null
    for (const lineId of entry.line_ids) {
      delete linePackDecisions.value[lineId]
      delete pendingPackLines.value[lineId]
    }
    actionNote.value = ''
  } catch (reason) {
    setEntryError(entry, errorMessage(reason))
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
  createError.value = ''
  createPackDecision.value = null
  createPackPending.value = Boolean(entry.purchase_unit)
  // 模型读出来的描述**只当预填用**（U03）：R01 那种「本邨枯萍某邨3斗」让人改文字
  // 没意义，他也不知道该打什么；真正的动作是选择已有候选，或者在这里起个名字。
  newName.value = entry.suggested_name || entry.description
  newNameZh.value = entry.suggested_name_zh || ''
  newCategoryId.value = null
  newBaseUnit.value = ''
  droppedUnit.value = ''
  paperPackUnit.value = ''
  closeMenu()
  void loadCategories()
  // 单位目录回来之后才知道原件上那个单位能不能用，所以预填排在它后面。
  void loadUnits().then(() => applyUnitPrefill(entry))
}

/**
 * 原件上的采购单位**只有对得上单位目录才预填**（2026-12-07）。
 *
 * ⚠️ 原先对不上的那一大类是「箱」「case」这种包装单位，而它们**必然**被服务端
 * 拒绝，照抄过来等于让表单带着一个保证存不进去的值开场。**U21 之后它们对得上了**
 * （归一成 `case` / `bottle`），所以这条路现在走的是预填那一支——原件写「20 箱」，
 * 这一格就是 `case`，人一下都不用改。
 *
 * 留空那一支只剩真正认不出来的写法（`件/2`）：那时把「原件上写的是什么、为什么
 * 用不了」说在那一格旁边，否则人只会觉得这一格自己空了。
 */
function applyUnitPrefill(entry: FoodItemIntakeEntry) {
  if (creatingFor.value !== entry.description_normalized) return
  const raw = (entry.purchase_unit ?? '').trim()
  const known = catalogUnit(raw)
  // ⚠️ **认得出来还不够，还得能当基础单位**（U24，2026-12-17）。
  // U21 期间「箱」对得上就直接预填进这一格，于是建出来的是一条按箱计价的食材。
  // 现在这一格只收能比较的单位，箱 / 袋 / 瓶归到 `paperPackUnit`，由那句提示带出。
  const usable = canBeBaseUnit(unitCatalog.value, known)
  newBaseUnit.value = usable ? (known as string) : ''
  paperPackUnit.value = known && !usable ? known : ''
  droppedUnit.value = known || !raw ? '' : raw
}

function closeCreate() {
  creatingFor.value = null
  createError.value = ''
  closeMenu()
}

/** 「建一个新食材」现在是个开关：面板从它底下长出来，再点一下收回去。 */
function toggleCreate(entry: FoodItemIntakeEntry) {
  if (creatingFor.value === entry.description_normalized) closeCreate()
  else openCreate(entry)
}

async function toggleUnitEditor(entry: FoodItemIntakeEntry) {
  const key = entry.description_normalized
  if (unitEditorFor.value === key) { unitEditorFor.value = null; return }
  const selected = selectedFoodItems.value[key]
  if (!selected) return
  unitEditorFor.value = key
  unitEditItem.value = null
  unitEditValue.value = ''
  unitEditError.value = ''
  void loadUnits()
  try {
    const item = await getFoodItem(selected.id)
    if (unitEditorFor.value !== key) return
    unitEditItem.value = item
    unitEditValue.value = item.base_unit
  } catch (reason) { unitEditError.value = errorMessage(reason) }
}

async function saveUnit(entry: FoodItemIntakeEntry) {
  if (!unitEditItem.value || !unitEditValue.value || unitSaving.value) return
  const key = entry.description_normalized
  unitSaving.value = true
  unitEditError.value = ''
  try {
    unitEditItem.value = await updateFoodItem(unitEditItem.value.id, { base_unit: unitEditValue.value })
    intake.value = await getFoodItemIntake(target.value)
    for (const lineId of entry.line_ids) {
      delete linePackDecisions.value[lineId]
      delete pendingPackLines.value[lineId]
    }
    actionNote.value = `已将「${selectedFoodItems.value[key]?.name || unitEditItem.value.name}」的计价单位改为${unitDisplayLabel(unitCatalog.value, unitEditValue.value)}。`
  } catch (reason) { unitEditError.value = errorMessage(reason) }
  finally { unitSaving.value = false }
}

function closeMenu() {
  openMenu.value = null
  creatingCategory.value = false
  categoryError.value = ''
}

function toggleMenu(menu: 'category') {
  if (openMenu.value === menu) closeMenu()
  else {
    closeMenu()
    openMenu.value = menu
  }
}

function chooseCategory(item: Category) {
  newCategoryId.value = item.id
  closeMenu()
}

function chooseUnit(unit: string) {
  newBaseUnit.value = unit
  // 人自己挑过之后，「原件那个写法用不了」这句话就说完了，不再占地方。
  droppedUnit.value = ''
}

function startCategoryCreate() {
  creatingCategory.value = true
  categoryError.value = ''
  newCategoryName.value = ''
  newCategoryKind.value = 'food'
}

/**
 * 当场建一个分类，建完直接选上（2026-12-07，用户要求）。
 *
 * ⚠️ **类型必须人选一次**，不能默认成「食材」了事：周报把食材和杂货分开统计，
 * 一条清洁用品记成食材，食材小计就悄悄偏高，而且事后没人看得出是哪一条弄的。
 * 这是这个小表单上唯一一个不能替人做的决定，所以它和名称并排摆着。
 */
async function createAndChooseCategory() {
  if (categoryBusy.value) return
  const name = newCategoryName.value.trim()
  if (!name) {
    categoryError.value = '请先填分类名称。'
    return
  }
  categoryBusy.value = true
  categoryError.value = ''
  try {
    const created = await createCategory({
      name, name_zh: null, kind: newCategoryKind.value
    })
    categories.value = [...categories.value, created]
    newCategoryId.value = created.id
    closeMenu()
  } catch (reason) {
    categoryError.value = errorMessage(reason)
  } finally { categoryBusy.value = false }
}

// 点到下拉外面 / 按 Esc 就收起来。⚠️ 用 `mousedown` 的捕获阶段而不是 `click`：
// 选项上的 `click` 要先能到达它自己的处理函数，而捕获阶段的判断是「点的是不是
// 自己人」，不是「点的是不是选项」，所以两者不冲突。
function onDocumentPointer(event: Event) {
  const node = event.target as HTMLElement | null
  if (node && typeof node.closest === 'function' && node.closest('.anchored-select')) return
  closeMenu()
}

function onDocumentKey(event: Event) {
  if ((event as KeyboardEvent).key === 'Escape') closeMenu()
}

function watchOutside(listen: boolean) {
  if (typeof document === 'undefined') return
  const bind = listen ? document.addEventListener : document.removeEventListener
  bind.call(document, 'mousedown', onDocumentPointer, true)
  bind.call(document, 'keydown', onDocumentKey, true)
}

watch(() => openMenu.value !== null, watchOutside)
onUnmounted(() => watchOutside(false))

async function createAndAssign(entry: FoodItemIntakeEntry) {
  if (busy.value) return
  if (!newName.value.trim() || newCategoryId.value === null || !newBaseUnit.value.trim()) {
    createError.value = '新建食材要填名称、分类，还要挑一下价格按什么单位算。'
    return
  }
  // 这两句引的是 `PackSpecConfirm` 上那个按钮名，所以「不知道，稍后补」一个字不动。
  if (createPackPending.value) { createError.value = '请先说一下一箱里有多少，或者点「不知道，稍后补」。'; return }
  busy.value = true
  createError.value = ''
  try {
    const updated = await createAndAssignFoodItemIntake(target.value, entry.description_normalized, {
      name: newName.value.trim(),
      name_zh: newNameZh.value.trim() || null,
      category_id: newCategoryId.value,
      base_unit: newBaseUnit.value.trim(),
      specification: null
    }, createPackDecision.value ? { ...createPackDecision.value, source_name: entry.source_name } : null)
    intake.value = updated
    const selected = updated.selected_entries.find(row => row.description_normalized === entry.description_normalized)?.food_item
    if (selected) selectedFoodItems.value = {
      ...selectedFoodItems.value,
      [entry.description_normalized]: { id: selected.id, name: selected.name_zh || selected.name }
    }
    if (selected) newlyCreatedFor.value[entry.description_normalized] = selected.id
    creatingFor.value = null
    createError.value = ''
  } catch (reason) {
    createError.value = errorMessage(reason)
  } finally { busy.value = false }
}

async function book() {
  if (busy.value || readyCount.value === 0) return
  if (Object.values(pendingPackLines.value).some(Boolean)) {
    const entry = displayedEntries.value.find(row => needsPackDecision(row))
    if (entry && unitEditorFor.value !== entry.description_normalized) void toggleUnitEditor(entry)
    bookError.value = entry
      ? '还有商品的包装规格待确认。请在对应商品下展开「更改已选定食材单位」，填好规格或点「不知道，稍后补」。'
      : '还有商品的包装规格待确认。请在对应商品下填好规格，或点「不知道，稍后补」。'
    return
  }
  busy.value = true
  bookError.value = ''
  const bookingLines = intake.value?.ready_lines ?? []
  try {
    const outcome = await bookFoodItemIntake(target.value, false, linePackDecisions.value)
    intake.value = outcome.intake
    for (const row of outcome.results.filter(row => row.ok)) {
      delete linePackDecisions.value[row.line_id]
      delete pendingPackLines.value[row.line_id]
    }
    actionNote.value = outcome.failed
      ? `已入库 ${outcome.booked} 行，${outcome.failed} 行没能入库，请看下面的提示。`
      : `已入库 ${outcome.booked} 行。`
    if (outcome.failed) {
      bookError.value = outcome.results
        .filter((row) => !row.ok)
        .map((row) => row.error?.message ?? '这一行暂时入不了库。')
        .join('；')
    }
    savedPrices.value = []
    const foodByLine = new Map(bookingLines.map(line => [line.line_id, line.food_item_id]))
    const bookedByFood = new Map<number, Set<number>>()
    for (const row of outcome.results) {
      const foodId = foodByLine.get(row.line_id)
      if (!row.ok || !row.purchase_id || !foodId) continue
      if (!bookedByFood.has(foodId)) bookedByFood.set(foodId, new Set())
      bookedByFood.get(foodId)!.add(row.purchase_id)
    }
    for (const [foodId, remaining] of bookedByFood) {
      try {
        let offset = 0
        while (remaining.size) {
          const history = await getPriceHistory(foodId, null, offset)
          for (const row of history.items) {
            if (!remaining.delete(row.purchase.id)) continue
            const conversion = row.conversion
            savedPrices.value.push(conversion.normalized_unit_price !== null
              ? `${row.purchase.quantity} ${row.purchase.purchase_unit} · ${row.purchase.currency} ${conversion.normalized_unit_price}/${conversion.base_unit}`
              : conversion.status === 'pending_pack_spec'
                ? `${row.purchase.quantity} ${row.purchase.purchase_unit} · 原始价格已保存，内容量待补`
                : `${row.purchase.quantity} ${row.purchase.purchase_unit} · 原始价格已保存，暂不能按 ${conversion.base_unit} 比价`)
          }
          offset += history.items.length
          if (!history.items.length || offset >= history.total) break
        }
        if (remaining.size) savedPrices.value.push('已入库，部分价格摘要未查到；请到价格历史查看。')
      } catch { savedPrices.value.push('已入库，价格摘要暂时读取失败；请到价格历史重试。') }
    }
    if (!outcome.failed) {
      emit('booked', {
        booked: outcome.booked,
        waiting: outcome.intake.needs_food_item_line_count,
        priceSummary: savedPrices.value.join('；')
      })
    }
  } catch (reason) {
    bookError.value = errorMessage(reason)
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

        <button v-if="selectedFoodItems[entry.description_normalized] && !hasListedSelection(entry)"
          class="ui-button candidate-button selected" aria-pressed="true" :disabled="busy"
          @click="unassign(entry)">
          ✓ 已选定 · {{ selectedFoodItems[entry.description_normalized].name }}
        </button>

        <view class="selection-tools">
          <text v-if="selectedFoodItems[entry.description_normalized] && needsPackDecision(entry) && unitEditorFor !== entry.description_normalized"
            class="pack-attention" role="status">这件商品还要确认包装规格。</text>
          <view class="tool-buttons">
            <button v-if="selectedFoodItems[entry.description_normalized] && newlyCreatedFor[entry.description_normalized] !== selectedFoodItems[entry.description_normalized].id"
              class="ui-button secondary unit-edit-toggle" :disabled="busy || unitSaving"
              :aria-expanded="unitEditorFor === entry.description_normalized" @click="toggleUnitEditor(entry)">
              更改已选定食材单位 <text aria-hidden="true">{{ unitEditorFor === entry.description_normalized ? '▲' : '▼' }}</text>
            </button>
            <button class="ui-button secondary browse-button" :disabled="busy" @click="pickingFor = entry">
              查看其他已创建食材
            </button>
          </view>
        </view>

        <!-- 选不上 / 取消不掉时，话就写在刚点过的那几个按钮下面（2026-12-16）。 -->
        <text v-if="entryErrors[entry.description_normalized]" class="field-error" role="alert">
          {{ entryErrors[entry.description_normalized] }}
        </text>

        <view v-if="selectedFoodItems[entry.description_normalized] && newlyCreatedFor[entry.description_normalized] !== selectedFoodItems[entry.description_normalized].id"
          v-show="unitEditorFor === entry.description_normalized" class="unit-edit-panel">
          <text class="unit-edit-hint">修改的是食材库中「{{ selectedFoodItems[entry.description_normalized].name }}」的计价单位，会影响这条食材的价格比较；已入库的原始采购记录不变。</text>
          <text v-if="unitEditorFor === entry.description_normalized && !unitEditItem && !unitEditError" class="muted">正在读取食材…</text>
          <view v-if="unitEditorFor === entry.description_normalized && unitEditItem" class="field">
            <text class="field-label">价格按什么单位算</text>
            <UnitPicker :model-value="unitEditValue" :catalog="unitCatalog" label="价格按什么单位算"
              :only-base-units="true" :loading="!unitCatalog && !unitsError" :failure="unitsError || null"
              @update:model-value="unitEditValue = $event" @retry="retryUnits" />
            <button class="ui-button save-unit" :disabled="unitSaving || unitEditValue === unitEditItem.base_unit"
              @click="saveUnit(entry)">{{ unitSaving ? '保存中…' : '保存计价单位' }}</button>
          </view>
          <text v-if="unitEditorFor === entry.description_normalized && unitEditError" class="field-error" role="alert">{{ unitEditError }}</text>
          <view v-for="line in packLinesFor(entry)" :key="line.line_id" class="line-pack">
            <text class="line-pack-title">{{ line.source_name || '这笔采购' }} · 包装规格</text>
            <PackSpecConfirm :purchase-unit="line.purchase_unit" :food-item-id="line.food_item_id"
              :base-unit="line.base_unit" :description="line.description" :source-name="line.source_name"
              :ready="true" @decision="value => { if (value) linePackDecisions[line.line_id] = value; else delete linePackDecisions[line.line_id] }"
              @pending="value => pendingPackLines[line.line_id] = value" />
          </view>
        </view>

        <!--
          ⚠️ **这一摞表单要看得出是从哪个按钮底下长出来的**（2026-12-07，用户要求）。
          原先「建一个新食材」是一个孤零零的按钮，点下去底下接着出现一条分隔线和
          四个格子——和上面的候选、「查看其他已创建食材」挤在同一张卡里，谁也不知道
          这摞格子属于谁。现在按钮和表单包在同一个框里：展开时按钮变成这个框的标题
          （实心绿、带 ▲），表单紧挨着它、同一道边框里，所以「这是刚才那一下的结果」
          不用猜。
        -->
        <view class="create-block" :class="{ open: creatingFor === entry.description_normalized }">
          <button class="ui-button secondary create-toggle" :disabled="busy"
            :aria-expanded="creatingFor === entry.description_normalized"
            @click="toggleCreate(entry)">
            <text>建一个新食材</text>
            <text class="create-caret" aria-hidden="true">{{ creatingFor === entry.description_normalized ? '▲' : '▼' }}</text>
          </button>

          <view v-if="creatingFor === entry.description_normalized" class="create-form">
            <text class="create-hint">建好之后直接挂到「{{ entry.description || '这一句描述' }}」上。</text>
            <view class="field">
              <text class="field-label">名称</text>
              <input v-model="newName" class="ui-input" aria-label="食材名称" />
            </view>
            <view class="field">
              <text class="field-label">中文名（可不填）</text>
              <input v-model="newNameZh" class="ui-input" aria-label="食材中文名" />
            </view>
            <!--
              ⚠️ 分类**不用 `<picker>`**（2026-12-07，用户要求）：那东西在 H5 上盖住整屏，
              人正要给「响铃卷」选分类，而「响铃卷」四个字被遮掉了。这里贴着格子往下展开。
            -->
            <view class="field anchored-select category-select">
              <text class="field-label">分类</text>
              <button class="ui-input select-face" :class="{ open: openMenu === 'category' }"
                aria-haspopup="listbox" :aria-expanded="openMenu === 'category'" aria-label="分类"
                @click="toggleMenu('category')">
                <text :class="{ 'select-placeholder': !chosenCategory }">
                  {{ chosenCategory ? (chosenCategory.name_zh || chosenCategory.name) : '请选择分类' }}
                </text>
                <text class="select-caret" aria-hidden="true">{{ openMenu === 'category' ? '▲' : '▼' }}</text>
              </button>

              <view v-if="openMenu === 'category'" class="select-menu">
                <scroll-view class="select-list" scroll-y>
                  <button v-for="item in categories" :key="item.id" class="select-option"
                    :class="{ chosen: item.id === newCategoryId }"
                    :aria-pressed="item.id === newCategoryId"
                    @click="chooseCategory(item)">
                    <text>{{ item.name_zh || item.name }}</text>
                    <!-- 只给杂货打标：食材是这张单上的常态，给常态打标只是噪声，
                         而把清洁用品当成食材选进去是会算错周报的那一种错。 -->
                    <text v-if="item.kind === 'supplies'" class="select-kind">杂货</text>
                  </button>
                  <text v-if="!categories.length" class="select-empty">还没有任何分类，先在下面建一个。</text>
                </scroll-view>

                <!-- 当场建分类（2026-12-07，用户要求）：没有这一下，碰到一个
                     现有分类装不下的商品，人就得离开这一页去分类管理里建，
                     回来之后这张表单填的东西全没了。 -->
                <view class="select-foot">
                  <button v-if="!creatingCategory" class="ui-button ghost select-new" @click="startCategoryCreate">
                    ＋ 新建一个分类
                  </button>
                  <view v-else class="new-category">
                    <input v-model="newCategoryName" class="ui-input" aria-label="新分类名称" placeholder="分类名称" />
                    <view class="kind-row">
                      <text class="field-label">这一类算</text>
                      <button v-for="kind in KINDS" :key="kind" class="ui-button secondary kind-button"
                        :class="{ selected: newCategoryKind === kind }" :aria-pressed="newCategoryKind === kind"
                        @click="newCategoryKind = kind">{{ KIND_LABELS[kind] }}</button>
                    </view>
                    <text class="muted small">周报把食材和杂货分开统计，选错了那边的小计就不对。</text>
                    <text v-if="categoryError" class="field-error" role="alert">{{ categoryError }}</text>
                    <view class="entry-actions">
                      <button class="ui-button" :disabled="categoryBusy" @click="createAndChooseCategory">
                        {{ categoryBusy ? '正在建…' : '建好并选上' }}
                      </button>
                      <button class="ui-button ghost" :disabled="categoryBusy" @click="creatingCategory = false">取消</button>
                    </view>
                  </view>
                </view>
              </view>
            </view>
            <!--
              ⚠️ 这一格**从目录里选，不让人手打**（2026-12-07）。原先这里是个自由
              输入框，还拿原件上的采购单位预填——原件写「箱」，表单就带着「箱」开场，
              而当时服务端**必然**拒绝它，等于摆了一个怎么点都不动的按钮。
              ⚠️ **2026-12-17（第 7 次网页端 UX）改了三件事**：
              ① 标签从「基础单位」改成「价格按什么单位算」（用户拍板：描述，不另起
                 名字；食材库那张表单同步改）。「基础单位」是系统词，第 5 次就点出来过。
              ② 220px 高的纵向滚动列表换成分组按钮网格（`UnitPicker.vue`），一屏看完。
              ③ **箱 / 袋 / 瓶这一组从这一格撤掉**（U24，推翻 U21）。单据上写「袋」时
                 不再预填进这一格，改成在上面说一句「填表的时候，写的是按「袋」记」
                 ——人接着就知道下面那一格要填的是「1 袋 = 多少克」。
            -->
            <view class="field unit-select">
              <text class="field-label">价格按什么单位算</text>
              <text class="muted unit-help">选了什么，这个食材的价格就按什么比。按箱 / 袋 / 瓶买的货也选这里的单位——一箱里有多少，下面那一格填。</text>
              <UnitPicker :model-value="newBaseUnit" :catalog="unitCatalog"
                label="价格按什么单位算" :raw-text="entry.purchase_unit"
                :raw-token="droppedUnit ? null : newBaseUnit"
                :only-base-units="true" :hint="paperPackHint"
                :loading="!unitCatalog && !unitsError" :failure="unitsError || null"
                @update:model-value="chooseUnit" @retry="retryUnits" />
              <text v-if="newBaseUnit" class="unit-chosen" role="status">已选：{{ newBaseUnitLabel }}</text>
            </view>
            <PackSpecConfirm v-if="entry.purchase_unit" :purchase-unit="entry.purchase_unit"
              :base-unit="newBaseUnit" :description="entry.description" :source-name="entry.source_name"
              :ready="true" @decision="createPackDecision = $event" @pending="createPackPending = $event" />
            <view class="entry-actions">
              <button class="ui-button" :disabled="busy" @click="createAndAssign(entry)">新建并使用</button>
              <button class="ui-button ghost" :disabled="busy" @click="closeCreate">取消</button>
            </view>
            <!--
              ⚠️ 这一下存不下去，话要说在**这里**，不是页顶（2026-12-07）：表单展开之后
              按钮在屏幕中间，页顶早滚出视口了，人点下去什么都看不见，会当成已经建好。
            -->
            <text v-if="createError" class="field-error" role="alert">{{ createError }}</text>
          </view>
        </view>

      </view>

      <view v-for="line in standalonePackLines" v-show="pendingPackLines[line.line_id] || linePackDecisions[line.line_id]"
        :key="line.line_id" class="ui-card entry standalone-pack">
        <text class="entry-name">{{ line.description || '这件商品' }}</text>
        <text class="muted">{{ line.source_name || '这笔采购' }} · 请确认包装规格</text>
        <PackSpecConfirm :purchase-unit="line.purchase_unit" :food-item-id="line.food_item_id"
            :base-unit="line.base_unit" :description="line.description" :source-name="line.source_name"
            :ready="true" @decision="value => { if (value) linePackDecisions[line.line_id] = value; else delete linePackDecisions[line.line_id] }"
            @pending="value => pendingPackLines[line.line_id] = value" />
      </view>

      <!-- ⚠️ 这一页不阻断：按钮上写的是**可以入库的行数**，不是「完成」。 -->
      <view class="ui-card book">
        <text v-for="(line, index) in savedPrices" :key="index" class="history-note" role="status">{{ line }}</text>
        <text v-if="bookError" class="field-error" role="alert">{{ bookError }}</text>
        <button class="ui-button book-all" :disabled="busy || readyCount === 0" @click="book">
          {{ readyCount ? `入库这 ${readyCount} 行` : '没有可以入库的行' }}
        </button>
      </view>
    </template>

    <view v-if="pickingFor" class="picker-overlay" @click.self="pickingFor = null">
      <view class="ui-card picker-dialog" role="dialog" aria-modal="true" aria-label="查看其他已创建食材">
        <IngredientPicker mode="library" @select="chooseFromPicker" @close="pickingFor = null" />
        <text v-if="entryErrors[pickingFor.description_normalized]" class="field-error" role="alert">
          {{ entryErrors[pickingFor.description_normalized] }}
        </text>
      </view>
    </view>
  </view>
</template>

<style scoped>
.intake-page { display: flex; flex-direction: column; gap: 16px; padding: 24px; }
.page-head { display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap; }
.page-title { font-size: 20px; font-weight: 600; }
.back-link { min-height: 44px; margin: 0; background: none; border: 0; padding: 10px 12px; color: var(--green); font-size: 16px; }
.state-card { display: flex; flex-direction: column; gap: 10px; padding: 16px; }
.summary { display: flex; flex-direction: column; gap: 6px; padding: 16px 20px; }
.summary-title { font-size: 17px; font-weight: 600; }
.entry { display: flex; flex-direction: column; gap: 12px; padding: 20px; }
.entry-head { display: flex; flex-direction: column; gap: 4px; }
.entry-name { font-size: 16px; font-weight: 600; overflow-wrap: anywhere; }
.prefilled { display: flex; flex-direction: column; gap: 6px; padding: 10px;
  border: 1px solid var(--line); border-radius: 8px; }
.prefilled-name { font-size: 15px; }
.candidates { display: flex; min-width: 0; flex-direction: column; gap: 6px; }
.candidate-button { width: 100%; }
.candidate-count { margin-left: 4px; font-size: 14px; }
.ui-button.selected { border-color: var(--green-dark); background: var(--green-dark); color: #fff; }
.ui-button.selected .candidate-count { color: #e4f1e8; }
.selection-tools { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.tool-buttons { display: flex; justify-content: flex-end; gap: 10px; flex-wrap: wrap; margin-left: auto; }
.entry-actions { display: flex; gap: 10px; flex-wrap: wrap; }
.picker-overlay { position: fixed; inset: 0; z-index: 60; display: flex; align-items: center;
  justify-content: center; padding: 16px; background: var(--dialog-scrim); }
.picker-dialog { width: min(680px, 100%); max-height: 86vh; overflow: auto; padding: 20px; }
/* 「建一个新食材」和它展开出来的表单是**同一个框**：收起时就是一个按钮，
   展开时按钮变成这个框的标题，表单在同一道边框里紧跟着它。 */
.create-block { display: flex; flex-direction: column; align-items: flex-start; }
.create-block.open { align-self: stretch; align-items: stretch;
  border: 1px solid var(--green); border-radius: 8px; background: #f4f9f5; }
.create-toggle { gap: 8px; }
.create-caret { font-size: 14px; }
.create-block.open .create-toggle { justify-content: space-between;
  border-color: var(--green); border-radius: 7px 7px 0 0;
  background: var(--green); color: #fff; }
.create-form { display: flex; flex-direction: column; gap: 10px; padding: 14px; }
.create-hint { color: var(--muted); font-size: 15px; line-height: 1.55; overflow-wrap: anywhere; }
.field { display: flex; flex-direction: column; gap: 4px; }
.field-label { font-size: 14px; color: var(--muted); }

/* 分类 / 基础单位下拉：贴着那一格展开，不盖住页面。父级要 `position: relative`，
   而且这一路上**不许有 `overflow: hidden`**，否则菜单会被卡片裁掉。 */
.anchored-select { position: relative; }
.select-group { display: block; padding: 8px 12px 4px; color: var(--muted);
  font-size: 14px; font-weight: 650; }
.retry-units { min-height: 44px; margin-left: 6px; padding: 4px 10px; font-size: 15px; }
/* 单位那一格 2026-12-17 从浮层改成常驻网格，所以要自己的说明与回显样式。 */
.unit-help { font-size: 15px; line-height: 1.55; }
.unit-chosen { color: #176b4d; font-size: 15px; font-weight: 650; }
.select-face { display: flex; align-items: center; justify-content: space-between; gap: 8px;
  text-align: left; font: inherit; font-weight: 400; cursor: pointer; }
.select-face.open { border-color: var(--green); }
.select-placeholder { color: var(--muted); }
.select-caret { color: var(--muted); font-size: 14px; }
.select-menu { position: absolute; top: 100%; left: 0; right: 0; z-index: 40; margin-top: 4px;
  border: 1px solid var(--green); border-radius: 8px; background: var(--surface);
  box-shadow: 0 14px 34px rgb(23 59 46 / 18%); }
/* ⚠️ 列表压到 4 条左右就够：底下那条「＋ 新建一个分类」是这个菜单的半条命
   （没有它，碰到装不下的商品就得离开这一页），列表太长它就落到视野外面去了。 */
.select-list { max-height: 176px; }
.select-option { display: flex; align-items: center; justify-content: space-between; gap: 8px;
  width: 100%; min-height: 44px; margin: 0; padding: 10px 12px; border: 0;
  border-bottom: 1px solid var(--line); background: none; color: var(--ink);
  font: inherit; text-align: left; cursor: pointer; }
.select-option::after { border: 0; }
.select-option:active { background: #eef5f0; }
.select-option.chosen { background: #eef5f0; font-weight: 650; }
.select-kind { flex: none; padding: 2px 7px; border-radius: 5px;
  background: #eef2ff; color: #3730a3; font-size: 14px; }
.select-empty { display: block; padding: 12px; color: var(--muted); font-size: 15px; }
.select-foot { padding: 8px; border-top: 1px solid var(--line); background: #f8faf8;
  border-radius: 0 0 7px 7px; }
.select-new { width: 100%; justify-content: flex-start; }
.new-category { display: flex; flex-direction: column; gap: 8px; padding: 4px; }
.kind-row { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.kind-button { min-height: 44px; padding: 7px 14px; font-size: 15px; }
.book { display: flex; flex-direction: column; gap: 10px; padding: 20px; }
.book-all { align-self: flex-start; }
.unit-edit-toggle { gap: 10px; }
.unit-edit-panel { display: flex; flex-direction: column; gap: 14px; width: 100%; padding: 16px;
  border: 1px solid var(--line); border-radius: 8px; background: #f6faf6; }
.unit-edit-hint { color: var(--muted); font-size: 15px; line-height: 1.55; }
.save-unit { align-self: flex-start; margin-top: 10px; }
.pack-attention { color: var(--warning); font-size: 15px; font-weight: 650; }
.line-pack { display: flex; flex-direction: column; gap: 8px; padding-top: 14px; border-top: 1px solid var(--line); }
.line-pack-title { font-size: 16px; font-weight: 650; }
/* 2026-12-16：本页 14px 以下的字清零（原 11 处）。`.muted` 走到 15px、`.small`
   落在 14px，两档都在 PRODUCT.md 的硬下限之上，而且仍分得出主次——`.small` 原来
   是 13px，和 `.muted` 叠在一起用（class="muted small"），压到 14px 就不剩层级了。 */
.muted { color: var(--muted); font-size: 15px; line-height: 1.6; }
.small { font-size: 14px; }
.field-error { color: var(--error); font-size: 15px; line-height: 1.5; }
.history-note { padding: 12px; border-radius: 6px; background: #fff5e9; color: #704007;
  font-size: 15px; line-height: 1.55; }
@media (max-width: 600px) {
  .intake-page { padding: 16px; }
  .entry { padding: 16px; }
  .tool-buttons { width: 100%; }
  .tool-buttons .ui-button { flex: 1 1 100%; }
}
</style>
