import type { PriceExclusions } from '../../shared/api'
import { t } from '../../shared/i18n'

export function exclusionMessages(excluded: PriceExclusions): string[] {
  const messages: string[] = []
  if (excluded.undated) messages.push(t('prices.excluded.undated', { n: excluded.undated }))
  if (excluded.unit_unknown) messages.push(t('prices.excluded.unitUnknown', { n: excluded.unit_unknown }))
  if (excluded.pending_pack_spec) messages.push(t('prices.excluded.pendingPackSpec', { n: excluded.pending_pack_spec }))
  if (excluded.incompatible_unit) messages.push(t('prices.excluded.incompatibleUnit', { n: excluded.incompatible_unit }))
  if (excluded.other_currency) messages.push(t('prices.excluded.otherCurrency', { n: excluded.other_currency }))
  return messages
}
