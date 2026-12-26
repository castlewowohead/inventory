/**
 * File selection, isolated from the invoice components.
 *
 * Why an adapter: `uni.chooseFile` is **not supported on App** (uni-app
 * compatibility table), while `uni.chooseImage` is. Keeping both calls here means
 * the App adapter task has one file to change, and business code never branches
 * on the platform.
 *
 * On H5 both APIs create a hidden `<input type="file">` and click it, so a picker
 * must be called straight from a user gesture — never after an `await`.
 */

import { t } from '../i18n'

/** A file the user selected. `source` is what the upload adapter needs. */
export interface PickedFile {
  name: string
  size: number
  contentType: string
  /** H5 hands back a real `File`; other platforms hand back a local path. */
  source: File | string
}

export class PickerUnavailableError extends Error {
  constructor(message: string) {
    super(message)
    this.name = 'PickerUnavailableError'
  }
}

export class PickerCancelledError extends Error {
  constructor() {
    super(t('shared.picker.cancelled'))
    this.name = 'PickerCancelledError'
  }
}

/** Extensions the backend accepts (src/services/invoices.py ALLOWED_UPLOAD_EXTENSIONS). */
export const DOCUMENT_EXTENSIONS = ['.jpg', '.jpeg', '.png', '.pdf', '.heic'] as const
export const INTAKE_EXTENSIONS = [...DOCUMENT_EXTENSIONS, '.csv', '.xlsx'] as const

function isCancel(reason: unknown): boolean {
  const message = reason && typeof reason === 'object' && 'errMsg' in reason
    ? String((reason as { errMsg?: unknown }).errMsg ?? '')
    : String(reason ?? '')
  return message.includes('cancel')
}

function normalize(entry: unknown, fallbackIndex: number): PickedFile | null {
  if (typeof File !== 'undefined' && entry instanceof File) {
    return {
      name: entry.name || `file-${fallbackIndex + 1}`,
      size: entry.size,
      contentType: entry.type || '',
      source: entry
    }
  }
  if (entry && typeof entry === 'object') {
    const item = entry as { path?: unknown; size?: unknown; name?: unknown; type?: unknown }
    if (typeof item.path === 'string') {
      const path = item.path
      const guessed = path.split(/[\/]/).pop() || `file-${fallbackIndex + 1}`
      return {
        name: typeof item.name === 'string' && item.name ? item.name : guessed,
        size: typeof item.size === 'number' ? item.size : 0,
        contentType: typeof item.type === 'string' ? item.type : '',
        source: path
      }
    }
  }
  if (typeof entry === 'string') {
    return {
      name: entry.split(/[\/]/).pop() || `file-${fallbackIndex + 1}`,
      size: 0,
      contentType: '',
      source: entry
    }
  }
  return null
}

function toPickedFiles(result: { tempFiles?: unknown; tempFilePaths?: unknown }): PickedFile[] {
  const raw = result.tempFiles ?? result.tempFilePaths
  const list = Array.isArray(raw) ? raw : raw === undefined || raw === null ? [] : [raw]
  const files: PickedFile[] = []
  list.forEach((entry, index) => {
    const picked = normalize(entry, index)
    if (picked) files.push(picked)
  })
  return files
}

/**
 * Whether this device can take a photo on the spot.
 *
 * H5 touch devices keep selected files in the batch so another photo can follow.
 * A touch-screen laptop follows the same route. App uses the camera directly.
 */
export function isCameraCaptureAvailable(): boolean {
  // #ifndef H5
  // `uni.chooseImage` is the one picker App supports (`pickDocuments` rejects there),
  // so on App the camera is not an extra entry — it is the only one that works.
  return true
  // #endif
  const touch = typeof navigator !== 'undefined' && typeof navigator.maxTouchPoints === 'number'
    ? navigator.maxTouchPoints > 0
    : false
  const coarse = typeof window !== 'undefined' && typeof window.matchMedia === 'function'
    ? window.matchMedia('(pointer: coarse)').matches
    : false
  return touch || coarse
}

/**
 * Whether the upload entry should be **two buttons side by side** — a camera and
 * a file chooser — instead of one.
 *
 * U08（2026-12-06 导师第 3 条）：手机上点「上传单据」拿到的是系统文件选择器，还要在
 * 它里面再点一次「拍照」。两个并排的按钮去掉那一次多余的点：点哪个都是**一次**点击，
 * 而且都通向同一个批次、同一张整理页。⚠️ 这**不是**恢复 `multifiles.md` 第 38 节按
 * 真机反馈撤掉的那个弹层——弹层要求人在看到相机之前先替系统分类。
 *
 * ⚠️ 判据是**设备能力**（`isCameraCaptureAvailable()`），不是屏幕宽度：带触摸屏的
 * 笔记本会多看见一个「拍照」，这是第 37 节已经记过的已知代价，不按 UA 另做例外。
 *
 * 首页与单据库顶部共用这一个判据，理由不是去重：那两处**必须一样**，否则同一台设备
 * 在两个页面上看到两种入口形状。
 */
export function hasSeparateCameraEntry(): boolean {
  // #ifndef H5
  // App 的上传入口本来就直达相机，而它**没有**可用的文件选择器（`pickIntakeFiles` 在
  // 那里直接 reject），所以摆第二个按钮只会多一个按不动的死按钮。App 维持现状。
  return false
  // #endif
  return isCameraCaptureAvailable()
}

const PHOTO_EXTENSIONS: Record<string, string> = {
  'image/jpeg': 'jpg', 'image/jpg': 'jpg', 'image/png': 'png', 'image/heic': 'heic', 'image/heif': 'heic'
}

function shotExtension(file: File, fallbackName: string): string {
  const named = /\.(jpe?g|png|heic)$/i.exec(file.name || fallbackName)
  if (named) return named[1].toLowerCase() === 'jpeg' ? 'jpg' : named[1].toLowerCase()
  return PHOTO_EXTENSIONS[(file.type || '').toLowerCase()] ?? 'jpg'
}

let lastStamp = ''
let sameSecond = 1

/** 拍下的时刻，精确到秒；同一秒内的第二张加序号，否则两张照片会同名。 */
function shotStamp(): string {
  const now = new Date()
  const pad = (value: number) => String(value).padStart(2, '0')
  const stamp = `${now.getFullYear()}${pad(now.getMonth() + 1)}${pad(now.getDate())}`
    + `-${pad(now.getHours())}${pad(now.getMinutes())}${pad(now.getSeconds())}`
  if (stamp !== lastStamp) { lastStamp = stamp; sameSecond = 1; return stamp }
  sameSecond += 1
  return `${stamp}-${sameSecond}`
}

/**
 * A photo taken on the spot has no name worth keeping: the browser hands back
 * `image.jpg` — the same name on every shot, and sometimes **no name at all**,
 * which the extension whitelist would then reject outright. Name it after the
 * moment it was taken, so a stack shot one by one reads as separate pages.
 *
 * ⚠️ Only a real `File` is renamed. A platform that hands back a local path
 * uploads under that path's own name (`upload.ts`), so relabelling it here would
 * make the card disagree with the original the server stored.
 */
function nameCameraShot(file: PickedFile): PickedFile {
  if (typeof File === 'undefined' || !(file.source instanceof File)) return file
  const name = `photo-${shotStamp()}.${shotExtension(file.source, file.name)}`
  const renamed = new File([file.source], name, { type: file.source.type || file.contentType })
  return { name, size: renamed.size, contentType: renamed.type, source: renamed }
}

/** The system file chooser can also return a fresh camera shot on mobile H5. */
function nameGenericCameraShot(file: PickedFile): PickedFile {
  if (typeof File === 'undefined' || !(file.source instanceof File)) return file
  const original = file.source.name.trim()
  if (/^image\.(jpe?g|png|heic)$/i.test(original)) return nameCameraShot(file)
  if (!original && (!file.source.type || file.source.type.startsWith('image/'))) return nameCameraShot(file)
  return file
}

/**
 * Camera or gallery photos. Supported on H5 and App.
 * `sourceType: ['camera']` requests the system camera. Its confirmation screen
 * belongs to the browser/OS and cannot be controlled by this H5 call.
 */
export function pickPhotos(from: 'camera' | 'album', count: number): Promise<PickedFile[]> {
  return new Promise<PickedFile[]>((resolve, reject) => {
    uni.chooseImage({
      count: Math.max(1, count),
      sourceType: [from],
      success: (result) => resolve(toPickedFiles(result as { tempFiles?: unknown })),
      fail: (reason) => reject(isCancel(reason) ? new PickerCancelledError() : reason)
    })
  }).then((files) => from === 'camera' ? files.map(nameCameraShot) : files)
}

/**
 * PDF or image files from the file system.
 *
 * ⚠️ `uni.chooseFile` is **unavailable on App**; the error says so instead of
 * failing silently, and the App file picker stays an open adapter task.
 */
export function pickDocuments(count: number): Promise<PickedFile[]> {
  // #ifndef H5
  return Promise.reject(
    new PickerUnavailableError(
      t('shared.picker.noDocuments')
    )
  )
  // #endif
  return new Promise((resolve, reject) => {
    uni.chooseFile({
      count: Math.max(1, count),
      type: 'all',
      extension: [...DOCUMENT_EXTENSIONS],
      success: (result) => resolve(toPickedFiles(result as { tempFiles?: unknown })),
      fail: (reason) => reject(isCancel(reason) ? new PickerCancelledError() : reason)
    })
  })
}

/** Mixed intake files; each selected file still uses its own backend endpoint. */
export function pickIntakeFiles(count = 50): Promise<PickedFile[]> {
  // #ifndef H5
  return Promise.reject(new PickerUnavailableError(
    t('shared.picker.noIntakeFiles')
  ))
  // #endif
  return new Promise<PickedFile[]>((resolve, reject) => {
    uni.chooseFile({
      count: Math.max(1, count), type: 'all', extension: [...INTAKE_EXTENSIONS],
      success: (result) => resolve(toPickedFiles(result as { tempFiles?: unknown })),
      fail: (reason) => reject(isCancel(reason) ? new PickerCancelledError() : reason)
    })
  }).then((files) => files.map(nameGenericCameraShot))
}

/** CSV/XLSX selection. H5 only until an App file picker is implemented. */
export function pickSpreadsheet(): Promise<PickedFile[]> {
  // #ifndef H5
  return Promise.reject(new PickerUnavailableError(t('shared.picker.noSpreadsheet')))
  // #endif
  return new Promise((resolve, reject) => {
    uni.chooseFile({
      count: 1,
      type: 'all',
      extension: ['.csv', '.xlsx'],
      success: (result) => resolve(toPickedFiles(result as { tempFiles?: unknown })),
      fail: (reason) => reject(isCancel(reason) ? new PickerCancelledError() : reason)
    })
  })
}

export function isCancelledPick(reason: unknown): boolean {
  return reason instanceof PickerCancelledError
}
