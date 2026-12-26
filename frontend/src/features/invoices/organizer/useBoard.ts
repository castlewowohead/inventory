/**
 * 整理页的板子本身：这一批、它的分组、每组装着的卡片、展开状态和勾选。
 *
 * `refresh()` 是整页的枢纽——移动、识别、归档、删除做完都叫它一次。别的组合
 * 函数要在刷新时跟着重算的东西（补填队列就是一个）用 `onRefresh()` 挂上来，
 * 这样这里不必认识它们，而它们也不用各自再发一轮请求。
 */
import { computed, onUnmounted, ref } from 'vue'
import {
  closeIntakeBatch, createIntakeDateGroup, deleteIntakeDateGroup, errorMessage,
  getIntakeBatch, getIntakeGroupItems, getIntakeGroups, getIntakeItems, setIntakeItemNotPurchase,
  type IntakeBatch, type IntakeGroup, type IntakeItem
} from '../../../shared/api'
import {
  bucketKey, buildBoard, isHandedOff, isIsoDate, monthDayLabel, type BoardTarget
} from '../intakeBoard'
import type { Bucket } from './types'
import { t } from '../../../shared/i18n'

/** How many cards one page of a bucket holds. 加载更多 asks for the next page. */
const PAGE_SIZE = 20
/** Groups per request; a batch with more than this many groups keeps paging. */
const GROUP_PAGE = 100
const MAX_GROUPS = 300
/** U01a：归档成「不是进货单」的那几页一次读这么多。 */
const ARCHIVED_PAGE = 50
const closedGroupsKey = (batchId: number) => `inventory:organizer:${batchId}:closed-groups`

function readClosedGroups(batchId: number): string[] {
  try {
    const saved: unknown = uni.getStorageSync(closedGroupsKey(batchId))
    return Array.isArray(saved) ? saved.filter((key): key is string => typeof key === 'string') : []
  } catch {
    return []
  }
}

function saveClosedGroups(batchId: number, keys: Set<string>) {
  try { uni.setStorageSync(closedGroupsKey(batchId), [...keys]) } catch { /* Storage is optional. */ }
}

export const PENDING: BoardTarget = { purchaseDate: null, sourceName: null }

export interface BoardOptions {
  /** 整理页**只用** `?batch=` 指的那一批（见 `boot`）。 */
  batchId: () => number | null
  onOpened: (id: number) => void
  onFinished: () => void
}

export type UseBoard = ReturnType<typeof useBoard>

export function useBoard(options: BoardOptions) {
  const batch = ref<IntakeBatch | null>(null)
  /** Older running backends do not yet send the two completion counters. */
  const fallbackCounts = ref<{ batchId: number; total: number; unfinished: number } | null>(null)
  const groups = ref<IntakeGroup[]>([])
  const buckets = ref<Record<string, Bucket>>({})
  const expanded = ref<string[]>([])
  const manuallyClosed = new Set<string>()
  const selection = ref<IntakeItem[]>([])
  const loading = ref(true)
  const error = ref('')
  const conflict = ref('')
  const notice = ref('')
  /** U01a：归档成「不是进货单」的那几页，以及它们那一折的开合与出错提示。 */
  const archived = ref<IntakeItem[]>([])
  const archivedOpen = ref(false)
  const archiveBusy = ref(false)
  const archiveError = ref('')
  /**
   * 这一批还有几项识别失败——**只为了决定「重试识别失败项」要不要出现**。
   *
   * 不能数页面上已加载的卡片：整理页只加载展开了的那几组，一张收起来的组里的失败
   * 项数不到。所以问服务端一次 `missing=recognition_failed`，只要 `total`。
   */
  const failedCount = ref(0)
  const failedCountError = ref('')
  /**
   * 「这一批填完了」正在收口（第 22 节）。失败就留在按钮旁边说（同第 13 节 ③：
   * 反馈要落在手指边上）；成功的反馈是整页换成了单据库。
   */
  const finishing = ref(false)
  const finishError = ref('')
  const newDate = ref('')
  const dateBusy = ref(false)
  const dateToDelete = ref<string | null>(null)

  let stopped = false
  const refreshHooks: ((batchId: number) => Promise<void>)[] = []
  const bootHooks: (() => Promise<void>)[] = []
  onUnmounted(() => { stopped = true })

  const isStopped = () => stopped
  /** 刷新这一批时要跟着重算的东西（补填队列）。 */
  const onRefresh = (hook: (batchId: number) => Promise<void>) => { refreshHooks.push(hook) }
  /** `boot()` 读完这一批之后要做的事（自动识别）。 */
  const onBoot = (hook: () => Promise<void>) => { bootHooks.push(hook) }

  const board = computed(() => buildBoard(groups.value))
  const canMove = computed(() => batch.value?.status === 'open')
  const selectedIds = computed(() => new Set(selection.value.map((item) => item.id)))
  const pendingBucket = computed(() => buckets.value[bucketKey(PENDING)] ?? null)
  const contentTotal = computed(() => groups.value.reduce((sum, group) => sum + group.item_count, 0))
  const groupedTotal = computed(() => contentTotal.value - board.value.pendingCount)
  const suggestedTotal = computed(() =>
    board.value.dated.reduce((sum, section) => sum + section.suggestedCount, 0)
    + board.value.undated.reduce((sum, group) => sum + group.suggestedCount, 0))
  /** Every supplier name decided anywhere in this batch, for the 移到… panel. */
  const knownSources = computed(() => {
    const names = new Map<string, string>()
    for (const group of groups.value) {
      if (group.source_name) names.set(group.source_name_normalized ?? group.source_name, group.source_name)
    }
    return [...names.values()]
  })
  const unsettledFiles = computed(() =>
    (batch.value?.files ?? []).filter((file) => file.status === 'pending' || file.status === 'failed'))
  /**
   * 还剩几项没填完——**问服务端的那个数**，不是数页面上的卡片。
   *
   * 整理页只加载展开了的那几组，一个收起来的组里还剩几项数不到，那样这个按钮会在
   * 真还没填完时亮起来——比少一个按钮糟得多（同第 18 节 ①）。
   */
  const itemCount = computed(() => {
    if (!batch.value) return null
    if (typeof batch.value.item_count === 'number') return batch.value.item_count
    return fallbackCounts.value?.batchId === batch.value.id ? fallbackCounts.value.total : null
  })
  const unfinishedCount = computed(() => {
    if (!batch.value) return null
    if (typeof batch.value.unfinished_item_count === 'number') return batch.value.unfinished_item_count
    return fallbackCounts.value?.batchId === batch.value.id ? fallbackCounts.value.unfinished : null
  })
  /** 按不动时说得出还差什么（第 13 节 ⑥：按钮自己暗着并解释，不是点下去才被拒）。 */
  const finishBlocked = computed(() => {
    if (!batch.value) return ''
    if (!canMove.value) return t('invoices.organizer.moveBlockedClosed')
    if (itemCount.value === null || unfinishedCount.value === null) return t('invoices.organizer.moveChecking')
    if (itemCount.value === 0) return t('invoices.organizer.moveNothing')
    if (unfinishedCount.value > 0) {
      // ⚠️「删除」而不是「移除」：上传页那个按钮 2026-12-15（`ac415f1`）已经按
      // `PRODUCT.md` 改名了，这句话指的就是它，两边得叫同一个名字。
      return t('invoices.organizer.finishBlocked', { n: unfinishedCount.value })
    }
    return ''
  })

  /**
   * ⚠️ Returns the bucket **read back out of the ref**, never the object that was
   * just put in. Writing to the plain object would skip the reactive proxy, and
   * the symptom is specific and misleading: the group keeps showing 正在读取…
   * forever because the finished load never reaches the template.
   */
  function bucketOf(target: BoardTarget): Bucket {
    const key = bucketKey(target)
    if (!buckets.value[key]) buckets.value[key] = { items: [], total: 0, loading: false, error: '' }
    return buckets.value[key]
  }

  function isExpanded(target: BoardTarget): boolean {
    return expanded.value.includes(bucketKey(target))
  }

  async function toggleExpanded(target: BoardTarget) {
    const key = bucketKey(target)
    if (expanded.value.includes(key)) {
      manuallyClosed.add(key)
      expanded.value = expanded.value.filter((value) => value !== key)
      if (batch.value) saveClosedGroups(batch.value.id, manuallyClosed)
      return
    }
    manuallyClosed.delete(key)
    expanded.value = [...expanded.value, key]
    if (batch.value) saveClosedGroups(batch.value.id, manuallyClosed)
    if (!buckets.value[key]?.items.length) await loadBucket(target)
  }

  /** A re-read hands over fresh versions; the selection must follow them. */
  function syncSelection(items: IntakeItem[]) {
    if (!selection.value.length) return
    const byId = new Map(items.map((item) => [item.id, item]))
    selection.value = selection.value.map((item) => byId.get(item.id) ?? item)
  }

  async function loadBucket(target: BoardTarget, append = false) {
    if (!batch.value) return
    const bucket = bucketOf(target)
    bucket.loading = true
    try {
      const page = await getIntakeGroupItems(batch.value.id, {
        purchaseDate: target.purchaseDate, sourceName: target.sourceName
      }, PAGE_SIZE, append ? bucket.items.length : 0)
      bucket.items = append ? [...bucket.items, ...page.items] : page.items
      bucket.total = page.total
      bucket.error = ''
      syncSelection(page.items)
    } catch (reason) {
      bucket.error = errorMessage(reason)
    } finally {
      bucket.loading = false
    }
  }

  /** 只问个数；失败时明说，避免把未知误显示成零。 */
  async function loadFailedCount(batchId: number) {
    try {
      failedCount.value = (await getIntakeItems(batchId, 1, 0, { missing: 'recognition_failed' })).total
      failedCountError.value = ''
    } catch {
      failedCountError.value = t('invoices.organizer.failedCountUnread')
    }
  }

  /**
   * U01a：这一批里被归档成「不是进货单」的那几页。
   *
   * 它们不在任何一组里（服务端的分组查询把它们排除掉了），所以必须单独读一遍——
   * 否则「它去哪了」在界面上没有答案，而归档本来就是**可撤销**的。
   */
  async function loadArchived(batchId: number) {
    try {
      const collected: IntakeItem[] = []
      for (;;) {
        const page = await getIntakeItems(batchId, ARCHIVED_PAGE, collected.length, { notPurchase: 'true' })
        collected.push(...page.items)
        if (collected.length >= page.total) break
        if (!page.items.length) throw new Error(t('invoices.organizer.archiveListPartial'))
      }
      archived.value = collected
      archiveError.value = ''
    } catch (reason) {
      archiveError.value = t('invoices.organizer.archiveListFailed', { message: errorMessage(reason) })
    }
  }

  async function loadGroups(batchId: number) {
    const collected: IntakeGroup[] = []
    for (;;) {
      const page = await getIntakeGroups(batchId, GROUP_PAGE, collected.length)
      collected.push(...page.groups)
      if (!page.groups.length || collected.length >= page.total || collected.length >= MAX_GROUPS) break
    }
    groups.value = collected
  }

  /** Read every item only when the running API lacks the completion counters. */
  async function loadFallbackCounts(current: IntakeBatch) {
    if (typeof current.item_count === 'number' && typeof current.unfinished_item_count === 'number') {
      fallbackCounts.value = null
      return
    }
    fallbackCounts.value = null
    let offset = 0
    let total = 0
    let unfinished = 0
    do {
      const page = await getIntakeItems(current.id, 200, offset)
      total = page.total
      unfinished += page.items.filter((item) => item.review_status !== 'completed').length
      offset += page.items.length
      if (!page.items.length && offset < total) throw new Error(t('invoices.organizer.itemsPartial'))
    } while (offset < total)
    if (!stopped && batch.value?.id === current.id) fallbackCounts.value = { batchId: current.id, total, unfinished }
  }

  /**
   * 每一组默认都是展开的，卡片直接露在外面。
   *
   * ⚠️ 原来只有小看板（≤12 组且 ≤30 项）才自动展开，再大一点就每组都要先点一下
   * 「查看内容」（2026-12-02 反馈）。整理这件事要做的就是一张张看纸，收起来是
   * 帮倒忙——而且组越多、纸越多，要点的次数越多，正好反了。「收起」按钮留着，
   * 手动收起过的那几组仍然记着（`manuallyClosed`），刷新不会把它们弹回来。
   *
   * 代价是每次刷新按组各取一页（每页 20 张）：组多的时候请求也多，但都是小 JSON，
   * 而且本来展开了就要取。
   */
  async function reloadVisible() {
    const live = new Set(groups.value.map((group) =>
      bucketKey({ purchaseDate: group.purchase_date, sourceName: group.source_name })))
    expanded.value = expanded.value.filter((key) => live.has(key))
    const visibleGroups = groups.value.filter((group) =>
      group.purchase_date !== null || group.source_name !== null)
    expanded.value = [...new Set([...expanded.value, ...visibleGroups
      .map((group) => bucketKey({ purchaseDate: group.purchase_date, sourceName: group.source_name }))
      .filter((key) => !manuallyClosed.has(key))])]
    const targets: BoardTarget[] = [PENDING]
    for (const group of groups.value) {
      const target = { purchaseDate: group.purchase_date, sourceName: group.source_name }
      if (expanded.value.includes(bucketKey(target))) targets.push(target)
    }
    await Promise.all(targets.map((target) => loadBucket(target)))
  }

  async function refresh(showSpinner = false) {
    if (!batch.value) return
    if (showSpinner) loading.value = true
    const batchId = batch.value.id
    try {
      const [current] = await Promise.all([
        getIntakeBatch(batchId), loadGroups(batchId), loadFailedCount(batchId),
        loadArchived(batchId), ...refreshHooks.map((hook) => hook(batchId))])
      if (stopped) return
      batch.value = current
      await loadFallbackCounts(current)
      await reloadVisible()
      error.value = ''
    } catch (reason) {
      // ⚠️ 外面这一层**只补里面那句说不出来的事**：是哪一步失败了，以及屏幕上还留着
      // 旧内容。`errorMessage()` 回来的话自带句号，也自带「请检查网络后重试」这类处置
      // 建议，再套一遍就会变成两个句号加两句「怎么办」（2026-12-15 实跑截到）。
      error.value = t('invoices.organizer.refreshFailed', { message: errorMessage(reason) })
    } finally {
      loading.value = false
    }
  }

  /**
   * ⚠️ 整理页**一定**带着 `?batch=` 进来：工作台在挂载它之前就核对过那一批还开着
   * （`verifyInitialBoard` / `syncHistory`），没有 batch 的链接根本走不到这里。所以
   * 这里不再退回 `/current`，也不再有「`batchId` 为空时 404 就算没批次」那条路——
   * 两条都是读不到的死分支（`IntakeLedger.vue` 不在此列，它没动）。
   */
  async function boot() {
    loading.value = true
    const batchId = options.batchId()
    try {
      if (batchId === null) { batch.value = null; return }
      const opened = await getIntakeBatch(batchId)
      if (stopped) return
      manuallyClosed.clear()
      for (const key of readClosedGroups(opened.id)) manuallyClosed.add(key)
      batch.value = opened
      options.onOpened(opened.id)
      await Promise.all([loadGroups(opened.id), loadFailedCount(opened.id), loadFallbackCounts(opened),
        loadArchived(opened.id), ...refreshHooks.map((hook) => hook(opened.id))])
      await reloadVisible()
      error.value = ''
    } catch (reason) {
      // 同上：里面那句已经说了怎么办，这里只说清是哪一步没成。
      error.value = t('invoices.organizer.openFailed', { message: errorMessage(reason) })
    } finally {
      loading.value = false
    }
    if (batch.value) for (const hook of bootHooks) void hook()
  }

  /** Switching to another batch starts from an empty board. */
  function reset() {
    batch.value = null
    fallbackCounts.value = null
    groups.value = []
    buckets.value = {}
    expanded.value = []
    manuallyClosed.clear()
    selection.value = []
    archived.value = []
    archivedOpen.value = false
    archiveError.value = ''
    failedCount.value = 0
    failedCountError.value = ''
    error.value = ''
  }

  /**
   * 「这不是进货单」：归档这一页，或者把归档撤销。
   *
   * ⚠️ 归档**不是删除**：原件、读出来的候选与人确认过的日期/供应商一个字都不动，
   * 所以这里不问「确定吗」——红色对话框留给真会清空东西的操作（第 13 节 ②）。
   */
  async function setNotPurchase(item: IntakeItem, archive: boolean, closeMenu: () => void) {
    if (!batch.value || archiveBusy.value) return
    archiveBusy.value = true
    archiveError.value = ''
    closeMenu()
    try {
      await setIntakeItemNotPurchase(batch.value.id, item.id, item.version, archive)
      if (archive) selection.value = selection.value.filter((selected) => selected.id !== item.id)
      archivedOpen.value = true
      await refresh()
    } catch (reason) {
      archiveError.value = errorMessage(reason)
    } finally { archiveBusy.value = false }
  }

  /**
   * 这一批填完了（第 22 节）：收口，回单据库。
   *
   * 没有确认对话框：按钮只有在这一批**一项不剩**时才按得动，收口不删任何东西、
   * 也不动已经入账的采购记录，多问一句只是挡路（红色对话框留给真会清空东西的那些
   * 操作，第 13 节 ②）。
   */
  async function finishBatch() {
    if (!batch.value || finishing.value || finishBlocked.value) return
    finishing.value = true
    finishError.value = ''
    try {
      batch.value = await closeIntakeBatch(batch.value.id)
      options.onFinished()
    } catch (reason) {
      finishError.value = errorMessage(reason)
      await refresh()
    } finally { finishing.value = false }
  }

  async function addDateGroup() {
    if (!batch.value || dateBusy.value) return
    const value = newDate.value.trim()
    if (!isIsoDate(value)) { error.value = t('invoices.organizer.badIsoDate'); return }
    dateBusy.value = true
    try {
      await createIntakeDateGroup(batch.value.id, value)
      newDate.value = ''
      error.value = ''
      notice.value = t('invoices.organizer.dateCreated', { date: monthDayLabel(value) })
      await refresh()
    } catch (reason) { error.value = errorMessage(reason) }
    finally { dateBusy.value = false }
  }

  async function removeDateGroup() {
    const value = dateToDelete.value
    if (!batch.value || !value || dateBusy.value) return
    dateBusy.value = true
    try {
      await deleteIntakeDateGroup(batch.value.id, value)
      dateToDelete.value = null
      error.value = ''
      notice.value = t('invoices.organizer.dateDeleted', { date: monthDayLabel(value) })
      await refresh()
    } catch (reason) { error.value = errorMessage(reason) }
    finally { dateBusy.value = false }
  }

  // --- 选择 -----------------------------------------------------------------

  function toggle(item: IntakeItem) {
    selection.value = selectedIds.value.has(item.id)
      ? selection.value.filter((selected) => selected.id !== item.id)
      : [...selection.value, item]
  }

  function selectAllPending() {
    const items = pendingBucket.value?.items ?? []
    const missing = items.filter((item) => !selectedIds.value.has(item.id))
    selection.value = missing.length
      ? [...selection.value, ...missing]
      : selection.value.filter((item) => !items.some((loaded) => loaded.id === item.id))
  }

  function clearSelection() {
    selection.value = []
  }

  /** 多选条上「删除选中」按不动的原因，或 `''`（第 13 节 ⑥）。 */
  const deleteSelectedBlocked = computed(() => {
    const started = selection.value.filter(isHandedOff)
    if (!canMove.value) return t('invoices.organizer.deleteBlockedClosed')
    if (started.length) return t('invoices.organizer.deleteBlockedStarted', { n: started.length })
    return ''
  })

  return {
    batch, groups, buckets, expanded, selection, loading, error, conflict, notice,
    archived, archivedOpen, archiveBusy, archiveError, failedCount, failedCountError,
    finishing, finishError, newDate, dateBusy, dateToDelete,
    board, canMove, selectedIds, pendingBucket, contentTotal, groupedTotal, suggestedTotal,
    knownSources, unsettledFiles, itemCount, unfinishedCount, finishBlocked, deleteSelectedBlocked,
    isStopped, onRefresh, onBoot,
    bucketOf, isExpanded, toggleExpanded, loadBucket, loadArchived, refresh, boot, reset,
    setNotPurchase, finishBatch, addDateGroup, removeDateGroup,
    toggle, selectAllPending, clearSelection
  }
}
