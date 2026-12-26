/**
 * 单位目录：一次读、三处用（2026-12-17，第 7 次网页端 UX）。
 *
 * ⚠️ **为什么要这个模块**：改之前 `GET /api/prices/units` 在三个组件里各读一次
 * （`IngredientForm.vue`、`FoodItemIntakePage.vue`、`PackSpecConfirm.vue`），
 * 每个组件还各写一遍「token → 中文名」的查找。本次把采购单位那一格也改成从目录里选
 * 之后会变成四处，于是：
 *
 * - 一张填表页上打开一行就发四个同样的请求；
 * - 「这个 token 叫什么」有四份实现，其中 `PackSpecConfirm` 的那份把分组也拍平了，
 *   于是它认不出「按件计数」这一组——而那一组正是这次的主角。
 *
 * 目录是**纯静态的**（服务端那个函数不查库），所以在模块级缓存一份就够了；失败时
 * 不缓存，下一次调用会重试。
 */
import { getPriceUnits, type DisplayUnit, type PriceUnits } from '../../shared/api'
import { locale } from '../../shared/i18n'

/** 一组单位，`name` 是量纲名（`mass` / `volume` / `count` / `package`）。 */
export type UnitGroup = PriceUnits['dimensions'][number]
export type UnitEntry = UnitGroup['units'][number]

/**
 * 单位的英文名（英文版开发计划第 1 次，2026-12-26）。
 *
 * ### 为什么前端要有这张表
 *
 * `GET /api/prices/units` 给的 `label` 是**中文**（后端
 * `services/catalog/ingredients.py` 的 `UNIT_LABELS`，21 个，闭集），而它直接印在
 * 单位选择器、包装规格面板、食材库列表和价格页上。**英文模式下不用服务端给的
 * `label`，改查这张表**；后端一个字不改（见 `frontend/docs/ux-en.md`
 * 「后端来的中文怎么办」第 1 条）。
 *
 * ### 为什么取的是符号而不是全称
 *
 * 重量和体积那十个本来就有国际符号（`UNIT_SYMBOLS`），而**英文名和符号是同一个词**：
 * 中文那边「千克 (kg)」要加括号，是为了帮人把界面上的中文和原件上印的英文对上；
 * 英文界面上界面词本身就是原件上印的那个词，再加一个 `(lb)` 是纯噪音。所以
 * `unitDisplayLabel()` 在英文模式下不挂括号（见该函数）。
 *
 * ⚠️ 这张表是闭集，**key 必须和后端的 `UNIT_LABELS` 一一对应**。后端加一个单位而
 * 这里没加，`unitLabel()` 会原样印出 token（`carton` 这种），不会崩——退化成
 * 系统写法，和读不到目录时是同一个样子。
 */
const UNIT_LABELS_EN: Record<string, string> = {
  lb: 'lb', oz: 'oz', g: 'g', kg: 'kg',
  gallon: 'gal', qt: 'qt', pt: 'pt', fl_oz: 'fl oz',
  l: 'L', ml: 'ml', each: 'each', dozen: 'dozen',
  bag: 'bag', bottle: 'bottle', box: 'box', can: 'can',
  carton: 'carton', case: 'case', cup: 'cup', jar: 'jar', pack: 'pack',
}

/**
 * 量纲分组的英文名（`/api/prices/units` 的 `dimensions[].label` 同样是中文）。
 *
 * 四个，闭集。单位网格的分组标题用它（`UnitPicker.vue`、`PackSpecEditor.vue`）。
 */
const UNIT_GROUP_LABELS_EN: Record<string, string> = {
  mass: 'By weight',
  volume: 'By volume',
  count: 'By count',
  package: 'Counted by the piece (bottle / can / case…)',
}

/** 分组的显示名；英文模式查上面那张表，不用服务端给的中文 `label`。 */
export function unitGroupLabel(group: UnitGroup): string {
  if (locale.value !== 'en') return group.label
  return UNIT_GROUP_LABELS_EN[group.name] || group.label
}

let cached: PriceUnits | null = null
let inflight: Promise<PriceUnits> | null = null

/** 读一次单位目录；已经读到过就直接给回那一份。 */
export function loadUnitCatalog(): Promise<PriceUnits> {
  if (cached) return Promise.resolve(cached)
  if (!inflight) {
    inflight = getPriceUnits()
      .then(catalog => { cached = catalog; return catalog })
      .finally(() => { inflight = null })
  }
  return inflight
}

/** 只在测试和「重试加载单位」里用：把缓存丢掉，下一次重新读。 */
export function resetUnitCatalog(): void {
  cached = null
}

/**
 * token 的显示名；不认识就原样返回。
 *
 * ⚠️ 要查**所有**分组，包括「按件计数」那一组。原先 `PackSpecConfirm` 把分组拍平成
 * 一个 token 数组再比较，于是瓶 / 罐 / 箱 这一组整组查不到名字，界面上直接露出
 * `bottle` 这种内部写法。
 *
 * ⚠️ **英文模式下根本不看 `catalog`**：服务端给的 `label` 是中文，查 `UNIT_LABELS_EN`
 * （见上）。所以英文界面上就算单位目录没读到，单位名也是对的。
 */
export function unitLabel(catalog: PriceUnits | null, token: string | null | undefined): string {
  if (!token) return ''
  if (locale.value === 'en') return UNIT_LABELS_EN[token] || token
  for (const group of catalog?.dimensions ?? []) {
    for (const unit of group.units) if (unit.unit === token) return unit.label
  }
  return token
}

/** 这个 token 在不在目录里。 */
export function isCatalogUnit(catalog: PriceUnits | null, token: string | null | undefined): boolean {
  if (!token) return false
  return (catalog?.dimensions ?? []).some(group => group.units.some(unit => unit.unit === token))
}

/** 这个 token 是不是按件计数的单位（瓶 / 罐 / 箱……）。 */
export function isPackageUnit(catalog: PriceUnits | null, token: string | null | undefined): boolean {
  if (!token) return false
  return (catalog?.packaging_units ?? []).includes(token)
}

/**
 * 这两个单位能不能直接换算：同一个分组就能，否则不能。
 *
 * ⚠️ 「按件计数」那一组是个例外：组里每个单位各自成一个量纲，所以一瓶换不成一箱。
 * 判据和后端 `dimension_of()` 一致——那边 `package:bottle` 与 `package:case` 是两个
 * 不同的字符串，这边就是「同组但 token 不同 = 换不了」。
 */
export function unitsInterchangeable(
  catalog: PriceUnits | null, from: string | null | undefined, to: string | null | undefined
): boolean {
  if (!from || !to) return false
  if (from === to) return true
  const group = (catalog?.dimensions ?? []).find(item => item.units.some(unit => unit.unit === from))
  if (!group || !group.units.some(unit => unit.unit === to)) return false
  return !isPackageUnit(catalog, from)
}

/**
 * 给人看的完整单位名：有国际符号的写成「千克 (kg)」，没有的只有中文
 * （用户 2026-12-17 第 1 条）。
 *
 * ⚠️ **选单位的地方用这个，叙述句里用 `unitLabel()`**。
 * 「1 箱 = 24 罐 × 355 毫升 (ml)/罐」里那个 `(ml)` 是纯噪音——那句话里单位已经有
 * 上下文了。符号是给**正拿着单据找对应项**的那一刻用的。
 *
 * ⚠️ **英文模式下没有括号那一层**：加括号的理由是帮人把界面上的中文和原件上印的
 * 英文对上，而英文界面上界面词本身就是原件上印的那个词——`lb (lb)` 是纯噪音
 * （见 `UNIT_LABELS_EN` 的说明）。所以英文下它和 `unitLabel()` 给的是同一个串。
 */
export function unitDisplayLabel(
  catalog: PriceUnits | null, token: string | null | undefined
): string {
  if (!token) return ''
  if (locale.value === 'en') return unitLabel(catalog, token)
  const entry = findUnit(catalog, token)
  return entry?.display_label || entry?.label || token
}

/**
 * 这个单位能不能当食材的「价格按什么单位算」（U24，2026-12-17）。
 *
 * ⚠️ 判据是服务端给的 `can_be_base_unit`，**不是**「分组名以 `package:` 开头」。
 * 后者等于把业务规则抄一份到界面上，下次放开某个单位时两边会不一致。
 *
 * ⚠️ 目录还没读到时返回 `false`：此时界面上一个候选都不该显示，而不是先把全部
 * 单位摆出来、等目录到了再撤掉几个。
 */
export function canBeBaseUnit(
  catalog: PriceUnits | null, token: string | null | undefined
): boolean {
  return findUnit(catalog, token)?.can_be_base_unit === true
}

/** 只保留能当基础单位的那些单位，分组结构不变（空组会被丢掉）。 */
export function baseUnitGroups(catalog: PriceUnits | null): UnitGroup[] {
  return (catalog?.dimensions ?? [])
    .map(group => ({ ...group, units: group.units.filter(unit => unit.can_be_base_unit) }))
    .filter(group => group.units.length > 0)
}

/**
 * 「$1.20/瓶（$0.0034/毫升）」——主显人话单位，副显可比单位。
 *
 * 口径的出处是调研里查到的 WebstaurantStore：它把 `$42.99/Case` 和
 * `$0.15/Fluid Ounce` 并排印。这里主副顺序和它相反（它主显箱价），因为这个应用的
 * 用户数的是罐。
 *
 * ⚠️ **两个数都由服务端算好**，这里只负责拼字符串。自己拿 `per_base` 乘会和后端
 * 的舍入差一分钱（实测 `$0.0034 × 355 = $1.207`，真值 `$1.20`）。
 *
 * 没有显示单位、或者服务端没给出换算后的价时，只印基础单位那一个数——按磅买的肉
 * 本来就不需要这一层。
 */
export function unitPriceText(
  catalog: PriceUnits | null,
  options: {
    base: string | null
    baseUnit: string
    display: string | null
    displayUnit: DisplayUnit | null
    currencySymbol?: string
  },
): string {
  const symbol = options.currencySymbol ?? ''
  const baseText = options.base === null
    ? ''
    : `${symbol}${options.base}/${unitLabel(catalog, options.baseUnit)}`
  if (!options.displayUnit || options.display === null) return baseText
  const displayText = `${symbol}${options.display}/${unitLabel(catalog, options.displayUnit.unit)}`
  // ⚠️ 括号跟着语言走：中文用全角「（）」、英文用半角并留一个空格，不然
  // `$1.20/bottle（$0.0034/ml）` 里会混进两个中文标点。
  if (!baseText) return displayText
  return locale.value === 'en'
    ? `${displayText} (${baseText})`
    : `${displayText}（${baseText}）`
}

function findUnit(catalog: PriceUnits | null, token: string | null | undefined): UnitEntry | null {
  if (!token) return null
  for (const group of catalog?.dimensions ?? []) {
    for (const unit of group.units) if (unit.unit === token) return unit
  }
  return null
}
