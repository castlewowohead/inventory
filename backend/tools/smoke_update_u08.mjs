/**
 * Isolated H5 smoke for the 2026-12-06 update (U08: one tap to the camera, then
 * the next shot). Run from the repo root:
 *
 *   node backend/tools/smoke_update_u08.mjs
 *
 * Covers, with real clicks in a real browser against a real server:
 *   U08 ① 单据库顶部在能拍照的设备上是**两个并排的按钮**：「＋ 拍照」拿到的
 *          `<input>` 是 `accept="image/*"` 且**带 `capture`**，「选择文件」拿到的
 *          input **不带 `capture`**；两者都**不先弹网页菜单**（第 38 节撤掉的那个
 *          弹层没有回来）。
 *       ② 批次页在触摸设备上出现「再拍一张」，与「继续选择文件」并排；连喂两张
 *          合成 JPEG 进**同一个批次**，两个名字不同（`photo-<时刻>.jpg`）。
 *       ③ 关掉触摸模拟回到桌面宽度，顶部只有一个「＋ 上传单据」，它的 input
 *          **不带 `capture`**，批次页也没有「再拍一张」。
 *
 * ⚠️ 两种设备各开**一个全新的浏览器进程**：判据是设备能力，组件在 `onMounted`
 * 读一次，所以换设备就得换一份新文档；而这台机器上 headless Edge 对同一站点的
 * 第二次整页加载会卡住（U07 记录里的已知环境事实），重载不是可选项。
 *
 * ⚠️ 文件选择器**不真的打开**：`HTMLInputElement.prototype.click` 换成一个记录器，
 * 记下 input 长什么样就返回（headless 下系统对话框本来也点不动）。照片按
 * `DataTransfer` 塞进那个 input 再派发 `change`——uni 的 `chooseImage` 监听的就是
 * 它，所以走的仍是产品代码那条路。
 *
 * ⚠️ `OCR_PROVIDER=fake`、**0 次模型调用**、零后端改动：U08 只动前端。两张 JPEG
 * 是当场用 Pillow 画的纯色图，不是客户原件。
 *
 * ⚠️ **真机复核仍是必须的**：Edge 的 `capture` 只证明入口接到了相机，不证明某部
 * 手机上的相机行为。第 38 节踩过这个坑——旧截图不能当新实现的验收。
 *
 * Everything (database, uploads, browser profiles) lives in a session temp dir
 * and is removed at the end.
 */
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import http from 'node:http'
import net from 'node:net'
import { spawn, spawnSync } from 'node:child_process'

const root = process.cwd()
const backend = path.join(root, 'backend')
const frontend = path.join(root, 'frontend', 'dist', 'build', 'h5')
const python = path.join(backend, '.venv', 'Scripts', 'python.exe')
const edge = 'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe'
const work = fs.mkdtempSync(path.join(os.tmpdir(), 'inventory-browser-'))
const db = path.join(work, 'smoke.db').replaceAll('\\', '/')
const API = 5361
const WEB = 5362
const PHONE_CDP = 9375
const DESK_CDP = 9376
const env = { ...process.env, APP_ENV: 'testing', PORT: String(API), HOST: '127.0.0.1',
  OCR_PROVIDER: 'fake', DATABASE_URL: `sqlite:///${db}`,
  FILE_STORAGE_DIR: path.join(work, 'uploads'), SECRET_KEY: 'isolated-browser-smoke' }
const children = []
const findings = {}
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms))
const assert = (condition, message) => { if (!condition) throw new Error(message) }

async function requireFreePort(port) {
  await new Promise((resolve, reject) => {
    const probe = net.connect({ host: '127.0.0.1', port })
    probe.once('connect', () => { probe.destroy(); reject(new Error(`Port ${port} is already in use`)) })
    probe.once('error', (error) => {
      probe.destroy()
      error.code === 'ECONNREFUSED' ? resolve() : reject(error)
    })
  })
}

function runPython(args) {
  const result = spawnSync(python, args, { cwd: backend, env, encoding: 'utf8', windowsHide: true })
  if (result.status !== 0) throw new Error(`python failed: ${result.stderr || result.stdout}`)
  return result.stdout
}

async function waitUntil(check, label, max = 25000) {
  const start = Date.now()
  while (Date.now() - start < max) {
    try { const result = await check(); if (result) return result } catch {}
    await sleep(150)
  }
  throw new Error(`Timed out: ${label}`)
}

function start(command, args, cwd = root) {
  const child = spawn(command, args, { cwd, env, windowsHide: true, stdio: ['ignore', 'pipe', 'pipe'] })
  children.push(child)
  child.logs = ''
  const keep = (data) => { child.logs = (child.logs + String(data)).slice(-8000) }
  child.stdout.on('data', keep)
  child.stderr.on('data', keep)
  return child
}

function staticServer() {
  // ⚠️ `.mjs` 这一条是**必须的**（U07 记录里查明的那件事）：整理页的原件查看器静态
  // 依赖 pdf.js，它的 `pdf.worker.min-*.mjs` 按 `application/octet-stream` 发出去时
  // 浏览器拒绝执行模块脚本，整个页面组件就挂不上来。
  const types = { '.html': 'text/html', '.js': 'text/javascript', '.css': 'text/css',
    '.mjs': 'text/javascript',
    '.json': 'application/json', '.svg': 'image/svg+xml', '.png': 'image/png',
    '.woff2': 'font/woff2', '.wasm': 'application/wasm' }
  const server = http.createServer((request, response) => {
    const pathname = new URL(request.url, 'http://127.0.0.1').pathname
    if (pathname.startsWith('/api/') || pathname === '/health') {
      const proxy = http.request({ hostname: '127.0.0.1', port: API, method: request.method,
        path: request.url, headers: request.headers }, (incoming) => {
        response.writeHead(incoming.statusCode, incoming.headers)
        incoming.pipe(response)
      })
      proxy.on('error', (error) => { response.writeHead(502); response.end(error.message) })
      request.pipe(proxy)
      return
    }
    const requested = path.resolve(frontend, `.${decodeURIComponent(pathname)}`)
    const file = requested.startsWith(frontend) && fs.existsSync(requested)
      && fs.statSync(requested).isFile() ? requested : path.join(frontend, 'index.html')
    response.writeHead(200, { 'content-type': types[path.extname(file)] || 'application/octet-stream' })
    fs.createReadStream(file).pipe(response)
  })
  server.listen(WEB, '127.0.0.1')
  return server
}

async function api(url, options = {}) {
  const response = await fetch(`http://127.0.0.1:${API}${url}`, options)
  const data = response.status === 204 ? null : await response.json()
  assert(response.ok, `${url}: ${response.status} ${JSON.stringify(data)}`)
  return data
}

class Cdp {
  constructor(socket) {
    this.socket = socket
    this.next = 1
    this.pending = new Map()
    this.problems = []
    socket.addEventListener('message', (event) => {
      const data = JSON.parse(event.data)
      if (data.method === 'Runtime.exceptionThrown') {
        this.problems.push(data.params.exceptionDetails.exception?.description
          ?? data.params.exceptionDetails.text)
      }
      if (data.method === 'Log.entryAdded' && data.params.entry.level === 'error') {
        this.problems.push(`${data.params.entry.text} ${data.params.entry.url ?? ''}`)
      }
      const pending = this.pending.get(data.id)
      if (!pending) return
      this.pending.delete(data.id)
      data.error ? pending.reject(new Error(data.error.message)) : pending.resolve(data.result)
    })
  }
  send(method, params = {}) {
    const id = this.next++
    return new Promise((resolve, reject) => {
      this.pending.set(id, { resolve, reject })
      this.socket.send(JSON.stringify({ id, method, params }))
    })
  }
  async eval(expression) {
    const result = await this.send('Runtime.evaluate',
      { expression, returnByValue: true, awaitPromise: true, userGesture: true })
    if (result.exceptionDetails) {
      throw new Error(`${expression}: ${result.exceptionDetails.exception?.description ?? result.exceptionDetails.text}`)
    }
    return result.result.value
  }
}

const clickByText = (text, selector = 'button,uni-button') =>
  `(() => { const node=[...document.querySelectorAll(${JSON.stringify(selector)})]
     .find((n)=>n.innerText.trim().includes(${JSON.stringify(text)}));
     if(!node) throw new Error('no button: ' + ${JSON.stringify(text)}); node.click(); return true })()`

/** 按 class 点，不按文案——`<text>` 在 H5 下是 inline 的 `uni-text`，两行标题的
 *  `innerText` 里有没有换行不是这一步要验的东西。 */
const clickSelector = (selector) =>
  `(() => { const node=document.querySelector(${JSON.stringify(selector)});
     if(!node) throw new Error('no element: ' + ${JSON.stringify(selector)}); node.click(); return true })()`

/**
 * 换掉文件选择器的 `click`：记下 input 长什么样就返回。
 * uni 的 `chooseImage` / `chooseFile` 建好 input、`appendChild` 到 body、再 `click()`，
 * 所以这一下就是「系统选择面板会不会开相机」那个问题的全部答案。
 */
const INSTALL_RECORDER = `(() => {
  window.__picks = []
  window.__lastPickEl = null
  const native = HTMLInputElement.prototype.click
  HTMLInputElement.prototype.click = function () {
    if (this.type === 'file') {
      window.__lastPickEl = this
      window.__picks.push({ accept: this.accept, capture: this.getAttribute('capture'),
        multiple: this.multiple })
      return
    }
    return native.apply(this, arguments)
  }
  return true })()`

/** 把一张合成照片塞进刚才那个 input 再派发 change——走的仍是产品代码那条路。 */
const feedPhoto = (base64, name) => `(() => {
  const el = window.__lastPickEl
  if (!el) throw new Error('no file input was clicked')
  const binary = atob(${JSON.stringify(base64)})
  const bytes = new Uint8Array(binary.length)
  for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i)
  const transfer = new DataTransfer()
  transfer.items.add(new File([bytes], ${JSON.stringify(name)}, { type: 'image/jpeg' }))
  el.files = transfer.files
  el.dispatchEvent(new Event('change'))
  return true })()`

/** 一张纯色 JPEG。两张颜色不同，字节就不同——否则后端会按重复内容挡掉第二张。 */
function solidJpeg(color) {
  const file = path.join(work, `shot-${color}.jpg`)
  runPython(['-c',
    'from PIL import Image; import sys;'
    + ' Image.new("RGB", (600, 900), sys.argv[2]).save(sys.argv[1], "JPEG", quality=70)',
    file, color])
  return fs.readFileSync(file).toString('base64')
}

const browsers = []
/** 一台「设备」=一个全新的浏览器进程 + 一份新 profile + 一次首屏加载。 */
async function openDevice({ port, touch, width, height, url }) {
  const child = start(edge, ['--headless=new', '--disable-gpu', '--no-first-run',
    '--remote-allow-origins=*', `--remote-debugging-port=${port}`,
    `--user-data-dir=${path.join(work, `edge-${port}`)}`,
    `--window-size=${width},${height}`, 'about:blank'])
  const target = await waitUntil(async () => {
    const list = await (await fetch(`http://127.0.0.1:${port}/json/list`)).json()
    return list.find((page) => page.type === 'page')
  }, `Edge CDP on ${port}`)
  const socket = new WebSocket(target.webSocketDebuggerUrl)
  await new Promise((resolve, reject) => {
    socket.addEventListener('open', resolve, { once: true })
    socket.addEventListener('error', reject, { once: true })
  })
  const cdp = new Cdp(socket)
  browsers.push({ cdp, child })
  await cdp.send('Runtime.enable')
  await cdp.send('Log.enable')
  // 设备能力要在页面脚本跑起来**之前**就位：组件在 onMounted 读一次就定下来。
  await cdp.send('Emulation.setDeviceMetricsOverride',
    { width, height, deviceScaleFactor: 1, mobile: touch })
  await cdp.send('Emulation.setTouchEmulationEnabled',
    touch ? { enabled: true, maxTouchPoints: 5 } : { enabled: false })
  await cdp.send('Page.navigate', { url })
  await waitUntil(async () => (await cdp.eval(
    `document.querySelectorAll('.page-heading .upload-primary').length`)) === 1,
    `单据库顶部要加载出来（${port}）`)
  return cdp
}

let server
try {
  for (const port of [API, WEB, PHONE_CDP, DESK_CDP]) await requireFreePort(port)
  runPython(['-m', 'alembic', 'upgrade', 'head'])
  start(python, ['app.py'], backend)
  await waitUntil(async () => (await fetch(`http://127.0.0.1:${API}/health`)).ok, 'Flask')
  server = staticServer()
  await waitUntil(async () => (await fetch(`http://127.0.0.1:${WEB}/`)).ok, 'H5 server')
  const first = solidJpeg('darkslategray')
  const second = solidJpeg('peru')

  // ========== 手机：390×844 + 触摸 ==========================================
  const phone = await openDevice({ port: PHONE_CDP, touch: true, width: 390, height: 844,
    url: `http://127.0.0.1:${WEB}/?view=invoices` })

  // --- ① 顶部两个并排的按钮，各自接到了什么 ---------------------------------
const readHeading = `(() => {
    const pair = document.querySelector('.page-heading .upload-pair')
    const box = (node) => { const rect=node.getBoundingClientRect();
      return { label: node.innerText.replace(/\\s+/g, ' ').trim(),
        top: Math.round(rect.top), width: Math.round(rect.width) } }
    return { has_pair: Boolean(pair),
      primary_title: document.querySelector('.page-heading .upload-primary-title').innerText.trim(),
      primary_hint: document.querySelector('.page-heading .upload-primary-hint').innerText.trim(),
      pair_boxes: pair ? [...pair.querySelectorAll('button,uni-button')].map(box) : null,
      labels: [...document.querySelectorAll('.page-heading button,.page-heading uni-button')]
        .map((b)=>b.innerText.replace(/\\s+/g, ' ').trim()),
      page_width: document.documentElement.scrollWidth } })()`
  findings.phone_heading = await phone.eval(readHeading)
  assert(findings.phone_heading.has_pair, `手机上要有那一对按钮：${JSON.stringify(findings.phone_heading)}`)
  assert(findings.phone_heading.primary_title === '＋ 拍照',
    `大的那个按钮写着「拍照」：${JSON.stringify(findings.phone_heading)}`)
  assert(findings.phone_heading.pair_boxes.length === 2
    && findings.phone_heading.pair_boxes[1].label === '选择文件',
    `旁边那个写着「选择文件」：${JSON.stringify(findings.phone_heading.pair_boxes)}`)
  assert(findings.phone_heading.pair_boxes[0].top === findings.phone_heading.pair_boxes[1].top,
    `「拍照」与「选择文件」要**并排**（同一行）：${JSON.stringify(findings.phone_heading.pair_boxes)}`)
  assert(findings.phone_heading.pair_boxes[0].width > findings.phone_heading.pair_boxes[1].width,
    `「拍照」是大的那一个：${JSON.stringify(findings.phone_heading.pair_boxes)}`)
  assert(findings.phone_heading.page_width === 390,
    `窄屏不许横向溢出：${findings.phone_heading.page_width}`)

  await phone.eval(INSTALL_RECORDER)
  // 「选择文件」：系统选择器，**不带 capture**。
  await phone.eval(clickSelector('.page-heading .upload-pair .upload-files'))
  findings.file_input = await waitUntil(async () => (await phone.eval(`window.__picks[0] ?? null`)),
    'the file chooser input')
  assert(findings.file_input.capture === null,
    `「选择文件」的 input 不许带 capture：${JSON.stringify(findings.file_input)}`)
  assert(findings.file_input.accept.includes('.pdf') && findings.file_input.accept.includes('.jpg'),
    `「选择文件」收的是整理用的那几种：${JSON.stringify(findings.file_input)}`)
  // 两个按钮谁都不先弹网页菜单：点完除了那个隐藏 input 什么都没多出来。
  findings.no_sheet_after_files = await phone.eval(
    `document.querySelectorAll('.overlay,.sheet,.action-sheet,uni-action-sheet').length`)
  assert(findings.no_sheet_after_files === 0,
    `「选择文件」不许先弹网页菜单：${findings.no_sheet_after_files}`)
  // 取消它（uni 的 chooseFile 监听 cancel），再走相机那一边。
  await phone.eval(`(() => { window.__lastPickEl.dispatchEvent(new Event('cancel')); return true })()`)

  // 「拍照」：`accept="image/*"` 且**带 capture**，一下直达相机。
  await phone.eval(clickSelector('.page-heading .upload-pair .upload-primary'))
  findings.camera_input = await waitUntil(async () => (await phone.eval(`window.__picks[1] ?? null`)),
    'the camera input')
  assert(findings.camera_input.accept === 'image/*' && findings.camera_input.capture !== null,
    `「拍照」的 input 要 accept="image/*" 且带 capture：${JSON.stringify(findings.camera_input)}`)
  findings.no_sheet_after_camera = await phone.eval(
    `document.querySelectorAll('.overlay,.sheet,.action-sheet,uni-action-sheet').length`)
  assert(findings.no_sheet_after_camera === 0,
    `「拍照」不许先弹网页菜单：${findings.no_sheet_after_camera}`)

  // --- ② 第一张照片进批次页，第二张从「再拍一张」接着进同一批 ---------------
  await phone.eval(feedPhoto(first, 'image.jpg'))
  findings.batch_actions = await waitUntil(async () => await phone.eval(`(() => {
    const bar = document.querySelector('.batch-panel .actions')
    if (!bar) return null
    const labels = [...bar.querySelectorAll('button,uni-button')].map((b)=>b.innerText.trim())
    return labels.includes('再拍一张') ? labels : null })()`), 'the batch page with 再拍一张')
  assert(findings.batch_actions.slice(0, 2).join() === '再拍一张,继续选择文件',
    `批次页上两个按钮并排：${JSON.stringify(findings.batch_actions)}`)
  findings.batch_id = await waitUntil(async () => await phone.eval(
    `document.querySelector('.batch-panel .title')?.dataset.batchId ?? null`), 'the batch id')
  await waitUntil(async () => (await api(`/api/intake-batches/${findings.batch_id}`)).files.length === 1,
    'the first shot reached the batch')

  await phone.eval(clickByText('再拍一张', '.batch-panel .actions button,.batch-panel .actions uni-button'))
  findings.second_camera_input = await waitUntil(async () => (await phone.eval(`window.__picks[2] ?? null`)),
    'the second camera input')
  assert(findings.second_camera_input.accept === 'image/*'
    && findings.second_camera_input.capture !== null,
    `「再拍一张」也要直达相机：${JSON.stringify(findings.second_camera_input)}`)
  await phone.eval(feedPhoto(second, 'image.jpg'))
  findings.batch_files = await waitUntil(async () => {
    const batch = await api(`/api/intake-batches/${findings.batch_id}`)
    return batch.files.length === 2 ? batch.files.map((file) => file.original_name) : null
  }, 'both shots are in the same batch')
  assert(findings.batch_files.every((name) => /^photo-\d{8}-\d{6}(-\d+)?\.jpg$/.test(name)),
    `两张都按拍下的时刻命名：${JSON.stringify(findings.batch_files)}`)
  assert(new Set(findings.batch_files).size === 2,
    `两个名字必须不同：${JSON.stringify(findings.batch_files)}`)
  findings.batch_total = (await api('/api/intake-batches/unfinished')).batch_total
  assert(findings.batch_total === 1,
    `两张照片只建了一个批次：${findings.batch_total}`)
  findings.batch_page_width = await phone.eval(`document.documentElement.scrollWidth`)
  assert(findings.batch_page_width === 390,
    `批次页窄屏不许横向溢出：${findings.batch_page_width}`)
  findings.phone_problems = phone.problems.slice()

  // ========== 桌面：1280×900，没有触摸 ======================================
  // ⚠️ 换一个**新的浏览器进程**：判据在 onMounted 读一次，而这台机器上同一站点的
  // 第二次整页加载会卡住（U07 记录）。
  const deskBrowser = browsers[0]
  deskBrowser.cdp.socket.close()
  spawnSync('taskkill', ['/PID', String(deskBrowser.child.pid), '/T', '/F'], { windowsHide: true })
  const desktop = await openDevice({ port: DESK_CDP, touch: false, width: 1280, height: 900,
    url: `http://127.0.0.1:${WEB}/?view=invoices` })

  findings.desktop_heading = await desktop.eval(readHeading)
  assert(!findings.desktop_heading.has_pair
    && findings.desktop_heading.primary_title === '＋ 上传单据'
    && findings.desktop_heading.labels.length === 2,
    `桌面只有一个「上传单据」：${JSON.stringify(findings.desktop_heading)}`)
  await desktop.eval(INSTALL_RECORDER)
  await desktop.eval(clickSelector('.page-heading .upload-primary'))
  findings.desktop_input = await waitUntil(async () => (await desktop.eval(`window.__picks[0] ?? null`)),
    'the desktop input')
  assert(findings.desktop_input.capture === null && findings.desktop_input.accept.includes('.pdf'),
    `桌面那个 input 不许带 capture：${JSON.stringify(findings.desktop_input)}`)
  await desktop.eval(`(() => { window.__lastPickEl.dispatchEvent(new Event('cancel')); return true })()`)
  // 桌面的批次页也不该出现「再拍一张」——同一个判据。
  // ⚠️ U10：进批次页的那一下从侧栏「接着整理」→ 清单「管理文件」，改成单据库
  // 「待处理」里那张**文件夹卡片**上的「打开任务」。落点是同一页。
  await waitUntil(async () => (await desktop.eval(
    `document.querySelectorAll('.icon-folder').length`)) === 1, 'the folder card in the library')
  await desktop.eval(`(() => { const card=document.querySelector('.icon-folder');
    const button=[...card.querySelectorAll('.icon-actions button,.icon-actions uni-button')]
      .find((b)=>b.innerText.trim()==='打开任务');
    if(!button) throw new Error('no 打开任务'); button.click(); return true })()`)
  findings.desktop_batch_actions = await waitUntil(async () => await desktop.eval(`(() => {
    const bar = document.querySelector('.batch-panel .actions')
    const labels = bar ? [...bar.querySelectorAll('button,uni-button')].map((b)=>b.innerText.trim()) : null
    return labels && labels.includes('继续选择文件') ? labels : null })()`), 'the desktop batch page')
  assert(!findings.desktop_batch_actions.includes('再拍一张'),
    `桌面批次页不该有「再拍一张」：${JSON.stringify(findings.desktop_batch_actions)}`)
  findings.desktop_problems = desktop.problems.slice()

  console.log(JSON.stringify({ passed: true, ...findings }, null, 2))
} finally {
  for (const browser of browsers) { try { browser.cdp.socket.close() } catch {} }
  if (server) await new Promise((resolve) => server.close(resolve))
  for (const child of children.reverse()) {
    if (child.pid && child.exitCode === null) {
      spawnSync('taskkill', ['/PID', String(child.pid), '/T', '/F'], { windowsHide: true })
    }
  }
  const tempRoot = fs.realpathSync(os.tmpdir())
  const target = fs.realpathSync(work)
  if (target.startsWith(`${tempRoot}${path.sep}`)
      && path.basename(target).startsWith('inventory-browser-')) {
    try { fs.rmSync(target, { recursive: true, force: true, maxRetries: 10, retryDelay: 300 }) }
    catch (error) { console.warn(`Smoke cleanup could not remove ${target}: ${error.message}`) }
  } else {
    throw new Error(`Refusing to remove unexpected smoke directory: ${target}`)
  }
}
