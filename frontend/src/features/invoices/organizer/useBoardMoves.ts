/**
 * 一条移动命令，四条路进来。
 *
 * 拖手柄、组上的「移入所选」、「移到…」面板、补填面板，全部落到 `dispatchMove`，
 * 由它发那一条 M06 命令（`POST /api/intake-batches/<id>/moves`）。这既是计划第 4 节
 * 的要求，也是这四条路唯一不会各走各路的办法：版本检查、幂等键和撤销账本都在
 * 服务端那一份，而不是客户端的四个变体。
 *
 * ### 冲突与失败
 *
 * 内容带版本。整批移动在第一次写之前就全量校验，所以一张过期的卡片会让这一步
 * 整个失败，而不是做一半；页面随即说出来并重读。不是冲突的失败保留同一个
 * `request_key` 供「重试这一步」，所以重试不会把东西移动两次。
 */
import { ref } from 'vue'
import {
  ApiError, errorMessage, getIntakeGroupItems, moveIntakeItems, undoIntakeMove, type IntakeItem
} from '../../../shared/api'
import {
  alreadyThere, bucketKey, isHandedOff, isIsoDate, knownSourceOf, onlyConfirms, sameSource,
  zoneAction, zoneLabel, zoneTarget, type BoardTarget, type DropZone
} from '../intakeBoard'
import { t } from '../../../shared/i18n'
import type { UseBoard } from './useBoard'

export const PENDING_ZONE: DropZone = { kind: 'pending' }

export type UseBoardMoves = ReturnType<typeof useBoardMoves>

export function useBoardMoves(board: UseBoard) {
  const { batch, canMove, selection, expanded, error, conflict, notice, refresh } = board

  const moving = ref(false)
  const lastMove = ref<{ id: number; text: string } | null>(null)
  const failed = ref<{ key: string; zone: DropZone; items: IntakeItem[] } | null>(null)
  /**
   * 「这一张要放进别人家吗」——拖到某个供应商组、而这张卡片自己已经有供应商时问一次。
   *
   * ⚠️ 这不是多一道手续，而是一次实际发生过的静默覆盖：`03_Kunkee_Trading_1p.pdf`
   * 那一页纸面读出 KUN KEE TRADING INC.，一下拖进 NEW MOY'S 组就被写成了
   * NEW MOY'S，之后再怎么改日期都跟着错（第 17 节 ②）。两条路都留着：合并过去，
   * 或者只改日期、把它自己的供应商留着。
   */
  const sourceClash = ref<{
    zone: DropZone; items: IntakeItem[]; target: string; names: string[]
  } | null>(null)
  /**
   * 改**一整组**日期/供应商的那张小面板。
   *
   * ⚠️ 单张卡片不走这里：改一张的日期或供应商都弹补填面板，对着原件改
   * （`openDateEdit` / `openSourceEdit`）。
   */
  const groupEdit = ref<{ kind: 'date' | 'source'; items: IntakeItem[]; value: string } | null>(null)
  const loadingGroupEdit = ref(false)

  let moveCounter = 0

  function nextRequestKey(action: string): string {
    moveCounter += 1
    return `org-${batch.value?.id ?? 0}-${action}-${Date.now().toString(36)}-${moveCounter}`
  }

  async function dispatchMove(zone: DropZone, items: IntakeItem[], reuseKey?: string, confirmed = false) {
    if (!batch.value || moving.value) return
    if (!canMove.value) {
      conflict.value = t('invoices.organizer.moveClosed')
      return
    }
    // Already in a draft: say why instead of letting the server refuse the batch.
    const locked = items.filter(isHandedOff)
    const movable = items.filter((item) => !isHandedOff(item))
    if (!movable.length) {
      conflict.value = locked.length === 1
        ? t('invoices.organizer.moveLockedOne')
        : t('invoices.organizer.moveLockedMany', { n: locked.length })
      return
    }
    const pending = movable.filter((item) => !alreadyThere(item, zone))
    if (!pending.length) {
      notice.value = t('invoices.organizer.moveNoChange', { zone: zoneLabel(zone) })
      return
    }
    const action = zoneAction(zone)
    const target = zoneTarget(zone)
    // 把一张已经有供应商的卡片放进另一家的组里，先问一句（第 17 节 ②）。
    if (action === 'group' && !confirmed) {
      const clashing = pending.filter((item) =>
        knownSourceOf(item) !== null && !sameSource(knownSourceOf(item), target.sourceName))
      if (clashing.length) {
        sourceClash.value = {
          zone, items: pending, target: target.sourceName ?? '',
          names: [...new Set(clashing.map((item) => knownSourceOf(item) as string))]
        }
        return
      }
    }
    const key = reuseKey ?? nextRequestKey(action)
    moving.value = true
    notice.value = ''
    try {
      const result = await moveIntakeItems(batch.value.id, {
        request_key: key,
        action,
        items: pending.map((item) => ({ id: item.id, version: item.version })),
        ...(action === 'date' || action === 'group' ? { purchase_date: target.purchaseDate as string } : {}),
        ...(action === 'source' || action === 'group' ? { source_name: target.sourceName as string } : {})
      })
      const moved = new Set(result.items.map((item) => item.id))
      selection.value = selection.value.filter((item) => !moved.has(item.id))
      const skipped = locked.length ? t('invoices.organizer.moveSkipped', { n: locked.length }) : ''
      // 卡片本来就摆在目标那一组、这一下只是把系统建议确认下来时，不要说「已移到」
      // ——屏幕上一步没动，这么写就是在说谎（2026-12-15 用户反馈，见 `onlyConfirms`）。
      const confirmedField = t(action === 'date' ? 'invoices.organizer.fieldDate'
        : action === 'source' ? 'invoices.organizer.fieldSource' : 'invoices.organizer.fieldBoth')
      const movedNothing = pending.every((item) => onlyConfirms(item, zone))
      lastMove.value = {
        id: result.move_id,
        text: movedNothing
          ? t('invoices.organizer.moveConfirmed', { n: result.items.length, field: confirmedField, skipped })
          : t('invoices.organizer.moveDone', { n: result.items.length, zone: zoneLabel(zone), skipped })
      }
      failed.value = null
      conflict.value = ''
      error.value = ''
      if (zone.kind !== 'pending') expanded.value = [...new Set([...expanded.value, bucketKey(target)])]
      await refresh()
    } catch (reason) {
      if (reason instanceof ApiError && reason.status === 409) {
        // The server rolled the whole move back, so nothing moved by halves.
        conflict.value = t('invoices.organizer.moveConflict', { message: reason.message })
        failed.value = null
        await refresh()
      } else {
        error.value = errorMessage(reason)
        failed.value = { key, zone, items: pending }
      }
    } finally {
      moving.value = false
    }
  }

  /**
   * 「合并过去」还是「只改日期」。
   *
   * 只改日期这一条走的是普通的 `date` 命令：卡片自己的供应商（人定的或纸面读出的）
   * 一个字不动，于是它会在那一天下面**自成一组**，而不是并进别人家。
   */
  function resolveSourceClash(keepSource: boolean) {
    const ask = sourceClash.value
    if (!ask) return
    sourceClash.value = null
    const target = zoneTarget(ask.zone)
    if (!keepSource) { void dispatchMove(ask.zone, ask.items, undefined, true); return }
    if (target.purchaseDate) void dispatchMove({ kind: 'date', purchaseDate: target.purchaseDate }, ask.items)
  }

  function retryFailedMove() {
    const pendingRetry = failed.value
    if (pendingRetry) void dispatchMove(pendingRetry.zone, pendingRetry.items, pendingRetry.key)
  }

  async function undoLast() {
    const move = lastMove.value
    if (!batch.value || !move || moving.value) return
    moving.value = true
    try {
      await undoIntakeMove(batch.value.id, move.id)
      lastMove.value = null
      conflict.value = ''
      notice.value = t('invoices.organizer.undone')
      await refresh()
    } catch (reason) {
      if (reason instanceof ApiError && reason.status === 409) conflict.value = reason.message
      else error.value = errorMessage(reason)
    } finally {
      moving.value = false
    }
  }

  /** 移入所选 on a group, and the keyboard equivalent of dropping. */
  function moveSelected(zone: DropZone) {
    if (selection.value.length) void dispatchMove(zone, [...selection.value])
  }

  function sendToPending(items: IntakeItem[]) {
    if (items.length) void dispatchMove(PENDING_ZONE, items)
  }

  function confirmSuggestedDate(item: IntakeItem, date: string) {
    if (!isIsoDate(date)) { error.value = t('invoices.organizer.badSuggestedDate'); return }
    const zone: DropZone = item.decided_source_name
      ? { kind: 'group', purchaseDate: date, sourceName: item.decided_source_name }
      : { kind: 'date', purchaseDate: date }
    void dispatchMove(zone, [item])
  }

  async function openGroupEdit(kind: 'date' | 'source', targets: BoardTarget[], value: string, count: number) {
    const current = batch.value
    if (!current || !canMove.value || loadingGroupEdit.value) return
    if (count > 200) { error.value = t('invoices.organizer.groupTooBigPick'); return }
    loadingGroupEdit.value = true
    try {
      const pages = await Promise.all(targets.map((target) => getIntakeGroupItems(current.id, target, 200)))
      if (pages.some((page) => page.total > 200)) { error.value = t('invoices.organizer.groupTooBig'); return }
      const items = pages.flatMap((page) => page.items)
      if (!items.length) { error.value = t('invoices.organizer.groupEmpty'); return }
      groupEdit.value = { kind, items, value }
      error.value = ''
    } catch (reason) { error.value = errorMessage(reason) }
    finally { loadingGroupEdit.value = false }
  }

  function saveGroupEdit() {
    const edit = groupEdit.value
    if (!edit) return
    const value = edit.value.trim()
    if (edit.kind === 'date' && !isIsoDate(value)) { error.value = t('invoices.organizer.badIsoDate'); return }
    if (edit.kind === 'source' && !value) { error.value = t('invoices.organizer.needSourceName'); return }
    groupEdit.value = null
    const zone: DropZone = edit.kind === 'date'
      ? { kind: 'date', purchaseDate: value } : { kind: 'source', sourceName: value }
    void dispatchMove(zone, edit.items)
  }

  return {
    moving, lastMove, failed, sourceClash, groupEdit, loadingGroupEdit,
    nextRequestKey, dispatchMove, resolveSourceClash, retryFailedMove, undoLast,
    moveSelected, sendToPending, confirmSuggestedDate, openGroupEdit, saveGroupEdit
  }
}
