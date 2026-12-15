import type { IntakeItem } from '../../../shared/api'

/** One group's loaded page of cards. `total` is the server's count, not the page's. */
export interface Bucket {
  items: IntakeItem[]
  total: number
  loading: boolean
  error: string
}

/**
 * Everything a card on the board can ask for.
 *
 * The same handlers are wired under 待整理, under a dated 供应商 group and
 * under 「只定了供应商，还缺日期」. Passing them as one object is what lets
 * `BoardCards.vue` be the single place that knows the wiring.
 */
export interface CardActions {
  toggle: (item: IntakeItem) => void
  preview: (item: IntakeItem) => void
  menu: (item: IntakeItem) => void
  drag: (item: IntakeItem, event: unknown) => void
  confirmDate: (item: IntakeItem, date: string) => void
  resume: (item: IntakeItem) => void
  withdraw: (item: IntakeItem) => void
  refill: (item: IntakeItem) => void
  archive: (item: IntakeItem) => void
  start: (item: IntakeItem, purchaseDate: string | null, sourceName: string | null) => void
  editSource: (item: IntakeItem) => void
  editDate: (item: IntakeItem) => void
  /** Why this one card cannot start a form by itself, or `''`. */
  startProblem: (item: IntakeItem, purchaseDate: string | null, sourceName: string | null) => string
}
