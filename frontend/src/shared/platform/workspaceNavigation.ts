/**
 * U10 dropped `batches`: the list of unfinished uploads is no longer a view of
 * its own. It lives inside 「单据库 · 待处理」 as folder cards, and opening one
 * goes straight to that batch's `batch` (upload) view.
 */
export type WorkspaceView = 'upload' | 'batch' | 'organize' | 'invoices' | 'review' | 'ingredients'

export interface WorkspaceLocation {
  view: WorkspaceView
  invoiceId: number | null
  /**
   * `batch`/`organize` 上是**这一页在看哪一批**；`review`（填表页）上不是——
   * 那里它说的是**从哪儿进来的**，也就是返回和填完之后该回哪个整理页
   * （2026-12-14 决定）。填表页为空就是从单据库进来的，回单据库。
   *
   * ⚠️ 别拿 `review` 上的这个值当「这张单据属于哪一批」用：一张单据的出处在
   * `invoice.intake_sources` 里，从单据库点进来的那张照样有出处，但不该回整理页。
   */
  batchId?: number | null
  foodItemId?: number | null
  ingredientTab?: 'catalog' | 'prices'
}

const fallback: WorkspaceLocation = { view: 'invoices', invoiceId: null, foodItemId: null }

/**
 * Keep browser history details outside business components. App back handling is a later adapter task.
 *
 * ⚠️ 两个**旧链接别名**在这里落地，而不是在页面里：`view=prices` 是食材页的价格
 * 页签，`view=ledger` 是 2026-12-13 下架的财务表格——它落到**同一批**的卡片整理页，
 * `batch` 参数照旧带着。
 *
 * ⚠️ **改写地址栏的只有整理页这一条路**（`verifyInitialBoard` 只管 `view=organize`，
 * 见 `legacyWorkspaceView`）：直接打开 `?view=ledger&batch=N` 会被 replace 成
 * `?view=organize&batch=N`，而直接打开 `?view=prices` **地址栏不动**（2026-12-14
 * 人工走查实测）。两者都不会「后退一次回到一个已经没有的视图」——`prices` 解析出来
 * 的仍是活着的食材价格页签，只是那条别名留在地址栏里；之后从界面上离开再后退，
 * `syncHistory()` 里那一下才会把它改写掉。`view=batches` 同理不改写（U10 已记）。
 */
export function readWorkspaceLocation(): WorkspaceLocation {
  // #ifdef H5
  const params = new URLSearchParams(window.location.search)
  const requested = params.get('view')
  const view: WorkspaceView = requested === 'upload' || requested === 'batch' || requested === 'organize' || requested === 'ingredients' || requested === 'review' || requested === 'invoices'
    ? requested
    : requested === 'prices' ? 'ingredients'
    : requested === 'ledger' ? 'organize'
    : 'invoices'
  const rawId = params.get('invoice')
  const invoiceId = rawId && /^[1-9]\d*$/.test(rawId) && Number.isSafeInteger(Number(rawId))
    ? Number(rawId)
    : null
  const rawFoodId = params.get('food_item')
  const rawBatchId = params.get('batch')
  const batchId = rawBatchId && /^[1-9]\d*$/.test(rawBatchId) && Number.isSafeInteger(Number(rawBatchId))
    ? Number(rawBatchId) : null
  const foodItemId = rawFoodId && /^[1-9]\d*$/.test(rawFoodId) && Number.isSafeInteger(Number(rawFoodId))
    ? Number(rawFoodId)
    : null
  return {
    view,
    invoiceId: view === 'review' ? invoiceId : null,
    batchId: view === 'batch' || view === 'organize' || view === 'review' ? batchId : null,
    foodItemId: view === 'ingredients' ? foodItemId : null,
    ingredientTab: view === 'ingredients' && (requested === 'prices' || params.get('tab') === 'prices') ? 'prices' : 'catalog'
  }
  // #endif
  return fallback
}

/**
 * Is the URL currently on a legacy alias (`view=prices`, `view=ledger`)?
 *
 * The caller rewrites it with `writeWorkspaceLocation(location, true)` once the
 * destination is settled, so the alias never stays in the history.
 */
export function legacyWorkspaceView(): boolean {
  // #ifdef H5
  const requested = new URLSearchParams(window.location.search).get('view')
  return requested === 'prices' || requested === 'ledger'
  // #endif
  return false
}

export function writeWorkspaceLocation(location: WorkspaceLocation, replace = false): void {
  // #ifdef H5
  const next = new URL(window.location.href)
  next.searchParams.set('view', location.view)
  if (location.view === 'review' && location.invoiceId !== null) {
    next.searchParams.set('invoice', String(location.invoiceId))
  } else {
    next.searchParams.delete('invoice')
  }
  if ((location.view === 'batch' || location.view === 'organize' || location.view === 'review') && location.batchId) {
    next.searchParams.set('batch', String(location.batchId))
  } else {
    next.searchParams.delete('batch')
  }
  if (location.view === 'ingredients' && location.foodItemId) next.searchParams.set('food_item', String(location.foodItemId))
  else next.searchParams.delete('food_item')
  if (location.view === 'ingredients' && location.ingredientTab === 'prices') next.searchParams.set('tab', 'prices')
  else next.searchParams.delete('tab')
  const currentPath = `${window.location.pathname}${window.location.search}${window.location.hash}`
  const nextPath = `${next.pathname}${next.search}${next.hash}`
  if (currentPath === nextPath) return
  window.history[replace ? 'replaceState' : 'pushState']({}, '', nextPath)
  // #endif
}

export function onWorkspaceHistoryChange(callback: () => void): () => void {
  // #ifdef H5
  window.addEventListener('popstate', callback)
  return () => window.removeEventListener('popstate', callback)
  // #endif
  return () => {}
}
