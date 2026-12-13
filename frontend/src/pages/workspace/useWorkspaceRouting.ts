/**
 * 工作台只有一页，视图靠 `?view=` 切。这里管的就是「换一个视图」这件事：
 * 问一句没保存的输入、确认落点还在、改地址栏、招呼单据库那张清单，以及浏览器
 * 的前进后退。页面本身只说要去哪儿。
 *
 * 之前这些判断散在十几个导航函数里，每个都把「先 `confirmLeave()`、再
 * `location.value = …`、再 `writeWorkspaceLocation(…)`」抄一遍，漏一处就是
 * 一次悄悄丢掉输入或者后退回一个已经没有的视图。
 */
import { ref } from 'vue'
import { getIntakeBatch } from '../../shared/api'
import { confirmLeave, pendingLeaveReason, watchPageUnload } from '../../shared/platform/leaveGuard'
import {
  legacyWorkspaceView,
  onWorkspaceHistoryChange,
  readWorkspaceLocation,
  writeWorkspaceLocation,
  type WorkspaceLocation
} from '../../shared/platform/workspaceNavigation'

/** 单据库那张清单对外露的两手；视图切换不重建它，所以它自己记着筛选和页码。 */
export interface InvoiceListHandle {
  refresh: () => Promise<void>
  showCompleted: () => void
}

export interface WorkspaceRoutingOptions {
  list: () => InvoiceListHandle | null
  /**
   * 前进后退换了视图。本地那些还没传上去的文件队列归页面自己收拾——它们是
   * 内存里的东西，不在地址栏里，也就不该由这里替它们做主。
   */
  onHistoryLeave?: (from: WorkspaceLocation, to: WorkspaceLocation) => void
}

export interface NavigateOptions {
  /**
   * 先问过页面「还没保存的要不要留下」。默认问：忘了传顶多多问一句，
   * 反过来忘了问就是把人填了一半的东西直接丢掉。已经问过（比如挑完文件
   * 的那条路）或者刚存完才传 `false`。
   */
  confirm?: boolean
  /** 改写当前这一条历史，不压新的——后退不会再回到被改写掉的那一条。 */
  replace?: boolean
  /** 落点是整理页：先确认这一批还开着，已经结束的改落单据库。 */
  checkBatch?: boolean
  /** 真的落在单据库时，顺手招呼清单刷新或者切到「已完成」。 */
  list?: 'refresh' | 'completed'
}

export function useWorkspaceRouting(options: WorkspaceRoutingOptions) {
  const location = ref<WorkspaceLocation>(readWorkspaceLocation())
  const boardRoutePending = ref(location.value.view === 'organize')
  let stopHistory = () => {}
  let stopUnload = () => {}

  /** 结束了的批次是存档，它的整理页不再是个落点。 */
  async function openBatchId(batchId: number | null | undefined): Promise<number | null> {
    if (batchId == null) return null
    try { return (await getIntakeBatch(batchId)).status === 'open' ? batchId : null }
    catch { return null }
  }

  /** 走成了返回 true；被「还没保存」拦下来返回 false。 */
  async function navigateTo(next: WorkspaceLocation, settings: NavigateOptions = {}): Promise<boolean> {
    if (settings.confirm !== false && !await confirmLeave()) return false
    let target = next
    if (settings.checkBatch && target.view === 'organize' && await openBatchId(target.batchId) === null) {
      target = { view: 'invoices', invoiceId: null }
    }
    location.value = target
    writeWorkspaceLocation(target, settings.replace === true)
    if (target.view === 'invoices') {
      if (settings.list === 'completed') options.list()?.showCompleted()
      else if (settings.list === 'refresh') void options.list()?.refresh()
    }
    return true
  }

  function replaceClosedBoard(): Promise<boolean> {
    return navigateTo({ view: 'invoices', invoiceId: null }, { confirm: false, replace: true, list: 'refresh' })
  }

  /**
   * ⚠️ 旧链接 `?view=ledger&batch=N` 落在**同一批**的卡片整理页（财务表格
   * 2026-12-13 下架）。批次已经结束的仍旧回单据库，走的还是 `replaceClosedBoard()`。
   * 无论哪一种，URL 里的别名都用 replace 改写掉，后退不会再回到它。
   */
  async function verifyInitialBoard() {
    const initial = location.value
    if (initial.view !== 'organize') return
    const openId = await openBatchId(initial.batchId)
    if (location.value === initial) {
      if (openId === null) await replaceClosedBoard()
      else if (legacyWorkspaceView()) writeWorkspaceLocation(initial, true)
    }
    boardRoutePending.value = false
  }

  /**
   * Browser back / forward. The URL already changed when this runs, so a user who
   * decides to stay gets the previous view pushed back on.
   */
  async function syncHistory() {
    const next = readWorkspaceLocation()
    const current = location.value
    if (next.view === current.view && next.invoiceId === current.invoiceId && (next.batchId ?? null) === (current.batchId ?? null) && (next.foodItemId ?? null) === (current.foodItemId ?? null) && (next.ingredientTab ?? 'catalog') === (current.ingredientTab ?? 'catalog')) return
    if (pendingLeaveReason() && !await confirmLeave()) {
      writeWorkspaceLocation(current)
      return
    }
    if (next.view === 'organize' && await openBatchId(next.batchId) === null) {
      await replaceClosedBoard()
      return
    }
    // 后退到一个旧的 `?view=ledger` 链接也要改写掉，否则再后退一次又回到它。
    if (legacyWorkspaceView()) writeWorkspaceLocation(next, true)
    options.onHistoryLeave?.(current, next)
    location.value = next
    if (next.view === 'invoices') void options.list()?.refresh()
  }

  /** 挂载时调用：地址栏可能在这之间变过（直接打开、刷新恢复）。 */
  function start() {
    location.value = readWorkspaceLocation()
    boardRoutePending.value = location.value.view === 'organize'
    stopHistory = onWorkspaceHistoryChange(() => { void syncHistory() })
    stopUnload = watchPageUnload()
    void verifyInitialBoard()
  }

  function stop() {
    stopHistory()
    stopUnload()
  }

  return { location, boardRoutePending, openBatchId, navigateTo, start, stop }
}
