<script setup lang="ts">
import { computed, onUnmounted, ref, watch } from 'vue'
import { errorMessage, getIntakeItemOriginal, getInvoiceFileContent, getPurchase, reopenInvoice, updateInvoice, voidInvoice, type Invoice, type InvoiceLine, type Purchase } from '../../shared/api'
import { downloadAttachment } from '../../shared/platform/download'
import OriginalDocumentViewer from './OriginalDocumentViewer.vue'
import { displayName, t } from '../../shared/i18n'

const props = defineProps<{ invoice: Invoice; returnToBoard: boolean }>()
const emit = defineEmits<{ back: []; openExisting: [id: number]; currencyChanged: [invoice: Invoice]; reopened: [invoice: Invoice] }>()
const purchases = ref<Record<number, Purchase>>({})
const failedIds = ref<number[]>([])
const loading = ref(false)
const originalExpanded = ref(true)
const downloadError = ref('')
const editingCurrency = ref(false)
const currencyChoice = ref<'USD' | 'CNY'>('USD')
const currencySaving = ref(false)
const currencyError = ref('')
const reopening = ref(false)
const reopenError = ref('')
const deleting = ref(false)
const deleteError = ref('')
let requestSequence = 0
onUnmounted(() => { requestSequence += 1 })

const confirmed = computed(() => props.invoice.lines.filter((line) => line.status === 'confirmed'))
const skipped = computed(() => props.invoice.lines.filter((line) => line.status === 'skipped'))
const fileCount = computed(() => props.invoice.files.length + props.invoice.intake_sources.length)
const receiptCurrency = computed(() => props.invoice.currency || 'USD')
const hasRevisions = computed(() => Object.values(purchases.value).some((purchase) => purchase.revision_count > 0 || !!purchase.voided_at))

async function loadPurchases() {
  const sequence = ++requestSequence
  purchases.value = {}
  failedIds.value = []
  const ids = [...new Set(confirmed.value.map((line) => line.purchase_id).filter((id): id is number => id !== null))]
  loading.value = ids.length > 0
  const loaded: Record<number, Purchase> = {}
  const failures: number[] = []
  // A large invoice should not send every purchase request at once.
  for (let offset = 0; offset < ids.length; offset += 6) {
    const batch = await Promise.allSettled(ids.slice(offset, offset + 6).map((id) => getPurchase(id)))
    if (sequence !== requestSequence) return
    batch.forEach((result, index) => {
      const id = ids[offset + index]
      if (result.status === 'fulfilled') loaded[id] = result.value
      else failures.push(id)
    })
  }
  if (sequence !== requestSequence) return
  purchases.value = loaded
  failedIds.value = failures
  loading.value = false
}

watch(() => props.invoice, () => { void loadPurchases() }, { immediate: true })

function purchaseFor(line: InvoiceLine): Purchase | null {
  return line.purchase_id === null ? null : purchases.value[line.purchase_id] ?? null
}

function productName(purchase: Purchase): string {
  if (purchase.line_kind === 'adjustment') return purchase.original_description || t('invoices.receipt.adjustment')
  return displayName(purchase.food_item) || purchase.original_description || t('invoices.receipt.unnamed')
}

function description(purchase: Purchase): string | null {
  const value = purchase.original_description?.trim()
  return value && value !== productName(purchase) ? value : null
}

function grouped(value: string): string {
  const [whole, fraction] = value.split('.')
  return `${whole.replace(/\B(?=(\d{3})+(?!\d))/g, ',')}${fraction === undefined ? '' : `.${fraction}`}`
}

function money(value: string | null, currency: string | null): string {
  if (value === null) return t('invoices.receipt.unknownAmount')
  const sign = value.startsWith('-') ? '−' : ''
  const digits = grouped(sign ? value.slice(1) : value)
  if (currency === 'USD') return `${sign}$${digits}`
  if (currency === 'CNY') return `${sign}¥${digits}`
  return `${sign}${currency ? `${currency} ` : ''}${digits}`
}

function quantity(purchase: Purchase): string {
  if (purchase.quantity === null) return t('invoices.receipt.unknownQuantity')
  return `${grouped(purchase.quantity)}${purchase.purchase_unit ? ` ${purchase.purchase_unit}` : ''}`
}

/**
 * 对账对不上时，这一块摆在**整张原件上面**（2026-12-16 用户拍板，Q4）。
 *
 * ⚠️ 它原先在原件**后面**，而原件是不限高、整张铺在回执里的（2026-12-06 的展示
 * 方式，本次不动）。于是「请核对原件」这句话落在一屏到几屏之后，而它要人做的事
 * 正是对照上面那张原件。现在警示和**实际入库金额**一起前置到原件之前，人先知道
 * 差多少、再往下看原件。
 *
 * ⚠️ 原来那句「单据总额与完成时入库金额不一致，请核对原件」只说了「不一致」，
 * 没说差多少，人得自己滚到回执底部去找两个数。这里把数字写进话里。
 */
const reconciliationTitle = computed(() =>
  props.invoice.reconciliation.status === 'mismatch'
    ? t('invoices.receipt.alertMismatch')
    : t('invoices.receipt.alertNoDiff'))

const reconciliationMessage = computed(() => {
  const result = props.invoice.reconciliation
  const currency = receiptCurrency.value
  // 「完成入库时实际记进去的」= 完成那一刻服务端的对账结果，和回执底部那一行同源。
  const booked = result.confirmed_amount === null
    ? '' : t('invoices.receipt.bookedWas', { amount: money(result.confirmed_amount, currency) })
  switch (result.status) {
    case 'balanced': return ''
    case 'mismatch': return t('invoices.receipt.reconMismatch', {
      total: money(result.invoice_total ?? props.invoice.invoice_total, currency),
      booked: money(result.confirmed_amount, currency),
      difference: money(result.difference, currency),
    })
    case 'no_total': return t('invoices.receipt.reconNoTotal', { booked })
    case 'mixed_currencies': return t('invoices.receipt.reconMixed')
    case 'currency_required': return t('invoices.receipt.reconCurrencyRequired', { booked })
    case 'currency_mismatch': return t('invoices.receipt.reconCurrencyMismatch', { booked })
    default: return t('invoices.receipt.reconUnknown', { booked })
  }
})

async function downloadOriginal(fileId: number, name: string) {
  downloadError.value = ''
  try {
    downloadAttachment(await getInvoiceFileContent(props.invoice.id, fileId), name)
  } catch (error) {
    downloadError.value = errorMessage(error)
  }
}

async function downloadIntakeOriginal(batchId: number, itemId: number, name: string) {
  downloadError.value = ''
  try {
    downloadAttachment(await getIntakeItemOriginal(batchId, itemId), name)
  } catch (error) {
    downloadError.value = errorMessage(error)
  }
}

function beginCurrencyEdit() {
  currencyChoice.value = props.invoice.currency === 'CNY' ? 'CNY' : 'USD'
  currencyError.value = ''
  editingCurrency.value = true
}

async function saveCurrency() {
  if (currencySaving.value) return
  currencySaving.value = true
  currencyError.value = ''
  try {
    const stored = await updateInvoice(props.invoice.id, { currency: currencyChoice.value })
    editingCurrency.value = false
    emit('currencyChanged', stored)
  } catch (error) {
    currencyError.value = errorMessage(error)
  } finally {
    currencySaving.value = false
  }
}

async function reopenForEditing() {
  if (reopening.value || currencySaving.value) return
  reopening.value = true
  reopenError.value = ''
  try {
    emit('reopened', await reopenInvoice(props.invoice.id))
  } catch (error) {
    reopenError.value = errorMessage(error)
  } finally {
    reopening.value = false
  }
}

/**
 * 删掉这张已经入库的单据（2026-12-15 用户拍板，从单据库的卡片搬到这里）。
 *
 * ⚠️ 这个动作走的是 `voidInvoice`：**作废已入库的采购记录、连原件一起删**。在卡片
 * 上它和「重命名」并排蹲在同一行灰色小字里，读起来像「把这张卡片收掉」；摆在回执
 * 末尾，人是先看完上面那份采购明细才看见它的——要作废的就是那几行。
 *
 * 两道确认框照旧（措辞与单据库那条路一字不差，同一个动作不该有两种说法）：第一道
 * 说原件会一起删掉，第二道单说已入库的那几行。删完回到进来的地方，列表顺带重取。
 */
async function removeInvoice() {
  if (deleting.value || reopening.value || currencySaving.value) return
  const name = props.invoice.source_name
    ? t('invoices.receipt.deleteNamed', { name: props.invoice.source_name,
        date: props.invoice.invoice_date
          ? t('invoices.receipt.deleteNamedDate', { date: props.invoice.invoice_date }) : '' })
    : (props.invoice.invoice_date
        ? t('invoices.receipt.deleteDated', { date: props.invoice.invoice_date })
        : t('invoices.receipt.deleteThisOne'))
  const agreed = await new Promise<boolean>((resolve) => uni.showModal({
    title: t('invoices.receipt.deleteTitle'),
    content: t('invoices.receipt.deleteText', { name }),
    confirmText: t('invoices.receipt.deleteConfirm'), cancelText: t('invoices.receipt.cancel'),
    confirmColor: '#9a3b2f',
    success: (result) => resolve(Boolean(result.confirm)), fail: () => resolve(false)
  }))
  if (!agreed) return
  const bookedIds = confirmed.value.map((line) => line.id)
  if (bookedIds.length) {
    const agreedBooked = await new Promise<boolean>((resolve) => uni.showModal({
      title: t('invoices.receipt.deleteBookedTitle'),
      content: t('invoices.receipt.deleteBookedText', { n: bookedIds.length }),
      confirmText: t('invoices.receipt.deleteBookedConfirm'),
      cancelText: t('invoices.receipt.deleteBookedCancel'),
      confirmColor: '#9a3b2f',
      success: (result) => resolve(Boolean(result.confirm)), fail: () => resolve(false)
    }))
    if (!agreedBooked) return
  }
  deleting.value = true
  deleteError.value = ''
  try {
    await voidInvoice(props.invoice.id, bookedIds.length ? bookedIds : undefined)
    emit('back')
  } catch (error) {
    deleteError.value = errorMessage(error)
  } finally {
    deleting.value = false
  }
}
</script>

<template>
  <view class="receipt-page">
    <button class="back-link" @click="emit('back')">← {{ returnToBoard ? t('invoices.receipt.backToBoard') : t('invoices.receipt.backToList') }}</button>
    <view class="receipt ui-card">
      <view class="receipt-header">
        <view class="supplier-block">
          <text class="eyebrow">{{ t('invoices.receipt.eyebrow', { id: invoice.id }) }}</text>
          <text class="field-label">{{ t('invoices.receipt.vendorLabel') }}</text>
          <text class="supplier" role="heading" aria-level="1">{{ invoice.source_name || t('invoices.receipt.vendorBlank') }}</text>
          <view class="metadata">
            <text>{{ t('invoices.receipt.date', { date: invoice.invoice_date || t('invoices.receipt.dateBlank') }) }}</text>
          </view>
        </view>
        <view class="total-block">
          <view class="badges"><text class="status">{{ t('invoices.receipt.status') }}</text><text v-if="invoice.recognition.is_fake" class="demo">{{ t('invoices.receipt.demo') }}</text><button class="edit-receipt" :disabled="reopening || currencySaving" @click="reopenForEditing">{{ reopening ? t('invoices.receipt.reopening') : t('invoices.receipt.reopen') }}</button></view>
          <text v-if="reopenError" class="load-error reopen-error" role="alert">{{ reopenError }}</text>
          <text class="field-label">{{ t('invoices.receipt.totalLabel') }}</text>
          <text class="grand-total">{{ money(invoice.invoice_total, receiptCurrency) }}</text>
          <button v-if="!editingCurrency" class="currency-edit" @click="beginCurrencyEdit">{{ t('invoices.receipt.currencyEdit', { currency: receiptCurrency }) }}</button>
          <view v-else class="currency-form">
            <text>{{ t('invoices.receipt.currencyNote') }}</text>
            <picker :range="['USD', 'CNY']" :value="currencyChoice === 'CNY' ? 1 : 0" @change="currencyChoice = Number($event.detail.value) === 1 ? 'CNY' : 'USD'">
              <view class="ui-input currency-picker">{{ currencyChoice }} ▾</view>
            </picker>
            <view class="currency-actions"><button class="ui-button" :disabled="currencySaving" @click="saveCurrency">{{ t('invoices.receipt.save') }}</button><button class="ui-button secondary" :disabled="currencySaving" @click="editingCurrency = false">{{ t('invoices.receipt.cancel') }}</button></view>
            <text v-if="currencyError" class="load-error" role="alert">{{ currencyError }}</text>
          </view>
        </view>
      </view>

      <view class="summary-bar">
        <text>{{ t('invoices.receipt.recordedCount', { n: invoice.reconciliation.confirmed_count }) }}</text>
        <text>{{ t('invoices.receipt.skippedCount', { n: invoice.reconciliation.skipped_count }) }}</text>
        <text>{{ t('invoices.receipt.fileCount', { n: fileCount }) }}</text>
        <button v-if="fileCount" class="original-button" :aria-expanded="originalExpanded" @click="originalExpanded = !originalExpanded">{{ originalExpanded ? t('invoices.receipt.hideOriginal') : t('invoices.receipt.showOriginal') }}</button>
      </view>

      <!-- ⚠️ 差额警示和实际入库金额在**原件之前**（2026-12-16 用户拍板，Q4）：
           人先知道差多少，再往下对照整张原件。原件本身仍然完整展开，不限高、跟着
           页面一起滚（2026-12-06 的展示方式没有被推翻）。 -->
      <view v-if="reconciliationMessage" class="reconciliation-alert" role="alert">
        <text class="alert-title">{{ reconciliationTitle }}</text>
        <text class="alert-body">{{ reconciliationMessage }}</text>
      </view>

      <view v-if="originalExpanded && fileCount && invoice.entry_source !== 'import'" class="inline-original">
        <OriginalDocumentViewer :invoice-id="invoice.id" :files="invoice.files" :sources="invoice.intake_sources" :is-fake="invoice.recognition.is_fake" :focus="null" :visible="originalExpanded" fit-content />
      </view>

      <view v-if="originalExpanded && invoice.entry_source === 'import' && fileCount" class="import-files">
        <button v-for="file in invoice.files" :key="file.id" class="ui-button secondary" @click="downloadOriginal(file.id, file.original_name)">{{ t('invoices.receipt.downloadSheet', { name: file.original_name }) }}</button>
        <button v-for="source in invoice.intake_sources" :key="source.item_id" class="ui-button secondary" @click="downloadIntakeOriginal(source.batch_id, source.item_id, source.original_name)">{{ t('invoices.receipt.downloadSheetRow', { name: source.original_name, row: source.row_no ?? '' }) }}</button>
        <text v-if="downloadError" class="load-error" role="alert">{{ downloadError }}</text>
      </view>

      <view v-if="invoice.possible_duplicate_invoice_ids.length" class="duplicate-note" role="status">
        <text>{{ t('invoices.receipt.duplicate') }}</text>
        <button v-for="id in invoice.possible_duplicate_invoice_ids" :key="id" class="retry-button" @click="emit('openExisting', id)">{{ t('invoices.receipt.openDuplicate', { id }) }}</button>
      </view>

      <view v-if="hasRevisions" class="revision-note" role="status">{{ t('invoices.receipt.revisionNote') }}</view>

      <view class="items-heading"><text role="heading" aria-level="2">{{ t('invoices.receipt.itemsTitle') }}</text><text class="item-count">{{ t('invoices.receipt.itemCount', { n: confirmed.length }) }}</text></view>
      <view class="table-head" aria-hidden="true"><text>{{ t('invoices.receipt.headItem') }}</text><text>{{ t('invoices.receipt.headQuantity') }}</text><text>{{ t('invoices.receipt.headPrice') }}</text><text>{{ t('invoices.receipt.headAmount') }}</text></view>
      <view v-if="loading" class="loading-row" role="status">{{ t('invoices.receipt.loadingPurchases') }}</view>
      <view v-else-if="confirmed.length === 0" class="loading-row">{{ t('invoices.receipt.noItems') }}</view>
      <view v-else class="item-list">
        <view v-for="line in confirmed" :key="line.id" class="item-row" :class="{ voided: purchaseFor(line)?.voided_at }">
          <template v-if="purchaseFor(line)">
            <view class="item-name">
              <text class="product">{{ productName(purchaseFor(line)!) }}</text>
              <text v-if="description(purchaseFor(line)!)" class="description">{{ t('invoices.receipt.recordDescription', { text: description(purchaseFor(line)!) ?? '' }) }}</text>
              <text v-if="purchaseFor(line)!.line_kind === 'adjustment'" class="row-note">{{ t('invoices.receipt.adjustment') }}</text>
              <text v-if="purchaseFor(line)!.voided_at" class="row-note">{{ t('invoices.receipt.voidedPurchase') }}</text>
              <text v-else-if="purchaseFor(line)!.amount_mismatch" class="row-note">{{ t('invoices.receipt.amountMismatch') }}</text>
            </view>
            <text class="item-quantity">{{ quantity(purchaseFor(line)!) }}</text>
            <text class="item-price">{{ money(purchaseFor(line)!.unit_price, purchaseFor(line)!.currency) }}<text v-if="purchaseFor(line)!.purchase_unit" class="per-unit"> / {{ purchaseFor(line)!.purchase_unit }}</text></text>
            <text class="item-amount">{{ money(purchaseFor(line)!.line_amount, purchaseFor(line)!.currency) }}</text>
          </template>
          <template v-else>
            <view class="item-name"><text class="product">{{ line.description || t('invoices.receipt.lineNo', { n: line.line_no }) }}</text><text class="row-note">{{ line.purchase_id === null ? t('invoices.receipt.purchaseMissing') : t('invoices.receipt.purchaseReadFailed') }}</text></view>
            <text class="item-quantity">—</text><text class="item-price">—</text><text class="item-amount">—</text>
          </template>
        </view>
      </view>
      <view v-if="failedIds.length" class="load-error" role="alert">{{ t('invoices.receipt.loadError', { n: failedIds.length }) }}<button class="retry-button" @click="loadPurchases">{{ t('invoices.receipt.retry') }}</button></view>

      <view v-if="skipped.length" class="skipped-section">
        <text class="skipped-title">{{ t('invoices.receipt.skippedTitle', { n: skipped.length }) }}</text>
        <!--
          原因只在**真有**的时候摆（2026-12-15）。跳过不再要求写原因，
          原来那句「未填写原因」于是会挂在**每一行**上，把一个正常结果
          说成一件没做完的事。旧单据里存过的原因照旧显示。
        -->
        <view v-for="line in skipped" :key="line.id" class="skipped-row"><text>{{ line.description || t('invoices.receipt.lineNo', { n: line.line_no }) }}</text><text v-if="line.skip_reason">{{ line.skip_reason }}</text></view>
      </view>

      <view class="receipt-footer">
        <view><text class="footer-label">{{ t('invoices.receipt.footerBooked') }}</text><text class="footer-value">{{ money(invoice.reconciliation.confirmed_amount, receiptCurrency) }}</text></view>
        <view v-if="invoice.reconciliation.difference !== null"><text class="footer-label">{{ t('invoices.receipt.footerDifference') }}</text><text class="footer-value">{{ money(invoice.reconciliation.difference, receiptCurrency) }}</text></view>
        <text v-if="invoice.completed_at" class="completed-date">{{ t('invoices.receipt.completedAt', { date: invoice.completed_at.slice(0, 10) }) }}</text>
      </view>
    </view>

    <!-- ⚠️ 删除摆在回执**外面、最末尾**（2026-12-15 用户拍板，从单据库的卡片搬过来）：
         人是先看完上面那份采购明细才走到这里的，要作废的就是那几行。它不是回执的一
         部分，所以在卡片之外另起一块，不占回执里任何版面。 -->
    <view class="receipt-danger">
      <text class="danger-note">
        {{ t('invoices.receipt.deleteNote') }}<text v-if="confirmed.length">{{ t('invoices.receipt.deleteNoteBooked', { n: confirmed.length }) }}</text>{{ t('invoices.receipt.deleteNoteTail') }}
      </text>
      <button class="danger-button" :aria-label="t('invoices.receipt.deleteAria', { name: `${invoice.source_name || t('invoices.receipt.vendorBlank')}${invoice.invoice_date ? ` ${invoice.invoice_date}` : ''}` })"
        :disabled="deleting || reopening || currencySaving" @click="removeInvoice">{{ deleting ? t('invoices.receipt.deleting') : t('invoices.receipt.delete') }}</button>
      <text v-if="deleteError" class="load-error" role="alert">{{ deleteError }}</text>
    </view>
  </view>
</template>

<style scoped>
.receipt-page { max-width: 1160px; width: 100%; margin: 0 auto; display: flex; flex-direction: column; gap: 14px; }
.back-link { align-self: flex-start; min-height: 44px; margin: 0; padding: 7px 0; border: 0; background: transparent; color: var(--green); text-align: left; font-size: 16px; cursor: pointer; }
.back-link::after, .original-button::after, .retry-button::after { border: 0; }
.receipt { overflow: hidden; box-shadow: 0 12px 32px rgba(27, 57, 40, .05); }
.receipt-header { display: flex; justify-content: space-between; gap: 32px; padding: 28px 36px 24px; }
.supplier-block, .total-block { display: flex; flex-direction: column; gap: 6px; min-width: 0; }
.supplier-block { flex: 1; }
/* 字号那条覆盖删掉了：`tokens.css` 的 `.eyebrow` 第 8 次通查已经提到 14px
   （2026-12-19），再写一遍是一条不起作用的规则。这里只剩本页要的下边距。 */
.eyebrow { margin-bottom: 12px; }
.field-label { color: var(--muted); font-size: 14px; }
.supplier { font-size: clamp(23px, 2.4vw, 29px); font-weight: 750; line-height: 1.25; overflow-wrap: anywhere; }
.metadata { display: flex; flex-wrap: wrap; gap: 8px 22px; margin-top: 10px; color: var(--muted); font-size: 15px; }
.total-block { align-items: flex-end; text-align: right; }
.badges { display: flex; flex-wrap: wrap; justify-content: flex-end; gap: 7px; margin-bottom: 13px; }
.status, .demo { padding: 5px 10px; border-radius: 99px; background: #e7f3eb; color: var(--green); font-size: 14px; font-weight: 700; }
.demo { background: #fff2d8; color: #7b4a03; }
.edit-receipt { width: auto; min-height: 44px; margin: -6px -8px 0 8px; padding: 6px 8px; border: 0; background: transparent; color: var(--green); font-size: 16px; font-weight: 700; cursor: pointer; }
.edit-receipt::after { border: 0; }
.reopen-error { margin: 0; text-align: left; }
.grand-total { font-size: clamp(30px, 3.5vw, 43px); font-weight: 750; line-height: 1.15; white-space: nowrap; }
.currency-edit { min-height: 44px; margin: 0 -8px 0 0; padding: 8px; border: 0; background: transparent; color: var(--green); font-size: 14px; cursor: pointer; }
.currency-edit::after { border: 0; }
.currency-form { display: flex; flex-direction: column; align-items: flex-end; gap: 9px; max-width: 300px; color: var(--muted); font-size: 14px; line-height: 1.5; }
.currency-picker { min-width: 116px; text-align: left; color: var(--ink); }
.currency-actions { display: flex; gap: 8px; }
.currency-form .load-error { margin: 0; }
.summary-bar { display: flex; align-items: center; flex-wrap: wrap; gap: 10px 28px; min-height: 60px; padding: 10px 36px; background: #edf5ed; color: var(--ink); font-size: 15px; }
.summary-bar strong { font-size: 18px; }
.original-button { min-height: 44px; margin: 0 0 0 auto; padding: 8px 0; border: 0; background: transparent; color: var(--green); font-size: 16px; font-weight: 700; cursor: pointer; }
/* 不设高度：原件整张铺在回执里，跟着页面一起滚。原来这里是 min(72vh, 760px)，
   于是一张立着的收据只能露出上面三分之一，想看下半张要先在这个小格子里滚一遍。 */
.inline-original { margin: 20px 36px 0; overflow: hidden; border: 1px solid var(--line); border-radius: 8px; }
.import-files { display: flex; flex-wrap: wrap; gap: 8px; padding: 20px 36px 0; }
.import-files .ui-button { max-width: 100%; overflow-wrap: anywhere; }
.reconciliation-alert, .revision-note, .load-error { margin: 20px 36px 0; padding: 11px 14px; border-radius: 7px; background: #fff4df; color: #704007; font-size: 14px; line-height: 1.5; }
/* 前置的那一块自己带标题：状态不能只靠颜色，黄底之外还要有一句写出来的话
   （PRODUCT.md 无障碍硬要求、DESIGN.md「颜色加文字」）。 */
.reconciliation-alert { display: flex; flex-direction: column; gap: 4px; padding: 14px; }
.alert-title { font-size: 17px; font-weight: 700; }
.alert-body { font-size: 16px; line-height: 1.55; }
.duplicate-note { display: flex; align-items: center; flex-wrap: wrap; gap: 6px 12px; margin: 20px 36px 0; padding: 11px 14px; border-radius: 7px; background: #fff4df; color: #704007; font-size: 14px; }
.revision-note { background: #edf5ed; color: var(--muted); }
.items-heading { display: flex; justify-content: space-between; align-items: baseline; padding: 30px 36px 14px; font-size: 21px; font-weight: 700; }
.item-count { font-size: 15px; color: var(--muted); font-weight: 400; }
.table-head, .item-row { display: grid; grid-template-columns: minmax(0, 2.5fr) minmax(120px, 1fr) minmax(145px, 1.1fr) minmax(150px, 1.15fr); column-gap: 18px; align-items: center; }
.table-head { margin: 0 36px; padding: 13px 14px; border-top: 2px solid var(--ink); border-bottom: 1px solid var(--line); color: var(--muted); font-size: 15px; font-weight: 650; }
.table-head text:last-child { text-align: right; }
.item-list { padding: 0 36px; }
.item-row { min-height: 90px; padding: 17px 14px; border-bottom: 1px solid var(--line); }
.item-row.voided { background: #f9f5f2; }
.item-name { display: flex; flex-direction: column; gap: 5px; min-width: 0; }
.product { font-size: 20px; font-weight: 650; line-height: 1.3; overflow-wrap: anywhere; }
.description { color: var(--muted); font-size: 15px; line-height: 1.4; overflow-wrap: anywhere; }
.row-note { color: var(--warning); font-size: 14px; }
.item-quantity, .item-price, .item-amount { font-size: 18px; line-height: 1.35; overflow-wrap: anywhere; }
.item-amount { text-align: right; font-size: 21px; font-weight: 700; }
.per-unit { color: var(--muted); font-size: 14px; }
.loading-row { padding: 30px 50px; color: var(--muted); }
.retry-button { min-height: 44px; margin: 0 0 0 7px; padding: 2px 8px; border: 0; background: transparent; color: var(--green); font-size: 16px; font-weight: 700; cursor: pointer; }
.skipped-section { margin: 28px 36px 0; padding: 20px 14px 6px; border-top: 1px solid var(--line); }
.skipped-title { display: block; margin-bottom: 8px; color: var(--muted); font-size: 16px; font-weight: 700; }
.skipped-row { display: flex; justify-content: space-between; gap: 20px; padding: 10px 0; color: var(--muted); font-size: 15px; }
.skipped-row text:first-child { color: var(--ink); }
.receipt-footer { display: flex; align-items: flex-end; flex-wrap: wrap; gap: 20px 48px; margin: 30px 36px 0; padding: 22px 14px 28px; border-top: 2px solid var(--ink); }
.receipt-footer > view { display: flex; flex-direction: column; gap: 7px; }
.footer-label { color: var(--muted); font-size: 14px; }
.footer-value { font-size: 23px; font-weight: 700; }
.completed-date { margin-left: auto; color: var(--muted); font-size: 14px; }
/* 回执之外的末尾那一块：不吃 `.receipt` 的内边距，也不占回执里的版面。 */
.receipt-danger { display: flex; flex-direction: column; align-items: flex-start; gap: 6px; padding: 2px 2px 10px; }
.danger-note { max-width: 68ch; color: var(--muted); font-size: 15px; line-height: 1.6; }
/* 这一块里只有它一个按钮，而这一页上的动作（「修改」「币种 · 修改」「展开原件」）
   都是文字按钮，所以按 DESIGN.md「轻重跟着邻居走」用**红字**，不用红底实心——
   一张只读的回执上，最重的东西不该是「删除」。 */
.danger-button { width: auto; min-height: 44px; margin: 0; padding: 10px 14px 10px 0; border: 0; background: transparent; color: var(--error); font-size: 16px; font-weight: 700; text-align: left; cursor: pointer; }
.danger-button::after { border: 0; }
.danger-button:disabled { opacity: .54; cursor: not-allowed; }
.receipt-danger .load-error { margin: 0; }
@media (max-width: 700px) {
  .receipt-header { flex-direction: column; gap: 20px; padding: 22px 20px; }
  .total-block { align-items: flex-start; text-align: left; }
  .currency-form { align-items: flex-start; }
  .badges { justify-content: flex-start; margin: 0 0 4px; }
  .summary-bar { padding: 12px 20px; gap: 8px 17px; }
  .original-button { margin-left: 0; }
  .inline-original { margin: 16px 20px 0; }
  .items-heading { padding: 24px 20px 12px; }
  .table-head { display: none; }
  .item-list { padding: 0 20px; }
  .item-row { grid-template-columns: minmax(0, 1fr) auto; gap: 8px 16px; min-height: 0; padding: 17px 0; }
  .item-name { grid-column: 1 / -1; grid-row: 1; }
  .item-quantity { grid-column: 1; grid-row: 2; color: var(--muted); font-size: 16px; }
  .item-amount { grid-column: 2; grid-row: 2; align-self: start; font-size: 20px; white-space: nowrap; }
  .item-price { grid-column: 1 / -1; grid-row: 3; color: var(--muted); font-size: 16px; }
  .product { font-size: 19px; }
  .reconciliation-alert, .revision-note, .load-error, .duplicate-note { margin: 16px 20px 0; }
  .import-files { padding: 16px 20px 0; }
  .skipped-section { margin: 24px 20px 0; }
  .receipt-footer { margin: 24px 20px 0; padding: 20px 0 24px; gap: 20px 32px; }
  .completed-date { margin-left: 0; width: 100%; }
}
</style>
