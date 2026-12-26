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

/**
 * uni-app **自己那套**内建组件的语言（英文版开发计划第 4 次，2026-12-26 用户拍板）。
 *
 * ⚠️ 为什么要这一段：H5 的 `<picker>` 底栏那两个键（「取消 / 完成」）不在我们的模板里，
 * 是 uni 自己渲染的（`.uni-picker-container .uni-picker-action`），`t()` 碰不到。
 * 第 3 次英文扫描剩下的 6 条就是它。
 *
 * ⚠️ **只能靠 `localStorage` 那一格，不能只调 `uni.setLocale()`**（2026-12-26 实测）：
 * `uni-h5` 的 `useI18n()` 在**启动时读一次** `localStorage['UNI_LOCALE']`，之后
 * `uni.setLocale()` 做的只是改 `app.$vm.$locale` 这个 ref 并写回同一格 storage，
 * **不会**回头去改那个 i18n 实例的 locale（`initAppVm` / `setLocale` 的实现）。
 * 所以写 storage 的时机必须早于 `createApp()`——这段代码在模块体里跑，而这个模块在
 * `main.ts` 的 import 图里，赶得上。
 *
 * ⚠️ **已知代价**：uni 内建组件的语言**到下一次打开页面才跟上**。英文模式下进来，
 * picker 底栏就是 `Cancel / Done`；但在同一次会话里现场切语言，那两个键会停在原来的
 * 语言，直到刷新。根治要改 `uni-h5` 自己的 i18n 实例，不在本计划范围内。
 *
 * ⚠️ **这是全局开关，不是只针对 picker**：它也会换掉其他 uni 内建组件的默认文字
 * （`showModal` 不传 `confirmText` / `cancelText` 时的那两个按钮等）。我们自己的
 * `showModal` 调用**全都显式传了**两个按钮的字，所以实测影响面只有 picker——
 * 用户知道这一点之后选了开。
 *
 * uni 的语言码是 `zh-Hans` / `en`，不是我们这里的 `zh` / `en`。
 */
const UNI_LOCALE_KEY = 'UNI_LOCALE'

function syncUniLocale(next: Locale): void {
  const uniCode = next === 'en' ? 'en' : 'zh-Hans'
  // #ifdef H5
  // ⚠️ 写的是**裸的** `localStorage`，不是 `uni.setStorageSync`：uni 自己读这一格时
  // 当纯字符串读（`localStorage[UNI_STORAGE_LOCALE]`），而 `setStorageSync` 会给值
  // 包一层自己的编码，包完 uni 就认不出来了。
  try { window.localStorage.setItem(UNI_LOCALE_KEY, uniCode) } catch { /* Storage is optional. */ }
  // #endif
  // 应用已经起来之后再调这一下，`app.$vm.$locale` 和 storage 才不会各说各的；
  // 模块体里跑的那一次 `getApp()` 还是空的，`setLocale` 会直接返回 false，无妨。
  try { uni.setLocale(uniCode) } catch { /* 老版本没有这个 API。 */ }
}
syncUniLocale(locale.value)

/**
 * 标签页标题和 `<html lang>`，跟着界面语言走。
 *
 * ⚠️ 三处都要有，缺一处就对不上（2026-12-26 实测）：
 *
 * 1. `frontend/index.html` 的引导脚本——Vue 挂载**之前**先按存下来的偏好设一遍，
 *    否则标签页会先闪一下另一种语言；
 * 2. `pages/workspace/index.vue` 的 `onMounted`——uni 挂载时会照 `src/pages.json`
 *    的 `navigationBarTitleText`（中文）把 `document.title` **再覆写一遍**，
 *    所以挂载完要再设一次；
 * 3. 这里，`setLocale()` 里——管的是现场切语言那一下。
 */
export function syncDocumentLocale(next: Locale = locale.value): void {
  // #ifdef H5
  try {
    document.documentElement.lang = next === 'en' ? 'en' : 'zh-CN'
    document.title = next === 'en' ? en['shared.shell.documentTitle'] : zh['shared.shell.documentTitle']
  } catch { /* 没有 document 的环境（SSR 预渲染）什么都不做。 */ }
  // #endif
}

export function setLocale(next: Locale): void {
  if (locale.value === next) return
  locale.value = next
  syncUniLocale(next)
  syncDocumentLocale(next)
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
