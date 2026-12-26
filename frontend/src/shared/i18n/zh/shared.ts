/**
 * 全站外框、通用动作和报错兜底的中文词条。
 *
 * ⚠️ key 一律 `feature.component.what`。两份字典的 key 集合必须完全一致——
 * `en/shared.ts` 的类型就是 `typeof sharedZh`，少一条或多一条都编译不过
 * （见 `../index.ts` 的说明）。
 */
export const sharedZh = {
  // --- 外框（`pages/workspace/index.vue`）---------------------------------
  'shared.shell.brandCaption': '采购单据工作台',
  'shared.shell.nav': '工作台导航',
  'shared.shell.invoices': '单据库',
  'shared.shell.ingredients': '食材',
  'shared.shell.connecting': '正在连接…',
  'shared.shell.connected': '已连接',
  'shared.shell.connectionLost': '连接中断',
  /** 开关那两档**两种语言下都印原文**：`中文` 是给中文用户认的，不算 CJK 泄漏。 */
  'shared.shell.language': '界面语言',
  'shared.shell.languageZh': '中文',
  'shared.shell.languageEn': 'English',
  'shared.workspace.uploadVoided': '这批单据已作废，无法继续整理。',

  // --- 通用动作 -----------------------------------------------------------
  'shared.action.retry': '重试',
  'shared.action.prevPage': '上一页',
  'shared.action.nextPage': '下一页',

  // --- 报错兜底（`shared/api/errors.ts`）-----------------------------------
  //
  // ⚠️ **中文这一档没有新写的话**，全是原来就在 `errors.ts` 里的那几句，一个字没改。
  //
  // ⚠️ 下面四条（notFound / conflict / amountMismatch / notImplemented）**中文模式
  // 根本走不到**：中文模式照旧显示后端那句具体的话（`userMessage()`），按 code 兜底
  // 只发生在英文模式。它们在这里出现仅仅是因为两份字典的 key 集合必须一致，所以取的
  // 是现成的通用句，**不是**为它们新编的中文——真要给中文也配具体的话，那是翻译后端
  // 541 处抛错，另一个项目（见 `frontend/docs/ux-en.md`「后端来的中文怎么办」）。
  'shared.error.validation': '暂时无法完成操作，请检查填写的内容后重试。',
  'shared.error.notFound': '暂时无法处理，请稍后重试。',
  'shared.error.conflict': '暂时无法处理，请稍后重试。',
  'shared.error.amountMismatch': '暂时无法处理，请稍后重试。',
  'shared.error.notImplemented': '暂时无法处理，请稍后重试。',
  'shared.error.httpError': '操作未成功，请检查填写的内容后重试。',
  'shared.error.serverError': '暂时无法处理，请稍后重试。',
  'shared.error.network': '暂时无法连接，请检查网络后重试。',
  'shared.error.unknown': '请求失败，请稍后重试。',
} as const
