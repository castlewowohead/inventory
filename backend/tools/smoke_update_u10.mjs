/**
 * Isolated H5 smoke for the 2026-12-06 update (U10). Replaces the U05 / U06
 * smoke: those two steps kept their reasons but lost their landing places.
 * Run from the repo root:
 *
 *   node backend/tools/smoke_update_u10.mjs
 *
 * Covers, with real clicks in a real browser against a real server:
 *   - the sidebar (and the narrow-screen bottom bar) is down to 「单据库」「食材」:
 *     **no 「接着整理」**, and the retired `?view=batches` falls back to the library.
 *   - 「单据库 · 待处理」 shows one **folder card per upload task**, newest first,
 *     with the three status badges, the failed file's own message, and
 *     「N 项 · 还剩 N 项 · 传入时刻」 — while a **page** still never appears there
 *     on its own (that is the part of U05 this step keeps: 3 pages, 2 cards).
 *   - a folder is the **smallest unit here**: the only two actions on it are
 *     「打开任务」 and 「删除整个任务」. Opening one lands on that batch's **upload
 *     page**, where removing a single file lives; a closed task is reopened first.
 *   - `item_total` and `unfinished_item_count` still disagree on the wire (3 ≠ 2),
 *     which is why only one of them is shown now.
 *
 * ⚠️ `OCR_PROVIDER=fake` and no model is called: U10 is zero-model, zero-backend.
 * The PDFs are blank pages generated here, not customer originals.
 *
 * Everything (database, uploads, browser profile) lives in a session temp dir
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
const API = 5341
const WEB = 5342
const CDP = 9363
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
  const types = { '.html': 'text/html', '.js': 'text/javascript', '.css': 'text/css',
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
function json(method, data) {
  return { method, headers: { 'content-type': 'application/json' }, body: JSON.stringify(data) }
}

class Cdp {
  constructor(socket) {
    this.socket = socket
    this.next = 1
    this.pending = new Map()
    socket.addEventListener('message', (event) => {
      const data = JSON.parse(event.data)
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
      { expression, returnByValue: true, awaitPromise: true })
    if (result.exceptionDetails) {
      throw new Error(`${expression}: ${result.exceptionDetails.exception?.description ?? result.exceptionDetails.text}`)
    }
    return result.result.value
  }
}

const clickByText = (text, selector = 'button,uni-button') =>
  `(() => { const node=[...document.querySelectorAll(${JSON.stringify(selector)})]
     .find((n)=>n.textContent.trim().includes(${JSON.stringify(text)}));
     if(!node) throw new Error('no button: ' + ${JSON.stringify(text)}); node.click(); return true })()`

function blankPdf(name, pages) {
  const file = path.join(work, name)
  runPython(['-c',
    'from pypdf import PdfWriter; import sys; w=PdfWriter();'
    + ' [w.add_blank_page(width=612,height=792) for _ in range(int(sys.argv[2]))]; w.write(sys.argv[1])',
    file, String(pages)])
  return file
}

async function uploadFile(batchId, name, bytes, type = 'application/pdf') {
  const form = new FormData()
  form.append('file', new Blob([bytes], { type }), name)
  return api(`/api/intake-batches/${batchId}/files`, { method: 'POST', body: form })
}

let server
let cdp
try {
  for (const port of [API, WEB, CDP]) await requireFreePort(port)
  runPython(['-m', 'alembic', 'upgrade', 'head'])
  start(python, ['app.py'], backend)
  await waitUntil(async () => (await fetch(`http://127.0.0.1:${API}/health`)).ok, 'Flask')
  server = staticServer()
  await waitUntil(async () => (await fetch(`http://127.0.0.1:${WEB}/`)).ok, 'H5 server')

  // --- 空库：U10 之后侧栏只剩两项，没有「接着整理」 -------------------------
  start(edge, ['--headless=new', '--disable-gpu', '--no-first-run', '--remote-allow-origins=*',
    `--remote-debugging-port=${CDP}`, `--user-data-dir=${path.join(work, 'edge')}`,
    '--window-size=1280,900', `http://127.0.0.1:${WEB}/?view=invoices`])
  const target = await waitUntil(async () => {
    const pages = await (await fetch(`http://127.0.0.1:${CDP}/json/list`)).json()
    return pages.find((page) => page.type === 'page' && page.url.includes(String(WEB)))
  }, 'Edge CDP')
  const socket = new WebSocket(target.webSocketDebuggerUrl)
  await new Promise((resolve, reject) => {
    socket.addEventListener('open', resolve, { once: true })
    socket.addEventListener('error', reject, { once: true })
  })
  cdp = new Cdp(socket)
  await cdp.send('Runtime.enable')

  const sidebar = () => cdp.eval(
    `[...document.querySelectorAll('#workspace-sidebar .sidebar-link')].map((n)=>n.innerText.trim())`)
  findings.sidebar = await waitUntil(async () => {
    const labels = await sidebar()
    return labels.length ? labels : null
  }, 'sidebar rendered')
  assert(findings.sidebar.join() === '单据库,食材',
    `侧栏只剩两项、没有「接着整理」：${JSON.stringify(findings.sidebar)}`)

  // --- `?view=batches` 这条 URL 没了：收藏过它的人落回单据库 ----------------
  // ⚠️ 落回的是**视图**，地址栏那一串不会被改写（`readWorkspaceLocation()` 认不出
  // 的 `view=` 一律当 `invoices`，但没人去 replaceState）。所以这里验的是看见了什么，
  // 不是地址栏写着什么。
  await cdp.eval(`location.href='http://127.0.0.1:${WEB}/?view=batches'`)
  findings.dead_url = await waitUntil(async () => {
    const shown = await cdp.eval(`({ search: location.search,
      tabs: document.querySelector('.tabs')?.innerText.replace(/\\s+/g,' ').trim() ?? null })`)
    return shown.tabs && shown.tabs.includes('待处理') ? shown : null
  }, 'the retired ?view=batches falls back to the library')

  // --- 空库的待处理：没有文件夹卡片，说「暂无待处理单据」 -------------------
  findings.empty_pending = await waitUntil(async () => await cdp.eval(
    `document.querySelector('.state-card')?.innerText.trim()`), 'empty pending state')
  assert(findings.empty_pending.includes('暂无待处理单据'),
    `空待处理的原话：${JSON.stringify(findings.empty_pending)}`)
  assert((await cdp.eval(`document.querySelectorAll('.icon-folder').length`)) === 0,
    '空库里不该有文件夹卡片')

  // --- 造数据：一批已收口但还有剩余，一批开着且有一个切炸了的文件 -----------
  const closed = (await api('/api/intake-batches', { method: 'POST' })).id
  await uploadFile(closed, 'first.pdf', fs.readFileSync(blankPdf('first.pdf', 2)))
  const closedItems = await waitUntil(async () => {
    const result = await api(`/api/intake-batches/${closed}/items`)
    return result.total === 2 ? result.items : null
  }, 'first batch has two pages')
  // 其中一页开始填表：它不再是「还没变成单据的页」（`item_total`），但仍算在它那一批
  // 的「还剩 N 项」里（`unfinished_item_count`）。两个口径就是在这里分开的——U10 之后
  // 界面只显示后者，前者仍然算、仍然返回。⚠️ 要在收口之前做：收口过的批次不许再移动内容。
  await api(`/api/intake-batches/${closed}/moves`, json('POST', {
    request_key: 'u10-split-counts', action: 'group',
    items: [{ id: closedItems[0].id, version: closedItems[0].version }],
    purchase_date: '2026-12-04', source_name: 'Folder Market',
  }))
  const regrouped = (await api(`/api/intake-batches/${closed}/items`)).items
    .find((item) => item.id === closedItems[0].id)
  await api(`/api/intake-batches/${closed}/reviews`, json('POST', {
    items: [{ id: regrouped.id, version: regrouped.version }],
    suggested_group: { purchase_date: '2026-12-04', source_name: 'Folder Market' },
  }))
  await api(`/api/intake-batches/${closed}/close`, { method: 'POST' })

  const open = (await api('/api/intake-batches', { method: 'POST' })).id
  await uploadFile(open, 'second.pdf', fs.readFileSync(blankPdf('second.pdf', 1)))
  const bad = await uploadFile(open, 'broken.pdf', Buffer.from('%PDF-1.4\nnope'))
  // 切页在后台线程里跑，所以上传那一刻它可能还是 `pending`：等它落到 `failed`。
  findings.failed_file = await waitUntil(async () => {
    const batch = await api(`/api/intake-batches/${open}`)
    const file = batch.files.find((item) => item.id === bad.file.id)
    return file.status === 'failed' ? file : null
  }, `这一份要切炸：${JSON.stringify(bad.file)}`)

  const listing = await api('/api/intake-batches/unfinished')
  findings.counts = {
    batch_total: listing.batch_total, item_total: listing.item_total,
    file_total: listing.file_total,
    per_batch: listing.batches.map((batch) => ({ id: batch.id,
      status: batch.status, left: batch.unfinished_item_count })),
  }
  assert(listing.batch_total === 2 && listing.item_total === 2 && listing.file_total === 1,
    `两批、2 页还没变成单据、1 份文件没处理完：${JSON.stringify(findings.counts)}`)
  // ⚠️ 两个口径仍然不同（3 ≠ 2）。U10 让界面只显示前者，所以「相加对不上」不再露给人看，
  // 但接口上它还在——`item_total` 没有被删掉。
  assert(listing.batches.reduce((sum, batch) => sum + batch.unfinished_item_count, 0) === 3,
    `各批之和应为 3，与 item_total 的 2 不同：${JSON.stringify(findings.counts)}`)

  // --- U10：单据库「待处理」里是文件夹卡片，横幅没了 ------------------------
  await cdp.eval(`location.href='http://127.0.0.1:${WEB}/?view=invoices'`)
  await waitUntil(async () => (await cdp.eval(
    `document.querySelectorAll('.icon-folder').length`)) === 2,
    `两张文件夹卡片：${await cdp.eval('document.body.innerText')}`)
  findings.library_shape = await cdp.eval(`({
    banner: document.querySelectorAll('.intake-pending').length,
    folders: document.querySelectorAll('.icon-folder').length,
    invoiceCards: document.querySelectorAll('.icon-card:not(.icon-folder)').length,
    heading: document.querySelector('.folders-title')?.innerText.trim(),
    mentionsAPage: document.body.innerText.includes('第 1 页'),
  })`)
  assert(findings.library_shape.banner === 0,
    `U05 那条横幅要没了：${JSON.stringify(findings.library_shape)}`)
  assert(findings.library_shape.heading === '还没整理完的上传任务 · 2',
    `文件夹那一段的标题：${JSON.stringify(findings.library_shape.heading)}`)
  // ⚠️ U05 赶走的是「纸铺进账目表」。文件夹的粒度是**一次上传任务**，所以 3 张纸
  // 只出现 2 张卡；一页纸仍然不单独出现在这一页上。
  assert(findings.library_shape.folders === 2 && !findings.library_shape.mentionsAPage,
    `纸仍然不逐项铺开：${JSON.stringify(findings.library_shape)}`)
  // 已送审的那一页变成了一张单据草稿：它与文件夹并排，粒度不同是故意的。
  assert(findings.library_shape.invoiceCards === 1,
    `单据卡片照常显示：${JSON.stringify(findings.library_shape)}`)

  findings.folders = await cdp.eval(`[...document.querySelectorAll('.icon-folder')].map((card)=>({
    id: card.dataset.batchId,
    tag: card.querySelector('.card-tag').innerText.trim(),
    title: card.querySelector('.icon-title').innerText.trim(),
    counts: card.querySelector('.icon-subtitle').innerText.trim(),
    face: card.querySelector('.folder-window').innerText.replace(/\\s+/g,' ').trim(),
    errors: [...card.querySelectorAll('.card-error')].map((n)=>n.innerText.trim()),
    actions: [...card.querySelectorAll('.icon-actions button,.icon-actions uni-button')]
      .map((n)=>n.innerText.trim()),
  }))`)
  assert(findings.folders[0].id === String(open) && findings.folders[1].id === String(closed),
    `最新在前：${JSON.stringify(findings.folders.map((card) => card.id))}`)
  assert(findings.folders[0].title === '2 个文件' && findings.folders[1].title === 'first.pdf',
    `一个文件写名字、多个写个数：${JSON.stringify(findings.folders.map((card) => card.title))}`)
  assert(findings.folders[0].tag === '有文件处理失败' && findings.folders[1].tag === '已收口',
    `三种状态徽标：${JSON.stringify(findings.folders.map((card) => card.tag))}`)
  assert(findings.folders[0].errors.length === 1
    && findings.folders[0].errors[0].startsWith('broken.pdf：'),
    `切炸的文件要把原因写出来：${JSON.stringify(findings.folders[0].errors)}`)
  assert(findings.folders[1].counts.startsWith('2 项 · 还剩 2 项 · '),
    `卡上的数含填表中：${JSON.stringify(findings.folders[1].counts)}`)
  assert(findings.folders[1].face.includes('2') && findings.folders[1].face.includes('1 份文件'),
    `卡面写「N 项内容 · N 份文件」：${JSON.stringify(findings.folders[1].face)}`)
  // ⚠️ **文件夹是最小单位**：这一页只给「删整个任务」，删文件去上传页、删页去整理页。
  assert(findings.folders.every((card) => card.actions.join() === '打开任务,删除整个任务'),
    `卡片上只有两个动作：${JSON.stringify(findings.folders.map((card) => card.actions))}`)
  assert(!(await cdp.eval('document.body.innerText')).includes('暂无待处理单据'),
    '有东西要显示的时候不能同时说「暂无待处理单据」')

  // --- U10：点开文件夹 → 那个任务的上传页（图 2） ---------------------------
  await cdp.eval(`(() => { const card=[...document.querySelectorAll('.icon-folder')]
    .find((n)=>n.dataset.batchId===${JSON.stringify(String(open))});
    card.querySelector('.icon-open').click(); return true })()`)
  await waitUntil(async () => (await cdp.eval('location.search')).includes(`batch=${open}`),
    'landed on that batch\'s upload page')
  findings.open_folder_url = await cdp.eval('location.search')
  assert(findings.open_folder_url.includes('view=batch'),
    `落点是上传页不是整理页：${findings.open_folder_url}`)
  await waitUntil(async () => (await cdp.eval('document.body.innerText')).includes('broken.pdf'),
    `上传页要列出那两份文件：${await cdp.eval('document.body.innerText')}`)
  // 删一份文件的入口在这一页的每一行上，不在文件夹卡片上。
  findings.upload_page_actions = await cdp.eval(
    `[...document.querySelectorAll('button,uni-button')].map((n)=>n.innerText.trim())
       .filter((t)=>t==='移除'||t==='开始/继续填表')`)
  assert(findings.upload_page_actions.includes('移除') && findings.upload_page_actions.includes('开始/继续填表'),
    `上传页上有「移除」与「开始/继续填表」：${JSON.stringify(findings.upload_page_actions)}`)

  // --- U10：已收口的任务点开要先 reopen ------------------------------------
  assert((await api(`/api/intake-batches/${closed}`)).status === 'closed', '前提：这一批是收口的')
  await cdp.eval(`location.href='http://127.0.0.1:${WEB}/?view=invoices'`)
  await waitUntil(async () => (await cdp.eval(
    `document.querySelectorAll('.icon-folder').length`)) === 2, 'back on the library')
  await cdp.eval(`(() => { const card=[...document.querySelectorAll('.icon-folder')]
    .find((n)=>n.dataset.batchId===${JSON.stringify(String(closed))});
    card.querySelector('.icon-open').click(); return true })()`)
  await waitUntil(async () => (await api(`/api/intake-batches/${closed}`)).status === 'open',
    'the closed batch was reopened by opening its folder')
  await waitUntil(async () => (await cdp.eval('location.search')).includes(`batch=${closed}`),
    'landed on the reopened batch')
  findings.reopened = { url: await cdp.eval('location.search'),
    status: (await api(`/api/intake-batches/${closed}`)).status }

  // --- U10：一个任务真的做完了就从待处理里下来 ------------------------------
  // ⚠️ 顺序：归档与移除文件都要在收口**之前**——收口过的批次不许再改。
  const openItems = (await api(`/api/intake-batches/${open}/items`)).items
  for (const item of openItems) {
    await api(`/api/intake-batches/${open}/items/${item.id}/not-purchase`,
      json('POST', { version: item.version }))
  }
  await api(`/api/intake-batches/${open}/files/${bad.file.id}`, { method: 'DELETE' })
  await api(`/api/intake-batches/${open}/close`, { method: 'POST' })
  await cdp.eval(`location.href='http://127.0.0.1:${WEB}/?view=invoices'`)
  await waitUntil(async () => (await cdp.eval(
    `document.querySelectorAll('.icon-folder').length`)) === 1, 'only the reopened task is left')
  findings.left_on_library = await cdp.eval(
    `[...document.querySelectorAll('.icon-folder')].map((n)=>n.dataset.batchId)`)
  assert(findings.left_on_library.join() === String(closed),
    `做完的那个任务要下来：${JSON.stringify(findings.left_on_library)}`)

  // --- 窄屏（390×844）：底栏也没有「接着整理」，且不横向溢出 ----------------
  await cdp.send('Emulation.setDeviceMetricsOverride',
    { width: 390, height: 844, deviceScaleFactor: 1, mobile: true })
  await cdp.eval(`location.href='http://127.0.0.1:${WEB}/?view=invoices'`)
  await waitUntil(async () => (await cdp.eval(
    `document.querySelectorAll('.icon-folder').length`)) === 1, 'folder card on the narrow viewport')
  findings.narrow = await cdp.eval(`({ width: innerWidth,
    pageWidth: document.documentElement.scrollWidth,
    viewportWidth: document.documentElement.clientWidth,
    bottomBar: [...document.querySelectorAll('#workspace-sidebar .sidebar-link')].map((n)=>n.innerText.trim()) })`)
  assert(findings.narrow.pageWidth === 390,
    `窄屏不许横向溢出：${JSON.stringify(findings.narrow)}`)
  assert(findings.narrow.bottomBar.join() === '单据库,食材',
    `底栏也只剩两项：${JSON.stringify(findings.narrow.bottomBar)}`)


  console.log(JSON.stringify({ passed: true, ...findings }, null, 2))
} finally {
  cdp?.socket.close()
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
