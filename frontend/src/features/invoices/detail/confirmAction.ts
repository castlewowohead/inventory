/**
 * 填写页上那个「问一句」的对话框。四摊里有三摊要用它（重新识别、删原件、
 * 删整张单据、归档、拆出、并入），所以放在一处。
 *
 * ⚠️ 文案参数照旧由调用方给，这里一个字都不加：每一句都是对着那一个动作写的。
 * `fail` 返回 false——对话框打不开不能变成一次静默的「确认」。
 */
import { t } from '../../../shared/i18n'

export function confirmAction(title: string, content: string, options: { confirmText?: string; danger?: boolean } = {}): Promise<boolean> {
  return new Promise((resolve) => uni.showModal({
    title, content, confirmText: options.confirmText ?? t('invoices.confirm.continue'), cancelText: t('invoices.confirm.cancel'), confirmColor: options.danger ? '#9a3b2f' : '#176b4d',
    success: (result) => resolve(Boolean(result.confirm)), fail: () => resolve(false)
  }))
}
