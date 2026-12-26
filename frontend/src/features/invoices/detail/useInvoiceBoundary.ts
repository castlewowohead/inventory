/**
 * 第二摊：**拆出 / 并入另一张单据**。
 *
 * 单据边界只认纸面单号，读不出单号就一页一张（docs/multifiles.md 第 12 节）。
 * 那条规则宁可多拆：合错了两张发票的金额会相加，而「各行之和对不上单据总额」
 * 这个检查正好因此失效；拆错了在这里一眼看得见，并回去就是。
 * 没有这个入口，一张读不出单号的两页发票就再也合不回一张。
 */
import { computed, ref } from 'vue'
import {
  errorMessage, getInvoices, reassignIntakeReviewContents, type Invoice
} from '../../../shared/api'
import { confirmAction } from './confirmAction'
import type { InvoiceStore } from './types'
import { t } from '../../../shared/i18n'

export interface BoundaryDeps {
  /** 整张并走之后这张草稿已经作废，主文件据此换到目标单据上。 */
  openExisting: (invoiceId: number) => void
}

export function useInvoiceBoundary(store: InvoiceStore, deps: BoundaryDeps) {
  /** 选中的整理内容（`intake_sources` 的 `item_id`）。 */
  const selectedSources = ref<number[]>([])
  const mergeTargetId = ref<number | null>(null)
  const mergeCandidates = ref<Invoice[]>([])
  const boundaryBusy = ref(false)
  const boundaryError = ref('')
  const boundaryNote = ref('')

  const intakeBatchId = computed(() => store.invoice.value?.intake_sources[0]?.batch_id ?? null)
  /** 已经入账的行不能靠挪页改归属，那条路是撤销确认。 */
  const canReassign = computed(() => !!store.invoice.value && store.canManage.value
    && store.invoice.value.intake_sources.length > 0
    && store.invoice.value.reconciliation.confirmed_count === 0)
  const canSplit = computed(() => canReassign.value && selectedSources.value.length > 0
    && selectedSources.value.length < (store.invoice.value?.intake_sources.length ?? 0))

  function toggleSource(itemId: number) {
    selectedSources.value = selectedSources.value.includes(itemId)
      ? selectedSources.value.filter((value) => value !== itemId)
      : [...selectedSources.value, itemId]
  }

  function sourceEntries(itemIds: number[]) {
    return (store.invoice.value?.intake_sources ?? [])
      .filter((source) => itemIds.includes(source.item_id))
      .map((source) => ({ id: source.item_id, version: source.version }))
  }

  /**
   * 能并进去的其它草稿：同一批次、同一天、同一商家、还没入账过。
   *
   * 这四个条件是服务端自己的规则，先在界面上筛一遍，免得让人选中一个必然被拒的
   * 目标。真正的判定仍在服务端，被拒的理由原样显示出来。
   */
  async function loadMergeCandidates() {
    const item = store.invoice.value
    mergeCandidates.value = []
    mergeTargetId.value = null
    if (!item || !item.invoice_date || !item.source_name || intakeBatchId.value === null) return
    const page = await getInvoices(`?completed=false&limit=50`
      + `&date_from=${item.invoice_date}&date_to=${item.invoice_date}`
      + `&source=${encodeURIComponent(item.source_name)}`)
    mergeCandidates.value = page.items.filter((row) => row.id !== item.id
      && row.entry_source === item.entry_source
      && row.reconciliation.confirmed_count === 0
      && row.intake_sources.some((source) => source.batch_id === intakeBatchId.value))
  }

  async function runReassign(itemIds: number[], targetInvoiceId?: number) {
    const item = store.invoice.value
    if (!item || intakeBatchId.value === null || boundaryBusy.value) return
    boundaryBusy.value = true
    boundaryError.value = ''
    boundaryNote.value = ''
    try {
      const result = await reassignIntakeReviewContents(
        intakeBatchId.value, item.id, sourceEntries(itemIds), targetInvoiceId
      )
      selectedSources.value = []
      if (result.source_invoice_id === item.id && itemIds.length === item.intake_sources.length) {
        // 整张并走之后这张草稿已经作废，留在这里只会显示一张空单据。
        store.emitSaved()
        deps.openExisting(result.target_invoice_id)
        return
      }
      boundaryNote.value = result.created
        ? t('invoices.boundary.splitDone', { id: result.target_invoice_id })
        : t('invoices.boundary.mergeDone', { id: result.target_invoice_id })
      store.emitSaved()
      await store.refreshQuiet()
      await loadMergeCandidates()
    } catch (error) {
      boundaryError.value = errorMessage(error)
    } finally {
      boundaryBusy.value = false
    }
  }

  async function splitSelected() {
    if (!canSplit.value) return
    if (!await confirmAction(t('invoices.boundary.splitTitle'), t('invoices.boundary.splitText'))) return
    await runReassign(selectedSources.value)
  }

  async function mergeIntoTarget() {
    const item = store.invoice.value
    if (!item || mergeTargetId.value === null) return
    if (!await confirmAction(t('invoices.boundary.mergeTitle'),
      t('invoices.boundary.mergeText', { n: item.intake_sources.length, id: mergeTargetId.value ?? '' }))) return
    await runReassign(item.intake_sources.map((source) => source.item_id), mergeTargetId.value)
  }

  /** 原件清单开合时清一遍：上一次的选中与回话不该跨一次开合留着。 */
  function resetSelection() {
    boundaryError.value = ''
    boundaryNote.value = ''
    selectedSources.value = []
  }

  return {
    selectedSources, mergeTargetId, mergeCandidates, boundaryBusy, boundaryError, boundaryNote,
    intakeBatchId, canReassign, canSplit,
    toggleSource, loadMergeCandidates, splitSelected, mergeIntoTarget, resetSelection
  }
}
