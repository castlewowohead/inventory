/**
 * 全站外框、通用动作和报错兜底的中文词条。
 *
 * ⚠️ key 一律 `feature.component.what`。两份字典的 key 集合必须完全一致——
 * `en/shared.ts` 的类型就是 `typeof sharedZh`，少一条或多一条都编译不过
 * （见 `../index.ts` 的说明）。
 */
export const sharedZh = {
  // --- 外框（`pages/workspace/index.vue`）---------------------------------
  /**
   * 浏览器标签页的标题。
   *
   * ⚠️ 同一句话在 `frontend/index.html` 的引导脚本里**也写了一份字面量**：那一段
   * 要在 Vue 挂载之前就把标题放上去（否则标签页会先闪一下另一种语言），而那时
   * 字典还没加载。改这一条要**两处一起改**。
   */
  'shared.shell.documentTitle': '单据工作台',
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

  // --- 上传与文件选择（`shared/platform/{upload,filePicker}.ts`）----------
  //
  // ⚠️ 这几句**一个字都不许砍短**（`frontend/docs/ux-rules.md` 第 1 条）：上传中断、
  // 超时、失败时必须说清「已经保存了什么、还需做什么」。英文放不下就换行，不许删。
  'shared.upload.destinationBatch': '上传任务',
  'shared.upload.destinationInvoice': '单据',
  'shared.upload.unknownResultBatch': '不知道这份文件传上去了没有。请回到上传任务看一眼，没有的话再传一次。',
  'shared.upload.unknownResultInvoice': '不知道这份文件传上去了没有。请回到这张单据看一眼，没有的话再传一次。',
  'shared.upload.aborted': '上传已经停下。已经传上去的文件还在{destination}里，可以接着传剩下的。',
  'shared.upload.timeout': '这份文件传了太久，已经停下。请打开{destination}看一眼哪些传上去了，再把缺的补上。',
  'shared.upload.failed': '这份文件没有传完。请检查网络；文件太大的话，可以把照片压小，或者把多页 PDF 拆开再传。重传之前先打开{destination}看一眼，确认它是不是已经传上去了。',
  'shared.upload.tooLarge': '这个文件太大，传不上去。请把照片压小，或者把多页 PDF 拆开再传。',
  'shared.picker.cancelled': '已取消选择。',
  'shared.picker.noDocuments': '当前设备暂时无法选择 PDF 或图片文件。可以先用“拍照”上传。',
  'shared.picker.noIntakeFiles': '当前设备暂时无法选择已有文件。可以用「拍照」上传，或在浏览器中选择文件。',
  'shared.picker.noSpreadsheet': '当前设备暂时无法选择表格文件，请在浏览器中导入。',

  // --- 离开确认（`shared/platform/leaveGuard.ts`）-------------------------
  //
  // ⚠️ 标题和两个按钮都要说清「走了会怎样」，不许砍短（`ux-rules.md` 第 1、3 条）。
  'shared.leave.title': '还有未保存的内容',
  'shared.leave.confirm': '仍要离开',
  'shared.leave.cancel': '留在本页',

  // --- 文件大小与下载（`shared/format.ts`、`shared/platform/download.ts`）--
  'shared.format.sizeUnknown': '大小未知',
  'shared.download.appUnsupported': 'App 端尚未实现表格下载，请在 Web 上导出。',

  // --- 原件预览（`shared/platform/documentPreview.ts`）---------------------
  //
  // ⚠️ 「原件已保存」这半句**一个都不许删**（`ux-rules.md` 第 1 条）：预览失败
  // 时人最怕的是「我的单据没了」，而事实是原件好好地存着，只是这台设备画不出来。
  'shared.preview.canvasFailed': '浏览器没能把这一页转成图片。',
  'shared.preview.imageHeic': '无法预览 {name}。原件已保存；请换用支持 HEIC 的设备查看，或上传 JPG、PNG 格式。',
  'shared.preview.imageFailed': '无法预览 {name}。原件已保存，可下载后查看。',
  'shared.preview.imageUnsupported': '当前设备暂时无法预览图片，请下载原件查看。',
  'shared.preview.noImageContent': '原件没有可预览的图像内容。',
  'shared.preview.noCanvas': '浏览器没有可用的 canvas 2d 上下文。',
  'shared.preview.thumbnailUnsupported': '当前设备暂时无法生成原件缩略图。',
  'shared.preview.pdfAppUnsupported': 'App 端还没有 PDF 预览适配器：pdf.js 在那里没有 canvas，要改用平台的 PDF 组件或原生插件。',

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
