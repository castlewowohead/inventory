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
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import {
  addInvoiceLine, ApiError, deleteInvoiceLine, errorMessage,
  getInvoice, unconfirmInvoiceLine, updateInvoiceLine, userMessage,
  type Invoice, type InvoiceLine
} from '../../shared/api'
import { registerLeaveGuard } from '../../shared/platform/leaveGuard'
import { suggestedValue } from './evidence'
import {
  changedFields, draftOf, FIELD_LABEL, ISSUE_FIELDS, issuesByField, missingLabel,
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
   * 「确认此行」：这一行存好了，**没有入账**，请把人送到下一条还要填的行。
   * 入账是整张单据最后那一下的事（2026-12-07）。
   */
  lineDone: [lineId: number]
  /**
   * 人点了「原件上就是这个数」：这一行的 数量 × 单价 和金额对不上，但纸面如此。
   * ⚠️ 只记在页面上，**不落库**——它与原来逐行「仍按纸面金额入账」是同一个东西，
   * 只是那一下挪到了整页入账。刷新页面会再问一次，这是故意的：没有人点过的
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
const showOverrides = ref(false)
const deleting = ref(false)
const addingLine = ref(false)
const actionBusy = ref(false)
const actionError = ref('')
const actionNote = ref('')
const skipReason = ref('')
const skipError = ref('')
const showSkip = ref(false)
/** The draft as it stood when a 409 came back, kept for the comparison panel. */
const conflict = ref<{ mine: LineDraft } | null>(null)

/**
 * 这一行的 `数量 × 单价 ≈ 金额` 对不对得上——**服务端算的**（`RowAmountCheck`）。
 *
 * ⚠️ 2026-12-07 之前这块面板只在**点了入账被服务端拒绝之后**才出现，于是
 * 「这一行算错了」要等到最后才说；入账收口到整张单据之后更糟——一张单填完了
 * 才告诉你第 3 行有问题。现在它是**填的时候就在那儿**的一句话，算术每次读
 * 单据本来就算过（`_released_cells` 用的是同一个乘法）。
 * ⚠️ `unknown` 是「还有格子空着，算不了」，**不说它对**。
 */
const amountCheck = computed(() => props.line.amount_check)
const amountMismatch = computed(() => amountCheck.value?.status === 'mismatch')

const readOnly = computed(() => props.line.status === 'confirmed' || props.invoice.status === 'voided' || props.invoice.status === 'completed')
const changed = computed(() => changedFields(draft.value, props.line))
const dirty = computed(() => changed.value.length > 0)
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
  if (suggestion(target)) activeCandidate.value = target
  return true
}

onMounted(() => { if (!dirty.value) void focusFirstGap() })

function suggestion(name: DraftField): string | null {
  if (!(name in cropField) || draft.value[name].trim() || dismissed.value.has(name) || readOnly.value) return null
  return suggestedValue(props.line, cropField[name as keyof typeof cropField])
}

function acceptSuggestion(name: DraftField) {
  const value = suggestion(name)
  if (!value) return
  // 识别出来的是纸面原文（「$1,040.00」），金额框只收 `1040.00`（多文件计划 M12）。
  draft.value[name] = (MONEY_FIELDS as readonly string[]).includes(name)
    ? plainAmount(value)
    : value
  dismissed.value = new Set([...dismissed.value, name])
  activeCandidate.value = candidateFields.find((key) => suggestion(key)) ?? null
}

async function editSuggestion(name: DraftField) {
  dismissed.value = new Set([...dismissed.value, name])
  draft.value[name] = ''
  activeCandidate.value = candidateFields.find((key) => suggestion(key)) ?? null
  focusField.value = null
  await nextTick()
  focusField.value = name
}

function inheritedNote(name: 'purchase_date' | 'source_name' | 'currency'): string {
  if (draft.value[name].trim()) return '这一行用你填的'
  const header = name === 'purchase_date' ? props.invoice.invoice_date
    : name === 'source_name' ? props.invoice.source_name : props.invoice.currency || 'USD'
  return header ? `不填就按单据上的 ${header} 记` : '单据上这一项也是空的'
}

// Leaving the page with unsaved cell edits asks first (plan section 6).
// ⚠️ **换一行会自动保存，离开整页不会**，所以这道提示留着。它守的是关掉标签页、
// 刷新、切到别的视图——`beforeunload` 等不了一个 PATCH 回来，`pendingLeaveReason()`
// 也是同步的。这条边界要说在提示语里，否则人会以为「反正会自动存」。
const stopGuard = registerLeaveGuard(
  () => (dirty.value && !readOnly.value
    ? `第 ${props.line.line_no} 行改了 ${changed.value.map((key) => FIELD_LABEL[key]).join('、')}，还没有保存。`
      + `换到别的行会自动保存，但现在离开这一页会丢掉这些修改。`
    : null),
  () => { draft.value = draftOf(props.line) }
)
onUnmounted(stopGuard)

/**
 * 人离开这一行时**自动把改动存下来**（2026-12-07，用户要求）。
 *
 * 原先这里弹一个「这一行还没保存」的对话框，两个出路是「放弃修改」或「留在本行」
 * 去点那个保存按钮。**那个按钮已经撤掉了**，所以这个对话框也没有存在的理由：
 * 它问的是一个人不该被问的问题——他改了一格、要去看下一行，「要不要保存」
 * 这件事没有第二个答案。
 *
 * 返回 `null` = **走不了**，人留在这一行上：
 *
 * - 格式不对（`validateDraft`）→ 错误就写在他刚改的那一格旁边；
 * - 版本冲突 / 服务端拒绝 → `patch()` 已经把两边的值摆出来了。
 *
 * ⚠️ **存不下去时不许放人走。** 自动保存最容易出的事故是「以为存上了，其实
 * 400 了」，而人已经翻到了下一行——那比弹一个对话框糟得多。
 * ⚠️ **正在保存时也不放人走**：两次 PATCH 抢同一个 `version`，第二次必然 409。
 *
 * 成功时返回服务端那一版，调用方要拿它的 `version` 去做下一件事
 * （`skipLine` / `restoreLine` 紧接着就要用）。
 */
async function saveBeforeLeaving(): Promise<InvoiceLine | null> {
  if (readOnly.value || !dirty.value) return props.line
  if (saving.value) return null
  return await patch('离开这一行时已自动保存。')
}

/** 父组件在切行 / 收起 / 做整页动作之前调它。`false` = 请让人留在这一行。 */
async function confirmLeaveLine(): Promise<boolean> {
  return (await saveBeforeLeaving()) !== null
}

defineExpose({ confirmLeaveLine, hasUnsavedEdits: () => dirty.value && !readOnly.value, focusFirstGap })

/** One PATCH of the cells this page holds. 食材不在其中（见 `missing`）。 */
async function patch(note = '已保存这一行。'): Promise<InvoiceLine | null> {
  if (saving.value || readOnly.value) return null
  savedNote.value = ''
  saveError.value = ''
  const errors = validateDraft(draft.value)
  fieldErrors.value = errors
  if (Object.keys(errors).length) {
    saveError.value = '有字段还不符合格式，请先按字段旁的提示修改。'
    return null
  }
  const body = patchBody(draft.value, props.line) ?? { version: props.line.version }
  const submitted = { ...draft.value }
  saving.value = true
  try {
    const stored = await updateInvoiceLine(props.invoice.id, props.line.id, body)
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

function showActionFailure(code: string, message: string, details?: Record<string, unknown>) {
  const missing = details?.missing_fields
  actionError.value = userMessage(message)
  if (Array.isArray(missing)) {
    fieldErrors.value = Object.fromEntries(missing.filter((name): name is DraftField =>
      typeof name === 'string' && name in FIELD_LABEL && name !== 'food_item_id')
      .map((name) => [name, '确认前请填写并保存此字段。']))
  }
  if (code === 'conflict') emit('reload')
}

/**
 * 「确认此行」——**存下这一行，然后去下一条。一分钱都不入账**（2026-12-07）。
 *
 * 这个按钮原来叫「确认此行并入账」，点一下就写一条 `purchases`。用户的要求是
 * **整张单据填完才统一入账**，所以这里只剩两件事：把没保存的格子存下来，
 * 再请父组件把人送到下一条还要填的行。
 *
 * ⚠️ **它不再调 `confirmInvoiceLine`**，所以这一页上没有任何一条路会写采购记录。
 * 采购记录的唯一入口仍然是「对某一行点确认」（步骤 05 的规则一个字没改），
 * 只是那一下由整页那个按钮代发——`/food-item-intake/book` 走的还是 `confirm_lines`。
 * ⚠️ 因此也不再需要 `beforeConfirm`（存单据头）：这一下不产生任何会继承单据头的
 * 事实，单据头在整页那一下之前存。
 */
async function confirmLine() {
  if (actionBusy.value || saving.value || props.line.status !== 'pending' || readOnly.value) return
  actionBusy.value = true
  actionError.value = ''
  actionNote.value = ''
  try {
    const stored = dirty.value ? await patch('已存下这一行。') : props.line
    if (!stored) return
    emit('lineDone', stored.id)
  } catch (error) {
    actionError.value = errorMessage(error)
    if (error instanceof ApiError && error.status === 409) {
      actionError.value += ' 请重新读取单据后再试。'
      emit('reload')
    }
  } finally { actionBusy.value = false }
}

/** Skipping is a versioned state change and never creates a purchase. */
async function skipLine() {
  if (actionBusy.value || props.line.status !== 'pending') return
  skipError.value = ''
  if (!skipReason.value.trim()) {
    skipError.value = '请先写明跳过原因。'
    return
  }
  // ⚠️ 要拿**自动保存之后**那一版的 `version`：先存再改状态，用旧版本号必然 409。
  const saved = await saveBeforeLeaving()
  if (!saved) return
  actionBusy.value = true
  actionError.value = ''
  let changedOnServer = false
  try {
    await updateInvoiceLine(props.invoice.id, props.line.id, {
      version: saved.version, status: 'skipped', skip_reason: skipReason.value.trim()
    })
    changedOnServer = true
    emit('stored', await getInvoice(props.invoice.id), true)
    showSkip.value = false
    actionNote.value = '这一行已移除，没有生成采购记录。'
  } catch (error) {
    actionError.value = changedOnServer
      ? `跳过请求已成功，但详情回读失败：${errorMessage(error)}。请点「重新读取详情」核对当前状态。`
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
    actionNote.value = '这一行已恢复，可以继续核对。'
  } catch (error) {
    actionError.value = changedOnServer
      ? `恢复请求已成功，但详情回读失败：${errorMessage(error)}。请点「重新读取详情」核对当前状态。`
      : errorMessage(error)
    if (error instanceof ApiError && error.status === 409) emit('reload')
  } finally { actionBusy.value = false }
}

async function unconfirmLine() {
  if (actionBusy.value || props.line.status !== 'confirmed') return
  const ok = await new Promise<boolean>((resolve) => uni.showModal({
    title: '修改这行入库记录？',
    content: `第 ${props.line.line_no} 行原来的入库记录会撤销并保留历史。修改后请重新确认这一行入库。`,
    confirmText: '继续修改', cancelText: '取消',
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
    actionNote.value = '这一行已退回待核对。改完之后，它会在整张单据入账时一起入账。'
  } catch (error) {
    actionError.value = changedOnServer
      ? `撤销请求已成功，但详情回读失败：${errorMessage(error)}。请点「重新读取详情」核对当前状态。`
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
  savedNote.value = '已改用最新保存的内容。你刚才的输入已丢弃。'
}

function resolveWithMine() {
  draft.value = { ...(conflict.value?.mine ?? draft.value) }
  conflict.value = null
  void patch('已重新保存你的输入。')
}

function discard() {
  draft.value = draftOf(props.line)
  fieldErrors.value = {}
  saveError.value = ''
  savedNote.value = ''
}

async function addBlankLine() {
  if (addingLine.value) return
  if (!await confirmLeaveLine()) return
  addingLine.value = true
  saveError.value = ''
  try {
    await addInvoiceLine(props.invoice.id, { line_kind: 'purchase' })
    emit('reload')
  } catch (error) {
    saveError.value = errorMessage(error)
  } finally { addingLine.value = false }
}

async function removeLine() {
  if (deleting.value) return
  const ok = await new Promise<boolean>((resolve) => {
    uni.showModal({
      title: '删掉这一行？',
      content: `第 ${props.line.line_no} 行是手工加的，删掉后不会留下记录。识别出来的行不能删——那种请标成「跳过」。`,
      confirmText: '删掉这一行', cancelText: '不删',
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

async function removeRecognizedLine() {
  if (readOnly.value || actionBusy.value || props.line.status !== 'pending' || handAdded.value) return
  const ok = await new Promise<boolean>((resolve) => {
    uni.showModal({
      title: '移除多余行？',
      content: `确定移除第 ${props.line.line_no} 行？`,
      confirmText: '移除这一行', cancelText: '保留',
      confirmColor: '#9a3b2f',
      success: (result) => resolve(Boolean(result.confirm)),
      fail: () => resolve(false)
    })
  })
  if (!ok) return
  skipReason.value = '原件没有对应的采购行（多余识别行）'
  await skipLine()
}

// A new line means a new draft. Only the id is watched: when the parent swaps in
// the server's version of the *same* line, the form must keep what is typed.
watch(() => props.line.id, () => {
  draft.value = draftOf(props.line)
  dismissed.value = new Set()
  activeCandidate.value = candidateFields.find((key) => suggestion(key)) ?? null
  focusField.value = null
  fieldErrors.value = {}
  saveError.value = ''
  savedNote.value = ''
  conflict.value = null
  actionError.value = ''
  actionNote.value = ''
  skipReason.value = ''
  showSkip.value = false
  showOverrides.value = Boolean(props.line.purchase_date || props.line.source_name || props.line.currency)
}, { immediate: true })
</script>

<template>
  <view class="editor">
    <view v-if="line.status === 'pending' && !readOnly" class="editor-head">
      <view v-if="handAdded" class="head-tags"><text class="tag">手工加的行</text></view>
      <button v-if="handAdded" class="ui-button secondary remove-row" :disabled="deleting" @click="removeLine">
        {{ deleting ? '删除中…' : '删掉这一行' }}
      </button>
      <button v-else class="ui-button secondary remove-row" :disabled="actionBusy || saving" @click="removeRecognizedLine">移除多余行</button>
    </view>

    <view v-if="readOnly" class="note" role="status">
      <text v-if="invoice.status === 'completed'">这张单据已完成。如需更改，请点右上角“修改”。</text>
      <text v-else-if="line.status === 'confirmed'">
        这一行已经入账。如需更改，请点下方“修改此行”；改完之后，它会在整张单据入账时一起入账。
      </text>
      <text v-else>这张单据已作废，不能再改。</text>
    </view>
    <view v-else-if="line.status === 'skipped'" class="note" role="status">
      这一行已移除{{ line.skip_reason ? `（原因：${line.skip_reason}）` : '' }}。恢复后可以继续核对。
    </view>

    <view v-if="conflict" class="conflict" role="alert">
      <text class="conflict-title">这一行被改过了，两边的值不一样</text>
      <text class="conflict-message">这行在你编辑期间发生了变化，请对照原件选择要保留的内容。</text>
      <view class="conflict-table">
        <view class="conflict-row heading"><text>项目</text><text>你的输入</text><text>最新保存的内容</text></view>
        <view v-for="key in changedFields(conflict.mine, line)" :key="key" class="conflict-row">
          <text>{{ FIELD_LABEL[key] }}</text>
          <text>{{ conflict.mine[key] || '（空）' }}</text>
          <text>{{ serverDraft[key] || '（空）' }}</text>
        </view>
      </view>
      <text class="muted small">两个值都可能看起来是对的，请对着原件选。</text>
      <view class="conflict-actions">
        <button class="ui-button secondary" @click="resolveWithServer">使用最新内容</button>
        <button class="ui-button" @click="resolveWithMine">保留我的输入并保存</button>
      </view>
    </view>

    <view v-if="hasConsensusPrefill && !readOnly" class="note" role="status">
      已识别文件数据并自动填写
    </view>
    <view v-if="missing.length" class="note" role="status">
      还缺 <text class="emphasis">{{ missing.map(missingLabel).join('、') }}</text>，填上才能入账；也可以写明原因跳过这一行。
    </view>
    <view v-if="generalIssues.length" class="issue-block" role="status">
      <text v-for="(issue, index) in generalIssues" :key="`general-${index}`" class="issue-text">
        待核对（{{ FIELD_LABEL[issue.field as keyof typeof FIELD_LABEL] || '这一项' }}）：{{ issue.message ? userMessage(issue.message) : '请对照原件核对。' }}
      </text>
    </view>

    <view class="fields">
      <view class="field">
        <view class="field-label-row"><text class="field-label">{{ FIELD_LABEL.description }}</text><text v-if="suggestion('description')" class="ai-badge">AI 识别 · 待核对</text></view>
        <input v-model="draft.description" class="ui-input" :disabled="readOnly || actionBusy"
          :focus="focusField === 'description'" @focus="activeCandidate = 'description'"
          :aria-label="FIELD_LABEL.description" :placeholder="suggestion('description') || ''" />
        <view v-if="suggestion('description') && activeCandidate === 'description'" class="ai-review">
          <text>请对照原件核对</text>
          <view class="ai-actions"><button class="accept" @click="acceptSuggestion('description')">此数据正确</button><button class="edit" @click="editSuggestion('description')">修改</button></view>
        </view>
        <text v-for="(issue, index) in issues.get('description') ?? []" :key="index" class="issue-text">{{ userMessage(issue.message || '请核对商品名称。') }}</text>
        <text v-if="fieldErrors.description" class="error-text" role="alert">{{ fieldErrors.description }}</text>
      </view>

      <view class="field-grid">
        <view v-for="name in MONEY_FIELDS" :key="name" class="field">
          <view class="field-label-row">
            <text class="field-label">{{ FIELD_LABEL[name] }}</text>
            <text v-if="releasedFields.has(name)" class="ai-badge released">整页对账已验过</text>
            <text v-else-if="suggestion(name)" class="ai-badge">AI 识别 · 待核对</text>
          </view>
          <input v-model="draft[name]" class="ui-input" :disabled="readOnly || actionBusy" inputmode="decimal"
            :focus="focusField === name" @focus="activeCandidate = name"
            :aria-label="FIELD_LABEL[name]" :placeholder="suggestion(name) || ''" />
          <view v-if="suggestion(name) && activeCandidate === name && !releasedFields.has(name)" class="ai-review">
            <text>请对照原件核对</text>
            <view class="ai-actions"><button class="accept" @click="acceptSuggestion(name)">此数据正确</button><button class="edit" @click="editSuggestion(name)">修改</button></view>
          </view>
          <text v-for="(issue, index) in issues.get(name) ?? []" :key="index" class="issue-text">
            {{ userMessage(issue.message || '请核对这一项。') }}<template v-if="issue.raw_text">（原文「{{ issue.raw_text }}」）</template>
          </text>
          <text v-if="fieldErrors[name]" class="error-text" role="alert">{{ fieldErrors[name] }}</text>
        </view>
        <view class="field">
          <view class="field-label-row"><text class="field-label">{{ FIELD_LABEL.purchase_unit }}</text><text v-if="suggestion('purchase_unit')" class="ai-badge">AI 识别 · 待核对</text></view>
        <input v-model="draft.purchase_unit" class="ui-input" :disabled="readOnly || actionBusy"
            :focus="focusField === 'purchase_unit'" @focus="activeCandidate = 'purchase_unit'"
            :aria-label="FIELD_LABEL.purchase_unit" :placeholder="suggestion('purchase_unit') || '例如：lb'" />
          <view v-if="suggestion('purchase_unit') && activeCandidate === 'purchase_unit'" class="ai-review">
            <text>请对照原件核对</text>
            <view class="ai-actions"><button class="accept" @click="acceptSuggestion('purchase_unit')">此数据正确</button><button class="edit" @click="editSuggestion('purchase_unit')">修改</button></view>
          </view>
          <text v-for="(issue, index) in issues.get('purchase_unit') ?? []" :key="index" class="issue-text">{{ userMessage(issue.message || '请核对采购单位。') }}</text>
          <text v-if="fieldErrors.purchase_unit" class="error-text" role="alert">{{ fieldErrors.purchase_unit }}</text>
        </view>
      </view>

      <!-- U02：差额定位。⚠️ 服务端只在**单格可解释**时才给这一条；多格同时错时
           它是 null，这里什么也不显示，整页的提示留在上方。 -->
      <view v-if="locatedCell" class="issue-block located-cell" role="status">
        <text class="issue-text">{{ locatedCell.message }}</text>
        <view v-if="locatedCell.suggested && !readOnly" class="ai-actions">
          <button class="accept" @click="draft.line_amount = locatedCell.suggested as string">用 {{ locatedCell.suggested }}</button>
        </view>
      </view>

      <button class="ui-button ghost override-toggle" :aria-pressed="showOverrides" @click="showOverrides = !showOverrides">
        {{ showOverrides ? '收起' : '这一行的日期 / 供应商 / 币种和整张单不一样？' }}
      </button>
      <view v-if="showOverrides" class="field-grid">
        <view class="field">
          <text class="field-label">{{ FIELD_LABEL.purchase_date }}</text>
          <input v-model="draft.purchase_date" class="ui-input" :disabled="readOnly || actionBusy"
            :aria-label="FIELD_LABEL.purchase_date" placeholder="YYYY-MM-DD；不填跟单据" />
          <text class="muted small">{{ inheritedNote('purchase_date') }}</text>
          <text v-if="fieldErrors.purchase_date" class="error-text" role="alert">{{ fieldErrors.purchase_date }}</text>
        </view>
        <view class="field">
          <text class="field-label">{{ FIELD_LABEL.source_name }}</text>
          <input v-model="draft.source_name" class="ui-input" :disabled="readOnly || actionBusy"
            :aria-label="FIELD_LABEL.source_name" placeholder="不填跟单据" />
          <text class="muted small">{{ inheritedNote('source_name') }}</text>
          <text v-if="fieldErrors.source_name" class="error-text" role="alert">{{ fieldErrors.source_name }}</text>
        </view>
        <view class="field">
          <text class="field-label">{{ FIELD_LABEL.currency }}</text>
          <picker :disabled="readOnly" :range="['与单据相同', 'USD', 'CNY']" :value="CURRENCIES.indexOf(draft.currency)"
            @change="draft.currency = CURRENCIES[Number($event.detail.value)] ?? ''">
            <view class="ui-input picker-text">{{ draft.currency || '与单据相同' }}</view>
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
        <text class="field-label">{{ FIELD_LABEL.food_item_id }}</text>
        <text>{{ line.food_item.name }}（{{ line.food_item.base_unit }}）</text>
      </view>
    </view>

    <!--
      ⚠️ **这里没有「保存这一行」**（2026-12-07）。改动在人离开这一行时自动存下
      （`saveBeforeLeaving()`）。留着那个按钮等于把一件没有第二个答案的事做成一道题，
      而且它和自动保存会同时存在两条写路径。
      这一行只是**说一句现在是什么状态**：正在存 / 存好了 / 存不下去（错误另起一行，
      而且会落到出问题的那一格旁边）。
    -->
    <text v-if="saving" class="saved-note" role="status" aria-live="polite">正在保存…</text>
    <text v-else-if="dirty" class="saved-note" role="status" aria-live="polite">
      改了 {{ changed.length }} 项，离开这一行时会自动保存。
    </text>
    <text v-else-if="savedNote" class="saved-note" role="status" aria-live="polite">{{ savedNote }}</text>
    <text v-if="saveError" class="error-text" role="alert">{{ saveError }}</text>

    <view v-if="!readOnly" class="editor-actions">
      <view class="secondary-actions">
        <!-- 「放弃修改」留着：它是**撤回**，不是保存的反面，而且是人改错一格之后
             唯一一条回到服务端那一版的路。没有改动时不摆出来，不留一个灰着的按钮。 -->
        <button v-if="dirty" class="ui-button secondary" :disabled="saving" @click="discard">放弃修改</button>
        <button class="ui-button secondary" :disabled="addingLine" @click="addBlankLine">
          {{ addingLine ? '正在加…' : '加一行' }}
        </button>
        <button v-if="handAdded && line.status === 'skipped'" class="ui-button ghost danger" :disabled="deleting" @click="removeLine">
          {{ deleting ? '删除中…' : '删掉这一行' }}
        </button>
      </view>
    </view>
    <view v-if="invoice.status !== 'voided' && invoice.status !== 'completed'" class="status-actions">
      <text v-if="actionNote" class="saved-note" role="status" aria-live="polite">{{ actionNote }}</text>
      <text v-if="actionError" class="error-text" role="alert">{{ actionError }}</text>
      <!--
        ⚠️ **填的时候就说，不等到入账**（2026-12-07）。这块面板原来只在「点了入账
        被服务端拒绝」之后才出现；入账收口到整张单据之后，那意味着一张单填完了
        才告诉你第 3 行算错了。现在它靠服务端每次读单据算的 `amount_check`，
        人在这一行上就看得见。
        两条出路都在这里：**改数字**（面板自己消失，没有状态要清），
        或者**「原件上就是这个数」**——那一下只记在页面上，整页入账时才带给服务端。
      -->
      <view v-if="amountMismatch && line.status === 'pending' && !readOnly" class="mismatch" role="alert">
        <text class="emphasis">这一行的数字对不上</text>
        <text>数量 × 单价 = {{ amountCheck.expected ?? '未提供' }}，而金额填的是 {{ line.line_amount ?? '未填' }}</text>
        <text>差 {{ amountCheck.difference ?? '未提供' }}（允许误差 {{ amountCheck.tolerance }}）</text>
        <text v-if="mismatchAccepted">已按纸面金额确认，这一行会在整张单据入账时一起入账。</text>
        <text v-else>请对照左边的原件核对这三格。改掉填错的那一个，这句话就没了；如果原件上写的确实是这个数，点下面那一下。</text>
        <view v-if="!mismatchAccepted" class="primary-actions">
          <button class="ui-button secondary" :disabled="actionBusy" @click="emit('acceptMismatch', line.id)">
            原件上就是这个数
          </button>
        </view>
      </view>
      <template v-if="line.status === 'pending'">
        <view class="status-buttons">
          <!--
            ⚠️ **这一下不入账**（2026-12-07 用户定）。它原来叫「确认此行并入账」，
            点一下就写一条 `purchases`。现在它只做两件事：存下这一行、去下一条。
            采购记录统一在整张单据那一下写——所以这一页上没有任何一条路会
            悄悄产生一条采购记录。
          -->
          <button class="ui-button" :disabled="actionBusy || saving" @click="confirmLine()">
            {{ actionBusy ? '处理中…' : '确认此行' }}
          </button>
          <button class="ui-button secondary" :disabled="actionBusy" :aria-expanded="showSkip" @click="showSkip = !showSkip">跳过此行</button>
        </view>
        <text class="muted small">「确认此行」只存下这一行并跳到下一条，不入账；整张单据填完后，在页面底部「完成单据」那一下一起入账。</text>
        <view v-if="showSkip" class="skip-form">
          <text class="field-label">跳过原因（必填）</text>
          <textarea v-model="skipReason" class="ui-input skip-input" aria-label="跳过原因" placeholder="例如：原件这一行不是采购，或无法辨认" />
          <text v-if="skipError" class="error-text" role="alert">{{ skipError }}</text>
          <button class="ui-button secondary" :disabled="actionBusy" @click="skipLine">保存跳过原因</button>
        </view>
      </template>
      <button v-else-if="line.status === 'skipped'" class="ui-button secondary" :disabled="actionBusy" @click="restoreLine">恢复这一行</button>
      <view v-else-if="line.status === 'confirmed'" class="confirmed-actions">
        <text class="muted small">如需更改，先退回这一行；改完之后，它会在整张单据入账时一起入账。</text>
        <button class="ui-button secondary" :disabled="actionBusy" @click="unconfirmLine">修改此行</button>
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
.tag { padding: 3px 8px; border-radius: 5px; background: #f1f3ee; color: var(--muted); font-size: 11px; }
.tag.confirmed { background: #e8f1e9; color: #155c3f; }
.tag.skipped { background: #fff5e9; color: #704007; }
.note { padding: 10px 12px; border-radius: 6px; background: #fff5e9; color: #704007; font-size: 13px; line-height: 1.55; }
.emphasis { font-weight: 700; }
.issue-block { display: flex; flex-direction: column; gap: 6px; }
.issue-text { color: #704007; font-size: 12px; line-height: 1.5; }
.fields { display: flex; flex-direction: column; gap: 16px; }
.field-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 14px 18px; }
.field { min-width: 0; display: flex; flex-direction: column; gap: 6px; }
.field-label { font-size: 13px; font-weight: 650; }
.field-label-row { display: flex; align-items: baseline; justify-content: space-between; gap: 8px; }
.ai-badge { color: var(--muted); font-size: 11px; white-space: nowrap; }
/* U02：放行过的格子不再是「待核对」——整页对账已经验过它了。 */
.ai-badge.released { color: var(--green); }
.located-cell { border-left: 3px solid #d79a3c; padding-left: 10px; }
.ui-input::placeholder { color: #78867d; opacity: 1; }
.ai-review { display: flex; align-items: center; justify-content: space-between; gap: 8px; min-height: 30px; color: var(--muted); font-size: 12px; }
.ai-actions { display: flex; flex-wrap: wrap; gap: 4px; }
.ai-actions button { min-height: 44px; margin: 0; padding: 7px 9px; border: 1px solid transparent; border-radius: 5px; color: #fff; font-size: 12px; cursor: pointer; }
.ai-actions button::after { border: 0; }
.ai-actions .accept { background: var(--green); }
.ai-actions .edit { background: var(--error); }
.error-text { color: var(--error); font-size: 13px; line-height: 1.5; }
.small { font-size: 12px; line-height: 1.5; }
.picker-text { display: flex; align-items: center; }
.override-toggle { align-self: flex-start; padding-left: 0; text-align: left; }
.chosen-readonly { display: flex; flex-direction: column; gap: 6px; padding: 12px; border: 1px solid var(--line); border-radius: 7px; background: #f9faf7; font-size: 14px; }
.saved-note { color: #155c3f; font-size: 13px; }
.editor-actions { display: flex; flex-direction: column; gap: 10px; padding-top: 12px; border-top: 1px solid var(--line); }
.status-actions { display: flex; flex-direction: column; gap: 10px; padding-top: 14px; border-top: 1px solid var(--line); }
.status-buttons, .confirmed-actions, .skip-form, .mismatch { display: flex; flex-direction: column; gap: 10px; }
.status-buttons { flex-direction: row; flex-wrap: wrap; }
.skip-input { min-height: 88px; width: 100%; box-sizing: border-box; }
.mismatch { padding: 14px; border: 1px solid #d6a66f; border-radius: 8px; background: #fff5e9; color: #704007; font-size: 13px; }
.confirmed-actions { align-items: flex-start; }
.primary-actions, .secondary-actions { display: flex; flex-wrap: wrap; gap: 10px; }
.danger { color: var(--error); }
.conflict { display: flex; flex-direction: column; gap: 10px; padding: 14px; border: 1px solid #d9a9a0; border-radius: 8px; background: #fdf1ef; }
.conflict-title { font-size: 14px; font-weight: 700; color: var(--error); }
.conflict-message { font-size: 13px; line-height: 1.55; }
.conflict-table { display: flex; flex-direction: column; }
.conflict-row { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1fr) minmax(0, 1fr); gap: 10px; padding: 8px 0; border-bottom: 1px solid #e8cfca; font-size: 13px; }
.conflict-row text { min-width: 0; overflow-wrap: anywhere; }
.conflict-row.heading { color: var(--muted); font-size: 12px; font-weight: 650; }
.conflict-actions { display: flex; flex-wrap: wrap; gap: 10px; }
@media (max-width: 899px) {
  .editor { padding: 16px; }
  .field-grid { grid-template-columns: 1fr; }
  .primary-actions .ui-button, .secondary-actions .ui-button { flex: 1 1 auto; }
  .status-actions { position: sticky; bottom: 0; z-index: 2; background: var(--surface, #fff); padding-bottom: 12px; }
  .status-buttons .ui-button { flex: 1 1 auto; }
}
</style>
