<script setup lang="ts">
import { computed, onUnmounted, ref, watch } from 'vue'
import { ApiError, errorMessage, getInvoice, reviseIntakeReviewClassification, updateInvoice } from '../../shared/api'
import type { Invoice, InvoiceHeaderInput } from '../../shared/api'
import { registerLeaveGuard } from '../../shared/platform/leaveGuard'
import { readDocumentEvidence } from './evidence'
import { plainAmount } from './lineDraft'
import DateFieldInput from './DateFieldInput.vue'
import { t, type DictKey } from '../../shared/i18n'

type HeaderKey = keyof InvoiceHeaderInput
const fields: { key: HeaderKey; labelKey: DictKey }[] = [
  { key: 'source_name', labelKey: 'invoices.header.fieldSource' },
  { key: 'invoice_date', labelKey: 'invoices.header.fieldDate' },
  { key: 'invoice_number', labelKey: 'invoices.header.fieldNumber' },
  { key: 'currency', labelKey: 'invoices.header.fieldCurrency' },
  { key: 'invoice_total', labelKey: 'invoices.header.fieldTotal' }
]
const evidenceKey: Record<HeaderKey, string> = {
  source_name: 'supplier', invoice_date: 'invoice_date', invoice_number: 'invoice_number',
  currency: 'currency', invoice_total: 'invoice_total'
}
type HeaderForm = Record<HeaderKey, string>
const props = defineProps<{ invoice: Invoice; canManage: boolean }>()
const emit = defineEmits<{ stored: [invoice: Invoice] }>()
const form = ref<HeaderForm>({ source_name: '', invoice_date: '', invoice_number: '', currency: 'USD', invoice_total: '' })
const baseline = ref<HeaderForm>({ ...form.value })
const editingSuggestions = ref<Set<HeaderKey>>(new Set())
const saving = ref(false)
let saveTask: Promise<boolean> | null = null
const errorText = ref('')
const fieldError = ref<Record<string, string>>({})
const evidence = computed(() => readDocumentEvidence(props.invoice.recognition.raw_document_fields))
/**
 * 纸面上读出来的商家，一个值而已。
 *
 * ⚠️ 这里原来摊开四行识别线索（纸面英文名、中文名、模型摘录、模型之间读法不一致
 * ……）。用户 2026-11-24 的话是「识别来源下面不需要讲一堆证据」——那几行回答的是
 * 「系统是怎么想的」，而老板要回答的是「这张纸上的商家对不对」。所以只留**一个
 * 值**，而且只在它和当前填着的不一样时才说出来（见下）：对得上的时候，把同一个
 * 名字再印一遍什么也没说。完整证据仍在 `raw_document_fields` 里，没有删数据。
 */
const paperSource = computed(() => {
  const field = evidence.value?.fields.find((item) => item.key === 'supplier')
  return field?.status === 'recognized' ? field.rawText?.trim() || null : null
})
/** 用户在这一页上点过「此来源正确」——只管这一次打开，不写库。 */
const sourceCheckedName = ref<string | null>(null)
/**
 * 来源这一格也给「此来源正确 / 修改」那一对（2026-11-24 反馈，第 17 节 ⑤）。
 *
 * 为什么不能只靠上面那条通用的 `suggestion()`：批次来的单据，商家在整理页就被人
 * 确认过了，`header_reviewed_fields` 里已经有 `source_name`，于是通用分支一个按钮
 * 都不给，来源成了这一页上唯一没有绿/红按钮的字段。而整理页上的商家**可能是整组
 * 带上的**（一张 KUN KEE 的纸被拖进 NEW MOY'S 组就会这样，第 17 节 ②），对着左边
 * 的原件复核一次正是这一页该干的事。
 *
 * ⚠️ 这一对**不挂「AI 识别 · 待核对」**那个标签：人已经确认过的东西再说一次「待
 * 核对」是假话。点「此来源正确」也不写库——库里本来就记着它已被确认，这一下只是
 * 「我看过了」，所以刷新之后会再出现一次。
 */
const sourceReview = computed(() => props.canManage && sourceCheckedName.value !== form.value.source_name.trim()
  && !editingSuggestions.value.has('source_name')
  && suggestion('source_name') === null
  && paperSource.value !== null && form.value.source_name.trim() !== '')
/** 纸面读的和填着的不是同一家——这一句才值得占一行。 */
const sourceMismatch = computed(() =>
  sourceReview.value && paperSource.value !== form.value.source_name.trim() ? paperSource.value : null)

function values(item: Invoice): HeaderForm {
  return {
    source_name: item.source_name ?? '', invoice_date: item.invoice_date ?? '',
    invoice_number: item.invoice_number ?? '', currency: item.currency ?? 'USD',
    invoice_total: item.invoice_total ?? ''
  }
}
function reset(item: Invoice, preserveSourceCheck = false) {
  const checkedSource = preserveSourceCheck && sourceCheckedName.value === (item.source_name ?? '').trim()
  form.value = values(item)
  baseline.value = values(item)
  editingSuggestions.value = new Set()
  fieldError.value = {}
  errorText.value = ''
  if (!checkedSource) sourceCheckedName.value = null
}
const dirty = computed(() => fields.some(({ key }) => form.value[key] !== baseline.value[key]) || editingSuggestions.value.size > 0)
watch(() => props.invoice.id, () => reset(props.invoice), { immediate: true })
// Saving another header field replaces the invoice prop. Keep the user's source
// check while the source itself has not changed; a different source needs review.
watch(() => props.invoice, (item) => { if (!dirty.value) reset(item, true) })

function suggestion(key: HeaderKey): string | null {
  if (!props.canManage || props.invoice.header_reviewed_fields.includes(key) || editingSuggestions.value.has(key)) return null
  const field = evidence.value?.fields.find((item) => item.key === evidenceKey[key])
  if (field?.status !== 'recognized') return null
  return values(props.invoice)[key] || field.rawText || null
}

async function save(keys?: HeaderKey[]): Promise<boolean> {
  if (!props.canManage) return false
  if (saveTask) {
    if (!await saveTask) return false
    return save(keys)
  }
  const task = saveOnce(keys)
  saveTask = task
  try { return await task } finally { if (saveTask === task) saveTask = null }
}

async function saveOnce(keys?: HeaderKey[]): Promise<boolean> {
  errorText.value = ''
  fieldError.value = {}
  const changed = (keys ?? fields.map(({ key }) => key)).filter((key) =>
    form.value[key] !== baseline.value[key] || editingSuggestions.value.has(key))
  if (!changed.length) return true
  const submitted = { ...form.value }
  const patch: Partial<InvoiceHeaderInput> = {}
  for (const key of changed) patch[key] = key === 'currency' ? form.value[key] || 'USD' : form.value[key].trim() || null
  if (patch.invoice_total !== undefined && patch.invoice_total !== null && !/^\d+(?:\.\d{1,2})?$/.test(patch.invoice_total)) {
    fieldError.value = { invoice_total: t('invoices.header.badTotal') }
    return false
  }
  const classificationChanged = props.invoice.intake_sources.length > 0 &&
    (patch.invoice_date !== undefined || patch.source_name !== undefined)
  if (classificationChanged && (!form.value.invoice_date.trim() || !form.value.source_name.trim())) {
    fieldError.value = { invoice_date: t('invoices.header.keepDateAndSource') }
    return false
  }
  saving.value = true
  try {
    let stored: Invoice
    if (classificationChanged) {
      const sources = props.invoice.intake_sources
      await reviseIntakeReviewClassification(sources[0]!.batch_id, props.invoice.id,
        sources.map((source) => ({ id: source.item_id, version: source.version })),
        form.value.invoice_date.trim(), form.value.source_name.trim())
      delete patch.invoice_date
      delete patch.source_name
      stored = Object.keys(patch).length ? await updateInvoice(props.invoice.id, patch) : await getInvoice(props.invoice.id)
    } else {
      stored = await updateInvoice(props.invoice.id, patch)
    }
    const next = values(stored)
    const current = { ...form.value }
    for (const key of changed) {
      if (current[key] === submitted[key]) current[key] = next[key]
    }
    form.value = current
    baseline.value = { ...baseline.value, ...Object.fromEntries(changed.map((key) => [key, next[key]])) }
    editingSuggestions.value = new Set([...editingSuggestions.value].filter((key) => !changed.includes(key)))
    emit('stored', stored)
    return true
  } catch (error) {
    errorText.value = errorMessage(error)
    if (error instanceof ApiError && typeof error.details?.field === 'string') {
      fieldError.value = { [error.details.field]: error.message }
    }
    return false
  } finally { saving.value = false }
}

async function savePending(): Promise<boolean> {
  while (saveTask || dirty.value) {
    if (!await save()) return false
  }
  return true
}

function accept(key: HeaderKey) {
  const value = suggestion(key)
  if (!value) return
  const invoiceId = props.invoice.id
  // 纸上的总额印的是「$1,040.00」，这个框只收 `1040.00`。照单收下会存不进去，
  // 而失败只会在行那边显示成「请先检查并保存单据信息」（多文件计划 M12）。
  form.value[key] = key === 'invoice_total' ? plainAmount(value) : value
  editingSuggestions.value = new Set([...editingSuggestions.value, key])
  void save([key]).then((ok) => {
    if (ok && key === 'source_name' && props.invoice.id === invoiceId) sourceCheckedName.value = form.value.source_name.trim()
  })
}
function edit(key: HeaderKey) {
  const value = suggestion(key)
  if (value) form.value[key] = key === 'invoice_total' ? plainAmount(value) : value
  editingSuggestions.value = new Set([...editingSuggestions.value, key])
  if (key === 'source_name') sourceCheckedName.value = null
}
/** 「此来源正确」：这一格的值已经在库里，点一下只是把这一对收起来。 */
function confirmSource() {
  sourceCheckedName.value = form.value.source_name.trim()
}

/**
 * 打开单据时一次认掉所有预填的头部格子（2026-12-06 用户决定）。
 *
 * 逐格的「此数据正确」在导师第 1 条那 30 下里占了一半，而 `crosscheck` 分歧的
 * 字段**根本不会预填**（`integrations/crosscheck.py`：一致才预填，分歧必须人填），
 * 所以这里认掉的恰好是「几个模型都读成同一个值」的那些，留空的仍然要人填。
 *
 * ⚠️ **这与行内三格的放行依据不同，代价也不同。** `_released_cells()` 放行数字靠
 * 的是本地算术（各行金额和 = 纸面总额、数量×单价 = 金额）；头部这几格**没有任何
 * 算术能复核**，依据只有「模型彼此同意」——而步骤 07 实测过模型会编造，编造出来
 * 的值看起来和真值一样。其中 `source_name` 与 `invoice_date` 是写进价格历史的键
 * （哪一家、哪一天），认错了会污染后面的涨价判断，且这一页上不再有任何一处提醒人
 * 去看它。**用户 2026-12-06 明确要了这个形状**，代价记在这里。
 *
 * 一次 `save(keys)` 写完，不是 N 次 PUT：这是「打开页面」这一下，不是人点了 N 次。
 */
async function acceptAllSuggestions(): Promise<boolean> {
  if (!props.canManage) return false
  const filled: HeaderKey[] = []
  for (const { key } of fields) {
    const value = suggestion(key)
    if (!value) continue
    // 纸上印的是「$1,040.00」，总额框只收 `1040.00`（多文件计划 M12）——与 accept() 同一条。
    form.value[key] = key === 'invoice_total' ? plainAmount(value) : value
    filled.push(key)
  }
  // 来源那一对（`sourceReview`）本来就不写库，收起来即可。
  const source = form.value.source_name.trim()
  if (!filled.length) {
    if (source) sourceCheckedName.value = source
    return false
  }
  editingSuggestions.value = new Set([...editingSuggestions.value, ...filled])
  const ok = await save(filled)
  if (ok && source) sourceCheckedName.value = form.value.source_name.trim()
  return ok
}
function changeCurrency(value: string | number) {
  form.value.currency = ['USD', 'CNY'][Number(value)] ?? 'USD'
  void save(['currency'])
}
function changeDate(value: string) {
  form.value.invoice_date = value
  if (value) void save(['invoice_date'])
}
const stopGuard = registerLeaveGuard(
  () => dirty.value ? t('invoices.header.leaveGuard') : null,
  () => reset(props.invoice)
)
defineExpose({ hasUnsavedChanges: () => dirty.value || saving.value, savePending, acceptAllSuggestions })
onUnmounted(stopGuard)
</script>

<template>
  <view class="ui-card header-card" role="region" :aria-label="t('invoices.header.region')">
    <text class="section-title" role="heading" aria-level="2">{{ t('invoices.header.title') }}</text>
    <text v-if="invoice.recognition.is_fake" class="muted">{{ t('invoices.header.demo') }}</text>
    <text class="muted">{{ t('invoices.header.lede') }}</text>
    <text v-if="invoice.intake_sources.length" class="muted">{{ t('invoices.header.syncNote', { n: invoice.intake_sources.length }) }}</text>
    <view class="header-grid">
      <view v-for="field in fields" :key="field.key" class="field">
        <view class="field-heading"><text class="label">{{ t(field.labelKey) }}</text><text v-if="suggestion(field.key)" class="ai-badge">{{ t('invoices.header.aiBadge') }}</text></view>
        <template v-if="canManage">
          <view v-if="field.key === 'currency' && !suggestion(field.key)">
            <picker :range="['USD', 'CNY']" :value="['USD', 'CNY'].indexOf(form.currency)" @change="changeCurrency($event.detail.value)"><view class="ui-input picker-text">{{ form.currency }}</view></picker>
          </view>
          <DateFieldInput v-else-if="field.key === 'invoice_date' && !suggestion(field.key)" :model-value="form.invoice_date" :label="t('invoices.header.fieldDateShort')" @update:model-value="changeDate" />
          <view v-else-if="suggestion(field.key)" class="suggestion-chip">{{ t('invoices.header.suggestion', { text: suggestion(field.key) ?? '' }) }}</view>
          <!-- 通用输入框：单号、总额、供应商走这里。**日期走不到这一支**——无候选时
               命中上面的 DateFieldInput，有候选时命中下面的 chip，点「修改」把候选置空
               之后又落回 DateFieldInput。所以这里原先那个 `invoice_date ? 'YYYY-MM-DD'`
               的占位字是够不到的死代码（2026-12-15 核实），去掉了。 -->
          <input v-else v-model="form[field.key]" class="ui-input" :inputmode="field.key === 'invoice_total' ? 'decimal' : 'text'" :aria-label="t(field.labelKey)" :placeholder="t('invoices.header.placeholder')" @blur="save([field.key])" />
          <view v-if="suggestion(field.key)" class="ai-review"><text>{{ t('invoices.header.checkAgainstOriginal') }}</text><view class="ai-actions"><button class="accept" :disabled="saving" @click="accept(field.key)">{{ field.key === 'source_name' ? t('invoices.header.acceptSource') : t('invoices.header.accept') }}</button><button class="edit" :disabled="saving" @click="edit(field.key)">{{ t('invoices.header.edit') }}</button></view></view>
          <!-- 已经确认过的来源：同一对按钮，没有「待核对」那个假标签（第 17 节 ⑤）。 -->
          <view v-else-if="field.key === 'source_name' && sourceReview" class="ai-review">
            <text>{{ sourceMismatch ? t('invoices.header.sourceFromPaper', { text: sourceMismatch }) : t('invoices.header.checkSource') }}</text>
            <view class="ai-actions">
              <button class="accept" :disabled="saving" @click="confirmSource">{{ t('invoices.header.acceptSource') }}</button>
              <button class="edit" :disabled="saving" @click="edit('source_name')">{{ t('invoices.header.edit') }}</button>
            </view>
          </view>
          <text v-if="fieldError[field.key]" class="field-error" role="alert">{{ fieldError[field.key] }}</text>
        </template>
        <text v-else>{{ form[field.key] || t('invoices.header.placeholder') }}</text>
      </view>
    </view>
    <text v-if="errorText" class="field-error" role="alert">{{ errorText }}</text>
    <view v-if="dirty && canManage" class="form-actions"><button class="ui-button secondary" :disabled="saving" @click="save()">{{ saving ? t('invoices.header.saving') : t('invoices.header.save') }}</button><button class="ui-button ghost" :disabled="saving" @click="reset(invoice)">{{ t('invoices.header.discard') }}</button></view>
  </view>
</template>

<style scoped>
.header-card { display:flex; flex-direction:column; gap:16px; padding:22px; min-width:0; }
.section-title { font-size:18px; font-weight:650; }
.header-grid { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:18px 24px; }
.field { display:flex; flex-direction:column; gap:7px; min-width:0; }
.field-heading { display:flex; justify-content:space-between; gap:8px; }
.label, .muted { color:var(--muted); font-size: 14px; }
.ai-badge { color:var(--muted); font-size: 14px; }
.suggested::placeholder { color:#8b9790; opacity:1; }
.ai-review { display:flex; align-items:center; justify-content:space-between; gap:10px; flex-wrap:wrap; color:var(--muted); font-size: 14px; }
.ai-actions, .form-actions { display:flex; gap:8px; flex-wrap:wrap; }
.ai-actions button { width:auto; min-height:44px; margin:0; padding:8px 12px; border:1px solid var(--line); font-size: 14px; }
.ai-actions button::after { border:0; }
.accept { background:var(--green); border-color:var(--green); color:#fff; }
.edit { background:#fff; color:var(--ink); }
.suggestion-chip { width:fit-content; max-width:100%; padding:8px 10px; border:1px dashed var(--green); border-radius:7px; color:var(--ink); overflow-wrap:anywhere; }
.picker-text { display:flex; align-items:center; }
.field-error { color:var(--error); font-size: 14px; }
@media (max-width:899px) { .header-card { padding:16px; } .header-grid { grid-template-columns:1fr; gap:14px; } }
</style>
