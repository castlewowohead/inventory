/**
 * 界面语言：一个响应式的 `locale`、一个 `t()`，没有 `vue-i18n`（英文版开发计划第 1 次）。
 *
 * ### 为什么不装 `vue-i18n`
 *
 * 要的东西只有三样：一个响应式的当前语言、一张查表、`{n}` 参数代入。这三样加起来
 * 四十行，而 `vue-i18n` 带来的是复数规则引擎、日期 / 货币本地化、消息编译器——
 * 本计划明确**不做**那些（见 `frontend/docs/ux-en.md`「范围 / 不做」）。
 *
 * ### 两份字典的 key 集合由 typecheck 守着
 *
 * 每个英文字典文件都声明成 `typeof <对应的中文字典>`：
 *
 * - **少一条** → TypeScript 说缺属性，编译不过；
 * - **多一条** → 对象字面量的多余属性检查，照样编译不过。
 *
 * 所以「两份字典 key 一致」不靠人肉比对，`npm run typecheck` 就是那道门。
 *
 * ### 切换不刷新页面
 *
 * `t()` 在读 `locale.value`，而它在模板的 render 里被调用，于是改 `locale` 就是
 * 一次普通的响应式更新——不重新挂载、不丢页面状态（整理页的展开、单据库的页码
 * 都在 `v-show` 的组件里，本来就不会被重建）。
 */
import { ref } from 'vue'
import { sharedZh } from './zh/shared'
import { sharedEn } from './en/shared'
import { pricesZh } from './zh/prices'
import { pricesEn } from './en/prices'
import { invoicesZh } from './zh/invoices'
import { invoicesEn } from './en/invoices'
import { ingredientsZh } from './zh/ingredients'
import { ingredientsEn } from './en/ingredients'

export type Locale = 'zh' | 'en'

/**
 * ⚠️ 本地偏好的 key。**默认中文**：本地没存过偏好时进中文界面
 * （`frontend/docs/ux-en.md`「已定的决定」第 2 条——实际使用者是用户和餐厅员工，
 * 默认英文等于让中文用户每次先切一下）。
 *
 * ⚠️ **不做浏览器语言自动探测**：员工的电脑多半是中文系统，探测会把中文用户甩进
 * 英文界面。也**不进地址栏 `?lang=`**：`?view=` 那套路由已经够绕。
 */
const STORAGE_KEY = 'inventory:locale'

function readSavedLocale(): Locale {
  try {
    return uni.getStorageSync(STORAGE_KEY) === 'en' ? 'en' : 'zh'
  } catch {
    // Storage is optional，读不到就按默认的中文来。
    return 'zh'
  }
}

export const locale = ref<Locale>(readSavedLocale())

export function setLocale(next: Locale): void {
  if (locale.value === next) return
  locale.value = next
  try { uni.setStorageSync(STORAGE_KEY, next) } catch { /* Storage is optional. */ }
}

const zh = { ...sharedZh, ...pricesZh, ...invoicesZh, ...ingredientsZh }
const en = { ...sharedEn, ...pricesEn, ...invoicesEn, ...ingredientsEn }

export type DictKey = keyof typeof zh

/**
 * 查一条界面文字。
 *
 * `t('prices.workspace.totalPurchases', { n: 4 })` → 「共 4 笔采购」 / `Purchases: 4`。
 *
 * ⚠️ 英文文案一律写成**不依赖单复数**的形状（`Purchases: 4`、`Fill in 3 more rows`），
 * 不出现 `item(s)` 这种括号写法；个别真绕不开的在那一条字典值上单独处理，
 * 不做通用的复数方案。
 *
 * ⚠️ `aria-label` 和屏幕阅读器用的隐藏文字**也走 `t()`**：读出来的同样是界面文字。
 *
 * ⚠️ **日期不本地化**：`shared/format.ts` 怎么拼还怎么拼，只把「年 / 月 / 日」
 * 这类字样换掉。`2026-12-26` 这种写法两种语言下都读得懂，换成 `Dec 26, 2026`
 * 会和原件上印的、以及导出文件里的写法对不上。
 */
export function t(key: DictKey, params?: Record<string, string | number>): string {
  const raw = (locale.value === 'en' ? en[key] : zh[key]) as string
  if (!params) return raw
  return raw.replace(/\{(\w+)\}/g, (whole, name: string) =>
    Object.prototype.hasOwnProperty.call(params, name) ? String(params[name]) : whole)
}

/**
 * 食材名、分类名印哪一个（「已定的决定」第 4 条）。
 *
 * 英文模式印 `name`，缺英文名才回退 `name_zh`；中文模式照旧中文名优先。
 *
 * ⚠️ **只填了中文名的那几条食材，在英文界面上仍然显示中文**——那是数据缺口，
 * 不是翻译缺口，**不替用户编英文名**。CJK 泄漏扫描把这一类算作「数据字段」，
 * 不计入泄漏条数。
 */
export function displayName(
  entity: { name?: string | null; name_zh?: string | null } | null | undefined
): string {
  if (!entity) return ''
  return locale.value === 'en'
    ? (entity.name || entity.name_zh || '')
    : (entity.name_zh || entity.name || '')
}
