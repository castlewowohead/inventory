/** Wire types mirror backend/src/api/schemas/ (one module per feature). Decimal values stay as strings. */
export type DecimalText = string | null

export interface IntakeBatchFile {
  id: number
  batch_id: number
  original_name: string
  status: 'pending' | 'ready' | 'failed' | 'discarded'
  item_count: number | null
  /** How many of this file's pages are already in a draft — blocks removing it. */
  handed_off_item_count: number
  /** When this file entered the batch. Two files can share a name; this tells them apart. */
  created_at: string
  size: number
  sheet_name: string | null
  error: { code: string; message: string } | null
}

export interface IntakeBatch {
  id: number
  status: 'open' | 'closed' | 'discarded'
  files: IntakeBatchFile[]
  /** How many classifiable contents this batch holds right now. */
  item_count: number
  /**
   * How many of them are not in a completed invoice yet (plan section 22).
   *
   * The board only loads the groups that are open, so counting the cards on
   * screen would miss whatever sits inside a collapsed one — the same reason
   * 「重试识别失败项」 asks the server (section 18 ①).
   */
  unfinished_item_count: number
  created_at: string
  updated_at: string
}

/**
 * Batches that are not organized yet: the 「接着整理」 list (U06) and the one-line
 * banner the document library shows above its own cards (U05).
 *
 * ⚠️ **The two counts answer different questions**, so the rows do not add up to
 * the banner — that is correct, not a bug:
 *
 * - `item_total` — pages that are **not an invoice yet** (any live draft excluded).
 *   This is the number on the banner.
 * - each batch's `unfinished_item_count` — what is left **in that batch**, drafts
 *   being filled included. This is the number on a list row.
 */
export interface IntakeUnfinishedPage {
  batches: IntakeBatch[]
  batch_total: number
  item_total: number
  file_total: number
  limit: number
  offset: number
}

/** One classification suggestion. Never a decision: M06 only writes `decided_*`. */
export interface IntakeCandidate {
  id: number
  field: 'purchase_date' | 'source_name'
  value: string | null
  value_normalized: string | null
  basis: 'paper' | 'same_file' | 'history' | 'similar_layout'
  confidence: DecimalText
  evidence: Record<string, unknown> | null
  created_at: string
}

/** How far date/supplier recognition got on one content. `status: null` = never run. */
export interface IntakeRecognition {
  status: 'pending' | 'done' | 'failed' | null
  recognized_at: string | null
  provider: string | null
  models: string[]
  prompt_sha12: string | null
  is_fake: boolean | null
  date_raw_text: string | null
  date_ambiguous: boolean
  /** Set when the day/month order was settled by the project default, not by the paper. */
  date_assumed_order: string | null
  date_problem: string | null
  date_readings: { value: string; order: string | null; note: string | null }[]
  date_order: string | null
  date_order_from: string | null
  notes: string[]
  error: { code: string; message: string } | null
}

/** One classifiable content: a PDF/image page or a spreadsheet row. */
export interface IntakeItem {
  id: number
  batch_id: number
  batch_file_id: number
  kind: 'page' | 'row'
  page_no: number | null
  row_no: number | null
  sheet_name: string | null
  original_name: string
  sha256: string
  decided_purchase_date: string | null
  decided_source_name: string | null
  decided_source_name_normalized: string | null
  decided_at: string | null
  version: number
  /**
   * Set once M08 handed this content to review. Non-null means the organizer
   * must not try to move it: the server answers 409, and the date/supplier are
   * changed through the review's classification revision instead.
   */
  handed_off_at: string | null
  /**
   * The draft this content is being filled in, while `handed_off_at` is set.
   * Without it the organizer has no way back into the fill page once the user
   * leaves it (`docs/multifiles.md` 第 11 节 ④).
   */
  review_invoice_id: number | null
  /** Where that draft stands: still being filled, booked, or discarded. */
  review_status: 'draft' | 'completed' | 'voided' | null
  pile_excluded: boolean
  /**
   * U01a：人点过「这不是进货单」的时刻。归档过的卡片不在任何一组里，整理页把它们
   * 单独列在「已归档」区；原件与已确认的日期/商家都留着，撤销归档就原样回来。
   */
  not_purchase_at: string | null
  /** Parsed spreadsheet cells; decimal fields remain strings from the server. */
  row_values: Record<string, string | null> | null
  candidates: IntakeCandidate[]
  recognition: IntakeRecognition
}

/**
 * A derived (date, supplier) content group. Empty date headers are persisted
 * separately, so a date remains visible after its last content moves away.
 */
export interface IntakeGroup {
  purchase_date: string | null
  source_name: string | null
  source_name_normalized: string | null
  item_count: number
  suggested_count: number
}

export interface IntakeGroupPage {
  groups: IntakeGroup[]
  total: number
  limit: number
  offset: number
}

/** The result of one move command, or of undoing it. */
export interface IntakeMoveResult {
  move_id: number
  request_key: string
  undone: boolean
  items: IntakeItem[]
}

export interface Page<T> {
  items: T[]
  total: number
  limit: number
  offset: number
}

export interface Health {
  status: string
  app_env: string
  version: string
}

/** 分类的顶层类型：食材，或杂货（餐盒包装、清洁用品这类不进嘴的消耗品）。 */
export type CategoryKind = 'food' | 'supplies'

export interface Category {
  id: number
  name: string
  name_zh: string | null
  kind: CategoryKind
  created_at: string
  updated_at: string
}

export interface CategoryRef {
  id: number
  name: string
  name_zh: string | null
  kind: CategoryKind
}

export interface FoodItemRef {
  id: number
  name: string
  name_zh: string | null
  specification: string | null
  base_unit: string
  category: CategoryRef
  needs_review: boolean
}

export interface FoodItem extends FoodItemRef {
  /**
   * 「平时怎么数」（U24，2026-12-17）。
   *
   * ⚠️ **只有单条详情（`GET /api/food-items/{id}`）会填**，列表里一律是 `null`：
   * 派生它要查一次 `pack_specs`，列表上逐行查就是 N 次查询，而食材库那张表上本来
   * 也不显示价格。两种响应的**键一样**，所以前端不用分两种类型。
   *
   * ⚠️ 这个字段在 `FoodItem` 上而不是 `FoodItemRef` 上：采购记录里内嵌的那个食材
   * （`food_item_ref_payload`）**没有这个键**，放上去就是让类型说谎。
   */
  display_unit: DisplayUnit | null
  created_at: string
  updated_at: string
}

export interface MergePlan {
  target: FoodItem
  sources: Array<{
    food_item: FoodItem
    purchase_count: number
    invoice_line_count: number
    pack_spec_count: number
    duplicate_pack_spec_count: number
  }>
  can_merge: boolean
  blockers: Array<{ code: string; message: string; details: Record<string, unknown> }>
  moved_purchase_count: number
  moved_invoice_line_count: number
  moved_pack_spec_count: number
  notes: string[]
}

export interface FoodItemSuggestion {
  food_item: FoodItem
  match_reason: 'exact' | 'prefix' | 'contains' | 'fuzzy' | 'merged_from' | 'recent' | 'frequent'
  score: number | null
  purchase_count: number | null
  last_purchase_date: string | null
  merged_from: string | null
}

export interface FoodItemSuggestions {
  query: string | null
  matches: FoodItemSuggestion[]
  recent: FoodItemSuggestion[]
  frequent: FoodItemSuggestion[]
  notes: string[]
}

export interface InvoiceFile {
  id: number
  original_name: string
  size: number
  sha256: string
  content_type: string
  page_order: number
  created_at: string
}

export interface IntakeSource {
  batch_id: number
  item_id: number
  batch_file_id: number
  version: number
  kind: 'page' | 'row'
  page_no: number | null
  row_no: number | null
  original_name: string
  content_type: string | null
}

export interface MatchCandidate {
  food_item: FoodItemRef
  purchase_count: number
  last_purchase_id: number | null
  last_purchase_date: string | null
  same_source: boolean
}

/**
 * One unresolved question the backend recorded about a draft line.
 *
 * ⚠️ These are **objects, not strings**: `review_issues` is handed over from
 * `invoice_lines.review_metadata["issues"]`, written either by the extraction
 * (`field` / `code` / `raw_text` / `message`) or by the spreadsheet import
 * (which adds `sheet` / `row` / `column` / `cell`). A line that still carries
 * any of them cannot be confirmed — `confirm_lines` rejects it with a 400 —
 * and the backend drops one only when its own `field` is PATCHed.
 */
export interface ReviewIssue {
  field: string
  code?: string
  message?: string
  raw_text?: string | null
  sheet?: string | null
  row?: number | null
  column?: number | null
  cell?: string | null
}

export interface InvoiceLine {
  id: number
  line_no: number
  status: 'pending' | 'confirmed' | 'skipped'
  skip_reason: string | null
  line_kind: 'purchase' | 'adjustment'
  food_item: FoodItemRef | null
  description: string | null
  quantity: DecimalText
  purchase_unit: string | null
  /**
   * 采购单位原文归一到单位目录的 token（`CS` → `case`、`lbs.` → `lb`），认不出是
   * `null`（2026-12-17，第 7 次网页端 UX）。
   *
   * ⚠️ **不要在前端拿 `aliases` 自己认一遍**：`lbs.` 这种带标点的写法在别名表里
   * 没有，归一逻辑（`normalize_purchase_unit`）只有一个 owner。认不出时
   * `missing_fields` 里也会出现 `purchase_unit`，这一行就不算填完。
   */
  purchase_unit_token: string | null
  unit_price: DecimalText
  line_amount: DecimalText
  purchase_date: string | null
  source_name: string | null
  currency: string | null
  raw_fields: Record<string, unknown>
  review_issues: ReviewIssue[]
  page: number | null
  version: number
  confirmed_at: string | null
  purchase_id: number | null
  missing_fields: string[]
  /**
   * 这一行自己的 `数量 × 单价 ≈ 金额` 对不对得上。**服务端每次读单据算一次**。
   *
   * ⚠️ 乘法在服务端做：`lineDraft.ts` 的契约是「数值全程是字符串、不在前端做乘除」。
   * ⚠️ `unknown` 是「三个数里有一个还空着，算不了」，**不是「没问题」**。
   */
  amount_check: {
    status: 'unknown' | 'balanced' | 'mismatch'
    expected: DecimalText
    difference: DecimalText
    tolerance: string
  }
  /**
   * 纸上没印单价时，服务端用 `金额 ÷ 数量` 算出来的单价**候选**（除得尽才有）。
   *
   * ⚠️ 它和 `page_check.released` 不是一回事：那些是**纸面读数**，直接进草稿；
   * 这个数**纸面上没有**，所以界面只把它摆成灰字候选，人点过「此数据正确」
   * 才落进草稿。进价格历史的单价仍然每一个都是人点头过的。
   */
  unit_price_from_amount: DecimalText
  match_candidates: MatchCandidate[]
  food_item_match: {
    reason: string
    food_item_id?: number
    keyword?: string | null
    description?: string | null
    suggested_name?: string
    suggested_name_zh?: string | null
    suggested_category_id?: number | null
    unit_raw?: string | null
  } | null
  created_at: string
  updated_at: string
}

export interface CategoryTotal {
  category_id: number | null
  name: string
  name_zh: string | null
  line_count: number
  amount: string
}

export interface Reconciliation {
  status: string
  invoice_total: DecimalText
  confirmed_amount: DecimalText
  difference: DecimalText
  tolerance: string
  line_count: number
  pending_count: number
  confirmed_count: number
  skipped_count: number
  by_category: CategoryTotal[]
  adjustment_total: CategoryTotal | null
  notes: string[]
}

/** 一格有证据可自动填入草稿的行内读数。 */
export interface ReleasedCell {
  line_id: number
  line_no: number
  field: 'quantity' | 'unit_price' | 'line_amount' | 'description' | 'purchase_unit'
  value: string
  /** 纸面原文，界面可以写「纸面写的是 19x」。 */
  raw_text: string
  /**
   * `page_total` = 整页对账过了；`row_arithmetic` = 这一行自己也算得平；
   * `model_agreement` = 两个模型读出同一个值（行内五格）。
   *
   * ⚠️ 前两种是本地算术，只在 `page_check.status === 'balanced'` 时出现；
   * 第三种与整页对账无关，`no_total`（手写单常态）上也会出现。
   */
  basis: 'page_total' | 'row_arithmetic' | 'model_agreement'
}

/**
 * 差额定位到的那一格。
 *
 * ⚠️ **只在单格可解释时才有值**：存在唯一一格、改掉它就对平。多格同时错时它是
 * null，界面只标整页——在多错的单子上指出一格，会给出一个看起来很确定的错误答案。
 */
export interface LocatedCell {
  line_id: number
  line_no: number
  field: string
  current: DecimalText
  suggested: DecimalText
  reason: 'row_arithmetic' | 'only_blank' | 'extra_line'
  /** 服务端的原话，界面照着显示。 */
  message: string
}

/**
 * U02：提取结束那一刻的整页对账及行内可放行格。
 *
 * 与 `Reconciliation` 不是一回事：那一个比的是**入账之后的采购记录**，是收口报告。
 * 算术放行要求 `balanced`；模型一致的读数在 `no_total` / `mismatch` 也可放行。
 */
export interface PageCheck {
  status: 'balanced' | 'mismatch' | 'no_total' | 'no_lines'
  paper_total: DecimalText
  paper_total_source: 'header' | 'paper_text' | null
  line_total: DecimalText
  difference: DecimalText
  tolerance: string
  counted_lines: number
  unreadable_lines: number
  released: ReleasedCell[]
  located: LocatedCell | null
  notes: string[]
}

/**
 * U01b：「本页可能不是进货单，请核实」。不可疑时整个对象是 null。
 *
 * ⚠️ **只提示**：界面不得据此折叠、跳过或自动归档。要归档，人去点「这不是进货单」。
 */
export interface PurchaseDocHint {
  message: string
  reasons: ('money_direction' | 'goods_kind' | 'no_lines_no_amount')[]
  details: string[]
  money_direction: string | null
  goods_kind: string | null
  evidence: string | null
}

/**
 * U03：入库前那一页上的一条——一句**初次入库**的商品描述。
 *
 * ⚠️ `food_item` 不为 null **不表示已经定了**：它可能是系统按关键词自动建的那一条，
 * `food_item_match.reason` 说得出它的来历。这一页存在的理由就是让人看它一眼。
 */
export interface FoodItemIntakeEntry {
  description: string
  description_normalized: string
  /** 与自动建食材共用的名称拆分结果；仅用于新建表单预填。 */
  suggested_name: string
  suggested_name_zh: string | null
  /** 这一批里有几行写着这句话。点一下，它们一起挂上。 */
  line_count: number
  invoice_ids: number[]
  line_ids: number[]
  food_item: FoodItemRef | null
  food_item_match: { reason: string; [key: string]: unknown } | null
  purchase_unit: string | null
  source_name: string | null
  candidates: MatchCandidate[]
}

/**
 * U03：入库前那一页。
 *
 * ⚠️ **不阻断**：`ready_line_count` 那些行照常入库，`entries` 里的挂「待建食材」，
 * 不进价格历史。`selected_entries` 是这次入库前人工选过、仍可撤销的描述。
 */
export interface FoodItemIntake {
  entries: FoodItemIntakeEntry[]
  selected_entries: FoodItemIntakeEntry[]
  invoice_ids: number[]
  ready_line_count: number
  ready_lines: Array<{
    invoice_id: number; line_id: number; food_item_id: number | null
    base_unit: string | null; purchase_unit: string | null
    source_name: string | null; description: string | null
    /** The choice already made while creating this ingredient for this purchase. */
    pack_spec_decision: PackDecision | null
  }>
  needs_food_item_line_count: number
  incomplete_line_count: number
  booked_line_count: number
  notes: string[]
}

export interface Invoice {
  id: number
  /** ⚠️ `not_purchase`（U01a）与 `voided` 不是一回事：作废连原件一起删，归档不删。 */
  status: 'draft' | 'in_review' | 'ready_to_complete' | 'completed' | 'voided' | 'not_purchase'
  source_name: string | null
  /** 分组键（规范化来源名，没填来源时是 `unsourced`）。显示一律用 source_name。 */
  source_key: string
  invoice_number: string | null
  invoice_date: string | null
  currency: string | null
  invoice_total: DecimalText
  header_reviewed_fields: string[]
  recognition: {
    provider: string | null
    is_fake: boolean
    recognized_at: string | null
    raw_document_fields: Record<string, unknown>
  }
  uploaded_at: string
  completed_at: string | null
  voided_at: string | null
  /** U01a：人点过「这不是进货单」的时刻。原件与已填的内容都还在，可以撤销。 */
  not_purchase_at: string | null
  updated_at: string
  files: InvoiceFile[]
  intake_sources: IntakeSource[]
  lines: InvoiceLine[]
  reconciliation: Reconciliation
  page_check: PageCheck
  purchase_doc_hint: PurchaseDocHint | null
  possible_duplicate_invoice_ids: number[]
  entry_source: string
  import_metadata: Record<string, unknown> | null
}

/** Current booked record; a completed invoice line may be older than this record. */
export interface Purchase {
  id: number
  line_kind: 'purchase' | 'adjustment'
  food_item: FoodItemRef | null
  purchase_date: string | null
  source_name: string | null
  original_description: string | null
  quantity: DecimalText
  purchase_unit: string | null
  purchase_unit_normalized: string | null
  pack_size: string | null
  pack_unit: string | null
  pack_spec_text: string | null
  pack_spec_provenance: 'confirmed' | 'preferred' | 'legacy_inferred' | 'unknown' | null
  unit_price: DecimalText
  line_amount: DecimalText
  currency: string | null
  amount_mismatch: boolean
  entry_source: string
  source_invoice: {
    invoice_id: number
    invoice_line_id: number
    line_no: number
    invoice_number: string | null
  } | null
  voided_at: string | null
  revision_count: number
  created_at: string
  updated_at: string
}

/** One extraction job (backend step 08). Mirrors `_job_payload` in backend/src/api/invoices.py. */
export interface ExtractionJob {
  id: number
  invoice_id: number
  invoice_file_id: number | null
  status: 'queued' | 'running' | 'succeeded' | 'failed'
  attempt: number
  doc_class: string | null
  route_source: string | null
  provider: string | null
  models: string[]
  prompt_sha12: string | null
  pages_total: number | null
  pages_done: number
  lines_created: number
  error_code: string | null
  error_message: string | null
  warnings: string[]
  usage: Record<string, unknown>
  started_at: string | null
  finished_at: string | null
  created_at: string | null
}

export interface ItemList<T> {
  items: T[]
  total: number
}

export interface PriceUnits {
  volume_system: string
  /**
   * `label` 是分组的中文显示名，`aliases` 是原件上可能出现的写法（`箱` / `CS` →
   * `case`）。两者都由服务端给：这一格在四个地方各有一个，前端各翻译一份、
   * 各认一遍中文写法的后果是同一个单位在几页上表现不同。
   *
   * ⚠️ `per_reference_unit` 对**计件单位是 null**：一瓶等于多少不是单位体系能
   * 回答的问题，摆一个 1 在那里会让人读成「1 瓶 = 1 个」。
   */
  dimensions: Array<{
    name: string
    label: string
    units: Array<{
      unit: string
      label: string
      /**
       * 国际符号（`kg`、`fl oz`），**只有重量和体积有**；`each` / `dozen` 和计件
       * 单位是 `null`（用户 2026-12-17 第 1 条：「把单位标在中文旁边，比如千克（kg）」）。
       *
       * ⚠️ 「个 (ea)」「箱 (CS)」这种缩写是行业黑话，写出来只会让人以为那是另一个
       * 单位。加符号的理由是帮人把界面上的中文和**原件上印的英文**对上，对不上的
       * 就别加——这条判断在服务端做，前端不要自己补。
       */
      symbol: string | null
      /** 拼好的「千克 (kg)」。用这个，别自己拼——四处拼法会不一致。 */
      display_label: string
      /**
       * 这个单位能不能当食材的「价格按什么单位算」（U24，2026-12-17）。
       * 计件单位一律 `false`。
       *
       * ⚠️ **判这个要看这个字段，不要看 `name` 是不是 `package:` 开头**：
       * 那等于把业务规则抄一份到界面上，下次放开某个单位时两边会不一致。
       */
      can_be_base_unit: boolean
      per_reference_unit: string | null
      aliases: string[]
    }>
  }>
  packaging_units: string[]
  rules: string[]
}

/**
 * 「平时怎么数」——给人看的那个单位（U24，2026-12-17）。
 *
 * 库里存的是能比价的基础单位（毫升 / 克 / 个），但界面主显「$0.58/罐」，
 * 毫升降成副显的小灰字。`per_base` 是「1 罐 = 355 毫升」里的 355。
 *
 * ⚠️ **不要拿 `per_base` 去乘价格**。每一处价格旁边已经附了算好的
 * `*_in_display_unit`；自己乘会和后端的舍入差一分钱——实测 `$0.0034/ml × 355`
 * 得到 `$1.207`，而真值是 `$1.20`。
 *
 * 没有可派生的包装规格时整块是 `null`，界面就只显示基础单位（按磅买的肉本来就
 * 不需要这一层，`$6.00/磅` 已经是人话了）。
 */
export interface DisplayUnit {
  unit: string
  label: string
  base_unit: string
  per_base: string
  /** 拼好的「1 罐 = 355 毫升」。 */
  text: string
}

export interface PackSpec {
  id: number | null
  food_item_id: number
  food_item?: FoodItemRef
  source_name: string | null
  source_name_normalized: string | null
  purchase_unit: string
  pack_size: string
  pack_unit: string
  spec_text: string | null
  note: string | null
  created_at: string
  updated_at: string
}

/** 包装链上的一级：「1 个上一级 = `pack_size` 个 `pack_unit`」。 */
export interface PackLevel {
  pack_size: string
  pack_unit: string
}

export interface PackDecision {
  mode: 'confirmed' | 'unknown' | 'existing'
  purchase_unit: string
  /**
   * ⚠️ `pack_size` / `pack_unit` 与 `levels` **二选一，不能一起送**（后端会 400）。
   * 新界面一律送 `levels`（哪怕只有一级）：乘法在服务端做，前端不做乘除。
   */
  pack_size?: string
  pack_unit?: string
  levels?: PackLevel[]
  spec_text?: string | null
  remember?: boolean
  change_kind?: 'product_change' | 'correction'
  reason?: string | null
  source_name?: string | null
}

/**
 * 一条填到一半的包装链折出来的结果（`POST /api/prices/pack-chain/preview`）。
 *
 * ⚠️ 换不出来时是 **200 + `ok:false`**，不是错误：人正一格一格地填，填到一半当然
 * 还换不出来。`needs_more_levels` 为真表示链子停在一个计件单位上，界面该把
 * 「再加一级」摆出来。
 */
export interface PackChainPreview {
  ok: boolean
  text: string | null
  pack_size: string | null
  pack_unit: string | null
  pack_unit_label?: string
  reason: string | null
  needs_more_levels: boolean
  max_levels: number
}

export interface PackSpecContext {
  purchase_unit: string | null
  base_unit: string | null
  is_packaging: boolean
  existing: { id: number; pack_size: string; pack_unit: string; spec_text: string | null; source_name: string | null } | null
  /**
   * 以前记过的那条链，一级一条，供界面预填（2026-12-17）。没记过就是空数组。
   * ⚠️ 只是预填：算价格用的是冻结在每一笔采购上的那个乘积。
   */
  existing_levels: PackLevel[]
  max_levels: number
  candidate: { pack_size: string; pack_unit: string; spec_text: string } | null
  needs_confirmation: boolean
  change_suspected: boolean
}

export interface PriceHistory {
  food_item: FoodItemRef
  base_unit: string
  display_unit: DisplayUnit | null
  currency: string | null
  items: Array<{
    purchase: Purchase
    conversion: {
      status: 'available' | 'pending_pack_spec' | 'unit_unknown' | 'incompatible_unit'
      base_unit: string
      base_quantity: string | null
      normalized_unit_price: string | null
      /** 同一笔钱按「平时怎么数」那个单位算一遍。`display_unit` 为 null 时也是 null。 */
      normalized_unit_price_in_display_unit: string | null
      pack_spec: PackSpec | null
      pack_spec_match: string | null
      reason: string | null
    }
  }>
  total: number
  limit: number
  offset: number
  convertible_count: number
  excluded: {
    total: number
    undated: number
    unit_unknown: number
    pending_pack_spec: number
    incompatible_unit: number
    other_currency: number
  }
  available_currencies: string[]
  notes: string[]
}

export interface PriceExclusions {
  total: number
  undated: number
  unit_unknown: number
  pending_pack_spec: number
  incompatible_unit: number
  other_currency: number
}

export interface PricePeriod {
  key: string
  date_from: string
  date_to: string
  days: number
  basis: string
}

export interface PricePeriodStats {
  period: PricePeriod
  weighted_average_unit_price: string | null
  weighted_average_unit_price_in_display_unit: string | null
  total_amount: string
  total_base_quantity: string
  purchase_count: number
  zero_amount_count: number
  amount_mismatch_count: number
  purchase_ids: number[]
}

export interface PriceComparison {
  status: 'available' | 'no_base_data' | 'no_current_data' | 'base_price_is_zero'
  reason: string | null
  current: PricePeriodStats
  base: PricePeriodStats
  change_amount: string | null
  /**
   * 差额按「平时怎么数」那个单位算。
   * ⚠️ 涨跌**幅**（`change_percent`）不换单位：比例换算前后是同一个数。
   */
  change_amount_in_display_unit: string | null
  change_percent: string | null
}

export interface MonthlyPrices {
  food_item: FoodItemRef
  currency: string
  base_unit: string
  display_unit: DisplayUnit | null
  months: PricePeriodStats[]
  comparison: PriceComparison
  excluded: PriceExclusions
  available_currencies: string[]
  notes: string[]
}

export interface WeeklyPrices {
  food_item: FoodItemRef
  currency: string
  base_unit: string
  display_unit: DisplayUnit | null
  weeks: PricePeriodStats[]
  comparison: PriceComparison
  excluded: PriceExclusions
  available_currencies: string[]
  notes: string[]
}

export interface SourcePrices {
  food_item: FoodItemRef
  currency: string
  base_unit: string
  display_unit: DisplayUnit | null
  period: PricePeriod
  sources: Array<{
    source_name: string | null
    source_name_normalized: string | null
    weighted_average_unit_price: string
    weighted_average_unit_price_in_display_unit: string | null
    total_amount: string
    total_base_quantity: string
    purchase_count: number
    first_purchase_date: string
    latest_purchase_date: string
    descriptions: string[]
    pack_spec: PackSpec | null
  }>
  cheapest_source_normalized: string | null
  spread_amount: string | null
  spread_amount_in_display_unit: string | null
  spread_percent: string | null
  excluded: PriceExclusions
  available_currencies: string[]
  notes: string[]
}

export interface AlertSettings {
  enabled: boolean
  threshold_percent: string
  updated_at: string
}

export interface PriceAlerts {
  settings: AlertSettings
  threshold_percent: string
  current_period: PricePeriod
  base_period: PricePeriod
  alerts: Array<{
    food_item: FoodItemRef
    currency: string
    base_unit: string
    display_unit: DisplayUnit | null
    comparison: PriceComparison
  }>
  compared_count: number
  skipped: Record<string, number>
  excluded: PriceExclusions
  notes: string[]
}
