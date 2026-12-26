/**
 * 第三摊：**原件管理与「补传文件」**。
 *
 * 原件操作从左侧查看器的工具条打开（「管理原件」），页面底部不再有「原件文件」
 * 卡片。原「单据更多操作」菜单里的三样——重新提取、识别记录、删除拍坏文件——
 * 都是对着这些原件做的事，所以也住在这张抽屉里。
 *
 * ⚠️ 删除整张单据与「这不是进货单」**不在这里**：那两样不是对原件做的事，它们
 * 在页面右上角，留在主文件里。
 */
import { ref } from 'vue'
import {
  deleteInvoiceFile, errorMessage, getIntakeItemOriginal, getInvoiceFileContent
} from '../../../shared/api'
import { downloadAttachment } from '../../../shared/platform/download'
import { t } from '../../../shared/i18n'
import { confirmAction } from './confirmAction'
import type { ActionBus, InvoiceStore } from './types'

export interface FilesDeps {
  /** 抽屉里能不能拆页/并单；展开时才去查可并入的草稿。 */
  canReassign: () => boolean
  loadMergeCandidates: () => Promise<void>
  resetBoundarySelection: () => void
  /** 补传完成后整页重读：页序与计数以服务端为准。 */
  reload: () => Promise<void>
}

export function useInvoiceFiles(store: InvoiceStore, actions: ActionBus, deps: FilesDeps) {
  /** 原件清单与识别诊断保留折叠；单据信息始终展开。 */
  const filesOpen = ref(false)
  const diagnosticsOpen = ref(false)
  const appending = ref(false)
  const originalDownloadError = ref('')

  /** 展开原件清单时才去查可并入的草稿：收着的时候没人需要这份名单。 */
  function toggleFiles() {
    filesOpen.value = !filesOpen.value
    deps.resetBoundarySelection()
    if (filesOpen.value && deps.canReassign()) void deps.loadMergeCandidates()
  }

  async function removeFile(fileId: number, name: string) {
    if (!await actions.prepare() || !store.invoice.value) return
    const id = store.invoice.value.id
    if (!await confirmAction(t('invoices.files.deleteTitle'), t('invoices.files.deleteText', { name }),
      { confirmText: t('invoices.files.deleteConfirm'), danger: true })) return
    actions.busy.value = true
    try {
      store.invoice.value = await deleteInvoiceFile(id, fileId)
      actions.note.value = t('invoices.files.deleted')
      store.emitSaved()
    } catch (error) {
      actions.error.value = t('invoices.files.deleteFailed', { message: errorMessage(error) })
    } finally {
      await actions.sync()
      actions.busy.value = false
    }
  }

  /** Files added from the detail view: re-read so page order and counts are the server's. */
  async function filesStored() {
    await deps.reload()
    store.emitSaved()
  }

  async function downloadOriginal(fileId: number, filename: string) {
    if (!store.invoice.value) return
    originalDownloadError.value = ''
    try {
      downloadAttachment(await getInvoiceFileContent(store.invoice.value.id, fileId), filename)
    } catch (error) { originalDownloadError.value = errorMessage(error) }
  }

  async function downloadIntakeOriginal(batchId: number, itemId: number, filename: string) {
    originalDownloadError.value = ''
    try {
      downloadAttachment(await getIntakeItemOriginal(batchId, itemId), filename)
    } catch (error) { originalDownloadError.value = errorMessage(error) }
  }

  /** 换了一张单据：抽屉收起来，补传面板也收起来。 */
  function resetForInvoice() {
    filesOpen.value = false
    diagnosticsOpen.value = false
    appending.value = false
  }

  return {
    filesOpen, diagnosticsOpen, appending, originalDownloadError,
    toggleFiles, removeFile, filesStored, downloadOriginal, downloadIntakeOriginal,
    resetForInvoice
  }
}
