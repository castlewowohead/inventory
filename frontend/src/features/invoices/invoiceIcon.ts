import type { Invoice } from '../../shared/api'
import { t } from '../../shared/i18n'

export type InvoiceIconKind = 'table' | 'pdf' | 'photo' | 'other'

export function invoiceIconKind(invoice: Invoice): InvoiceIconKind {
  const source = invoice.intake_sources[0]
  const file = invoice.files[0]
  const name = source?.original_name ?? file?.original_name ?? ''
  const extension = name.split('.').pop()?.toLowerCase() ?? ''
  const mediaType = source?.content_type ?? file?.content_type ?? ''
  if (source?.kind === 'row' || invoice.entry_source === 'import' || ['csv', 'xlsx', 'xls'].includes(extension)) return 'table'
  if (extension === 'pdf' || mediaType === 'application/pdf') return 'pdf'
  if (['jpg', 'jpeg', 'png', 'heic', 'heif'].includes(extension) || mediaType.startsWith('image/')) return 'photo'
  return 'other'
}

/**
 * 卡片左上角那个类型标记。
 *
 * ⚠️ 写的是**东西的名字**，不是文件扩展名（2026-12-14 用户确认）。原来这里返回
 * JPG / PNG / HEIC / EXCEL / CSV——「HEIC」对后厨的人没有任何意义，而 DESIGN.md
 * 给这四类东西的名字本来就是表格、PDF、照片、文件夹。扩展名只在文件名里出现，
 * 那里本来就看得到。
 */
export function invoiceIconLabel(invoice: Invoice): string {
  const kind = invoiceIconKind(invoice)
  if (kind === 'table') return t('invoices.icon.kindTable')
  if (kind === 'pdf') return t('invoices.icon.kindPdf')
  if (kind === 'photo') return t('invoices.icon.kindPhoto')
  return t('invoices.icon.kindOther')
}
