/**
 * 第一摊：**识别门禁与轮询**。
 *
 * 「这一页现在该给人看什么」只在这里判断：识别还在跑就不渲染审核区（`extractionGate`
 * 非 null 时主文件整块不挂），跑完落定那一刻把行读回来，失败时给重试与手工录入
 * 两条路。`ExtractionStatus` 那张卡自己报状态，这里只接着它的话。
 *
 * ⚠️ 门禁判断与文案一个字没改（2026-12-14 第 5 批只是搬家）。
 */
import { computed, ref, watch } from 'vue'
import { errorMessage, getInvoice, startExtraction, type ExtractionJob } from '../../../shared/api'
import { confirmAction } from './confirmAction'
import type { ActionBus, InvoiceStore } from './types'
import { t } from '../../../shared/i18n'

export interface ExtractionDeps {
  /** 识别失败后「加一行」走的仍是表单那一侧的加行。 */
  addLine: () => Promise<void>
}

export function useExtractionGate(store: InvoiceStore, actions: ActionBus, deps: ExtractionDeps) {
  /** 识别任务卡自己报它有没有话说；只有 'done' 可以藏起来。 */
  const extractionActivity = ref<'loading' | 'busy' | 'failed' | 'warned' | 'done' | 'none' | 'error'>('loading')
  const extractionJobs = ref<ExtractionJob[]>([])
  const extractionSettling = ref(false)
  const extractionSettleError = ref('')
  const waitingLong = ref(false)
  const originalOnly = ref(false)
  const manualAfterFailure = ref(false)
  const extractionStatus = ref<{ refresh: () => Promise<void> } | null>(null)
  let waitTimer: ReturnType<typeof setTimeout> | null = null

  const extractionGate = computed<'loading' | 'busy' | 'failed' | 'error' | null>(() => {
    const invoice = store.invoice.value
    if (!invoice || invoice.entry_source === 'import' || invoice.status === 'voided') return null
    if (extractionSettling.value) return 'loading'
    if (extractionSettleError.value || extractionActivity.value === 'error') return 'error'
    if (extractionActivity.value === 'loading') return 'loading'
    if (extractionActivity.value === 'busy') return 'busy'
    // A failed attempt may leave earlier or manually entered lines intact. Once
    // there are lines to review, show them with the failure card above the form.
    if (extractionActivity.value === 'failed' && !manualAfterFailure.value && invoice.lines.length === 0) return 'failed'
    return null
  })

  /**
   * 「识别进度」这张卡什么时候不该出现（第 17 节 ③）。
   *
   * 批次来的单据没有自己的 `files`——原件挂在 `intake_sources` 上，识别在整理页就已经
   * 做完了，这张单据上**永远不会有**识别任务。于是这张卡只会写一句「请先上传可识别
   * 的单据文件。」，而用户面前明明摆着原件和识别出来的行。它占掉的是表格和原件的
   * 位置，却一个问题也回答不了。
   *
   * ⚠️ 只有 `none`（既没有任务、也没有可识别的文件）才藏。真的有任务在跑、失败或
   * 带着警告时照常显示——那几种状态要么需要等，要么需要人动手。
   */
  const extractionSilent = computed(() => {
    const item = store.invoice.value
    return !!item && item.files.length === 0 && item.intake_sources.length > 0
      && extractionActivity.value === 'none'
  })

  const waitingText = computed(() => extractionJobs.value.some((job) => job.status === 'running')
    ? t('invoices.extraction.waitingBusy')
    : t('invoices.extraction.waitingQueued'))

  watch(extractionGate, (gate) => {
    if (waitTimer !== null) { clearTimeout(waitTimer); waitTimer = null }
    waitingLong.value = false
    if (gate === 'busy') waitTimer = setTimeout(() => { waitingLong.value = true }, 20_000)
  })

  /** Keep the review DOM absent until the finished job's lines have been reread. */
  async function extractionFinished() {
    if (store.invoiceId() === null) return
    extractionSettling.value = true
    extractionSettleError.value = ''
    const sequence = store.claim()
    try {
      const item = await getInvoice(store.invoiceId()!)
      if (!store.isCurrent(sequence)) return
      store.adopt(item)
      store.emitSaved()
    } catch (error) {
      if (store.isCurrent(sequence)) extractionSettleError.value = errorMessage(error)
    } finally {
      if (store.isCurrent(sequence)) extractionSettling.value = false
    }
  }

  async function retryExtraction() {
    if (!await actions.prepare() || !store.invoice.value) return
    const id = store.invoice.value.id
    if (!await confirmAction(t('invoices.extraction.rereadTitle'), t('invoices.extraction.rereadText'))) return
    actions.busy.value = true
    extractionSettling.value = true
    originalOnly.value = false
    manualAfterFailure.value = false
    try {
      await startExtraction(id)
      actions.note.value = t('invoices.extraction.rereadStarted')
    } catch (error) {
      actions.error.value = t('invoices.extraction.rereadFailed', { message: errorMessage(error) })
    } finally {
      await actions.sync()
      extractionSettling.value = false
      actions.busy.value = false
    }
  }

  async function enterManualReview() {
    manualAfterFailure.value = true
    originalOnly.value = false
    await deps.addLine()
  }

  /** 换了一张单据：门禁回到「还没读」，等新的那一张自己报状态。 */
  function resetForInvoice() {
    extractionActivity.value = 'loading'
    extractionJobs.value = []
    extractionSettling.value = false
    extractionSettleError.value = ''
    waitingLong.value = false
    originalOnly.value = false
    manualAfterFailure.value = false
  }

  function stop() {
    if (waitTimer !== null) clearTimeout(waitTimer)
  }

  return {
    extractionActivity, extractionJobs, extractionSettling, extractionSettleError,
    waitingLong, originalOnly, manualAfterFailure, extractionStatus,
    extractionGate, extractionSilent, waitingText,
    extractionFinished, retryExtraction, enterManualReview, resetForInvoice, stop
  }
}
