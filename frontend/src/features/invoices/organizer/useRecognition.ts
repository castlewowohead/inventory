/**
 * 读日期和供应商，以及读不出来时的补填队列。
 *
 * ### 遮罩只罩到第一批读完
 *
 * 单页 10—18 秒是远端模型的时间，十几页就是三四分钟。全程锁页等于把这三四分钟
 * 原样摆在人面前；而第一批读完，右边已经有几组可以动手了，剩下的页在后台一轮
 * 一轮读、自己补到板子上（2026-12-02 反馈）。
 *
 * ### 补填队列
 *
 * **读完一页算一页**，读不出日期/供应商的那张立刻排进来。这些页等多久都不会自己
 * 变好——识别已经跑完了，纸上那一格就是没读出来。后台还在读别的页，人这时候
 * 正好把它们补掉，两件事叠在一起走。
 */
import { computed, ref } from 'vue'
import {
  errorMessage, getIntakeItems, processIntakeBatch, recognizeIntakeBatch, type IntakeItem
} from '../../../shared/api'
import {
  isHandedOff, isIsoDate, knownSourceOf, paperSourceOf, unreadableFields, type DropZone
} from '../intakeBoard'
import { t } from '../../../shared/i18n'
import type { UseBoard } from './useBoard'
import type { UseBoardMoves } from './useBoardMoves'

/**
 * 一次驱动识别队列读几页。与后端的 `RECOGNITION_WORKERS` 对齐：那几页在服务端是
 * **同时读**的，所以一次要够它们一起跑；要一页一页地问，并发就白给了。
 * 它也是遮罩的时长——第一轮读完就放人进来，所以不能太大。
 */
export const RECOGNIZE_CHUNK = 4

const delay = (ms: number) => new Promise<void>((resolve) => { setTimeout(resolve, ms) })

export type UseRecognition = ReturnType<typeof useRecognition>

export function useRecognition(
  board: UseBoard, moves: UseBoardMoves, autoRecognize: () => number
) {
  const { batch, canMove, error, conflict, notice, refresh, isStopped } = board

  const processing = ref(false)
  const recognizing = ref(false)
  /** 自动这一趟在等后台切页：识别要读的那几页还没切出来。 */
  const splitting = ref(false)
  /** 遮罩只罩到**第一批读完**为止，不是罩到整批读完。 */
  const blocking = ref(false)
  /** 这一轮识别已经读完几项——**数出来的那个数**，不是编的百分比（同后端 README 5.6）。 */
  const recognizedCount = ref(0)

  /** 队列只进**没在填表**的页：已经送审的页要在填表页改分类，整理页动不了它。 */
  const fixQueue = ref<IntakeItem[]>([])
  /** 人点了「先不补了」。新来的页不再把它弹回来——那是打扰，不是提醒。 */
  const fixDismissed = ref(false)
  const fixOpen = ref(false)
  const fixDraft = ref<{ date: string; source: string }>({ date: '', source: '' })
  const fixSaving = ref(false)
  /**
   * 人自己从卡片上点「改日期」挑的那一张（2026-12-02 反馈）。
   *
   * ⚠️ 它借的是补填队列**那一张面板**：对着原件填日期，和队列里做的是同一件事，
   * 没有理由一个给整张原图、另一个给一个光秃秃的小对话框。区别只有两处：要填哪
   * 几格是点的时候定的（队列里是「识别读不出来的那几格」），以及它不排队——填完
   * 或取消就回到板子上。
   */
  const fixPick = ref<{ item: IntakeItem; fields: ('purchase_date' | 'source_name')[] } | null>(null)

  /** 格子里现在装的是哪一张卡片的值。换了卡片才重新取值，否则会冲掉正在打的字。 */
  let fixDraftFor: number | null = null
  /** 已经处理过的「开始/继续填表」计数（见 `autoRecognizeIfAsked`）。 */
  let autoHandled = 0

  /**
   * 什么时候罩住整页：等切页、以及第一批页正在读。之后让人进来干活。
   *
   * ⚠️ `blocking` **与 `recognizing` 相乘**，不是单看它自己（2026-12-02）：遮罩
   * 说的是「正在读」，所以它不能活得比那次读更久。`recognize()` 任何一条提前返回
   * 的路（批次换了、已经有一轮在跑、页面要走了）都因此不会把遮罩留在屏幕上——
   * 这比「每条返回路上都记得清一次标志」可靠，漏一条就是一块撤不掉的遮罩。
   */
  const busy = computed(() => splitting.value || (blocking.value && recognizing.value))

  const fixCurrent = computed(() => fixPick.value?.item ?? fixQueue.value[0] ?? null)
  const fixMissing = computed(() => fixPick.value
    ? fixPick.value.fields
    : (fixCurrent.value ? unreadableFields(fixCurrent.value) : []))
  /** 面板开着没有：队列开着，或者人自己挑了一张。 */
  const fixShown = computed(() => (fixOpen.value || fixPick.value !== null) && fixCurrent.value !== null)
  /** 面板上那一行大字：这张要你填什么。它是整页唯一的说明。 */
  const fixAsk = computed(() => {
    // 自己点进来改一张已经有值的：说「改」才对得上他按的那个按钮。
    const picked = fixPick.value
    if (picked && picked.fields.length === 1) {
      const date = picked.fields[0] === 'purchase_date'
      const has = date ? picked.item.decided_purchase_date : picked.item.decided_source_name
      const field = t(date ? 'invoices.organizer.fieldDate' : 'invoices.organizer.fieldSource')
      return t(has ? 'invoices.organizer.fixPromptEdit' : 'invoices.organizer.fixPromptFill', { field })
    }
    if (fixMissing.value.length === 2) return t('invoices.organizer.fixPromptBoth')
    if (fixMissing.value[0] === 'source_name') return t('invoices.organizer.fixPromptSource')
    return t('invoices.organizer.fixPromptDate')
  })
  /** 这一张缺的那几格都填上了才算补完；只缺供应商时不要求填日期，反之亦然。 */
  const fixReady = computed(() => {
    const missing = fixMissing.value
    if (!missing.length) return false
    if (missing.includes('purchase_date') && !isIsoDate(fixDraft.value.date.trim())) return false
    if (missing.includes('source_name') && !fixDraft.value.source.trim()) return false
    return true
  })
  /** 补填面板里能直接点的供应商名：这张纸自己读出的，加上这一批已经有的。 */
  const fixChoices = computed(() => {
    const paper = fixCurrent.value ? paperSourceOf(fixCurrent.value) : null
    return [...new Set([...(paper ? [paper] : []), ...board.knownSources.value])]
  })

  /** Page splitting runs in the background, so a pending file is worth re-reading. */
  async function process() {
    if (!batch.value || processing.value) return
    processing.value = true
    try {
      batch.value = (await processIntakeBatch(batch.value.id, true)).batch
      await refresh()
    } catch (reason) {
      error.value = errorMessage(reason)
    } finally {
      processing.value = false
    }
  }

  /**
   * Recognition sends scanned pages to the configured OCR provider. 从上传页点
   * 「开始/继续填表」时自动读取 pending；失败项仍由「重试识别失败项」处理。
   */
  async function recognize(retryFailed = false) {
    // 没跑起来就别留着遮罩（与 `busy` 那条乘法互为双保险）。
    if (!batch.value || recognizing.value) { blocking.value = false; return }
    const batchId = batch.value.id
    recognizing.value = true
    recognizedCount.value = 0
    notice.value = t('invoices.organizer.recognizeStarted')
    try {
      let count = 0
      let failures = 0
      for (;;) {
        const result = await recognizeIntakeBatch(batchId, retryFailed, retryFailed ? 50 : RECOGNIZE_CHUNK)
        if (isStopped() || batch.value?.id !== batchId) return
        if (!result.results.length) break
        count += result.results.length
        recognizedCount.value = count
        failures += result.results.filter((item) => item.outcome === 'failed').length
        // 第一批读完就撤遮罩：右边已经有东西可以动手了，剩下的页继续在后台读。
        blocking.value = false
        // ⚠️ 一轮读一次板子，**不是一页读一次**。一次 refresh 是 12—13 个请求
        // （2026-12-02 本机日志实测），一页一次时它们整整齐齐夹在两次模型调用之间，
        // 而遮罩盖着的那一轮还没人看得见。
        await refresh()
        notice.value = t('invoices.organizer.recognizeDone', { n: count })
        // A failed item stays eligible for retry. Never retry it in a tight loop.
        if (retryFailed) break
      }
      await refresh()
      notice.value = count
        ? t('invoices.organizer.recognizeRound', {
          n: count,
          failures: failures ? t('invoices.organizer.recognizeFailures', { n: failures }) : ''
        })
        : t('invoices.organizer.recognizeNothing')
    } catch (reason) {
      if (!isStopped()) error.value = errorMessage(reason)
    } finally {
      recognizing.value = false
      // 出错、批次换掉、页面离开时也要把人放出来，不能把遮罩留在屏幕上。
      blocking.value = false
    }
  }

  /**
   * 切页在后台跑。这时候开始识别，只会读到已经切出来的那几页，剩下的留在
   * 「等待识别」里。所以先等切页落定，最多约两分钟；等不到就照常开始，
   * 其余内容可从上传页按「开始/继续填表」续读。失败的切页仍可点「重试文件处理」。
   */
  async function waitForSplit() {
    const pending = () => batch.value?.files.some((file) => file.status === 'pending') ?? false
    if (!pending()) return
    splitting.value = true
    try {
      for (let tries = 0; tries < 40; tries += 1) {
        await delay(3000)
        if (isStopped() || !batch.value) return
        await refresh()
        if (isStopped() || !pending()) return
      }
    } finally {
      splitting.value = false
    }
  }

  /**
   * 上传页的「开始/继续填表」会触发识别；其它入口只回看，避免意外调用 OCR。
   *
   * ⚠️ 只认**新的一次**请求：`autoHandled` 记下已经处理过的计数，所以在整理页里
   * 刷新、离开再回来都不会再发一轮 OCR 调用。
   */
  async function autoRecognizeIfAsked() {
    const token = autoRecognize()
    if (!token || token === autoHandled) return
    autoHandled = token
    if (!batch.value || batch.value.status !== 'open' || recognizing.value) return
    await waitForSplit()
    if (isStopped() || !batch.value || batch.value.status !== 'open') return
    // 自动这一趟只罩到第一批读完；进入整理页时无需再点一次识别。
    blocking.value = true
    await recognize(false)
  }

  /**
   * 重算补填队列。每读完一轮叫一次，所以它要**便宜**：只问「人还没定日期或供应商」
   * 的那些页（服务端筛掉大半），读不出来的判断在本地做——接口上的 `missing=` 回答
   * 不了「识别有没有读出候选」。
   *
   * 已经在队列里的页保持原来的位置：一张卡片在人填着的时候跳到别处就填错了。
   */
  async function reloadFixQueue(batchId: number) {
    try {
      const page = await getIntakeItems(batchId, 200, 0, { missing: 'any' })
      if (isStopped() || batch.value?.id !== batchId) return
      const waiting = page.items.filter((item) => !isHandedOff(item) && unreadableFields(item).length)
      const order = new Map(fixQueue.value.map((item, index) => [item.id, index]))
      fixQueue.value = waiting.sort((left, right) =>
        (order.get(left.id) ?? Number.MAX_SAFE_INTEGER) - (order.get(right.id) ?? Number.MAX_SAFE_INTEGER))
      if (!fixQueue.value.length) { fixOpen.value = false; return }
      // 第一张排进来就弹出来——除非人已经说过「先不补了」，或者遮罩还盖着。
      //
      // ⚠️ `autoPending`：刚从上传页按着「开始/继续填表」进来、识别**马上就要开始**时也
      // 先不弹。那一刻 `boot` 已经读到上一轮留下的读不出的页，而遮罩还没升起来，
      // 于是面板会先弹出来、再被遮罩盖住——2026-12-02 实际遇到的就是这一幕。
      //
      // 人正对着自己挑的那一张填（`fixPick`）时也不动：换走他手里的纸就是填错。
      const autoPending = autoRecognize() !== autoHandled
      if (fixPick.value) return
      if (!fixDismissed.value && !busy.value && !autoPending && canMove.value && !fixOpen.value) openFix()
      else if (fixOpen.value) loadFixDraft()
    } catch {
      // 补填队列是帮忙的，读不到就安静退场：页头的「刷新」仍然能把它带回来。
    }
  }

  /**
   * 把手里这张卡片的现有值放进格子里。
   *
   * ⚠️ **同一张卡片不重放一次**：后台每读完一轮就 `refresh` 一次（十几秒一轮），
   * 那时候人正一位一位地敲日期——重放等于每十几秒把他打的字清一遍。只有换了
   * 卡片才重新取值。
   */
  function loadFixDraft() {
    const item = fixCurrent.value
    if (item && fixDraftFor === item.id) return
    fixDraftFor = item?.id ?? null
    fixDraft.value = {
      date: item?.decided_purchase_date ?? '',
      source: item ? knownSourceOf(item) ?? '' : ''
    }
  }

  function openFix() {
    if (!fixQueue.value.length) return
    fixDismissed.value = false
    fixOpen.value = true
    loadFixDraft()
  }

  function closeFix() {
    // ⚠️ 取消一张**自己挑的**卡片不等于说「先不补了」：那会把识别读不出来的那一队
    // 也一起按下去，而他根本没看过它们。
    if (fixPick.value) {
      fixPick.value = null
      fixDraftFor = null
      loadFixDraft()
      return
    }
    fixOpen.value = false
    fixDismissed.value = true
  }

  /**
   * 「这张不是进货单」：补填面板上的归档出口。
   *
   * ⚠️ 走的是卡片菜单上**同一条路**（`setNotPurchase` → U01a 的归档接口），不另开
   * 写路径。归档不是删除：原件、读出来的候选与已确认的值一个字都不动，撤销就回来，
   * 所以这里和卡片菜单上一样不问「确定吗」。
   *
   * ⚠️ **不自己动 `fixQueue`**：服务端的内容查询默认排除归档过的页，`setNotPurchase`
   * 末尾的 `refresh()` 会重算队列，这一张自己就不在了。两处各删一次迟早出现
   * 「界面上没了、服务端还在」。队列空了由 `reloadFixQueue` 关掉面板。
   *
   * 人自己挑的那一张（`fixPick`）归档完要放回板子：那张纸已经不用填了，还停在
   * 「请填写这张单据的供应商」上，就是在问一个没有答案的问题。
   */
  async function archiveFix(archive: (item: IntakeItem) => Promise<void>) {
    const item = fixCurrent.value
    if (!item || fixSaving.value || board.archiveBusy.value) return
    await archive(item)
    // ⚠️ 归档没成功就不要把人从这张纸上弹走：错误写在按钮上面那一行，他还看着原件。
    if (isStopped() || board.archiveError.value) return
    if (fixPick.value?.item.id === item.id) {
      fixPick.value = null
      fixDraftFor = null
    }
    loadFixDraft()
  }

  /** 这张先放着：排到队尾，不写任何决定（跳过不是「填错了也认」）。 */
  function skipFix() {
    if (fixQueue.value.length < 2) { closeFix(); return }
    fixQueue.value = [...fixQueue.value.slice(1), fixQueue.value[0]]
    loadFixDraft()
  }

  /**
   * 补填这一张：走的是**同一条 `/moves` 命令**（第 4 节），不另开写路径——拖拽、
   * 多选批量、点目标组、这里，四条路进同一个版本检查、同一个幂等键、同一本撤销账。
   */
  async function saveFix() {
    const item = fixCurrent.value
    if (!item || !fixReady.value || fixSaving.value) return
    // ⚠️ 自己挑的那一张**只写他点的那一格**：点「改日期」就只发日期。格子里的供应商
    // 是为了显示才填上的，顺手把它写成人工决定就是一次没人要的覆盖（第 17 节 ②）。
    // 队列那条路不受影响：它要填的就是识别读不出来的那几格。
    const fields = fixPick.value?.fields ?? null
    const date = !fields || fields.includes('purchase_date') ? fixDraft.value.date.trim() : ''
    const source = !fields || fields.includes('source_name') ? fixDraft.value.source.trim() : ''
    const zone: DropZone = date && source
      ? { kind: 'group', purchaseDate: date, sourceName: source }
      : date ? { kind: 'date', purchaseDate: date } : { kind: 'source', sourceName: source }
    fixSaving.value = true
    try {
      // confirmed：人正看着这一页的原件在填它自己的供应商，不是把它拖进别人家的组。
      await moves.dispatchMove(zone, [item], undefined, true)
    } finally {
      fixSaving.value = false
    }
    if (isStopped()) return
    // 自己挑的那一张填完就回板子上，不接着往下排队。
    if (fixPick.value?.item.id === item.id) {
      fixPick.value = null
      fixDraftFor = null
      loadFixDraft()
      return
    }
    // dispatchMove 末尾会 refresh，队列随之重算；这张填完了就不在队列里了。
    if (fixCurrent.value?.id === item.id) skipFix()
    else loadFixDraft()
    if (!fixQueue.value.length) fixOpen.value = false
  }

  /**
   * 只改这一张卡片的供应商（第 17 节 ①）。
   *
   * 用的是组上「修改供应商」那条同一个命令（`action: "source"`，带版本检查与撤销
   * 记录），只是作用在一项上，日期一个字不动。
   *
   * ⚠️ 弹的是**补填队列那一张面板**，和「改日期」一样（2026-12-07 反馈）：供应商名
   * 也印在纸上，光一个小对话框加一排名字，人只能凭记忆认。可点的名字面板自己
   * 有（`fixChoices`：这张纸读出的，加这一批已有的），所以这里只管把现有的值放
   * 进格子。
   */
  function openSourceEdit(item: IntakeItem) {
    if (!canMove.value) { conflict.value = t('invoices.organizer.sourceLockedClosed'); return }
    if (isHandedOff(item)) {
      conflict.value = t('invoices.organizer.sourceLockedFilling')
      return
    }
    fixPick.value = { item, fields: ['source_name'] }
    fixDraftFor = item.id
    fixDraft.value = {
      date: item.decided_purchase_date ?? '',
      source: item.decided_source_name ?? paperSourceOf(item) ?? ''
    }
    error.value = ''
  }

  /**
   * 只改这一张卡片的日期（2026-12-02 反馈）。
   *
   * ⚠️ 弹的是**补填队列那一张面板**，不是一个小对话框（同日第二次反馈）：日期就
   * 写在纸上，不给原件就只能凭记忆填。两条路因此共用同一块界面，区别只有「要填
   * 哪一格是点的时候定的」。保存走 `action: "date"`，只写日期——「只定了供应商，还缺
   * 日期」那一组的供应商是人定的，别被一次补日期顺手改掉。
   */
  function openDateEdit(item: IntakeItem) {
    if (!canMove.value) { conflict.value = t('invoices.organizer.dateLockedClosed'); return }
    if (isHandedOff(item)) {
      conflict.value = t('invoices.organizer.dateLockedFilling')
      return
    }
    const paper = item.candidates.find(
      (candidate) => candidate.field === 'purchase_date' && candidate.value)?.value ?? null
    fixPick.value = { item, fields: ['purchase_date'] }
    fixDraftFor = item.id
    fixDraft.value = {
      date: item.decided_purchase_date ?? paper ?? '',
      source: knownSourceOf(item) ?? ''
    }
    error.value = ''
  }

  return {
    processing, recognizing, splitting, blocking, recognizedCount, busy,
    fixQueue, fixOpen, fixDraft, fixSaving, fixPick,
    fixCurrent, fixMissing, fixShown, fixAsk, fixReady, fixChoices,
    process, recognize, autoRecognizeIfAsked, reloadFixQueue,
    openFix, closeFix, archiveFix, skipFix, saveFix, openSourceEdit, openDateEdit
  }
}
