/**
 * 第四摊：**入库流程**——`confirmWholePage` → `FoodItemIntakePage` →
 * `bookAndComplete` → 收口。
 *
 * ⚠️ 这一摊是整张单据唯一会动钱的路。顺序是：先存单据头、再问食材、然后入库、
 * 最后让人对照原件核对一遍再点「确认入库」，就是 `confirmWholePage` 上那段注释
 * 写的四步。服务端那几道闸一个字没放宽。
 *
 * ⚠️ 第四步**不替人点**（2026-12-16 用户拍板）：见 `bookAndComplete` 上的说明。
 */
import { computed, ref } from 'vue'
import {
  ApiError, bookFoodItemIntake, completeInvoice, errorMessage,
  getFoodItemIntake, getInvoice, getPackSpecContext, type Invoice
} from '../../../shared/api'
import type { ActionBus, InvoiceStore, LineNavigation } from './types'
import { t } from '../../../shared/i18n'

export interface BookingDeps {
  /** 先把单据头上还没保存的修改存下来；存不下去就不往下走。 */
  saveHeaderBeforeConfirm: () => Promise<boolean>
  /** 单据头脏不脏——收口前也要问一次。 */
  headerDirty: () => boolean
  /** 行编辑器那一道「这一行还没保存」。没有编辑器时当成可以走。 */
  confirmLeaveLine: () => Promise<boolean>
  nav: LineNavigation
  /** 收口成功 / 发现单据已经完成时往外报。 */
  emitCompleted: (batchId: number | null) => void
  /**
   * 填完这一张之后该回哪儿：整理页上点卡片进来的是那一批，单据库里点进来的是
   * `null`（回单据库）。⚠️ 不是这张单据的出处——2026-12-14 之前这里用的是出处，
   * 于是从单据库进来填完一张会被丢去整理页。
   */
  returnBatchId: () => number | null
  /** 收口时要清掉的那个选中行。 */
  clearSelectedLine: () => void
}

export function useInvoiceBooking(store: InvoiceStore, actions: ActionBus, deps: BookingDeps) {
  /**
   * U03：入库前的食材页，单张单据版。
   *
   * ⚠️ **它只有一个入口，而且是整张单据的最后那一下**（2026-12-07 用户定）。
   * 第一版有三个入口：右上角一个常驻按钮、逐行「确认此行并入库」被拦下时弹一次、
   * 整页入库剩下待建食材时再弹一次。于是同一张单上它会弹好几回，每回只问一个
   * 商品——而这一页存在的全部理由就是「同一句描述只问一次、整张单一起问」。
   *
   * 现在：`confirmWholePage()` 先问服务端这张单有没有初次入库的商品，
   * **有才打开、没有就直接入库**（原先连「没有要建的食材」也会弹出来给人看一眼）。
   * 批次来的单据另有整批一页在整理页上，那条路不变。
   */
  const foodIntakeOpen = ref(false)
  const pageBusy = ref(false)
  const pageNote = ref('')
  const closeoutOpen = ref(false)
  const checkedOriginal = ref(false)
  const completing = ref(false)
  const closeoutError = ref('')
  const closeoutSnapshot = ref('')

  const canComplete = computed(() => {
    const item = store.invoice.value
    return !!item && item.status === 'ready_to_complete'
      && item.reconciliation.line_count > 0 && item.reconciliation.pending_count === 0
      && !!item.invoice_date
  })

  /** 「完成单据」为什么还是灰的。没有理由就是能点了。 */
  const blockedReason = computed(() => {
    const item = store.invoice.value
    if (!item || canComplete.value) return ''
    const pending = item.reconciliation.pending_count
    if (pending > 0) {
      return t('invoices.booking.blockedPending',
        { n: pending, date: item.invoice_date ? '' : t('invoices.booking.blockedPendingDate') })
    }
    if (!item.invoice_date) return t('invoices.booking.blockedDate')
    if (item.reconciliation.line_count === 0) return t('invoices.booking.blockedNoLines')
    return t('invoices.booking.blockedUnknown')
  })

  /**
   * 只在**对不上**的时候说话。对上了，上面的「差额 0.00」已经说完了同一件事，
   * 再写一句「在容差 0.05 内对上了」只是把它翻译成系统的词。
   */
  const reconciliationNote = computed(() => {
    const result = store.invoice.value?.reconciliation
    switch (result?.status) {
      case 'balanced': return ''
      case 'not_checked': return t('invoices.booking.reconNotChecked', { n: result.pending_count })
      case 'no_total': return t('invoices.booking.reconNoTotal')
      case 'mixed_currencies': return t('invoices.booking.reconMixed')
      case 'currency_required': return t('invoices.booking.reconCurrencyRequired')
      case 'currency_mismatch': return t('invoices.booking.reconCurrencyMismatch')
      case 'mismatch': return t('invoices.booking.reconMismatch',
        { difference: result.difference ?? t('invoices.booking.reconUnknown') })
      default: return ''
    }
  })

  /**
   * 人点过「原件上就是这个数」的行（2026-12-07）。
   *
   * ⚠️ **只活在这一次打开期间，不落库。** 它是原来逐行「仍按纸面金额入库」那一下
   * 的同一个东西，只是入库挪到了整页，所以那一下也跟着挪了位置。刷新会再问一次——
   * 这是故意的：没有人点过的那一下，服务端的 `create_purchase` 就该继续拦着
   * （闸门仍然在服务端，不在这里）。
   */
  const acceptedMismatches = ref<Set<number>>(new Set())
  function acceptMismatch(lineId: number) {
    acceptedMismatches.value = new Set(acceptedMismatches.value).add(lineId)
  }
  /**
   * ⚠️ 三个数一改，「原件上就是这个数」认的就不是这一版了（2026-12-07）。
   * 那一下认的是**当时纸面上的那组数字**，不是「这一行以后怎么填都算核对过了」。
   * 不撤掉的话，人把金额改成另一个也对不上的数，页面会说「已按纸面金额确认」，
   * 而整页那一下就会带着 `accept_amount_mismatch` 把一个没人看过的数入了账。
   */
  function forgetMismatch(lineId: number) {
    if (!acceptedMismatches.value.has(lineId)) return
    const next = new Set(acceptedMismatches.value)
    next.delete(lineId)
    acceptedMismatches.value = next
  }

  /**
   * 这一行还要**人自己看一眼**吗？判据与服务端 `_line_stage()` 的 `incomplete` 同源，
   * 外加一条 2026-12-07 加的：**行内算术对不上，而人还没说「纸面就是这个数」**。
   *
   * ⚠️ `food_item_id` **不算**：「这句描述是哪个食材」归入库前那一页（U03），
   * 它不是「这一格 AI 没读出来」。两件事混在一个判据里，整页就永远停在
   * 「还有 N 行要填」上，而人去填了也没有一格可填。
   *
   * ⚠️ 算术那一条**写在这里，不写进 `_line_stage()`**：服务端那个判据管的是
   * 「这一行能不能入库」（`create_purchase` 自己会拦对不上的行），而这里管的是
   * 「要不要先请人看一眼」——后者是界面的判断。写进服务端会让对不上的行连
   * `accept_amount_mismatch` 都走不到，因为 `_ready_options` 根本不会选它。
   * ⚠️ 乘法是**服务端算的**（`line.amount_check`）：前端不做乘除，那是 `lineDraft.ts`
   * 的契约。
   */
  function needsTyping(line: Invoice['lines'][number]): boolean {
    return line.status === 'pending'
      && (line.missing_fields.some((name) => name !== 'food_item_id')
        || line.review_issues.length > 0
        || (line.amount_check?.status === 'mismatch'
          && !acceptedMismatches.value.has(line.id)))
  }
  const needsTypingLines = computed(() => (store.invoice.value?.lines ?? []).filter(needsTyping))
  /** 其中「算术对不上」的那几行，横幅上单独说一句——它和「有空格要填」不是一回事。 */
  const arithmeticLines = computed(() => needsTypingLines.value.filter(
    (line) => line.amount_check?.status === 'mismatch'))
  /** 数据定稿、等着入库的行（含还差食材的——它们不进价格历史，但不拦别的行）。 */
  const settledPendingCount = computed(() => (store.invoice.value?.lines ?? [])
    .filter((line) => line.status === 'pending' && !needsTyping(line)).length)

  /**
   * 自动填完之后落到**人真正要自己填的那一行**。
   *
   * 判据与服务端 `_line_stage()` 的 `incomplete` 同源：必填值没齐，或者还有拦路的
   * 待核对问题——两者都会在 `_confirm_one` 里拦住入库。截图里那张 #48 自动填完数字
   * 之后剩的就是第 2 行的商品名称，落点正是它。
   */
  async function locateNeedsInput(item: Invoice) {
    const target = item.lines.find(needsTyping)
    if (!target) { locatePending(item); return }
    await deps.nav.focusChecked(target)
  }

  function locatePending(item: Invoice, numbers?: unknown) {
    const pending = item.lines.find((line) => line.status === 'pending'
      && (!Array.isArray(numbers) || numbers.includes(line.line_no)))
    if (pending) deps.nav.show(pending)
  }

  /**
   * 「确认此行」之后去哪儿（2026-12-07）。
   *
   * 这一下**没有入库**——它只是「这条我填完了」。所以这里要做的就一件事：
   * 把人送到**下一条还要他看一眼的行**。一条都没有了就说一句「这一页填完了」，
   * 并指回页面底部「完成单据」那张卡上那个真正会入库的按钮。
   */
  async function goToNextLine(doneLineId: number) {
    const item = store.invoice.value
    if (!item) return
    const rest = item.lines.filter((line) => needsTyping(line) && line.id !== doneLineId)
    if (rest.length === 0) {
      // ⚠️ 说「下面」：那一下在页面底部「完成单据」那张卡上（2026-12-07 搬过去的）。
      pageNote.value = t('invoices.booking.pageDone')
      deps.clearSelectedLine()
      return
    }
    await deps.nav.focusNext(rest[0])
  }

  /**
   * **一次点完整页**（2026-12-06 用户要的效果）。
   *
   * 两模型一致的格子在提取那一刻就进了草稿，整页对平的数字格打开时已由
   * `autoFillChecked` 填好——所以到这里，人要做的只剩「最后点一下」。这一下按
   * 固定顺序做四件事：
   *
   * 1. 先存单据头上还没保存的修改（`saveHeaderBeforeConfirm`）；
   * 2. **先问食材，再入库**：读一次 `/food-item-intake`，这张单有初次入库的商品就
   *    把那一页整个打开，**一次把它们全问完**；没有就跳过这一步；
   * 3. 调 `/food-item-intake/book`：「数据定稿 + 食材已知」的行**一次全部入库**；
   * 4. 行都入完、单据能收口时**把最后核对面板打开**，人对照原件勾一下
   *    「我已检查原件有无漏行」，再点「确认入库」。⚠️ 这一步 2026-12-16 之前是
   *    「顺势收口」——没有新食材的单据于是一下就完成了，那道核对整个被跳过。
   *
   * ⚠️ **第 2 步在第 3 步之前，这是 2026-12-07 改的那一下。** 原先是先入库、入不完
   * 的再弹食材页——结果食材页变成了「入库的失败回执」：一张单可能弹两次，而且
   * 没有新食材时它也照样弹出来给人看一句「没有要建的食材」。先问后账之后，
   * 那一页要么一次问完所有新商品，要么根本不出现。
   *
   * ⚠️ **服务端的闸门一个字没放宽**：`purchases.food_item_id` 对采购行仍然必须非空、
   * 收口仍然要求没有待核对行。这里省掉的是原本 2N+1 下里的那 2N 下，不是任何一道校验。
   */
  async function confirmWholePage() {
    const item = store.invoice.value
    if (!item || pageBusy.value || !store.canManage.value) return
    if (needsTypingLines.value.length) { await locateNeedsInput(item); return }
    pageBusy.value = true
    pageNote.value = ''
    actions.error.value = ''
    try {
      if (!await deps.saveHeaderBeforeConfirm()) {
        actions.error.value = t('invoices.booking.headerDirty')
        return
      }
      // 待确认与已在本页选定的描述都进食材页：重新打开时仍能取消选择。
      // 历史精确命中的行不在这两组里，仍然直接入库。
      if (settledPendingCount.value > 0) {
        const intake = await getFoodItemIntake({ invoiceId: item.id })
        const specChecks = await Promise.allSettled(intake.ready_lines.map(line =>
          getPackSpecContext({ purchase_unit: line.purchase_unit || '',
            food_item_id: line.food_item_id || undefined, base_unit: line.base_unit || undefined,
            description: line.description || undefined, source_name: line.source_name || undefined })))
        const needsSpec = specChecks.some(check => check.status === 'rejected'
          || check.value.needs_confirmation)
        if (intake.entries.length > 0 || (intake.selected_entries?.length ?? 0) > 0 || needsSpec) {
          pageNote.value = intake.entries.length > 0
            ? t('invoices.booking.intakePending', { n: intake.entries.length })
            : ''
          foodIntakeOpen.value = true
          return
        }
      }
      await bookAndComplete(item.id)
    } catch (error) {
      actions.error.value = errorMessage(error)
      if (error instanceof ApiError && error.status === 409) await store.refreshQuiet()
    } finally {
      pageBusy.value = false
    }
  }

  /**
   * 入库，然后把人交给最后那道核对。`confirmWholePage` 在没有新食材时直接走这里；
   * 食材页上点完「入库这 N 行」之后也回到这里，所以那一页不是终点。
   *
   * ⚠️ **这里不再替人收口**（2026-12-16 用户拍板，第 5 次网页端 UX 的 Q1）。
   * 2026-12-16 之前，没有新食材的那条路走的是 `completeAfterBooking(id, waiting)`，
   * 而那个函数的 `autoComplete` 默认 `true`——于是一张「所有描述都在采购历史里精确
   * 命中」的单据，点一下「全部正确，入库并完成」就**直接入库并收口**，最终核对面板、
   * 「我已检查原件有无漏行」那一勾和「确认入库」一个都没出现（实测：留一条命中行、
   * 跳过其余 10 行，点完直接回到整理页，单据已是 `completed`）。新食材那条路本来就
   * 传 `false`，所以只有这一条捷径。它与 `imp_notes.md` 2026-11-10、
   * `ux-plan-web.md` 2026-12-15 的收口决定冲突，也撞产品第一原则（不出错账）。
   */
  async function bookAndComplete(invoiceId: number) {
    let waiting = 0
    try {
      // ⚠️ 只有人点过「原件上就是这个数」才带 true。闸门仍在服务端：
      // `create_purchase` 不带它就是 400，这是行内算术唯一的那道闸。
      const outcome = await bookFoodItemIntake(
        { invoiceId }, acceptedMismatches.value.size > 0)
      waiting = outcome.intake.needs_food_item_line_count
      if (outcome.booked > 0) pageNote.value = t('invoices.booking.booked', { n: outcome.booked })
      if (outcome.failed > 0) {
        const first = outcome.results.find((row) => !row.ok)
        actions.error.value = t('invoices.booking.bookFailed', { n: outcome.failed,
          message: first?.error?.message ?? t('invoices.booking.bookFailedFallback') })
      }
    } catch (error) {
      // 409「没有可以入库的行」= 该入的都入过了，或者剩下的还差数字。不是错误。
      if (!(error instanceof ApiError && error.status === 409)) throw error
    }
    await completeAfterBooking(invoiceId, waiting)
  }

  /**
   * 入库那一步之后剩下的：重读，然后把最后那道核对摆到人面前。
   *
   * ⚠️ **它不再替人点那一下**（2026-12-16，Q1）：行都入完、单据能收口时，这里打开
   * 的是页面底部那张卡上的**最后核对面板**（原件份数、已入库 / 已跳过行数、单据总额、
   * 已入库金额、差额），人勾过「我已检查原件有无漏行」才点得动「确认入库」。
   * 两条路（有新食材、没有新食材）从这里起走的是同一段。
   */
  async function completeAfterBooking(invoiceId: number, waiting: number) {
    const latest = await getInvoice(invoiceId)
    store.invoice.value = latest
    store.emitSaved()
    if (waiting > 0) {
      // 食材页上人可以只挂一部分就走；剩下的照 U03「不阻断」留在原地。
      // ⚠️ 这一句要自己说清「这张单据还没完成」（2026-12-16）：原先它只写「还有 N 行
      // 在等食材」，和前半句「已入库 M 行」连成一条灰提示，人读到的重点是「已入库」，
      // 而这张单其实没走完，页面底部那张卡也还按不动。
      pageNote.value += t('invoices.booking.waitingFood', { n: waiting })
      return
    }
    if (needsTypingLines.value.length) { await locateNeedsInput(latest); return }
    if (canComplete.value) { await openCloseout(); return }
    if (blockedReason.value) pageNote.value += ` ${blockedReason.value}`
  }

  /**
   * 食材页点完「入库这 N 行」之后：关掉它，把单据走完。
   *
   * ⚠️ **这里不再 book 一次**——那一页自己已经入过账了，`waiting` 就是它入完之后
   * 还剩几行在等食材。再调一次只会拿到一个 409。
   */
  async function finishAfterFoodIntake(booked: number, waiting: number, priceSummary = '') {
    const item = store.invoice.value
    foodIntakeOpen.value = false
    if (!item) return
    pageBusy.value = true
    try {
      pageNote.value = t('invoices.booking.booked', { n: booked })
      await completeAfterBooking(item.id, waiting)
      if (priceSummary) pageNote.value = `${pageNote.value} ${priceSummary}`.trim()
    } catch (error) {
      actions.error.value = errorMessage(error)
      if (error instanceof ApiError && error.status === 409) await store.refreshQuiet()
    } finally {
      pageBusy.value = false
    }
  }

  function closeoutValues(item: Invoice): string {
    return JSON.stringify({
      files: [...item.files.map((file) => [file.id, file.page_order]),
        ...item.intake_sources.map((source) => [source.item_id, source.page_no ?? source.row_no])],
      lines: item.lines.map((line) => [line.id, line.status, line.version]),
      header: [item.invoice_date, item.invoice_total, item.currency, item.header_reviewed_fields],
      reconciliation: item.reconciliation
    })
  }

  async function openCloseout() {
    if (!store.invoice.value || closeoutOpen.value) return
    closeoutError.value = ''
    if (deps.headerDirty()) {
      closeoutError.value = t('invoices.booking.closeoutHeaderDirty')
      return
    }
    if (!await deps.confirmLeaveLine()) return
    try {
      const item = await getInvoice(store.invoice.value.id)
      store.adopt(item)
      if (item.status === 'completed') { deps.emitCompleted(deps.returnBatchId()); return }
      if (!canComplete.value) {
        locatePending(item)
        closeoutError.value = item.reconciliation.pending_count > 0
          ? t('invoices.booking.closeoutPending', { n: item.reconciliation.pending_count })
          : !item.invoice_date
            ? t('invoices.booking.closeoutNoDate')
            : t('invoices.booking.closeoutNoLines')
        return
      }
      checkedOriginal.value = false
      closeoutSnapshot.value = closeoutValues(item)
      closeoutOpen.value = true
    } catch (error) {
      closeoutError.value = t('invoices.booking.closeoutReadFailed', { message: errorMessage(error) })
    }
  }

  async function finishInvoice() {
    if (!store.invoice.value || !checkedOriginal.value || completing.value) return
    completing.value = true
    closeoutError.value = ''
    try {
      const latest = await getInvoice(store.invoice.value.id)
      store.invoice.value = latest
      if (latest.status === 'completed') { deps.emitCompleted(deps.returnBatchId()); return }
      if (!canComplete.value) {
        closeoutOpen.value = false
        checkedOriginal.value = false
        locatePending(latest)
        closeoutError.value = latest.invoice_date
          ? t('invoices.booking.closeoutChanged')
          : t('invoices.booking.closeoutNoDate')
        return
      }
      if (closeoutValues(latest) !== closeoutSnapshot.value) {
        closeoutOpen.value = false
        checkedOriginal.value = false
        closeoutError.value = t('invoices.booking.closeoutContentChanged')
        return
      }
      const outcome = await completeInvoice(latest.id)
      store.invoice.value = outcome.invoice
      if (outcome.status !== 'completed' || outcome.invoice.status !== 'completed') {
        throw new Error(t('invoices.booking.closeoutUnsure'))
      }
      deps.emitCompleted(deps.returnBatchId())
    } catch (error) {
      closeoutError.value = errorMessage(error)
      if (error instanceof ApiError && error.status === 409) {
        const numbers = error.details?.pending_line_nos
        try {
          const latest = await getInvoice(store.invoice.value.id)
          store.invoice.value = latest
          closeoutOpen.value = false
          checkedOriginal.value = false
          locatePending(latest, numbers)
          if (Array.isArray(numbers) && numbers.length) {
            closeoutError.value += t('invoices.booking.closeoutLines',
              { numbers: numbers.join(t('invoices.booking.listSeparator')) })
          }
        } catch { closeoutError.value += t('invoices.booking.closeoutRereadDetail') }
      } else {
        // A lost response may follow a successful POST. Re-read before offering a retry.
        try {
          const latest = await getInvoice(store.invoice.value.id)
          store.invoice.value = latest
          if (latest.status === 'completed') deps.emitCompleted(deps.returnBatchId())
        } catch { closeoutError.value += t('invoices.booking.closeoutRereadCheck') }
      }
    } finally { completing.value = false }
  }

  /** 换了一张单据：收口面板与那一下的勾都回到没点过的样子。 */
  function resetForInvoice() {
    closeoutOpen.value = false
    checkedOriginal.value = false
    closeoutError.value = ''
  }

  return {
    foodIntakeOpen, pageBusy, pageNote,
    closeoutOpen, checkedOriginal, completing, closeoutError,
    canComplete, blockedReason, reconciliationNote,
    acceptedMismatches, acceptMismatch, forgetMismatch,
    needsTyping, needsTypingLines, arithmeticLines, settledPendingCount,
    locateNeedsInput, goToNextLine,
    confirmWholePage, finishAfterFoodIntake, openCloseout, finishInvoice,
    resetForInvoice
  }
}
