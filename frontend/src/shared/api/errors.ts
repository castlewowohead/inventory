import { locale, t, type DictKey } from '../i18n'

export interface ApiErrorBody {
  code: string
  message: string
  details?: Record<string, unknown>
}

export class ApiError extends Error {
  readonly code: string
  readonly status: number | null
  readonly details?: Record<string, unknown>

  constructor(body: ApiErrorBody, status: number | null = null) {
    super(body.message)
    this.name = 'ApiError'
    this.code = body.code
    this.status = status
    this.details = body.details
  }
}

function record(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

// ⚠️ `source_name` 的中文 2026-12-26 从「来源」改成「供应商」：术语表 2026-12-14 就把
// 「来源 / 采购来源」划进了「不再使用」，这张表是漏网的（用户 2026-12-26 拍板拉直）。
const fieldNames = {
  purchase_date: '采购日期', invoice_date: '单据日期', source_name: '供应商',
  invoice_number: '单号', invoice_total: '单据总额', quantity: '数量',
  purchase_unit: '采购单位', unit_price: '单价', line_amount: '金额',
  food_item_id: '食材', category_id: '分类', base_unit: '价格按什么单位算',
  name_zh: '中文名', line_kind: '记录类型', currency: '币种',
  date_from: '开始日期', date_to: '结束日期', header_row: '表头所在行',
  threshold_percent: '提醒涨幅', source_ids: '所选食材',
  confirmed_line_ids: '已入账明细', pack_size: '包装数量', pack_unit: '包装单位'
} satisfies Record<string, string>

type FieldKey = keyof typeof fieldNames

/**
 * 字段名的英文版（英文版开发计划第 1 次，2026-12-26）。
 *
 * 用词按 `PRODUCT.md`「界面术语」：`source_name` 是 **Vendor**（不是 `Source`），
 * `food_item_id` 是 **Ingredient**，`invoice_number` 是 **Invoice #**（导出表头上
 * 印的就是这个），`base_unit` 是那一整句问句 **What unit is the price counted by?**
 * （不许缩成 `Base unit`）。
 *
 * ⚠️ key 集合必须和上面那张中文表完全一致：类型是 `Record<FieldKey, string>`，
 * 少一条或多一条都编译不过，不靠人肉比对。
 */
const fieldNamesEn: Record<FieldKey, string> = {
  purchase_date: 'Purchase date', invoice_date: 'Invoice date', source_name: 'Vendor',
  invoice_number: 'Invoice #', invoice_total: 'Invoice total', quantity: 'Quantity',
  purchase_unit: 'Purchase unit', unit_price: 'Unit price', line_amount: 'Amount',
  food_item_id: 'Ingredient', category_id: 'Category',
  base_unit: 'What unit is the price counted by?',
  name_zh: 'Chinese name', line_kind: 'Kind of record', currency: 'Currency',
  date_from: 'Start date', date_to: 'End date', header_row: 'Header row',
  threshold_percent: 'Alert threshold', source_ids: 'Selected ingredients',
  confirmed_line_ids: 'Recorded lines', pack_size: 'Pack quantity', pack_unit: 'Pack unit'
}

/** 一个字段名，按当前语言。认不出来的 key 原样返回。 */
export function fieldName(key: string): string {
  const table = locale.value === 'en' ? fieldNamesEn : fieldNames
  return table[key as FieldKey] || key
}

/**
 * 单位目录里唯一一个带下划线的 token（`fl oz` 的规范写法）。
 *
 * ⚠️ 它是**给人看的**，不是内部字段名：后端拒绝一个包装单位时会把可选的基础单位
 * 全列出来（「请选择基础单位（lb, oz, g, kg, gallon, qt, pt, fl_oz, l, ml, each,
 * dozen）」），下面那条「这句话像不像内部报错」的判断会被这一个 token 绊倒，
 * 于是整句写得明明白白的解释被换成「暂时无法完成操作」——人拿着一句什么都没说的
 * 话，对着一个永远点不动的按钮（2026-12-07 实跑撞到的就是这一下）。
 * 所以判断之前先把它摘掉。
 */
const USER_FACING_TOKENS = /\bfl_oz\b/g

/**
 * 后端 `code` → 一句通用说明（英文版开发计划「后端来的中文怎么办」第 2 条）。
 *
 * ⚠️ **英文模式下报错不如中文模式具体，这是已知代价，用户 2026-12-26 知情后接受。**
 * 中文模式说「采购单位 不能是 留空」，英文模式只会说
 * "Check the information you entered and try again."。替代方案是翻译后端 541 处
 * 抛错，那是另一个项目，而且要动后端的分层口径。
 */
const CODE_KEYS: Record<string, DictKey> = {
  validation_error: 'shared.error.validation',
  not_found: 'shared.error.notFound',
  conflict: 'shared.error.conflict',
  amount_mismatch: 'shared.error.amountMismatch',
  not_implemented: 'shared.error.notImplemented',
  internal_error: 'shared.error.serverError',
  http_error: 'shared.error.httpError',
  network_error: 'shared.error.network',
}

function messageForCode(code: string, status: number | null = null): string {
  if (code === 'http_error' && status !== null && status >= 500) return t('shared.error.serverError')
  return t(CODE_KEYS[code] ?? 'shared.error.unknown')
}

/**
 * The API may return useful validation details with internal field names.
 *
 * ⚠️ **中文模式这一支一个字没改**：替换字段名、把 `null` 写成「留空」，再判断整句
 * 像不像内部报错。英文模式走不到这里的具体内容——它只会拿到那句通用说明
 * （见 `CODE_KEYS`）。
 */
export function userMessage(message: string): string {
  if (locale.value === 'en') return t('shared.error.validation')
  const translated = message
    .replace(/\b(?:purchase_date|invoice_date|source_name|invoice_number|invoice_total|quantity|purchase_unit|unit_price|line_amount|food_item_id|category_id|base_unit|name_zh|line_kind|currency|date_from|date_to|header_row|threshold_percent|source_ids|confirmed_line_ids|pack_size|pack_unit)\b/g, (key) => fieldNames[key as FieldKey])
    .replace(/\bnull\b/g, '留空')
  const probe = translated.replace(USER_FACING_TOKENS, '')
  if (/\/api\/|\b(?:GET|POST|PATCH|DELETE|HTTP|Flask|JSON)\b|\b[a-z]+_[a-z_]+\b/.test(probe)) {
    return t('shared.error.validation')
  }
  return translated
}

export function responseError(status: number, data: unknown): ApiError {
  const body = record(data) && record(data.error) ? data.error : null
  if (body && typeof body.code === 'string' && typeof body.message === 'string') {
    return new ApiError({
      code: body.code,
      // 英文模式下**不显示后端那句中文**，按 code 给一句通用英文。
      message: locale.value === 'en'
        ? messageForCode(body.code, status)
        : userMessage(body.message),
      details: record(body.details) ? body.details : undefined
    }, status)
  }
  return new ApiError({
    code: 'http_error',
    message: status >= 500
      ? t('shared.error.serverError')
      : t('shared.error.httpError')
  }, status)
}

export function networkError(reason: unknown): ApiError {
  const detail = record(reason) && typeof reason.errMsg === 'string' ? reason.errMsg : undefined
  return new ApiError({
    code: 'network_error',
    message: t('shared.error.network'),
    details: detail ? { cause: detail } : undefined
  })
}

/**
 * 任意一个失败原因 → 一句给人看的话。
 *
 * ⚠️ **已知代价**：各页把这个结果存进一个 `ref<string>`，所以**报错已经显示在屏幕上
 * 时切换语言，那一句会停在原来的语言**，直到下一次重试。要根治得把 122 处
 * `errorText.value = errorMessage(error)` 全改成存 code、显示时再查表——那不是翻译，
 * 是改业务代码，不在本计划范围内（见 `frontend/docs/ux-en.md`「已知代价」）。
 */
export function errorMessage(reason: unknown): string {
  if (reason instanceof ApiError) return messageForCodeOrMessage(reason)
  if (reason instanceof Error && reason.message) {
    // 前端自己抛的 `Error`：消息已经走过 `t()`，本来就是当前语言，原样用。
    return locale.value === 'en' ? reason.message : userMessage(reason.message)
  }
  return t('shared.error.unknown')
}

function messageForCodeOrMessage(error: ApiError): string {
  if (locale.value === 'en') return messageForCode(error.code, error.status)
  return error.message ? userMessage(error.message) : t('shared.error.unknown')
}
