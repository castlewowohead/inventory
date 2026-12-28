<script setup lang="ts">
/**
 * The draft form for one invoice line (F07).
 *
 * This is where the user turns what is printed or written on the paper into
 * stored values. The rules it exists to hold:
 *
 * - **A save carries `version`.** `_check_version` skips the check when the
 *   field is absent, so leaving it out would turn every save into a blind
 *   overwrite of whatever someone else stored meanwhile. A 409 re-reads the
 *   line and shows the two values side by side; this screen never picks one.
 * - **Only edited fields are sent.** The backend reads an absent key as "keep"
 *   and an explicit `null` as "set to unknown", so a full-form PATCH would push
 *   stale values over fresh ones even when the version still matched.
 * - **An empty cell stays empty.** The extraction leaves what it could not read
 *   as `null` on purpose, and `0` means a real thing here (a free line). The
 *   form shows which of the two each value is, and never converts between them.
 * - **改了一格、离开那一格就存**（2026-12-07）。没有「保存这一行」按钮，也不再
 *   等人换行才写：`saveCell()` 挂在每一格的失焦上，改过才发。⚠️ 同一时刻只许
 *   一个 PATCH 在飞（`queueSave()` 把它们串成一条链）——两次 PATCH 抢同一个
 *   `version`，第二次必然 409。
 * - **算术由服务端在每次 PATCH 里重算。** 这一页不做乘除（`lineDraft.ts` 第 1 条），
 *   所以「改完要重新算对不对」靠的是 PATCH 回来那一版的 `amount_check`：一格存下去
 *   就有新结论。存下去之前那块面板写的是**上一版**的数，所以它在这期间改口说
 *   「正在重新核对」，不摆一个已经不作数的结论。
 * - **`missing_fields` and `review_issues` are the server's words.** An issue
 *   blocks confirmation until the field it names is PATCHed — the backend drops
 *   it only then — so the form says which field clears which issue.
 * - **这一页只摆模型读得出来的格子**（2026-12-07）。商品名称 / 数量 / 单价 /
 *   金额 / 采购单位，加上这一行对单据头的覆盖值——全都是纸面上印着、识别能预填、
 *   人一眼能核对的东西。**「这句描述是哪个食材」不在其中**：它要人去想分类、
 *   去翻食材库，是另一类动作，而且同一句描述在几张单上只该做一次。它整张单据
 *   在最后那一下统一问（`FoodItemIntakePage`），所以 `food_item_id` 既不出现在
 *   表单里，也不出现在这里的 `missing_fields` 红字里。
 *
 * Completing the invoice is F09. An already
 * confirmed line is read-only here, because the backend refuses to PATCH it:
 * its numbers are in the purchase history, and editing the draft in place would
 * leave the two telling different stories.
 */
import { computed, nextTick, onUnmounted, ref, watch } from 'vue'
import {
  ApiError, deleteInvoiceLine, errorMessage,
  getInvoice, unconfirmInvoiceLine, updateInvoiceLine, userMessage,
  type Invoice, type InvoiceLine, type PriceUnits
} from '../../shared/api'
import UnitPicker from '../ingredients/UnitPicker.vue'
import { isCatalogUnit, loadUnitCatalog, resetUnitCatalog, unitLabel } from '../ingredients/unitCatalog'
import { registerLeaveGuard } from '../../shared/platform/leaveGuard'
import { suggestedValue } from './evidence'
import DateFieldInput from './DateFieldInput.vue'
import { displayName, locale, t } from '../../shared/i18n'
import {
  changedFields, draftOf, FIELD_LABEL, fieldLabel, ISSUE_FIELDS, issuesByField, missingLabel,
  patchBody, plainAmount, validateDraft,
  type DraftField, type LineDraft
} from './lineDraft'

const props = defineProps<{
  invoice: Invoice
  line: InvoiceLine
  /** 人已经点过「原件上就是这个数」。父组件记着，这里只用来换一句话。 */
  mismatchAccepted?: boolean
}>()

const emit = defineEmits<{
  /** The server's new version of this line; the parent replaces its copy. */
  applied: [line: InvoiceLine]
  stored: [invoice: Invoice, advance: boolean]
  /** Re-read the whole invoice (line added or deleted changes the counts). */
  reload: []
  /**
   * 「确认此行」：这一行存好了，**没有入库**，请把人送到下一条还要填的行。
   * 入库是整张单据最后那一下的事（2026-12-07）。
   */
  lineDone: [lineId: number]
  collapse: [lineId: number]
  /**
   * 人点了「原件上就是这个数」：这一行的 数量 × 单价 和金额对不上，但纸面如此。
   * ⚠️ 只记在页面上，**不落库**——它与原来逐行「仍按纸面金额入库」是同一个东西，
   * 只是那一下挪到了整页入库。刷新页面会再问一次，这是故意的：没有人点过的
   * 那一下，服务端的 `create_purchase` 就该继续拦着。
   */
  acceptMismatch: [lineId: number]
}>()

const CURRENCIES = ['', 'USD', 'CNY']
const MONEY_FIELDS = ['quantity', 'unit_price', 'line_amount'] as const

const draft = ref<LineDraft>(draftOf(props.line))
const fieldErrors = ref<Partial<Record<DraftField, string>>>({})
const saving = ref(false)
const saveError = ref('')
const savedNote = ref('')
const undoDraft = ref<LineDraft | null>(null)
let undoing = false
const showOverrides = ref(false)
const deleting = ref(false)
const actionBusy = ref(false)
const actionError = ref('')
const actionNote = ref('')
/** The draft as it stood when a 409 came back, kept for the comparison panel. */
const conflict = ref<{ mine: LineDraft } | null>(null)

/**
 * 这一行的 `数量 × 单价 ≈ 金额` 对不对得上——**服务端算的**（`RowAmountCheck`）。
 *
 * ⚠️ 2026-12-07 之前这块面板只在**点了入库被服务端拒绝之后**才出现，于是
 * 「这一行算错了」要等到最后才说；入库收口到整张单据之后更糟——一张单填完了
 * 才告诉你第 3 行有问题。现在它是**填的时候就在那儿**的一句话，算术每次读
 * 单据本来就算过（`_released_cells` 用的是同一个乘法）。
 * ⚠️ `unknown` 是「还有格子空着，算不了」，**不说它对**。
 */
const amountCheck = computed(() => props.line.amount_check)
const amountMismatch = computed(() => amountCheck.value?.status === 'mismatch')

const readOnly = computed(() => props.line.status === 'confirmed' || props.invoice.status === 'voided' || props.invoice.status === 'completed')
const changed = computed(() => changedFields(draft.value, props.line))
const dirty = computed(() => changed.value.length > 0)

/**
 * 服务端那条算术结论**还说不说得上话**（2026-12-07）。
 *
 * 三个数里有一个改了还没存下去，或者这一刻正在存，`amount_check` 算的就还是上一版
 * 的数。那时候面板上那句「数量 × 单价 = 950.00，而金额填的是 190.00」已经不是人眼前
 * 的东西了——人刚把 40 改成 8，页面却还在拿 40 跟他说话。
 *
 * ⚠️ 这里**不自己算一遍**顶上。前端的契约是数值全程是字符串、不做乘除
 * （`lineDraft.ts` 第 1 条），在这里破例等于把那条契约破在最容易出错的地方：
 * 这一格可能是 `1.` 这种还没打完的半截数。所以这期间只说「正在重新核对」，
 * 新结论等 PATCH 回来那一版。
 */
const moneyDirty = computed(() => changed.value.some(
  (name) => (MONEY_FIELDS as readonly string[]).includes(name)))
const recheckingAmount = computed(() => moneyDirty.value || saving.value)
const issues = computed(() => issuesByField(props.line.review_issues ?? []))
/** Issues whose field has no input of its own here; they get their own block so
 *  nothing the backend recorded is dropped on the floor. */
const generalIssues = computed(() => (props.line.review_issues ?? []).filter(
  (issue) => !(typeof issue.field === 'string' && ISSUE_FIELDS.has(issue.field))))
// ⚠️ `food_item_id` **永远不在这一页上说**（2026-12-07）：这一页只摆模型读得出来
// 的格子，「这句描述是哪个食材」整张单据在最后那一下统一问一次（`FoodItemIntakePage`）。
// 把它留在 `missing_fields` 里会在这里写出一条人在这一页上无从处理的红字。
const missing = computed(() => (props.line.missing_fields ?? []).filter(
  (name) => name !== 'food_item_id'))
/** Hand-added lines have no `raw_fields`; only those may be deleted. */
const handAdded = computed(() => Object.keys(props.line.raw_fields ?? {}).length === 0)
const hasConsensusPrefill = computed(() => {
  const fields = props.line.raw_fields?.fields
  return Boolean(fields && typeof fields === 'object' && Object.values(fields).some(
    (entry) => entry && typeof entry === 'object'
      && (entry as Record<string, unknown>).agreement === '多模型一致'
  ))
})
const serverDraft = computed(() => draftOf(props.line))
const dismissed = ref<Set<DraftField>>(new Set())
const activeCandidate = ref<DraftField | null>(null)
const focusField = ref<DraftField | null>(null)
const candidateFields = ['description', 'quantity', 'unit_price', 'line_amount', 'purchase_unit'] as const
const cropField = {
  description: 'item_description', quantity: 'quantity', unit_price: 'unit_price',
  line_amount: 'line_amount', purchase_unit: 'unit'
} as const

/** 服务端允许自动填的格子；依据可能是整页算术或双模型一致。 */
const releasedFields = computed(() => new Set(
  (props.invoice.page_check?.released ?? [])
    .filter((cell) => cell.line_id === props.line.id)
    .map((cell) => cell.field as string)
))

/** U02：差额定位到的那一格落在这一行时的说明。没有唯一解时服务端给 null。 */
const locatedCell = computed(() => {
  const located = props.invoice.page_check?.located ?? null
  return located && located.line_id === props.line.id ? located : null
})

/**
 * 「差额定位到这一格」那句话。
 *
 * ⚠️ 服务端的 `located.message` 是**中文**，但 `reason` 是闭集（三种），`line_no` /
 * `current` / `suggested` 也都在同一个对象上，所以英文模式按 `reason` 重说一遍，
 * 不去解析那句话。数字一个都不自己算。
 */
const locatedText = computed(() => {
  const located = locatedCell.value
  if (!located) return ''
  if (locale.value !== 'en') return located.message
  const key = located.reason === 'only_blank'
    ? 'invoices.line.locatedOnlyBlank'
    : located.reason === 'extra_line'
      ? 'invoices.line.locatedExtraLine'
      : 'invoices.line.locatedArithmetic'
  return t(key, { lineNo: located.line_no,
    current: located.current ?? '', suggested: located.suggested ?? '' })
})

/**
 * 打开这一行时**落到第一个还要人自己填的格子**上。
 *
 * AI 两个模型读法一致的格子在提取那一刻就已经进草稿了（`extraction.py` 的
 * `PREFILL_CROSSCHECK`），整页对平的数字格由 `acceptPageNumbers` 一次填好。
 * 所以这里还空着的格子，基本就是**模型之间没读成同一个值**的那几格——
 * 人要做的事只剩它们，光标应该已经在那里，而不是让人自己找。
 *
 * ⚠️ 只在**没有未保存修改**时落点：人正在打字时抢焦点会把光标从他手里拿走。
 */
const AUTO_FOCUS_FIELDS = ['description', 'quantity', 'unit_price', 'line_amount', 'purchase_unit'] as const

/**
 * 把光标放到这一行第一个还空着的格子上，返回有没有这样一格。
 *
 * ⚠️ 整页那一下的「去填第 N 行」要能调它：那一行**可能已经是展开的**，此时
 * 只改选中行等于什么都没发生——页面不动、光标也不动，点下去像坏了。
 */
async function focusFirstGap(): Promise<boolean> {
  if (readOnly.value) return false
  const target = AUTO_FOCUS_FIELDS.find((name) => !draft.value[name].trim())
  if (!target) return false
  focusField.value = null
  await nextTick()
  focusField.value = target
  if (hasCandidate(target)) activeCandidate.value = target
  return true
}

async function focusNextField(current: DraftField) {
  const index = AUTO_FOCUS_FIELDS.indexOf(current as typeof AUTO_FOCUS_FIELDS[number])
  const next = AUTO_FOCUS_FIELDS[index + 1]
  if (!next) { await confirmLine(); return }
  focusField.value = null
  await nextTick()
  focusField.value = next
  if (hasCandidate(next)) activeCandidate.value = next
  await nextTick()
  if (typeof document !== 'undefined') {
    const inputs = document.querySelectorAll<HTMLInputElement>('.line-wrap.active .fields input')
    inputs[index + 1]?.focus()
  }
}

// Explicit line navigation focuses the gap; initial mount leaves the page heading visible.

function suggestion(name: DraftField): string | null {
  if (!(name in cropField) || draft.value[name].trim() || dismissed.value.has(name) || readOnly.value) return null
  return suggestedValue(props.line, cropField[name as keyof typeof cropField])
}

/**
 * 纸上没印单价时，服务端按 `金额 ÷ 数量` 算的那个候选（2026-12-07 用户决定）。
 *
 * ⚠️ **和 `suggestion()` 分成两条，因为它们的提示语不能换**：那条是纸面读数，
 * 所以写「请对照原件核对」；这个数**原件上根本没有**，照抄那句就是支着人去
 * 原件上找一个不存在的格子。
 *
 * ⚠️ **纸面候选优先**：纸上印了单价就让纸面的先说，与 M07「单页证据优先」同源。
 * 除法在服务端做完（`lineDraft.ts` 的「前端不做乘除」），这里只负责显示。
 */
function derivedPrice(name: DraftField): string | null {
  if (name !== 'unit_price' || readOnly.value) return null
  if (draft.value.unit_price.trim() || dismissed.value.has('unit_price')) return null
  if (suggestion('unit_price')) return null
  return props.line.unit_price_from_amount
}

/** 这一格还有没有待人点头的候选——两种来源算一种事。 */
const hasCandidate = (name: DraftField) => Boolean(suggestion(name) || derivedPrice(name))

/**
 * 采购单位：**从单位目录里选，不再自由填写**（2026-12-17 用户拍板，第 7 次网页端 UX）。
 *
 * ⚠️ **改之前**这一格是个自由输入框，placeholder 写着「例如：lb」。原件写 `pacs`
 * 的那种行照样存得下去、也照样入得了库，错要等到价格那一页才说一句「采购单位
 * 'pacs' 既不是计量单位也不是包装单位，无法换算」——**错在填表那一刻，提示在几步
 * 之后的另一页**。
 *
 * ⚠️ **原文不丢**：`purchase_unit` 这一列照旧存人确认的值，而原件读出来的那个写法
 * 在 `raw_fields` 里，界面把它原样印在这一格旁边（`UnitPicker` 的 `rawText`）。
 * 系统**不替人对应**：目录里对得上的预先选上并注明「原件写的是『CS』」，对不上的
 * 一个都不选，由人挑。
 */
const unitCatalog = ref<PriceUnits | null>(null)
const unitsLoading = ref(true)
const unitsError = ref('')
async function loadUnits() {
  unitsLoading.value = true
  unitsError.value = ''
  try {
    unitCatalog.value = await loadUnitCatalog()
  } catch (reason) {
    unitsError.value = errorMessage(reason)
  } finally {
    unitsLoading.value = false
  }
}
void loadUnits()
function retryUnits() { resetUnitCatalog(); unitCatalog.value = null; void loadUnits() }

/**
 * 网格上该高亮哪一个。
 *
 * 草稿里存的可能仍是原件原文（`CS`），那不是目录 token，直接拿去比对一个都不会亮。
 * 所以：草稿已经是目录里的写法就用它；还是原文就用服务端归一出来的 token
 * （`purchase_unit_token`，`lbs.` 这类带标点的写法前端自己认不出来）。
 */
const chosenUnit = computed(() => {
  const value = draft.value.purchase_unit.trim()
  if (isCatalogUnit(unitCatalog.value, value)) return value
  if (value === (props.line.purchase_unit ?? '').trim()) return props.line.purchase_unit_token
  return null
})
const chosenUnitLabel = computed(() => unitLabel(unitCatalog.value, chosenUnit.value))
/** 原件读出来的那个写法：优先用识别候选，没有就用这一行现在存着的原文。 */
const unitRawText = computed(() => suggestion('purchase_unit') || props.line.purchase_unit || '')

function chooseUnit(unit: string) {
  if (readOnly.value || actionBusy.value) return
  draft.value.purchase_unit = unit
  // 点了一个格子就是「这一项我核对过了」，和别的格子上点「此数据正确」同一件事。
  dismissed.value = new Set([...dismissed.value, 'purchase_unit' as DraftField])
  activeCandidate.value = candidateFields.find(hasCandidate) ?? null
  // ⚠️ 这一下**不经过输入框**（这一格已经没有输入框了），所以必须自己存一次。
  saveCell()
}

/**
 * 「此数据正确」：把算出来的单价落进草稿。
 *
 * 取值的地方与 `acceptSuggestion` 不同，落下去之后一模一样——包括**立刻存一次**：
 * 人点的是按钮，那一格可能从头到尾没被点过，也就永远不会失焦。
 */
function acceptDerivedPrice(name: DraftField) {
  const value = derivedPrice(name)
  if (!value) return
  draft.value[name] = plainAmount(value)
  dismissed.value = new Set([...dismissed.value, name])
  activeCandidate.value = candidateFields.find(hasCandidate) ?? null
  saveCell()
}

function acceptSuggestion(name: DraftField) {
  const value = suggestion(name)
  if (!value) return
  // 识别出来的是纸面原文（「$1,040.00」），金额框只收 `1040.00`（多文件计划 M12）。
  draft.value[name] = (MONEY_FIELDS as readonly string[]).includes(name)
    ? plainAmount(value)
    : value
  dismissed.value = new Set([...dismissed.value, name])
  activeCandidate.value = candidateFields.find(hasCandidate) ?? null
  // ⚠️ 这一下**不经过那一格**：人点的是按钮，那个输入框可能从头到尾没被点过，
  // 也就永远不会失焦。不在这里存，这个值就只躺在页面上（2026-12-07）。
  saveCell()
}

async function editSuggestion(name: DraftField) {
  const value = suggestion(name) ?? derivedPrice(name)
  dismissed.value = new Set([...dismissed.value, name])
  draft.value[name] = value ? (MONEY_FIELDS as readonly string[]).includes(name) ? plainAmount(value) : value : ''
  activeCandidate.value = candidateFields.find(hasCandidate) ?? null
  focusField.value = null
  await nextTick()
  focusField.value = name
}

function inheritedNote(name: 'purchase_date' | 'source_name' | 'currency'): string {
  if (draft.value[name].trim()) return t('invoices.line.inheritedOwn')
  const header = name === 'purchase_date' ? props.invoice.invoice_date
    : name === 'source_name' ? props.invoice.source_name : props.invoice.currency || 'USD'
  return header
    ? t('invoices.line.inheritedHeader', { value: header })
    : t('invoices.line.inheritedBlank')
}
function changeDate(value: string) {
  draft.value.purchase_date = value
  if (value) saveCell()
}

// Leaving the page with unsaved cell edits asks first (plan section 6).
// ⚠️ **离开那一格会自动保存，离开整页不会**，所以这道提示留着。它守的是关掉标签页、
// 刷新、切到别的视图——`beforeunload` 等不了一个 PATCH 回来，`pendingLeaveReason()`
// 也是同步的。能撞上它的只剩一种人：**光标还停在他正在改的那一格里**就去关页面，
// 那一格还没失焦、也就还没存。这条边界要说在提示语里。
const stopGuard = registerLeaveGuard(
  () => (dirty.value && !readOnly.value
    ? t('invoices.line.leaveGuard', { n: props.line.line_no,
        fields: changed.value.map(fieldLabel).join(t('invoices.booking.listSeparator')) })
    : null),
  () => { draft.value = draftOf(props.line) }
)
onUnmounted(stopGuard)

/**
 * 同一时刻只许一个 PATCH 在飞——**保存串成一条链**（2026-12-07）。
 *
 * 改成逐格失焦就存之后，人从「数量」跳到「单价」再跳到「金额」是三次保存，而且
 * 三下挨得很近。并发发出去的话，第二、三次拿的还是**同一个旧 `version`**，服务端
 * 必然 409，于是人什么都没做错却看见一块「这一行被改过了」的红字——改的是他自己。
 *
 * 所以这里不丢也不拒：排队。前一次落地（`applied` 已经把服务端那一版交给父组件、
 * `props.line.version` 跟着更新）之后，下一次才算 `patchBody`。
 *
 * ⚠️ 排到队首时**重新看一眼 `dirty`**：前一次往往已经把这几格一起存了，这时候
 * 不用再发一个空 PATCH。但**不能顺手返回 `props.line`**：`applied` 交出去之后父组件
 * 要再渲染一拍，props 才换成服务端那一版，而 `skipLine` / `restoreLine` 紧接着就要
 * 拿这一版的 `version` 去发请求——拿到旧的必然 409。所以这里补上 `lastStored`。
 */
let saveChain: Promise<unknown> = Promise.resolve()
/** 最近一次保存拿回来的那一版，用来补 props 还没刷新过来的那一拍。 */
let lastStored: InvoiceLine | null = null

function queueSave(note: string): Promise<InvoiceLine | null> {
  const run = saveChain.then(async () => {
    if (readOnly.value || !dirty.value) {
      return lastStored && lastStored.id === props.line.id
        && lastStored.version > props.line.version ? lastStored : props.line
    }
    return await patch(note)
  })
  // 链子本身不许断：一次失败只是那一次返回 `null`，后面的保存照常排得上。
  saveChain = run.catch(() => undefined)
  return run
}

/**
 * **一格失焦就存**（2026-12-07，用户要求）。
 *
 * 原先是「离开这一行时自动保存」，再往前是一个「保存这一行」按钮。两版的毛病是
 * 同一个：改动在页面上躺着，人看不出它到底算不算数——而这一页上最要紧的那块提示
 * （「这一行的数字对不上」）说的是**服务端那一版**的数，于是人改对了金额，面板还
 * 在原地说着旧结论，要一直等到他想起来去点下一行。
 *
 * 现在只要动过并离开那一格，就发一次 PATCH；服务端回来那一版带着重算过的
 * `amount_check`，`applied` 一交给父组件，面板立刻说新结论。
 *
 * ⚠️ 失败不弹窗也不拦路：错误照旧写在出问题的那一格旁边（`patch()` 已经做了），
 * 而 `dirty` 还是真的——那一格的值留在表单里，人改好再失焦就是下一次保存。
 */
function saveCell() {
  if (readOnly.value || !dirty.value) return
  void queueSave(t('invoices.line.saved'))
}

/**
 * 人离开这一行之前**替他把剩下的存掉**。
 *
 * 逐格保存接上之后，走到这里通常已经没有什么要存了——它守的是最后一格：人改完
 * 一格没有失焦（直接点了另一行的标题、「加一行」或整页那个按钮）就要走。
 *
 * 返回 `null` = **走不了**，人留在这一行上：
 *
 * - 格式不对（`validateDraft`）→ 错误就写在他刚改的那一格旁边；
 * - 版本冲突 / 服务端拒绝 → `patch()` 已经把两边的值摆出来了。
 *
 * ⚠️ **存不下去时不许放人走。** 自动保存最容易出的事故是「以为存上了，其实
 * 400 了」，而人已经翻到了下一行——那比弹一个对话框糟得多。
 * ⚠️ **正在保存时不是「不放人走」，是排在它后面。** 走的是同一条链，前一次落地
 * 之后这一次才算 `patchBody`，所以拿到的是新 `version`，不会 409。
 *
 * 成功时返回服务端那一版，调用方要拿它的 `version` 去做下一件事
 * （`skipLine` / `restoreLine` 紧接着就要用）。
 */
async function saveBeforeLeaving(): Promise<InvoiceLine | null> {
  if (readOnly.value) return props.line
  return await queueSave(t('invoices.line.savedOnLeave'))
}

/** 父组件在切行 / 收起 / 做整页动作之前调它。`false` = 请让人留在这一行。 */
async function confirmLeaveLine(): Promise<boolean> {
  return (await saveBeforeLeaving()) !== null
}

defineExpose({ confirmLeaveLine, hasUnsavedEdits: () => dirty.value && !readOnly.value, focusFirstGap })

/** One PATCH of the cells this page holds. 食材不在其中（见 `missing`）。 */
async function patch(note = t('invoices.line.savedLine')): Promise<InvoiceLine | null> {
  if (saving.value || readOnly.value) return null
  savedNote.value = ''
  saveError.value = ''
  const errors = validateDraft(draft.value)
  fieldErrors.value = errors
  if (Object.keys(errors).length) {
    saveError.value = t('invoices.line.badFields')
    return null
  }
  const body = patchBody(draft.value, props.line) ?? { version: props.line.version }
  const previousDraft = draftOf(props.line)
  const submitted = { ...draft.value }
  saving.value = true
  try {
    const stored = await updateInvoiceLine(props.invoice.id, props.line.id, body)
    lastStored = stored
    emit('applied', stored)
    conflict.value = null
    // Apply the server's formatting only to cells unchanged while the request
    // was in flight. A later manual edit stays in the draft for the next save.
    const normalized = draftOf(stored)
    const current = { ...draft.value }
    for (const key of Object.keys(current) as DraftField[]) {
      if (current[key] === submitted[key]) current[key] = normalized[key]
    }
    draft.value = current
    if (!undoing) undoDraft.value = previousDraft
    savedNote.value = note
    return stored
  } catch (error) {
    saveError.value = errorMessage(error)
    if (error instanceof ApiError) {
      const field = error.details?.field
      if (typeof field === 'string' && field in FIELD_LABEL) {
        fieldErrors.value = { ...fieldErrors.value, [field as DraftField]: errorMessage(error) }
      }
      if (error.status === 409) await handleConflict(error)
    }
  } finally { saving.value = false }
  return null
}

async function undoLastEdit() {
  if (!undoDraft.value || dirty.value || saving.value || readOnly.value) return
  const previous = undoDraft.value
  undoing = true
  draft.value = { ...previous }
  await nextTick()
  const restored = await queueSave(t('invoices.line.undone'))
  if (restored) undoDraft.value = null
  undoing = false
}

function showActionFailure(code: string, message: string, details?: Record<string, unknown>) {
  const missing = details?.missing_fields
  actionError.value = userMessage(message)
  if (Array.isArray(missing)) {
    fieldErrors.value = Object.fromEntries(missing.filter((name): name is DraftField =>
      typeof name === 'string' && name in FIELD_LABEL && name !== 'food_item_id')
      .map((name) => [name, t('invoices.line.cellRequired')]))
  }
  if (code === 'conflict') emit('reload')
}

/**
 * 「确认此行」——**存下这一行，然后去下一条。一分钱都不入库**（2026-12-07）。
 *
 * 这个按钮原来叫「确认此行并入库」，点一下就写一条 `purchases`。用户的要求是
 * **整张单据填完才统一入库**，所以这里只剩两件事：把没保存的格子存下来，
 * 再请父组件把人送到下一条还要填的行。
 *
 * ⚠️ **它不再调 `confirmInvoiceLine`**，所以这一页上没有任何一条路会写采购记录。
 * 采购记录的唯一入口仍然是「对某一行点确认」（步骤 05 的规则一个字没改），
 * 只是那一下由整页那个按钮代发——`/food-item-intake/book` 走的还是 `confirm_lines`。
 * ⚠️ 因此也不再需要 `beforeConfirm`（存单据头）：这一下不产生任何会继承单据头的
 * 事实，单据头在整页那一下之前存。
 *
 * ⚠️ **不许用 `saving` 把这个按钮灰掉**（2026-12-07）：点它的那一下顺序是
 * mousedown → 上一格 blur（于是开始保存）→ click，按钮在 click 之前就灰了，
 * 这一下会被整个吞掉，人要点两次。排队（`queueSave`）本来就把并发挡住了。
 */
async function confirmLine() {
  if (actionBusy.value || props.line.status !== 'pending' || readOnly.value) return
  actionBusy.value = true
  actionError.value = ''
  actionNote.value = ''
  try {
    const stored = await queueSave(t('invoices.line.storedLine'))
    if (!stored) return
    emit('lineDone', stored.id)
  } catch (error) {
    actionError.value = errorMessage(error)
    if (error instanceof ApiError && error.status === 409) {
      actionError.value += t('invoices.line.rereadAndRetry')
      emit('reload')
    }
  } finally { actionBusy.value = false }
}

/** Skipping is a versioned state change and never creates a purchase. */
async function skipLine() {
  if (actionBusy.value || props.line.status !== 'pending') return
  // ⚠️ 要拿**自动保存之后**那一版的 `version`：先存再改状态，用旧版本号必然 409。
  const saved = await saveBeforeLeaving()
  if (!saved) return
  actionBusy.value = true
  actionError.value = ''
  let changedOnServer = false
  try {
    // 原因留空：界面不再替人编一句理由（后端允许 `skip_reason` 为空）。
    await updateInvoiceLine(props.invoice.id, props.line.id, {
      version: saved.version, status: 'skipped'
    })
    changedOnServer = true
    emit('stored', await getInvoice(props.invoice.id), true)
    actionNote.value = t('invoices.line.skipped')
  } catch (error) {
    actionError.value = changedOnServer
      ? t('invoices.line.skipOkReadFailed', { message: errorMessage(error) })
      : errorMessage(error)
    if (error instanceof ApiError && error.status === 409) emit('reload')
  } finally { actionBusy.value = false }
}

async function restoreLine() {
  if (actionBusy.value || props.line.status !== 'skipped') return
  const saved = await saveBeforeLeaving()
  if (!saved) return
  actionBusy.value = true
  actionError.value = ''
  let changedOnServer = false
  try {
    await updateInvoiceLine(props.invoice.id, props.line.id, {
      version: saved.version, status: 'pending'
    })
    changedOnServer = true
    emit('stored', await getInvoice(props.invoice.id), false)
    actionNote.value = t('invoices.line.restored')
  } catch (error) {
    actionError.value = changedOnServer
      ? t('invoices.line.restoreOkReadFailed', { message: errorMessage(error) })
      : errorMessage(error)
    if (error instanceof ApiError && error.status === 409) emit('reload')
  } finally { actionBusy.value = false }
}

async function unconfirmLine() {
  if (actionBusy.value || props.line.status !== 'confirmed') return
  const ok = await new Promise<boolean>((resolve) => uni.showModal({
    title: t('invoices.line.unconfirmTitle'),
    content: t('invoices.line.unconfirmText', { n: props.line.line_no }),
    confirmText: t('invoices.line.unconfirmConfirm'), cancelText: t('invoices.line.cancel'),
    confirmColor: '#176b4d',
    success: (result) => resolve(Boolean(result.confirm)), fail: () => resolve(false)
  }))
  if (!ok) return
  actionBusy.value = true
  actionError.value = ''
  let changedOnServer = false
  try {
    await unconfirmInvoiceLine(props.invoice.id, props.line.id, props.line.version)
    changedOnServer = true
    emit('stored', await getInvoice(props.invoice.id), false)
    actionNote.value = t('invoices.line.unconfirmed')
  } catch (error) {
    actionError.value = changedOnServer
      ? t('invoices.line.unconfirmOkReadFailed', { message: errorMessage(error) })
      : errorMessage(error)
    if (error instanceof ApiError && error.status === 409) emit('reload')
  } finally { actionBusy.value = false }
}

/**
 * A 409: someone stored a different version of this line while it was open.
 *
 * The line is re-read and both values are shown. Nothing is merged
 * automatically — the two numbers may both be plausible, and picking one for
 * the user is how the wrong price gets stored without anyone noticing.
 */
async function handleConflict(_error: ApiError) {
  conflict.value = {
    mine: { ...draft.value }
  }
  // Re-reading is the whole point of the 409: the parent gets the current line
  // so "服务端现在的值" below is the server's, not a guess.
  emit('reload')
}

function resolveWithServer() {
  draft.value = draftOf(props.line)
  fieldErrors.value = {}
  conflict.value = null
  saveError.value = ''
  savedNote.value = t('invoices.line.usedServer')
}

function resolveWithMine() {
  draft.value = { ...(conflict.value?.mine ?? draft.value) }
  conflict.value = null
  void queueSave(t('invoices.line.resaved'))
}

async function removeLine() {
  if (deleting.value) return
  const ok = await new Promise<boolean>((resolve) => {
    uni.showModal({
      title: t('invoices.line.deleteTitle'),
      content: t('invoices.line.deleteText', { n: props.line.line_no }),
      confirmText: t('invoices.line.deleteConfirm'), cancelText: t('invoices.line.deleteCancel'),
      confirmColor: '#9a3b2f',
      success: (result) => resolve(Boolean(result.confirm)),
      fail: () => resolve(false)
    })
  })
  if (!ok) return
  deleting.value = true
  saveError.value = ''
  try {
    await deleteInvoiceLine(props.invoice.id, props.line.id)
    emit('reload')
  } catch (error) {
    saveError.value = errorMessage(error)
  } finally { deleting.value = false }
}

/**
 * 行首的「跳过此行」——**这一页上唯一一条跳过路径**（2026-12-15）。
 * 它曾经叫「跳过多余行」并替人写死一句「原件没有对应的采购行（多余识别行）」：
 * 人跳过一行的理由很多（认不出、不是食材、重复……），替他填的那一句会原样进到
 * 采购回执上，成为一句没人说过的话。现在原因留空，只保留确认框。
 */
async function skipLineWithConfirm() {
  if (readOnly.value || actionBusy.value || props.line.status !== 'pending' || handAdded.value) return
  const ok = await new Promise<boolean>((resolve) => {
    uni.showModal({
      title: t('invoices.line.skipTitle'),
      content: t('invoices.line.skipText', { n: props.line.line_no }),
      confirmText: t('invoices.line.skipConfirm'), cancelText: t('invoices.line.skipCancel'),
      confirmColor: '#176b4d',
      success: (result) => resolve(Boolean(result.confirm)),
      fail: () => resolve(false)
    })
  })
  if (!ok) return
  await skipLine()
}

// A new line means a new draft. Only the id is watched: when the parent swaps in
// the server's version of the *same* line, the form must keep what is typed.
watch(() => props.line.id, () => {
  draft.value = draftOf(props.line)
  lastStored = null
  dismissed.value = new Set()
  activeCandidate.value = candidateFields.find(hasCandidate) ?? null
  focusField.value = null
  fieldErrors.value = {}
  saveError.value = ''
  savedNote.value = ''
  undoDraft.value = null
  conflict.value = null
  actionError.value = ''
  actionNote.value = ''
  showOverrides.value = Boolean(props.line.purchase_date || props.line.source_name || props.line.currency)
}, { immediate: true })
</script>

<template>
  <view class="editor" @keydown.esc.stop.prevent="emit('collapse', line.id)">
    <view v-if="line.status === 'pending' && !readOnly" class="editor-head">
      <view v-if="handAdded" class="head-tags"><text class="tag">{{ t('invoices.line.handAdded') }}</text></view>
      <button v-if="handAdded" class="ui-button secondary remove-row" :disabled="deleting" @click="removeLine">
        {{ deleting ? t('invoices.line.deleting') : t('invoices.line.deleteLine') }}
      </button>
      <!-- ⚠️ 不挂 `saving`：blur 先于 click，按钮会在这一下点到之前灰掉（见 `confirmLine`）。 -->
      <button v-else class="ui-button secondary remove-row" :disabled="actionBusy" @click="skipLineWithConfirm">{{ t('invoices.line.skipLine') }}</button>
    </view>

    <view v-if="readOnly" class="note" role="status">
      <text v-if="invoice.status === 'completed'">{{ t('invoices.line.invoiceCompleted') }}</text>
      <text v-else-if="line.status === 'confirmed'">
        {{ t('invoices.line.lineRecorded') }}
      </text>
      <text v-else>{{ t('invoices.line.invoiceVoided') }}</text>
    </view>
    <view v-else-if="line.status === 'skipped'" class="note" role="status">
      {{ t('invoices.line.lineSkipped', { reason: line.skip_reason ? t('invoices.line.lineSkippedReason', { text: line.skip_reason }) : '' }) }}
    </view>

    <view v-if="conflict" class="conflict" role="alert">
      <text class="conflict-title">{{ t('invoices.line.conflictTitle') }}</text>
      <text class="conflict-message">{{ t('invoices.line.conflictBody') }}</text>
      <view class="conflict-table">
        <view class="conflict-row heading"><text>{{ t('invoices.line.conflictField') }}</text><text>{{ t('invoices.line.conflictMine') }}</text><text>{{ t('invoices.line.conflictServer') }}</text></view>
        <view v-for="key in changedFields(conflict.mine, line)" :key="key" class="conflict-row">
          <text>{{ fieldLabel(key) }}</text>
          <text>{{ conflict.mine[key] || t('invoices.line.conflictEmpty') }}</text>
          <text>{{ serverDraft[key] || t('invoices.line.conflictEmpty') }}</text>
        </view>
      </view>
      <text class="muted small">{{ t('invoices.line.conflictHint') }}</text>
      <view class="conflict-actions">
        <button class="ui-button secondary" @click="resolveWithServer">{{ t('invoices.line.useServer') }}</button>
        <button class="ui-button" @click="resolveWithMine">{{ t('invoices.line.useMine') }}</button>
      </view>
    </view>

    <view v-if="hasConsensusPrefill && !readOnly" class="note" role="status">
      {{ t('invoices.line.autoFilled') }}
    </view>
    <view v-if="missing.length && !saveError" class="note" role="status">
      {{ t('invoices.line.missing', { fields: missing.map(missingLabel).join(t('invoices.booking.listSeparator')) }) }}
    </view>
    <view v-if="generalIssues.length" class="issue-block" role="status">
      <text v-for="(issue, index) in generalIssues" :key="`general-${index}`" class="issue-text">
        {{ t('invoices.line.generalIssue', {
          field: FIELD_LABEL[issue.field as keyof typeof FIELD_LABEL]
            ? fieldLabel(issue.field as keyof typeof FIELD_LABEL)
            : t('invoices.line.thisField'),
          message: issue.message ? userMessage(issue.message) : t('invoices.line.checkAgainstOriginal') }) }}
      </text>
    </view>

    <view class="fields">
      <view class="field">
        <view class="field-label-row"><text class="field-label">{{ fieldLabel('description') }}</text><text v-if="suggestion('description')" class="ai-badge">{{ t('invoices.line.aiBadge') }}</text></view>
        <!-- 改了就存，离开这一格那一刻（2026-12-07）。`saveCell()` 没改动时什么都不发。 -->
        <input v-model="draft.description" class="ui-input" :disabled="readOnly || actionBusy"
          :focus="focusField === 'description'" @focus="activeCandidate = 'description'" @blur="saveCell()" @confirm="focusNextField('description')"
          :aria-label="fieldLabel('description')" :placeholder="t('invoices.line.placeholder')" />
        <text v-if="suggestion('description')" class="suggestion-chip">{{ t('invoices.line.suggestion', { text: suggestion('description') ?? '' }) }}</text>
        <view v-if="suggestion('description') && activeCandidate === 'description'" class="ai-review">
          <text>{{ t('invoices.line.checkPrompt') }}</text>
          <view class="ai-actions"><button class="accept" @click="acceptSuggestion('description')">{{ t('invoices.line.accept') }}</button><button class="edit" @click="editSuggestion('description')">{{ t('invoices.line.edit') }}</button></view>
        </view>
        <text v-for="(issue, index) in issues.get('description') ?? []" :key="index" class="issue-text">{{ issue.message ? userMessage(issue.message) : t('invoices.line.checkDescription') }}</text>
        <text v-if="fieldErrors.description" class="error-text" role="alert">{{ fieldErrors.description }}</text>
      </view>

      <view class="field-grid">
        <view v-for="name in MONEY_FIELDS" :key="name" class="field">
          <view class="field-label-row">
            <text class="field-label">{{ fieldLabel(name) }}</text>
            <text v-if="releasedFields.has(name)" class="ai-badge released">{{ t('invoices.line.releasedBadge') }}</text>
            <text v-else-if="suggestion(name)" class="ai-badge">{{ t('invoices.line.aiBadge') }}</text>
            <text v-else-if="derivedPrice(name)" class="ai-badge">{{ t('invoices.line.derivedBadge') }}</text>
          </view>
          <input v-model="draft[name]" class="ui-input" :disabled="readOnly || actionBusy" inputmode="decimal"
            :focus="focusField === name" @focus="activeCandidate = name" @blur="saveCell()" @confirm="focusNextField(name)"
            :aria-label="fieldLabel(name)" :placeholder="t('invoices.line.placeholder')" />
          <text v-if="suggestion(name) || derivedPrice(name)" class="suggestion-chip">{{ t('invoices.line.suggestion', { text: suggestion(name) || derivedPrice(name) || '' }) }}</text>
          <view v-if="suggestion(name) && activeCandidate === name && !releasedFields.has(name)" class="ai-review">
            <text>{{ t('invoices.line.checkPrompt') }}</text>
            <view class="ai-actions"><button class="accept" @click="acceptSuggestion(name)">{{ t('invoices.line.accept') }}</button><button class="edit" @click="editSuggestion(name)">{{ t('invoices.line.edit') }}</button></view>
          </view>
          <!--
            纸上没印单价那一行：**只剩两个按钮，没有说明**（2026-12-07，用户要求）。
            ⚠️ 这一格的来历仍然说得出来——格子右上角那枚「按金额算出 · 待确认」还在，
            而且它**一直**在（不像这一行只在光标落进来时才出现）。这里再写一遍
            「纸上没印单价，这是用金额 ÷ 数量算的」，是把同一件事在同一格上说两遍。
          -->
          <view v-else-if="derivedPrice(name) && activeCandidate === name" class="ai-review">
            <view class="ai-actions"><button class="accept" @click="acceptDerivedPrice(name)">{{ t('invoices.line.accept') }}</button><button class="edit" @click="editSuggestion(name)">{{ t('invoices.line.edit') }}</button></view>
          </view>
          <text v-for="(issue, index) in issues.get(name) ?? []" :key="index" class="issue-text">
            {{ issue.message ? userMessage(issue.message) : t('invoices.line.checkField') }}<template v-if="issue.raw_text">{{ t('invoices.line.issueRaw', { text: issue.raw_text }) }}</template>
          </text>
          <text v-if="fieldErrors[name]" class="error-text" role="alert">{{ fieldErrors[name] }}</text>
        </view>
        <!--
          ⚠️ 2026-12-17（第 7 次）：自由输入框换成单位目录（`UnitPicker.vue`）。
          这一格没有「此数据正确 / 修改」那一对按钮——**点中一个格子本身就是确认**，
          也没有输入框可以「修改」。别的格子上那一对按钮一个没动（它是 2026-11-17
          的带日期决定，要改先问用户）。
        -->
        <view class="field unit-field">
          <view class="field-label-row"><text class="field-label">{{ fieldLabel('purchase_unit') }}</text><text v-if="suggestion('purchase_unit') && !chosenUnit" class="ai-badge">{{ t('invoices.line.aiBadge') }}</text></view>
          <UnitPicker :model-value="chosenUnit" :catalog="unitCatalog" :label="fieldLabel('purchase_unit')"
            :raw-text="unitRawText" :raw-token="line.purchase_unit_token"
            :disabled="readOnly || actionBusy" :loading="unitsLoading" :failure="unitsError || null"
            @update:model-value="chooseUnit" @retry="retryUnits" />
          <text v-if="chosenUnit" class="unit-chosen" role="status">{{ t('invoices.line.unitChosen', { unit: chosenUnitLabel }) }}</text>
          <text v-else class="unit-todo" role="status">{{ t('invoices.line.unitTodo') }}</text>
          <text v-for="(issue, index) in issues.get('purchase_unit') ?? []" :key="index" class="issue-text">{{ issue.message ? userMessage(issue.message) : t('invoices.line.checkUnit') }}</text>
          <text v-if="fieldErrors.purchase_unit" class="error-text" role="alert">{{ fieldErrors.purchase_unit }}</text>
        </view>
      </view>

      <view v-if="line.status === 'pending' && (amountMismatch || locatedCell)" class="mismatch" role="alert">
        <text class="emphasis">{{ t('invoices.line.mismatchTitle') }}</text>
        <text v-if="recheckingAmount">{{ t('invoices.line.rechecking') }}</text>
        <template v-else>
          <text v-if="locatedCell">{{ locatedText }}</text>
          <text v-else-if="amountMismatch">{{ t('invoices.line.mismatchBody', { expected: amountCheck.expected ?? t('invoices.line.mismatchNotGiven'), amount: line.line_amount ?? t('invoices.line.mismatchBlank'), difference: amountCheck.difference ?? t('invoices.line.mismatchNotGiven') }) }}</text>
          <text v-if="mismatchAccepted">{{ t('invoices.line.mismatchAccepted') }}</text>
          <view v-else class="mismatch-actions">
            <button v-if="locatedCell?.suggested" class="ui-button secondary" @click="draft.line_amount = locatedCell.suggested as string; saveCell()">{{ t('invoices.line.useSuggested', { value: locatedCell.suggested }) }}</button>
            <button class="ui-button secondary" :disabled="actionBusy" @click="emit('acceptMismatch', line.id)">{{ t('invoices.line.acceptMismatch') }}</button>
          </view>
        </template>
      </view>

      <button class="ui-button ghost override-toggle" :aria-pressed="showOverrides" @click="showOverrides = !showOverrides">
        {{ showOverrides ? t('invoices.line.overridesOpen') : t('invoices.line.overridesClosed') }}
      </button>
      <view v-if="showOverrides" class="field-grid">
        <view class="field">
          <text class="field-label">{{ fieldLabel('purchase_date') }}</text>
          <DateFieldInput :model-value="draft.purchase_date" :label="t('invoices.line.lineDateLabel')" :disabled="readOnly || actionBusy" @update:model-value="changeDate" />
          <text class="muted small">{{ inheritedNote('purchase_date') }}</text>
          <text v-if="fieldErrors.purchase_date" class="error-text" role="alert">{{ fieldErrors.purchase_date }}</text>
        </view>
        <view class="field">
          <text class="field-label">{{ fieldLabel('source_name') }}</text>
          <input v-model="draft.source_name" class="ui-input" :disabled="readOnly || actionBusy" @blur="saveCell()"
            :aria-label="fieldLabel('source_name')" :placeholder="t('invoices.line.sourcePlaceholder')" />
          <text class="muted small">{{ inheritedNote('source_name') }}</text>
          <text v-if="fieldErrors.source_name" class="error-text" role="alert">{{ fieldErrors.source_name }}</text>
        </view>
        <view class="field">
          <text class="field-label">{{ fieldLabel('currency') }}</text>
          <!-- 下拉没有「失焦」可言：选中那一下就是人改完了（2026-12-07）。 -->
          <picker :disabled="readOnly" :range="[t('invoices.line.currencySame'), 'USD', 'CNY']" :value="CURRENCIES.indexOf(draft.currency)"
            @change="draft.currency = CURRENCIES[Number($event.detail.value)] ?? ''; saveCell()">
            <view class="ui-input picker-text">{{ draft.currency || t('invoices.line.currencySame') }}</view>
          </picker>
          <text class="muted small">{{ inheritedNote('currency') }}</text>
        </view>
      </view>

      <!--
        2026-12-07：**这一页上没有食材表单了。**

        这里原先挂着 `FoodItemMatcher`——搜索、选分类、建新食材。U03 要搬走的就是
        它：员工在逐行核对数字的中途被要求做一件完全不同的事。U03 第一版只是在
        「确认此行」被拦下时把人弹到入库前那一页，表单本身还留在这里，于是这一页
        **同时**有两处问食材，而且弹出的时机是「碰到第一个新商品」——一张单要弹
        好几次。

        现在这一页只剩**模型读得出来、能自动填的格子**；「这句描述是哪个食材」
        整张单据在最后那一下问一次，同一句描述只问一次（`FoodItemIntakePage`）。
        ⚠️ 已经挂上的食材仍然显示出来——那是**信息**，不是要人填的东西。
      -->
      <view v-if="line.food_item" class="chosen-readonly">
        <text class="field-label">{{ fieldLabel('food_item_id') }}</text>
        <text>{{ t('invoices.line.foodItem', { name: displayName(line.food_item), unit: line.food_item.base_unit }) }}</text>
      </view>
    </view>

    <!--
      ⚠️ **这里没有「保存这一行」**（2026-12-07）。改动在人离开**那一格**时就存下
      （`saveCell()`）。留着那个按钮等于把一件没有第二个答案的事做成一道题，
      而且它和自动保存会同时存在两条写路径。
      这一行只是**说一句现在是什么状态**：正在存 / 存好了 / 存不下去（错误另起一行，
      而且会落到出问题的那一格旁边）。
      ⚠️ **「改了 N 项，光标离开这一格就会自动保存」那句撤掉了**（2026-12-07，验收反馈）：
      它只在人**正在改那一格**时出现，说的又是一件马上就会自己发生、人不用做任何事的事。
      自动保存要让人察觉的是**结果**（已保存 / 存不下去），不是过程。
      ⚠️ `savedNote` 这一支因此要加 `!dirty`：没有这个条件，人改下一格的时候下面还挂着
      上一次那句「已保存」，而眼前这一格的改动其实还没存——一句过时的「已保存」比没有话说糟。
    -->
    <text v-if="saving" class="saved-note" role="status" aria-live="polite">{{ t('invoices.line.saving') }}</text>
    <text v-else-if="savedNote && !dirty" class="saved-note" role="status" aria-live="polite">{{ savedNote }}</text>
    <view v-if="saveError && !conflict" class="save-failure" role="alert"><text class="error-text">{{ t('invoices.line.saveFailed', { message: saveError }) }}</text><button class="ui-button secondary" :disabled="saving" @click="queueSave(t('invoices.line.savedLine'))">{{ t('invoices.line.saveAgain') }}</button></view>
    <button v-if="undoDraft && !dirty && !saving && !readOnly" class="ui-button ghost undo-edit" @click="undoLastEdit">{{ t('invoices.line.undoEdit') }}</button>

    <button v-if="!readOnly && handAdded && line.status === 'skipped'" class="ui-button ghost danger" :disabled="deleting" @click="removeLine">
      {{ deleting ? t('invoices.line.deleting') : t('invoices.line.deleteLine') }}
    </button>
    <view v-if="invoice.status !== 'voided' && invoice.status !== 'completed'" class="status-actions">
      <text v-if="actionNote" class="saved-note" role="status" aria-live="polite">{{ actionNote }}</text>
      <text v-if="actionError" class="error-text" role="alert">{{ actionError }}</text>
      <!--
        ⚠️ **填的时候就说，不等到入库**（2026-12-07）。这块面板原来只在「点了入库
        被服务端拒绝」之后才出现；入库收口到整张单据之后，那意味着一张单填完了
        才告诉你第 3 行算错了。现在它靠服务端每次读单据算的 `amount_check`，
        人在这一行上就看得见。
        两条出路都在这里：**改数字**（面板自己消失，没有状态要清），
        或者**「原件上就是这个数」**——那一下只记在页面上，整页入库时才带给服务端。

        ⚠️ **人一改这三格，这块面板就不许再摆旧结论**（2026-12-07）。`amount_check`
        算的是服务端那一版，人把 40 改成 8 之后它还在拿 40 跟他说话，而「原件上就是
        这个数」认的也会是那一版——两件事都得等新结论。所以改了还没存下去的这段时间
        里只说一句「正在重新核对」，连那个按钮一起收起来。离开那一格就有新结论
        （`saveCell()` → PATCH → 重算过的 `amount_check`）。
      -->
      <template v-if="line.status === 'pending'">
        <view class="status-buttons">
          <!--
            ⚠️ **这一下不入库**（2026-12-07 用户定）。它原来叫「确认此行并入库」，
            点一下就写一条 `purchases`。现在它只做两件事：存下这一行、去下一条。
            采购记录统一在整张单据那一下写——所以这一页上没有任何一条路会
            悄悄产生一条采购记录。
          -->
          <button class="ui-button secondary" :disabled="actionBusy" @click="confirmLine()">
            {{ actionBusy ? t('invoices.line.busy') : t('invoices.line.lineDone') }}
          </button>
        </view>
      </template>
      <button v-else-if="line.status === 'skipped'" class="ui-button secondary" :disabled="actionBusy" @click="restoreLine">{{ t('invoices.line.restoreLine') }}</button>
      <view v-else-if="line.status === 'confirmed'" class="confirmed-actions">
        <text class="muted small">{{ t('invoices.line.recordedNote') }}</text>
        <button class="ui-button secondary" :disabled="actionBusy" @click="unconfirmLine">{{ t('invoices.line.unconfirm') }}</button>
      </view>
    </view>
  </view>
</template>

<style scoped>
.editor { display: flex; flex-direction: column; gap: 16px; padding: 20px; min-width: 0; }
.editor > .editor-head { display: flex; align-items: center; justify-content: flex-end; gap: 10px; }
.editor > .editor-head .head-tags { margin-right: auto; }
.editor-head { display: flex; align-items: start; justify-content: space-between; gap: 12px; }
.editor-title { display: block; margin-top: 6px; font-size: 17px; font-weight: 650; }
.head-tags { flex: none; display: flex; flex-wrap: wrap; justify-content: flex-end; gap: 6px; }
.tag { padding: 3px 8px; border-radius: 5px; background: #f1f3ee; color: var(--muted); font-size: 14px; }
.tag.confirmed { background: #e8f1e9; color: #155c3f; }
.tag.skipped { background: #fff5e9; color: #704007; }
.note { padding: 10px 12px; border-radius: 6px; background: #fff5e9; color: #704007; font-size: 16px; line-height: 1.55; }
.emphasis { font-weight: 700; }
.issue-block { display: flex; flex-direction: column; gap: 6px; }
.issue-text { color: #704007; font-size: 14px; line-height: 1.5; }
.fields { display: flex; flex-direction: column; gap: 16px; }
.field-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 14px 18px; }
.field { min-width: 0; display: flex; flex-direction: column; gap: 6px; }
.field-label { font-size: 14px; font-weight: 650; }
.field-label-row { display: flex; align-items: baseline; justify-content: space-between; gap: 8px; }
.ai-badge { color: var(--muted); font-size: 14px; white-space: nowrap; }
/* U02：放行过的格子不再是「待核对」——整页对账已经验过它了。 */
.ai-badge.released { color: var(--green); }
.ui-input::placeholder { color: #78867d; opacity: 1; }
.ai-review { display: flex; align-items: center; justify-content: space-between; gap: 8px; min-height: 30px; color: var(--muted); font-size: 14px; }
.ai-actions { display: flex; flex-wrap: wrap; gap: 4px; }
.ai-actions button { min-height: 44px; margin: 0; padding: 7px 9px; border: 1px solid transparent; border-radius: 5px; color: #fff; font-size: 14px; cursor: pointer; }
.ai-actions button::after { border: 0; }
.ai-actions .accept { background: var(--green); border-color: var(--green); color: #fff; }
.ai-actions .edit { background: #fff; border-color: var(--line); color: var(--ink); }
.suggestion-chip { width: fit-content; max-width: 100%; padding: 6px 8px; border: 1px dashed var(--green); border-radius: 6px; color: var(--ink); font-size: 14px; overflow-wrap: anywhere; }
.mismatch-actions { display: flex; flex-wrap: wrap; gap: 8px; }
.save-failure { display: flex; align-items: center; flex-wrap: wrap; gap: 10px; }
.undo-edit { align-self: flex-start; }
.error-text { color: var(--error); font-size: 14px; line-height: 1.5; }
/* 采购单位那一格 2026-12-17 从输入框换成单位网格，占两列。 */
.unit-field { grid-column: 1 / -1; }
.unit-chosen { color: #176b4d; font-size: 15px; font-weight: 650; }
.unit-todo { color: #704007; font-size: 15px; font-weight: 650; }
.small { font-size: 14px; line-height: 1.5; }
.picker-text { display: flex; align-items: center; }
.override-toggle { align-self: flex-start; padding-left: 0; text-align: left; }
.chosen-readonly { display: flex; flex-direction: column; gap: 6px; padding: 12px; border: 1px solid var(--line); border-radius: 7px; background: #f9faf7; font-size: 14px; }
.saved-note { color: #155c3f; font-size: 14px; }
.status-actions { display: flex; flex-direction: column; gap: 10px; padding-top: 14px; border-top: 1px solid var(--line); }
.status-buttons, .confirmed-actions, .mismatch { display: flex; flex-direction: column; gap: 10px; }
.status-buttons { flex-direction: row; flex-wrap: wrap; }
.mismatch { padding: 14px; border: 1px solid #d6a66f; border-radius: 8px; background: #fff5e9; color: #704007; font-size: 16px; }
.confirmed-actions { align-items: flex-start; }
.danger { color: var(--error); }
.conflict { display: flex; flex-direction: column; gap: 10px; padding: 14px; border: 1px solid #d9a9a0; border-radius: 8px; background: #fdf1ef; }
.conflict-title { font-size: 14px; font-weight: 700; color: var(--error); }
.conflict-message { font-size: 14px; line-height: 1.55; }
.conflict-table { display: flex; flex-direction: column; }
.conflict-row { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1fr) minmax(0, 1fr); gap: 10px; padding: 8px 0; border-bottom: 1px solid #e8cfca; font-size: 14px; }
.conflict-row text { min-width: 0; overflow-wrap: anywhere; }
.conflict-row.heading { color: var(--muted); font-size: 14px; font-weight: 650; }
.conflict-actions { display: flex; flex-wrap: wrap; gap: 10px; }
@media (max-width: 899px) {
  .editor { padding: 16px; }
  .field-grid { grid-template-columns: 1fr; }
  .status-actions { position: sticky; bottom: 0; z-index: 2; background: var(--surface, #fff); padding-bottom: 12px; }
  .status-buttons .ui-button { flex: 1 1 auto; }
}
</style>
