/**
 * 填写页（`InvoiceDetail.vue`）拆成四摊之后，几摊之间共用的那几样东西。
 *
 * 2026-12-14 第 5 批：识别门禁与轮询、拆出／并入面板、原件管理与补传、入库流程
 * 各自搬进一个组合函数，主文件只负责编排。**调用次序与文案一个字没改**——这里
 * 定义的接口就是为了让搬过去的代码原样能跑：共享的只有「这张单据」与「几个
 * 错误/提示落在哪一行字上」，不多也不少。
 */
import type { ComputedRef, Ref } from 'vue'
import type { Invoice, InvoiceLine } from '../../../shared/api'

/**
 * 「这张单据」这一份状态。读取序号（`claim` / `isCurrent`）留在主文件里，
 * 因为 `load()`、`refreshQuiet()` 与识别落定那一发共用同一个序号——换了一张单据
 * 之后，在飞的那几发都要作废。
 */
export interface InvoiceStore {
  invoice: Ref<Invoice | null>
  /** `props.invoiceId`。null 表示链接里没有有效 ID。 */
  invoiceId: () => number | null
  canManage: ComputedRef<boolean>
  /** 开一次新的读取；返回这一发的序号。 */
  claim: () => number
  /** 这一发还作数吗（期间没换单据、也没有别的读取插队）。 */
  isCurrent: (token: number) => boolean
  /** 换上服务端这一版，并保持选中行。 */
  adopt: (item: Invoice) => void
  /** 不把整页换成「正在读取…」的重读。 */
  refreshQuiet: () => Promise<void>
  emitSaved: () => void
}

/**
 * 右上角那两个动作与原件那几样共用的一组「忙 / 错 / 提示」。
 *
 * ⚠️ `prepareAction` 仍旧是动手之前的那一道：单据头脏着就拦下来、行编辑器先
 * 问一句。搬到别处也必须经过它，否则「未保存的输入」那条保障会出现缺口。
 */
export interface ActionBus {
  busy: Ref<boolean>
  error: Ref<string>
  note: Ref<string>
  prepare: (allowArchived?: boolean) => Promise<boolean>
  /** 动完手之后：重读 + 让识别卡自己刷新一次。 */
  sync: () => Promise<void>
}

/**
 * 把人送到某一行上。入库流程要用它（填不全时落到那一行），但「怎么滚、怎么
 * 放光标」是表单那一侧的事，所以作为依赖传进去。
 */
export interface LineNavigation {
  /**
   * 落到这一行，并把光标放进第一个还空着的格子。换行之前**先过**「这一行还没
   * 保存」那一问（原 `locateNeedsInput`）。
   */
  focusChecked: (line: InvoiceLine) => Promise<void>
  /**
   * 同上，但**不问**。
   *
   * ⚠️ 这两个不能合成一个（原来就是两份代码）：`goToNextLine` 跟在「确认此行」
   * 后面，那一行刚存完、本来就不脏，再问一句就是凭空多一个对话框；而
   * `locateNeedsInput` 可能从页面任何地方被叫起来，人手里那一行可能正脏着。
   */
  focusNext: (line: InvoiceLine) => Promise<void>
  /** 只把这一行摆到人面前，不动光标。 */
  show: (line: InvoiceLine) => void
}
