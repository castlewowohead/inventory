/**
 * Board model and card wording for the intake organizing page (M10).
 *
 * Kept out of the component because it is all pure: the server sends projected
 * `(date, supplier)` rows and classifiable contents, and the board turns them
 * into 日期 headers and supplier groups. Suggested counts remain visible.
 *
 * ⚠️ Two rules this file exists to hold on to:
 *
 * 1. **A suggestion is never a decision.** `decidedOf()` reads only
 *    `decided_*`, `suggestionsOf()` reads only `candidates`. The projected group
 *    is labeled as system-suggested until a person edits it or sends it to review.
 * 2. **Empty is not "failed".** A content with no supplier may never have been
 *    read, may have been read with nothing on the paper, or may have failed.
 *    `recognitionNote()` says which one, instead of one flat 「未知」.
 */

import type { IntakeCandidate, IntakeGroup, IntakeItem } from '../../shared/api'
import { t, type DictKey } from '../../shared/i18n'

/** Where a move is headed. `date: null, source: null` is 待归类. */
export interface BoardTarget {
  purchaseDate: string | null
  sourceName: string | null
}

export interface SupplierGroup extends BoardTarget {
  itemCount: number
  suggestedCount: number
}

export interface DateSection {
  /** Never null: a section exists because a date was decided. */
  purchaseDate: string
  itemCount: number
  suggestedCount: number
  /** Supplier groups plus, when it exists, the 商家待定 group of that date. */
  groups: SupplierGroup[]
}

export interface Board {
  /** The (null, null) bucket: nothing decided yet. */
  pendingCount: number
  /** One section per decided date, in the server's order. */
  dated: DateSection[]
  /** Supplier decided, date still missing — reachable only by fixing the date. */
  undated: SupplierGroup[]
}

export function buildBoard(groups: IntakeGroup[]): Board {
  let pendingCount = 0
  const dated: DateSection[] = []
  const undated: SupplierGroup[] = []
  const sections = new Map<string, DateSection>()
  for (const group of groups) {
    const entry: SupplierGroup = {
      purchaseDate: group.purchase_date, sourceName: group.source_name,
      itemCount: group.item_count, suggestedCount: group.suggested_count
    }
    if (group.purchase_date === null) {
      if (group.source_name === null) pendingCount = group.item_count
      else undated.push(entry)
      continue
    }
    let section = sections.get(group.purchase_date)
    if (!section) {
      section = { purchaseDate: group.purchase_date, itemCount: 0, suggestedCount: 0, groups: [] }
      sections.set(group.purchase_date, section)
      dated.push(section)
    }
    section.itemCount += group.item_count
    section.suggestedCount += group.suggested_count
    if (group.item_count > 0) section.groups.push(entry)
  }
  return { pendingCount, dated, undated }
}

/** `2026-11-08` → `11 月 8 日`. Anything unexpected is shown as it arrived. */
export function monthDayLabel(iso: string | null): string {
  const match = iso ? /^(\d{4})-(\d{2})-(\d{2})$/.exec(iso) : null
  if (!match) return iso ?? t('invoices.board.dateTbd')
  return t('invoices.board.monthDay', {
    month: Number(match[2]), day: Number(match[3]), mm: match[2], dd: match[3]
  })
}

/** The year, shown next to the label so a batch spanning years is not ambiguous. */
export function yearLabel(iso: string | null): string {
  const match = iso ? /^(\d{4})-\d{2}-\d{2}$/.exec(iso) : null
  return match ? match[1] : ''
}

/**
 * `2026-11-08` → `2026 年 11 月 8 日`。
 *
 * 用在**选日期和确认日期**的地方：「移到…」面板的日期按钮、卡片上那句「开始填表会
 * 确认系统建议」。板子上的日期标题仍用 `monthDayLabel` 加一行年份——那里年份是分组
 * 的属性；而要人当场认一个日期时，年月日得在同一行里连着读（第 3 次 critique F15：
 * 只写月日，跨年会选错）。⚠️ 不写成 `2026-11-08`：这一页其余地方都说「11 月 8 日」，
 * 中间冒出一个 ISO 串就是两种日期写法。
 */
export function fullDateLabel(iso: string | null): string {
  const match = iso ? /^(\d{4})-(\d{2})-(\d{2})$/.exec(iso) : null
  if (!match) return iso ?? t('invoices.board.dateTbd')
  return t('invoices.board.fullDate', {
    year: match[1], month: Number(match[2]), day: Number(match[3]), mm: match[2], dd: match[3]
  })
}

/**
 * True for a date this app will send as `purchase_date`.
 *
 * The calendar check matters: `2026-02-31` parses in some engines and the
 * server would reject it after the user already thought they were done.
 */
export function isIsoDate(value: string): boolean {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(value)) return false
  const [year, month, day] = value.split('-').map(Number)
  if (month < 1 || month > 12 || day < 1) return false
  return day <= new Date(Date.UTC(year, month, 0)).getUTCDate()
}

/** `第 3 页` / `第 12 行 · Sheet1` — the coordinate for looking at the original. */
export function cardLocation(item: IntakeItem): string {
  const unknown = t('invoices.board.unknownNo')
  if (item.kind === 'page') return t('invoices.board.pageNo', { n: item.page_no ?? unknown })
  const sheet = item.sheet_name ? t('invoices.board.rowSheet', { name: item.sheet_name }) : ''
  return t('invoices.board.rowNo', { n: item.row_no ?? unknown, sheet })
}

/** What a person has actually decided about this content. */
export function decidedOf(item: IntakeItem): { date: string | null; source: string | null } {
  return { date: item.decided_purchase_date, source: item.decided_source_name }
}

/**
 * True once M08 opened a fill-in draft for this content — the card reads 编辑中.
 *
 * ⚠️ The server is still the gate — a move of a handed-off content is a 409
 * either way. This flag exists so the page can **say so first**: the date and
 * supplier of something already in a draft are changed in that draft, or the
 * draft is withdrawn (`withdrawIntakeForms`) and the card comes back. Without
 * the flag the card looks movable and the user only finds out by being refused
 * (`docs/multifiles.md` M10 验证记录 ④ → M12 → 第 11 节 ③).
 */
export function isHandedOff(item: IntakeItem): boolean {
  return item.handed_off_at !== null
}

/**
 * What the card says about its draft, and what it offers to do about it.
 *
 * ⚠️ 编辑中 is only true while the draft is still open. Calling a booked invoice
 * 编辑中 would be a lie, and a discarded one would send the user to a button
 * that can only fail — so the three states get three sentences (第 11 节 ③).
 *
 * ⚠️ 已完成 was called 已入库 until 2026-11-24 (第 20 节): same fact, but the word
 * the rest of the app already uses for `status === 'completed'`，而且那张卡片不再
 * 是死胡同——它的动作是 `refill`。
 */
export function formState(item: IntakeItem): {
  label: string
  note: string
  /** `resume` opens the draft, `withdraw` throws it away, `refill` starts it over. */
  action: 'resume' | 'refill' | 'withdraw' | null
} | null {
  if (!isHandedOff(item)) return null
  const draft = item.review_invoice_id ? t('invoices.board.draftRef', { id: item.review_invoice_id }) : ''
  if (item.review_status === 'completed') {
    // 2026-11-24 反馈（第 20 节）：完成了也得能重来。原来这里只有「查看单据」，
    // 想重填得自己去单据里逐行撤销确认——那是系统内部的做法，不是老板的做法。
    return { label: t('invoices.board.handedCompleted'),
      note: t('invoices.board.handedCompletedNote', { draft }),
      action: 'refill' }
  }
  if (item.review_status === 'voided') {
    return { label: t('invoices.board.handedVoided'), note: t('invoices.board.handedVoidedNote', { draft }),
      action: 'withdraw' }
  }
  return { label: t('invoices.board.handedFilling'),
    note: t('invoices.board.handedFillingNote', { draft }),
    action: 'resume' }
}

/**
 * Why this selection cannot be handed to review yet, in the user's words, or
 * `''` when it can.
 *
 * These are the server's own rules (`services/intake_reviews.py` handoff), said
 * before the request rather than after: one draft is one explicitly chosen set
 * of 1—20 contents from a single confirmed (date, supplier) group, pages and
 * spreadsheet rows kept apart. A 日期/商家 group is **not** an invoice, so this
 * never sends "the whole group" by itself.
 */
export function handoffProblem(items: IntakeItem[], allowSuggested = false): string {
  if (!items.length) return t('invoices.board.startNeedPick')
  if (items.length > 20) return t('invoices.board.startTooMany')
  if (items.some(isHandedOff)) return t('invoices.board.startHasHandedOff')
  if (!allowSuggested && items.some((item) => !item.decided_purchase_date || !item.decided_source_name)) {
    return t('invoices.board.startNeedDecided')
  }
  if (!allowSuggested) {
    const groups = new Set(items.map((item) => `${item.decided_purchase_date}|${item.decided_source_name}`))
    if (groups.size !== 1) return t('invoices.board.startOneGroup')
  }
  if (new Set(items.map((item) => item.kind)).size !== 1) {
    return t('invoices.board.startOneKind')
  }
  return ''
}

/**
 * 这张纸上读出来的商家，**不管人已经决定了什么**。
 *
 * ⚠️ 和 `suggestionsOf()` 的区别就在这一句：那边一旦有了人工决定就不再提候选
 * （决定之后再提建议是噪音）。这边要的正是被压住的那个值——一张 KUN KEE 的纸被
 * 拖进 NEW MOY'S 组之后，纸面读的是什么只有这里还答得出来（第 17 节 ①②）。
 */
export function paperSourceOf(item: IntakeItem): string | null {
  const paper = item.candidates.find(
    (candidate) => candidate.field === 'source_name' && candidate.basis === 'paper' && candidate.value)
  return paper?.value ?? null
}

/** 这张卡片现在「属于」哪一家：人定的优先，其次是纸面读出的。 */
export function knownSourceOf(item: IntakeItem): string | null {
  return item.decided_source_name ?? paperSourceOf(item)
}

/** 两个商家名算不算同一家。大小写与空白不计，与后端的归一化同一个意思。 */
export function sameSource(left: string | null, right: string | null): boolean {
  return (left ?? '').trim().toLowerCase() === (right ?? '').trim().toLowerCase()
}

/** `缺日期和商家` / `缺商家` / `缺日期` / `''` — what is still missing. */
export function missingLabel(item: IntakeItem): string {
  const noDate = item.decided_purchase_date === null
  const noSource = item.decided_source_name === null
  if (noDate && noSource) return t('invoices.board.missingBoth')
  if (noSource) return t('invoices.board.missingSource')
  if (noDate) return t('invoices.board.missingDate')
  return ''
}

const BASIS_KEY: Record<IntakeCandidate['basis'], DictKey> = {
  paper: 'invoices.board.basisPaper',
  same_file: 'invoices.board.basisSameFile',
  history: 'invoices.board.basisHistory',
  similar_layout: 'invoices.board.basisSimilarLayout'
}

export interface SuggestionChip {
  id: number
  field: IntakeCandidate['field']
  /** What the suggestion says, already in display form. */
  text: string
  /** Why it was suggested — the user decides whether that reason is good enough. */
  basis: string
  /** The raw value a move would write. */
  value: string
}

/**
 * The suggestions for one content, best first.
 *
 * Only suggestions for a field **nobody has decided yet** are offered: once a
 * person has written the supplier, a candidate for it is history, not a choice.
 */
export function suggestionsOf(item: IntakeItem): SuggestionChip[] {
  const chips: SuggestionChip[] = []
  for (const candidate of item.candidates) {
    if (candidate.value === null) continue
    if (candidate.field === 'purchase_date' && item.decided_purchase_date !== null) continue
    if (candidate.field === 'source_name' && item.decided_source_name !== null) continue
    chips.push({
      id: candidate.id,
      field: candidate.field,
      text: candidate.field === 'purchase_date'
        ? (yearLabel(candidate.value)
          ? t('invoices.board.chipDated', {
            date: monthDayLabel(candidate.value), year: yearLabel(candidate.value)
          })
          : monthDayLabel(candidate.value))
        : candidate.value,
      basis: BASIS_KEY[candidate.basis] ? t(BASIS_KEY[candidate.basis]) : candidate.basis,
      value: candidate.value
    })
  }
  return chips
}

/**
 * 后端回的那句「日期为什么读不出来」，按闭集翻过来（英文版开发计划第 4 次）。
 *
 * ⚠️ 这是计划里「后端来的中文」的**第三处**（第 2 次查到的）：
 * `services/intake/recognition.py` 回两种、`normalization.py` 回三种，一共五种形状，
 * 原样被插进 `invoices.board.readingDateProblem` 的句子里。
 * **后端一个字没改**——和第 3 次处理 `display_unit.text` 那六处同一条做法。
 *
 * ⚠️ 五种形状之外的**原样回显**。编一句「读不出来」顶替，等于把后端真正说的理由
 * 吞掉，而这一行存在的意义就是说清为什么要人补日期（`ux-rules.md` 第 2 条）。
 * 中文模式下这几条查表查回来的就是后端那句原文，所以中文一个字没变。
 */
function dateProblemText(problem: string): string {
  if (problem === '纸面上认不出日期') return t('invoices.board.dateProblemUnreadable')
  if (problem === '识别结果里没有日期字段') return t('invoices.board.dateProblemMissing')
  const shape = /^认不出日期写法 (.+)$/.exec(problem)
  if (shape) return t('invoices.board.dateProblemShape', { raw: shape[1]! })
  const month = /^认不出英文月份 (.+)$/.exec(problem)
  if (month) return t('invoices.board.dateProblemMonth', { raw: month[1]! })
  const impossible = /^(.+) 不是一个存在的日期(?:：.*)?$/.exec(problem)
  if (impossible) return t('invoices.board.dateProblemImpossible', { raw: impossible[1]! })
  return problem
}

/**
 * One honest sentence about the reading of this content.
 *
 * ⚠️ `status === null` is 「还没读这张」, not 「读不出来」: the recognition queue
 * is driven separately from page splitting, and saying the wrong one would send
 * the user looking for a problem that is not there.
 */
export function recognitionNote(item: IntakeItem): string {
  const reading = item.recognition
  if (reading.error) return t('invoices.board.readingFailed', { message: reading.error.message })
  if (reading.status === null) return t('invoices.board.readingNotYet')
  if (reading.status === 'pending') return t('invoices.board.readingPending')
  if (reading.status === 'failed') return t('invoices.board.readingPageFailed')
  const notes: string[] = []
  if (!item.candidates.some((candidate) => candidate.field === 'source_name')) {
    notes.push(t('invoices.board.readingNoSource'))
  }
  if (reading.date_assumed_order) {
    // 第 15 节：日/月顺序定不死时按美式月/日/年读。说出依据，不说「要人工确认」
    // ——这张纸上 6/3 就是 6 月 3 日，再问一次只是把系统的犹豫转嫁给用户。
    const habit = t(reading.date_assumed_order === 'dmy'
      ? 'invoices.card.dateOrderDmy' : 'invoices.card.dateOrderMdy')
    const value = reading.date_readings[0]?.value ?? ''
    notes.push(t('invoices.board.readingDateHabit', { raw: reading.date_raw_text ?? '', habit, value }))
  } else if (reading.date_ambiguous) {
    notes.push(t('invoices.board.readingDateAmbiguous', { raw: reading.date_raw_text ?? '' }))
  } else if (reading.date_problem) {
    notes.push(t('invoices.board.readingDateProblem', { problem: dateProblemText(reading.date_problem) }))
  } else if (!item.candidates.some((candidate) => candidate.field === 'purchase_date')) {
    notes.push(t('invoices.board.readingNoDate'))
  }
  return notes.join(t('invoices.board.readingJoin'))
}

/**
 * 这张纸**读不出来**的那几样：人不补，系统就只能空着。
 *
 * ⚠️ 与接口上的 `missing=` 不是一回事：那个筛的是「人还没定」，而**绝大多数卡片
 * 一开始都没人定**（识别只给候选）。这里要的是另一件事——识别已经跑完了，而这一
 * 维度连一条候选都没读出来。这种页等再久也不会自己变好，只能由人看着原件填。
 *
 * 识别还没跑到（`null` / `pending`）的页**不算**：它还没轮到，不是读不出来。
 */
export function unreadableFields(item: IntakeItem): ('purchase_date' | 'source_name')[] {
  const reading = item.recognition.status
  if (reading !== 'done' && reading !== 'failed') return []
  const fields: ('purchase_date' | 'source_name')[] = []
  const read = (field: 'purchase_date' | 'source_name') =>
    item.candidates.some((candidate) => candidate.field === field && candidate.value)
  if (item.decided_purchase_date === null && !read('purchase_date')) fields.push('purchase_date')
  if (item.decided_source_name === null && !read('source_name')) fields.push('source_name')
  return fields
}

/** 「演示识别结果」 belongs on anything a fake OCR produced. */
export function isDemoReading(item: IntakeItem): boolean {
  return item.recognition.is_fake === true
}

/**
 * A place a card can be dropped or sent.
 *
 * ⚠️ `date` (the 日期 header) and `group` **with `sourceName: null`** (the
 * 商家待定 row under that date) write exactly the same thing — only the date.
 * They stay two zones so that hovering one does not highlight the other, and
 * so the wireframe's two drop levels keep their own wording.
 */
export type DropZone =
  | { kind: 'pending' }
  | { kind: 'date'; purchaseDate: string }
  | { kind: 'source'; sourceName: string }
  | { kind: 'group'; purchaseDate: string; sourceName: string | null }

/** Identity of a bucket of contents. JSON keeps supplier names unescaped-safe. */
export function bucketKey(target: BoardTarget): string {
  return JSON.stringify([target.purchaseDate, target.sourceName])
}

export function dropKey(zone: DropZone): string {
  if (zone.kind === 'pending') return JSON.stringify(['pending'])
  if (zone.kind === 'date') return JSON.stringify(['date', zone.purchaseDate])
  if (zone.kind === 'source') return JSON.stringify(['source', zone.sourceName])
  return JSON.stringify(['group', zone.purchaseDate, zone.sourceName])
}

export function parseDropKey(key: string | null): DropZone | null {
  if (!key) return null
  let parsed: unknown
  try {
    parsed = JSON.parse(key)
  } catch {
    return null
  }
  if (!Array.isArray(parsed)) return null
  const [kind, date, source] = parsed as [unknown, unknown, unknown]
  if (kind === 'pending') return { kind: 'pending' }
  if (kind === 'date' && typeof date === 'string') return { kind: 'date', purchaseDate: date }
  if (kind === 'source' && typeof date === 'string') return { kind: 'source', sourceName: date }
  if (kind === 'group' && typeof date === 'string' && (typeof source === 'string' || source === null)) {
    return { kind: 'group', purchaseDate: date, sourceName: source }
  }
  return null
}

/** The move this zone performs. `clear` sends the contents back to 待归类. */
export function zoneAction(zone: DropZone): 'clear' | 'date' | 'source' | 'group' {
  if (zone.kind === 'pending') return 'clear'
  if (zone.kind === 'source') return 'source'
  if (zone.kind === 'date' || zone.sourceName === null) return 'date'
  return 'group'
}

export function zoneTarget(zone: DropZone): BoardTarget {
  if (zone.kind === 'pending') return { purchaseDate: null, sourceName: null }
  if (zone.kind === 'source') return { purchaseDate: null, sourceName: zone.sourceName }
  if (zone.kind === 'date') return { purchaseDate: zone.purchaseDate, sourceName: null }
  return { purchaseDate: zone.purchaseDate, sourceName: zone.sourceName }
}

/**
 * True when this content already holds what the move would write — dropping it
 * where it already is must not spend a move the user would then try to undo.
 */
export function alreadyThere(item: IntakeItem, zone: DropZone): boolean {
  const action = zoneAction(zone)
  const target = zoneTarget(zone)
  if (action === 'clear') {
    return item.decided_purchase_date === null && item.decided_source_name === null
      && item.decided_at !== null
  }
  if (action === 'date') return item.decided_purchase_date === target.purchaseDate
  if (action === 'source') return item.decided_source_name === target.sourceName
  return item.decided_purchase_date === target.purchaseDate
    && item.decided_source_name === target.sourceName
}

/** 这张卡片现在**显示**在哪一天：人定的优先，其次纸面读出的那个建议。 */
export function shownDateOf(item: IntakeItem): string | null {
  if (item.decided_purchase_date !== null) return item.decided_purchase_date
  return item.candidates.find(
    (candidate) => candidate.field === 'purchase_date' && candidate.value)?.value ?? null
}

/**
 * 这一下**只是把系统建议确认下来，卡片一步没动**。
 *
 * ⚠️ 这不是 `alreadyThere()`。那个问的是「人确认过的值是不是已经等于要写的值」，
 * 等于就根本不发命令。这个问的是另一件事：**屏幕上这张卡片本来就摆在目标那一组里**
 * （它是按系统建议分的组），只是那个值还挂着「尚未确认」。于是把它拖到自己这一组，
 * 东西一步没动，但库里确实从「系统猜的」变成了「人定的」。
 *
 * 2026-12-15 用户反馈：这种时候横幅写「已把 1 项移到 7 月 9 日 / The Oil Doctors」
 * 是在说谎——没有任何东西被移动。行为保留（这条路确实有用，撤销也有意义：撤回去
 * 就是取消这次确认），只把话说成实际发生的事。
 */
export function onlyConfirms(item: IntakeItem, zone: DropZone): boolean {
  const action = zoneAction(zone)
  if (action === 'clear' || alreadyThere(item, zone)) return false
  const target = zoneTarget(zone)
  if ((action === 'date' || action === 'group') && shownDateOf(item) !== target.purchaseDate) return false
  if ((action === 'source' || action === 'group') && !sameSource(knownSourceOf(item), target.sourceName)) return false
  return true
}

/** 「11 月 8 日 / Costco」 — used in the undo banner, so it names the real target. */
export function zoneLabel(zone: DropZone): string {
  if (zone.kind === 'pending') return t('invoices.board.zonePending')
  if (zone.kind === 'source') return t('invoices.board.zoneSource', { name: zone.sourceName ?? '' })
  const date = monthDayLabel(zone.purchaseDate)
  const year = yearLabel(zone.purchaseDate)
  const dated = year ? t('invoices.board.zoneDated', { date, year }) : date
  if (zone.kind === 'date' || zone.sourceName === null) return t('invoices.board.zoneDateOnly', { dated })
  return t('invoices.board.zoneDateSource', { dated, name: zone.sourceName })
}
