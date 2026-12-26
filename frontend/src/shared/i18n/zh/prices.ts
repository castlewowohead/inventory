/**
 * 价格那一页（`features/prices/`）的中文词条。
 *
 * ⚠️ 这里的中文**基本是从组件里原样抽出来的**：中文文案的每一条都是历次网页端 UX
 * 对话定下的，不在这一轮重写。
 *
 * ⚠️ **唯一的例外是「来源 / 采购来源」→「供应商」**（2026-12-26 用户拍板）。
 * 这不是改文案，是**拉直一处旧不一致**：`PRODUCT.md`「界面术语」2026-12-14 就把
 * 「来源、采购来源」划进了「不再使用」，而这一页一直没跟上——同一页上
 * `legacyBaseUnit` 和 `correctionNote` 两条本来就写着「供应商」，页签却写「来源比价」，
 * 同一个概念在一页上有两个说法。空值那一档跟着用卡片上既有的写法「**供应商待填**」，
 * 不另造一个「来源未填」。
 *
 * ⚠️ **key 里的 `sources` 不动**：`tabSources` / `sourcesTitle` / `noSources` /
 * `loadingSources` 对应的是接口字段（`sources`、`source_name`），key 不是界面文字。
 * `PRODUCT.md` 禁的是英文**界面**上出现 `Source`，不是代码标识符。
 */
export const pricesZh = {
  // --- `PriceWorkspace.vue` ----------------------------------------------
  'prices.workspace.back': '← 返回食材',
  'prices.workspace.eyebrow': '价格历史',
  'prices.workspace.pickPrompt': '选择一条食材',
  'prices.workspace.switchItem': '切换食材',
  'prices.workspace.pickItem': '选择食材',
  'prices.workspace.tablist': '价格视图',
  'prices.workspace.tabAverage': '均价',
  'prices.workspace.tabHistory': '采购历史',
  'prices.workspace.tabSources': '供应商比价',
  'prices.workspace.tabAlerts': '涨价提醒',
  'prices.workspace.sectionTitle': '采购价格',
  'prices.workspace.comparedPer': '按每{unit}比较',
  'prices.workspace.comparedPerNote': '（库里按{base}存，换别家的{display}大小不一样时按{base}比）',
  'prices.workspace.displayUnit': '平时怎么数：{text}',
  // ⚠️ 这一句**不许为了排版砍短**（`frontend/docs/ux-rules.md` 第 3 条）：
  // 它要同时说清「这个口径已经作废」和「作废的后果是涨价看不见」。
  'prices.workspace.legacyBaseUnit': '这条食材的「价格按什么单位算」还停在「{unit}」，这个口径已经作废：{unit}有大有小，供应商装少一点，单价看起来一分都不会涨。请到食材库把它改成克 / 毫升 / 个之类能比较的单位，并填一条换算。',
  'prices.workspace.unitsUnavailable': '单位名称没读到（{message}），下面先按系统写法显示。',
  'prices.workspace.currencyLabel': '币种',
  'prices.workspace.currencyAll': '全部币种（逐条查看）',
  'prices.workspace.currencyHint': '查看均价或供应商比价时，请选择一种币种。',
  'prices.workspace.currencyRequired': '请选择一种币种查看价格。',
  'prices.workspace.loadingHistory': '正在加载价格历史…',
  'prices.workspace.totalPurchases': '共 {n} 笔采购',
  'prices.workspace.historyEmpty': '暂无采购价格记录。',
  'prices.workspace.dateMissing': '日期未填',
  'prices.workspace.bought': '购买 {quantity} {unit} · 共 {amount}',
  'prices.workspace.packContent': '本笔内容量：1 {unit} = {size} {packUnit}',
  'prices.workspace.packLegacy': '（旧数据按迁移时常用规格推定，待核实）',
  'prices.workspace.priceUncomparable': '暂不能比较单价',
  'prices.workspace.pendingPackSpec': '本笔包装内容量待补，暂不生成标准化价格。',
  'prices.workspace.unitUnknown': '采购单位无法识别，请检查采购记录。',
  'prices.workspace.incompatibleUnit': '采购单位与食材单位不一致，请检查采购记录。',
  'prices.workspace.correctionOpen': '更正本笔包装规格',
  'prices.workspace.correctionClose': '收起规格更正',
  'prices.workspace.correctionNote': '更正只修改这笔采购并写入修改日志；供应商换包装请在下一笔采购确认新规格。',
  'prices.workspace.correctionReason': '更正原因',
  'prices.workspace.correctionReasonHint': '更正原因，例如核对原包装标签',
  'prices.workspace.correctionIncomplete': '请选择本笔采用的规格，并填写更正原因。',
  'prices.workspace.correctionSave': '保存本笔更正',

  // --- `PriceAnalytics.vue` ----------------------------------------------
  'prices.analytics.weeklyTitle': '周均价',
  'prices.analytics.monthlyTitle': '月均价',
  'prices.analytics.periodSelect': '均价周期',
  'prices.analytics.byWeek': '按周',
  'prices.analytics.byMonth': '按月',
  'prices.analytics.weeksShown': '查看周数',
  'prices.analytics.monthsShown': '查看月数',
  'prices.analytics.weeks6': '6 周',
  'prices.analytics.weeks12': '12 周',
  'prices.analytics.months6': '6 个月',
  'prices.analytics.months12': '12 个月',
  'prices.analytics.basis': '按购买金额和数量计算平均单价。',
  'prices.analytics.loading': '正在加载价格…',
  'prices.analytics.thisWeek': '本周',
  'prices.analytics.thisMonth': '本月',
  'prices.analytics.lastWeek': '上周同期',
  'prices.analytics.lastMonth': '上月同期',
  'prices.analytics.period': '{from} 至 {to}（{days} 天）',
  /** 「本周 2026-12-21 至 2026-12-26（6 天）：$1.20/磅」整句，标点跟着语言走。 */
  'prices.analytics.periodLine': '{label} {period}：{price}',
  'prices.analytics.change': '变化 {percent}%（{amount}）',
  'prices.analytics.noBaseData': '上个比较时段没有采购，暂无涨幅。',
  'prices.analytics.noCurrentData': '这个比较时段没有采购，暂无涨幅。',
  'prices.analytics.basePriceZero': '上个比较时段的均价为 0，暂无涨幅。',
  'prices.analytics.noComparable': '暂无可比较的采购记录。',
  'prices.analytics.sameDaysWeek': '本周与上周按相同天数比较。',
  'prices.analytics.sameDaysMonth': '本月与上月按相同天数比较。',
  'prices.analytics.chartWeekly': '周均价折线，单位 {unit}；无数据时段断开',
  'prices.analytics.chartMonthly': '月均价折线，单位 {unit}；无数据时段断开',
  /** 折线下面那排小格子的时段标签（月份那一档直接印 `2026-12`，不走字典）。 */
  'prices.analytics.weekCell': '{from} 至 {to}',
  'prices.analytics.purchaseCount': '{n} 笔采购',
  'prices.analytics.sourcesTitle': '供应商比价',
  'prices.analytics.rangeLabel': '查看范围',
  'prices.analytics.last12Weeks': '近 12 周',
  'prices.analytics.last3Months': '近 3 个月',
  'prices.analytics.loadingSources': '正在加载供应商价格…',
  'prices.analytics.sourcesBasis': '{period} · 按每{unit}比较',
  'prices.analytics.sourcesStoredPer': '（库里按{base}存）',
  // ⚠️ 中文这一条**以句号开头**是刻意的：它紧跟在上面两条后面拼成一句话，
  // 中文原来的输出就是「…比较（库里按磅存）。价格也可能受…」。英文那一档
  // 改成以空格开头的独立句子——英文句尾不能挂一个孤零零的句号。
  'prices.analytics.sourcesQuality': '。价格也可能受规格和品质影响。',
  'prices.analytics.noSources': '该期间没有可比较的供应商。',
  'prices.analytics.lowestAverage': '平均价格最低：{name}',
  'prices.analytics.vendorMissing': '供应商待填',
  'prices.analytics.spread': '最高与最低均价相差 {amount}。',
  'prices.analytics.spreadWithPercent': '最高与最低均价相差 {amount}（{percent}%）。',
  'prices.analytics.badgeLowest': '最低均价',
  'prices.analytics.sourceMeta': '{n} 笔采购 · {from} 至 {to} · 共 {quantity} {unit}',

  // --- `PriceAlertsPanel.vue` --------------------------------------------
  'prices.alerts.title': '涨价提醒',
  'prices.alerts.intro': '查看哪些食材的采购价格上涨了。',
  'prices.alerts.compareBy': '比较方式',
  'prices.alerts.byWeek': '按周比较',
  'prices.alerts.byMonth': '按月比较',
  'prices.alerts.loading': '正在加载提醒…',
  'prices.alerts.enable': '启用提醒',
  'prices.alerts.threshold': '提醒涨幅（%）',
  'prices.alerts.save': '保存设置',
  'prices.alerts.saving': '保存中…',
  'prices.alerts.previewLabel': '按其他涨幅查看（%）',
  'prices.alerts.previewPlaceholder': '例如 20',
  'prices.alerts.previewShow': '查看',
  'prices.alerts.restore': '恢复保存值',
  'prices.alerts.thresholdInvalid': '涨幅请填 0 至 1000，最多两位小数。',
  'prices.alerts.saved': '提醒设置已保存。',
  'prices.alerts.previewNotice': '本次仅按 {percent}% 查询，保存的设置未改变。',
  'prices.alerts.settingsLineOn': '涨幅达到 {percent}% 时提醒 · 提醒已启用',
  'prices.alerts.settingsLineOff': '涨幅达到 {percent}% 时提醒 · 提醒已关闭',
  'prices.alerts.periodsWeek': '本周 {current}；上周同期 {base}。',
  'prices.alerts.periodsMonth': '本月 {current}；上月同期 {base}。',
  'prices.alerts.resultsTitle': '涨价提醒 · {n} 项',
  'prices.alerts.none': '没有达到提醒涨幅的采购价格上涨。',
  'prices.alerts.rowTitle': '{name} · {currency} · 上涨 {percent}%',
  'prices.alerts.rowPricesWeek': '本周 {current}；上周同期 {base}',
  'prices.alerts.rowPricesMonth': '本月 {current}；上月同期 {base}',
  'prices.alerts.skippedTitle': '暂时无法比较',
  'prices.alerts.skippedNoBase': '上个时段没有采购',
  'prices.alerts.skippedNoCurrent': '这个时段没有采购',
  'prices.alerts.skippedBaseZero': '上个时段均价为 0',
  'prices.alerts.skippedOther': '暂无足够的采购记录',
  'prices.alerts.skippedRow': '{reason}：{count} 项',

  // --- `priceCopy.ts`（被三个组件共用的那几条脚注）-------------------------
  'prices.excluded.undated': '{n} 笔采购未填写日期，无法计入价格统计。',
  'prices.excluded.unitUnknown': '{n} 笔采购的单位无法识别，暂不能比较单价。',
  'prices.excluded.pendingPackSpec': '{n} 笔采购的包装内容量待补，暂不能比较单价。',
  'prices.excluded.incompatibleUnit': '{n} 笔采购的单位与食材单位不一致，暂不能比较单价。',
  'prices.excluded.otherCurrency': '{n} 笔采购使用其他币种，请分开查看。',
} as const
