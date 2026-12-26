import type { sharedZh } from '../zh/shared'

/**
 * 全站外框、通用动作和报错兜底的英文词条。
 *
 * 用词出处：`PRODUCT.md`「界面术语」。`Invoices` / `Ingredients` /
 * `Connecting… / Connected / Connection lost` 都在那张 2026-12-26 的表里，
 * **一个字都不许在这里自由发挥**；要换说法先改 `PRODUCT.md`。
 */
export const sharedEn: Record<keyof typeof sharedZh, string> = {
  // --- Shell -------------------------------------------------------------
  // ⚠️ `frontend/index.html` 的引导脚本里也写了一份同样的字面量，改要改两处。
  'shared.shell.documentTitle': 'Invoice workspace',
  'shared.shell.brandCaption': 'Purchase invoice workspace',
  'shared.shell.nav': 'Workspace navigation',
  'shared.shell.invoices': 'Invoices',
  'shared.shell.ingredients': 'Ingredients',
  'shared.shell.connecting': 'Connecting…',
  'shared.shell.connected': 'Connected',
  'shared.shell.connectionLost': 'Connection lost',
  'shared.shell.language': 'Language',
  'shared.shell.languageZh': '中文',
  'shared.shell.languageEn': 'English',
  'shared.workspace.uploadVoided': 'This upload was voided, so there is nothing more to organize in it.',

  // --- Common actions ----------------------------------------------------
  'shared.action.retry': 'Retry',
  'shared.action.prevPage': 'Previous',
  'shared.action.nextPage': 'Next',

  // --- Uploading and picking files ---------------------------------------
  //
  // ⚠️ 这几句**一个字都不许砍短**（`ux-rules.md` 第 1 条）：上传中断、超时、失败时
  // 必须说清「已经保存了什么、还需做什么」。
  'shared.upload.destinationBatch': 'the upload',
  'shared.upload.destinationInvoice': 'the invoice',
  'shared.upload.unknownResultBatch': 'Cannot tell whether this file went up. Go back to the upload and look; if it is not there, send it again.',
  'shared.upload.unknownResultInvoice': 'Cannot tell whether this file went up. Go back to this invoice and look; if it is not there, send it again.',
  'shared.upload.aborted': 'Sending has stopped. The files already sent are still in {destination}, so you can go on with the rest.',
  'shared.upload.timeout': 'This file took too long and has stopped. Open {destination} to see which ones went up, then send the missing ones.',
  'shared.upload.failed': 'This file did not finish going up. Check your network; if the file is large, shrink the photo or split a multi-page PDF. Before sending it again, open {destination} and make sure it is not already there.',
  'shared.upload.tooLarge': 'This file is too large to go up. Shrink the photo, or split a multi-page PDF.',
  'shared.picker.cancelled': 'Nothing was picked.',
  'shared.picker.noDocuments': 'This device cannot pick PDFs or photos yet. Use "Take a photo" instead.',
  'shared.picker.noIntakeFiles': 'This device cannot pick files you already have yet. Use "Take a photo", or pick files in a browser.',
  'shared.picker.noSpreadsheet': 'This device cannot pick spreadsheets yet. Import them in a browser.',

  // --- Leaving with unsaved work -----------------------------------------
  'shared.leave.title': 'You have unsaved work',
  'shared.leave.confirm': 'Leave anyway',
  'shared.leave.cancel': 'Stay here',

  // --- File size and downloads -------------------------------------------
  'shared.format.sizeUnknown': 'Size unknown',
  'shared.download.appUnsupported': 'Downloading spreadsheets is not built for the app yet. Export on the web instead.',

  // --- Showing the original ----------------------------------------------
  //
  // ⚠️ 「原件已保存」那半句在英文里是 `The original is saved`，**不许删**
  // （`ux-rules.md` 第 1 条）：预览失败时要说清「什么还在、下一步做什么」。
  'shared.preview.canvasFailed': 'The browser could not turn this page into an image.',
  'shared.preview.imageHeic': 'Cannot show {name}. The original is saved; open it on a device that handles HEIC, or send it up as a JPG or PNG.',
  'shared.preview.imageFailed': 'Cannot show {name}. The original is saved, so you can download it and look at it there.',
  'shared.preview.imageUnsupported': 'This device cannot show photos yet. Download the original to look at it.',
  'shared.preview.noImageContent': 'There is no picture in this original to show.',
  'shared.preview.noCanvas': 'The browser has no canvas 2d context to draw on.',
  'shared.preview.thumbnailUnsupported': 'This device cannot make a thumbnail of the original yet.',
  'shared.preview.pdfAppUnsupported': 'There is no PDF viewer for the app yet: pdf.js has no canvas there, so it needs the platform PDF component or a native plugin.',

  // --- Error fallbacks ---------------------------------------------------
  //
  // ⚠️ **已知代价，用户 2026-12-26 知情后接受**：英文模式下的报错不如中文模式具体。
  // 中文模式说「采购单位 不能是 留空」，英文模式只会说下面这一句。替代方案是翻译后端
  // 541 处抛错，那是另一个项目。详见 `frontend/docs/ux-en.md`「已知代价」。
  'shared.error.validation': 'Check the information you entered and try again.',
  'shared.error.notFound': 'That is no longer there. Go back and open it again.',
  'shared.error.conflict': 'This was just changed somewhere else. Load it again and try once more.',
  'shared.error.amountMismatch': 'The amounts do not add up. Check the numbers against the original.',
  'shared.error.notImplemented': 'That cannot be done yet.',
  'shared.error.httpError': 'That did not go through. Check what you entered and try again.',
  'shared.error.serverError': 'Cannot handle that right now. Try again in a moment.',
  'shared.error.network': 'Cannot connect right now. Check your network and try again.',
  'shared.error.unknown': 'The request failed. Try again in a moment.',
}
