/**
 * 浮层的键盘行为：Esc 关掉、Tab 走不出这张卡、关掉之后焦点回到打开它的那个按钮。
 *
 * 为什么要有这个文件（2026-12-19 第 8 次通查）：这一套原来在
 * `InvoiceList.vue`（删除整个上传任务）和 `SpreadsheetImport.vue`（导出对话框）
 * 里各抄了一遍，而整理页的 9 个浮层一个都没有——**Esc 关不掉、Tab 会一路走到背后
 * 那一页上、关掉之后焦点掉回页面开头**。用键盘的人等于被困在一个看不见的弹层后面。
 * 抄第三遍不如把它收进来：三处用同一套写法，以后加浮层也只接这一个。
 *
 * ⚠️ 焦点元素的选择器里 `button` 这一条在 H5 上**是够不着 uni-app 的按钮的**——
 * 模板里的 `<button>` 渲染出来是 `<uni-button>`，不是 `button` 标签。真正管用的是
 * `[tabindex]:not([tabindex="-1"])`：`keyboardButtons.ts` 给每个 `uni-button` 都挂了
 * `tabindex`（可用的 0、不可用的 -1）。两条都留着，原生 `<input>` 走前一条。
 */
const FOCUSABLE = [
  'button:not([disabled])',
  'input:not([disabled])',
  'select:not([disabled])',
  'textarea:not([disabled])',
  '[tabindex]:not([tabindex="-1"])',
].join(', ')

export interface DialogFocusOptions {
  /** 浮层最外层那张卡的选择器，例如 `.overlay .sheet`。 */
  root: string
  /** 按 Esc 时做什么，通常就是那个 close 函数。省略表示这张浮层不给 Esc 关。 */
  onEscape?: () => void
  /**
   * 焦点先落在哪儿的选择器（相对 document）。省略就落在卡里第一个能聚焦的东西上。
   * 导出对话框用它把焦点放在**选中的那张版式卡**而不是「关闭」——「关闭」是退路，
   * 不是这一步要做的事。找不到就退回第一个。
   */
  initialFocus?: string
}

export interface DialogFocus {
  /** 浮层刚打开时调用。重复调用会先收掉上一张。 */
  open: (options: DialogFocusOptions) => void
  /** 浮层关掉时调用；焦点回到打开它的那个元素。 */
  close: () => void
  /** 组件卸载时调用，确保监听不会留在 document 上。 */
  dispose: () => void
}

/**
 * 一个组件一个实例。整理页有 9 张浮层，但同一时刻只开一张，所以共用一个实例、
 * 每次 `open` 换一个 `root` 就够了。
 */
export function createDialogFocus(): DialogFocus {
  let current: DialogFocusOptions | null = null
  let lastFocused: HTMLElement | null = null

  function rootElement(): Element | null {
    if (!current || typeof document === 'undefined') return null
    return document.querySelector(current.root)
  }

  /**
   * ⚠️ **必须把看不见的那些滤掉**（2026-12-19 实跑发现）。整理页的补填面板里嵌着
   * 原件查看器，而查看器自己那一排（上一页／下一页／缩放／下载）在这张面板上是用
   * CSS 收起来的——它们仍然带着 `tabindex="0"`，于是排在可聚焦列表的最前面，
   * 而对 `display: none` 的元素调 `.focus()` **什么都不会发生、也不报错**。
   * 实测的样子是：Esc 能关，但焦点从不进去、Tab 按十几下还在卡外面（`preventDefault`
   * 倒是每次都执行了）——一个「看起来装了锁、其实没锁上」的焦点陷阱。
   * `getClientRects()` 为空就说明它没有盒子，不该算一个落脚点。
   */
  function focusables(): HTMLElement[] {
    const root = rootElement()
    if (!root) return []
    return Array.from(root.querySelectorAll<HTMLElement>(FOCUSABLE))
      .filter((el) => el.getClientRects().length > 0)
  }

  function onKeydown(event: KeyboardEvent) {
    if (!current) return
    if (event.key === 'Escape') {
      if (!current.onEscape) return
      event.preventDefault()
      current.onEscape()
      return
    }
    if (event.key !== 'Tab') return
    const stops = focusables()
    if (!stops.length) return
    const first = stops[0]!
    const last = stops[stops.length - 1]!
    const active = document.activeElement as HTMLElement | null
    // 焦点已经跑到卡外面（关掉上一张留下的、或者浏览器自己给的）也算越界，
    // 不然 Tab 一下就走进背后那一页，再也回不来。
    const outside = !active || !rootElement()?.contains(active)
    if (event.shiftKey ? (outside || active === first) : (outside || active === last)) {
      event.preventDefault()
      ;(event.shiftKey ? last : first).focus()
    }
  }

  function open(options: DialogFocusOptions) {
    if (typeof document === 'undefined') return
    // 先收掉上一张，但**不要**把焦点还回去：这一张马上就要接管。
    if (current) document.removeEventListener('keydown', onKeydown)
    else lastFocused = document.activeElement as HTMLElement | null
    current = options
    document.addEventListener('keydown', onKeydown)
    // 浮层这一帧还没渲染出来，所以等 DOM 落定再找落脚点。
    requestAnimationFrame(() => {
      if (current !== options) return
      const picked = options.initialFocus
        ? document.querySelector<HTMLElement>(options.initialFocus)
        : null
      ;(picked ?? focusables()[0])?.focus()
    })
  }

  function close() {
    if (typeof document === 'undefined' || !current) return
    current = null
    document.removeEventListener('keydown', onKeydown)
    lastFocused?.focus()
    lastFocused = null
  }

  function dispose() {
    if (typeof document === 'undefined') return
    current = null
    lastFocused = null
    document.removeEventListener('keydown', onKeydown)
  }

  return { open, close, dispose }
}
