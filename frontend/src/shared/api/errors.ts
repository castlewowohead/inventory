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

const fieldNames: Record<string, string> = {
  purchase_date: '采购日期', invoice_date: '单据日期', source_name: '来源',
  invoice_number: '单号', invoice_total: '单据总额', quantity: '数量',
  purchase_unit: '采购单位', unit_price: '单价', line_amount: '金额',
  food_item_id: '食材', category_id: '分类', base_unit: '价格按什么单位算',
  name_zh: '中文名', line_kind: '记录类型', currency: '币种',
  date_from: '开始日期', date_to: '结束日期', header_row: '表头所在行',
  threshold_percent: '提醒涨幅', source_ids: '所选食材',
  confirmed_line_ids: '已入账明细', pack_size: '包装数量', pack_unit: '包装单位'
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

/** The API may return useful validation details with internal field names. */
export function userMessage(message: string): string {
  const translated = message
    .replace(/\b(?:purchase_date|invoice_date|source_name|invoice_number|invoice_total|quantity|purchase_unit|unit_price|line_amount|food_item_id|category_id|base_unit|name_zh|line_kind|currency|date_from|date_to|header_row|threshold_percent|source_ids|confirmed_line_ids|pack_size|pack_unit)\b/g, (key) => fieldNames[key])
    .replace(/\bnull\b/g, '留空')
  const probe = translated.replace(USER_FACING_TOKENS, '')
  if (/\/api\/|\b(?:GET|POST|PATCH|DELETE|HTTP|Flask|JSON)\b|\b[a-z]+_[a-z_]+\b/.test(probe)) {
    return '暂时无法完成操作，请检查填写的内容后重试。'
  }
  return translated
}

export function responseError(status: number, data: unknown): ApiError {
  const body = record(data) && record(data.error) ? data.error : null
  if (body && typeof body.code === 'string' && typeof body.message === 'string') {
    return new ApiError({
      code: body.code,
      message: userMessage(body.message),
      details: record(body.details) ? body.details : undefined
    }, status)
  }
  return new ApiError({
    code: 'http_error',
    message: status >= 500
      ? '暂时无法处理，请稍后重试。'
      : '操作未成功，请检查填写的内容后重试。'
  }, status)
}

export function networkError(reason: unknown): ApiError {
  const detail = record(reason) && typeof reason.errMsg === 'string' ? reason.errMsg : undefined
  return new ApiError({
    code: 'network_error',
    message: '暂时无法连接，请检查网络后重试。',
    details: detail ? { cause: detail } : undefined
  })
}

export function errorMessage(reason: unknown): string {
  if (reason instanceof Error && reason.message) return userMessage(reason.message)
  return '请求失败，请稍后重试。'
}
