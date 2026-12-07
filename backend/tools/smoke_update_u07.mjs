/**
 * Isolated H5 smoke for the 2026-12-06 update (U07: deleting in three layers).
 * Run from the repo root:
 *
 *   node backend/tools/smoke_update_u07.mjs
 *
 * Covers, with real clicks in a real browser against a real server:
 *   U07 ① 整理页多选条上的「删除选中（N）」: one request deletes every selected page
 *          or none of them, and the button **dims itself with the reason** when a
 *          selected page is already in a draft.
 *       ② 文件夹卡片上的「删除整个任务」: deletes the rest and **keeps the pages
 *          already being filled in**, naming the draft each one sits on; that batch
 *          stays in 「单据库 · 待处理」 with 「还剩 1 项」 and its invoice is untouched.
 *       ③ a batch with nothing filled in is really gone: the card disappears and
 *          `/unfinished` stops counting it.
 *
 * ⚠️ U10 moved that button: it used to sit on a row of the 「接着整理」 list, and it
 * now sits on a folder card in the document library. Same request, same semantics
 * — only the selectors and the way in changed here.
 *
 * ⚠️ `OCR_PROVIDER=fake` and no model is called: U07 is zero-model, zero-migration.
 * The PDFs are blank pages generated here, not customer originals.
 *
 * ⚠️ 「一整份文件」 is the third layer and is **not** retested here: it shipped long
 * before this round (`DELETE /<id>/files/<file_id>`, on every row of the upload
 * page) and `smoke_multifiles_browser.mjs` already drives it.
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
const API = 5351
const WEB = 5352
const CDP = 9373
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
  // ⚠️ `.mjs` 这一条是**必须的**：整理页的原件查看器静态依赖 pdf.js，而它的
  // `pdf.worker.min-*.mjs` 按 `application/octet-stream` 发出去时，浏览器按 HTML
  // 规范拒绝执行模块脚本（"Strict MIME type checking"），整个页面组件就挂不上来——
  // 页面空白，而控制台只报一条看着与整理页无关的 MIME 错误。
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
function json(method, data) {
  return { method, headers: { 'content-type': 'application/json' }, body: JSON.stringify(data) }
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

/**
 * 点某个任务那张**文件夹卡片**上的某个按钮。
 *
 * ⚠️ U10 把入口从侧栏「接着整理」那张清单搬进了单据库「待处理」：行变成了卡片，
 * `.batch-row` / `.batch-id` 变成 `.icon-folder[data-batch-id]`。被验的语义一个字
 * 没变——「删除整个任务」仍是同一条 `DELETE /<id>`。
 */
const clickInRow = (batchId, text) =>
  `(() => { const row=[...document.querySelectorAll('.icon-folder')]
     .find((n)=>n.dataset.batchId===${JSON.stringify(String(batchId))});
     if(!row) throw new Error('no folder card: ${batchId}');
     const button=[...row.querySelectorAll('button,uni-button')]
       .find((b)=>b.innerText.trim()===${JSON.stringify(text)});
     if(!button) throw new Error('no button on card: ' + ${JSON.stringify(text)});
     button.click(); return true })()`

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

/** 把一页分到一组再送进草稿，返回它的单据号——U07 要点名的就是这个号。 */
async function startADraft(batchId, item) {
  await api(`/api/intake-batches/${batchId}/moves`, json('POST', {
    request_key: `u07-${item.id}`, action: 'group',
    items: [{ id: item.id, version: item.version }],
    purchase_date: '2026-12-04', source_name: 'Delete Market',
  }))
  const fresh = (await api(`/api/intake-batches/${batchId}/items`)).items
    .find((row) => row.id === item.id)
  const handed = await api(`/api/intake-batches/${batchId}/reviews`, json('POST', {
    items: [{ id: fresh.id, version: fresh.version }],
  }))
  return handed.invoice_id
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

  // --- 造数据：一批 5 页（其中 1 页已开始填表）+ 一份切炸的；另一批什么都没填 ---
  const mixed = (await api('/api/intake-batches', { method: 'POST' })).id
  await uploadFile(mixed, 'five.pdf', fs.readFileSync(blankPdf('five.pdf', 5)))
  const bad = await uploadFile(mixed, 'broken.pdf', Buffer.from('%PDF-1.4\nnope'))
  const pages = await waitUntil(async () => {
    const result = await api(`/api/intake-batches/${mixed}/items`)
    return result.total === 5 ? result.items : null
  }, 'five pages are split out')
  const invoiceId = await startADraft(mixed, pages[0])
  await waitUntil(async () => {
    const file = (await api(`/api/intake-batches/${mixed}`)).files
      .find((item) => item.id === bad.file.id)
    return file.status === 'failed' ? file : null
  }, 'the broken file really failed')

  const plain = (await api('/api/intake-batches', { method: 'POST' })).id
  await uploadFile(plain, 'plain.pdf', fs.readFileSync(blankPdf('plain.pdf', 2)))
  await waitUntil(async () => (await api(`/api/intake-batches/${plain}/items`)).total === 2,
    'the plain batch has two pages')

  start(edge, ['--headless=new', '--disable-gpu', '--no-first-run', '--remote-allow-origins=*',
    `--remote-debugging-port=${CDP}`, `--user-data-dir=${path.join(work, 'edge')}`,
    '--window-size=1280,900', `http://127.0.0.1:${WEB}/?view=invoices`])
  const target = await waitUntil(async () => {
    const list = await (await fetch(`http://127.0.0.1:${CDP}/json/list`)).json()
    return list.find((page) => page.type === 'page' && page.url.includes(String(WEB)))
  }, 'Edge CDP')
  const socket = new WebSocket(target.webSocketDebuggerUrl)
  await new Promise((resolve, reject) => {
    socket.addEventListener('open', resolve, { once: true })
    socket.addEventListener('error', reject, { once: true })
  })
  cdp = new Cdp(socket)
  await cdp.send('Runtime.enable')
  await cdp.send('Log.enable')

  // --- ① 整理页：挑着删几页 -------------------------------------------------
  // ⚠️ **全程不重新加载整份页面**：在这台机器上 headless Edge 对同一个站点的
  // **第二次整页加载**会把入口脚本卡在 `readyState: "interactive"`（脚本连请求都没
  // 发出），与本轮改动无关（见文件末尾的已知边界）。
  //
  // ⚠️ U10 之后侧栏只剩两项，文件夹卡片就在单据库首屏上。进整理页这一下**走 URL
  // 直达那条路**（`history.pushState` + `popstate`，仍在同一个 SPA 实例里），不走
  // 「打开任务 → 开始填表」：后者会**自动开始识别**，而 U07 要验的是删除，不是识别。
  // 卡片本身那条路由在 ② 里按人走的那样点。
  await waitUntil(async () => (await cdp.eval(
    `document.querySelectorAll('#workspace-sidebar .sidebar-link').length`)) === 2,
    'the workspace shell is up')
  await waitUntil(async () => (await cdp.eval(
    `document.querySelectorAll('.icon-folder').length`)) === 2, 'two folder cards in the library')
  await cdp.eval(`(() => { history.pushState({}, '', '?view=organize&batch=${mixed}');
    dispatchEvent(new PopStateEvent('popstate')); return true })()`)
  // ⚠️ 这五页都在**右侧的组里**，待归类是空的：第 1 页人工定了日期与商家，M05
  // 的同文件推断把同一份 PDF 的另外四页也落到了那一组（都只是建议）。所以这里
  // 不点「选中本页」，而是逐张点卡片上的选中框。
  await waitUntil(async () => (await cdp.eval(
    `document.querySelectorAll('.group button,.group uni-button').length`)) >= 1,
    `整理页要出现那一组：${JSON.stringify(await cdp.eval(
      `({ href: location.href, text: document.body.innerText.slice(0, 300) })`))} ${JSON.stringify(cdp.problems)}`)
  const expandGroups = `(() => { const buttons=[...document.querySelectorAll('.group button,.group uni-button')]
    .filter((b)=>b.innerText.trim()==='查看内容'); buttons.forEach((b)=>b.click()); return buttons.length })()`
  await cdp.eval(expandGroups)
  await waitUntil(async () => (await cdp.eval(
    `document.querySelectorAll('.group .card').length`)) === 5,
    `展开之后五张卡片都在组里：${await cdp.eval(`document.querySelectorAll('.group .card').length`)}`)
  // 选三张**还没开始填表**的（`.card.handed-off` 是草稿里那一张）：这一次要留一页
  // 下来，才证明删的是**选中的那几项**，不是整批。
  findings.picked = await cdp.eval(
    `(() => { const picks=[...document.querySelectorAll('.group .card:not(.handed-off) .pick')]
       .slice(0, 3); picks.forEach((pick)=>pick.click()); return picks.length })()`)
  assert(findings.picked === 3, `要选中三张没填的卡片：${findings.picked}`)
  await waitUntil(async () => (await cdp.eval(
    `document.querySelector('.select-count')?.innerText.trim()`)) === '已选 3 项',
    'three unfilled cards selected')
  // ⚠️ 在 H5 上这些按钮是 `uni-button` 自定义元素，`button.disabled` 永远是
  // undefined——暗没暗要看 `disabled` 属性（CSS 的 `.ui-button[disabled]` 也看它）。
  findings.select_bar = await cdp.eval(`(() => {
    const bar=document.querySelector('.select-bar');
    const button=[...bar.querySelectorAll('button,uni-button')]
      .find((b)=>b.innerText.trim().startsWith('删除选中'));
    return { label: button.innerText.trim(), disabled: button.hasAttribute('disabled'),
      note: bar.querySelector('.select-note')?.innerText.trim() ?? null,
      actions: [...bar.querySelectorAll('button,uni-button')].map((b)=>b.innerText.trim()) } })()`)
  assert(findings.select_bar.label === '删除选中（3）' && !findings.select_bar.disabled
    && findings.select_bar.note === null,
    `选中项里没有填表中的，按钮就该按得动：${JSON.stringify(findings.select_bar)}`)

  await cdp.eval(clickByText('删除选中', '.select-bar button,.select-bar uni-button'))
  findings.delete_selected_dialog = await waitUntil(async () => await cdp.eval(
    `document.querySelector('.overlay .sheet-title')?.innerText.trim()`), 'delete dialog')
  assert(findings.delete_selected_dialog === '删除选中的 3 项？',
    `对话框标题：${JSON.stringify(findings.delete_selected_dialog)}`)
  await cdp.eval(clickByText('确认删除', '.overlay button,.overlay uni-button'))
  await waitUntil(async () => (await api(`/api/intake-batches/${mixed}/items`)).total === 2,
    'three pages are really gone')
  findings.after_selected_delete = {
    notice: await cdp.eval(`document.querySelector('.notice-line')?.innerText.trim() ?? null`),
    items: (await api(`/api/intake-batches/${mixed}/items`)).total,
    file_item_count: (await api(`/api/intake-batches/${mixed}`)).files
      .find((file) => file.original_name === 'five.pdf').item_count,
  }
  assert(findings.after_selected_delete.notice?.includes('已删 3 项'),
    `删完之后说出删了几项：${JSON.stringify(findings.after_selected_delete)}`)
  assert(findings.after_selected_delete.file_item_count === 2,
    `那份文件的页数要跟着改：${JSON.stringify(findings.after_selected_delete)}`)

  // --- ① 按钮自己解释：选中项里有已经开始填表的，它就暗着并说出原因 ---------
  await cdp.eval(expandGroups)
  await waitUntil(async () => (await cdp.eval(
    `document.querySelectorAll('.group .card.handed-off .pick').length`)) === 1,
    `草稿里那一张要在组里看得见：${await cdp.eval('document.body.innerText')}`)
  await cdp.eval(
    `(() => { document.querySelector('.group .card.handed-off .pick').click(); return true })()`)
  findings.blocked_delete = await waitUntil(async () => await cdp.eval(`(() => {
    const bar=document.querySelector('.select-bar'); if(!bar) return null;
    const button=[...bar.querySelectorAll('button,uni-button')]
      .find((b)=>b.innerText.trim().startsWith('删除选中'));
    if(!button) return null;
    return { label: button.innerText.trim(), disabled: button.hasAttribute('disabled'),
      note: bar.querySelector('.select-note')?.innerText.trim() ?? null } })()`),
    'the select bar is back with the filled page selected')
  assert(findings.blocked_delete.disabled
    && findings.blocked_delete.note === '其中 1 项已经开始填表，先撤回填表再删',
    `按钮要暗着并把原因写出来：${JSON.stringify(findings.blocked_delete)}`)

  // --- ② 文件夹卡片上的「删除整个任务」：删其余、留下已填表的并点名它的单据号 ---
  // 回单据库走侧栏那一下（整理页没有未保存输入，所以不会被离开确认拦住）。
  await cdp.eval(clickByText('单据库', '#workspace-sidebar .sidebar-link'))
  await waitUntil(async () => (await cdp.eval(
    `document.querySelectorAll('.icon-folder').length`)) === 2, 'back on the library')
  findings.row_actions = await cdp.eval(`[...document.querySelectorAll('.icon-folder')]
    .map((card)=>[...card.querySelectorAll('.icon-actions button,.icon-actions uni-button')]
      .map((b)=>b.innerText.trim()).join())`)
  // ⚠️ **文件夹是最小单位**：卡片上只有这两下，删文件在上传页、删页在整理页。
  assert(findings.row_actions.every((actions) => actions === '打开任务,删除整个任务'),
    `每张卡片上两个按钮：${JSON.stringify(findings.row_actions)}`)

  await cdp.eval(clickInRow(mixed, '删除整个任务'))
  findings.batch_dialog = await waitUntil(async () => await cdp.eval(`(() => {
    const sheet=document.querySelector('.overlay .sheet'); if(!sheet) return null;
    return { title: sheet.querySelector('.sheet-title').innerText.trim(),
      text: sheet.querySelector('.sheet-text')?.innerText.trim() ?? null,
      warning: sheet.querySelector('.conflict-text')?.innerText.replace(/\\s+/g,' ').trim() ?? null,
      actions: [...sheet.querySelectorAll('.sheet-actions button,.sheet-actions uni-button')]
        .map((b)=>b.innerText.trim()) } })()`),
    'the whole-batch dialog')
  assert(findings.batch_dialog.title === `删除整个上传任务 #${mixed}？`,
    `对话框标题：${JSON.stringify(findings.batch_dialog)}`)
  assert(findings.batch_dialog.text === '删除任务会清空所有已上传的文件，是否确认删除？',
    `问句要是那一句黑字：${JSON.stringify(findings.batch_dialog)}`)
  // ⚠️ 有人正在填表的那一批**根本不给删**（2026-12-06 第四轮反馈）：红字说明原因，
  // 按钮换成「前往撤销」，而不是删一半再解释剩下什么。
  assert(findings.batch_dialog.warning === '有在进行中的流程，无法删除，是否前往撤销任务',
    `红字原话：${JSON.stringify(findings.batch_dialog)}`)
  assert(findings.batch_dialog.actions.join() === '前往撤销,取消',
    `这种情况下没有「确认删除」：${JSON.stringify(findings.batch_dialog.actions)}`)

  // 「前往撤销」落在那一批的**整理页**——「撤回填表」就在那张卡片上。
  await cdp.eval(clickByText('前往撤销', '.overlay button,.overlay uni-button'))
  await waitUntil(async () => (await cdp.eval('location.search')).includes(`view=organize&batch=${mixed}`),
    'the undo button lands on the organizer')
  // 组默认是收起的，所以先展开再找那个按钮（与 ① 里同一个脚本）。
  await waitUntil(async () => (await cdp.eval(
    `document.querySelectorAll('.group button,.group uni-button').length`)) >= 1, 'the organizer is up')
  await cdp.eval(expandGroups)
  findings.undo_landing = {
    url: await cdp.eval('location.search'),
    undo_button: await waitUntil(async () => await cdp.eval(
      `[...document.querySelectorAll('.group .card button,.group .card uni-button')]
         .map((b)=>b.innerText.trim()).includes('撤回填表') || null`),
      'the 撤回填表 button is there'),
    items: (await api(`/api/intake-batches/${mixed}/items`)).total,
  }
  assert(findings.undo_landing.items === 2,
    `「前往撤销」不许删任何东西：${JSON.stringify(findings.undo_landing)}`)

  // --- ②b 服务端那条「删其余、留下已填表的」仍然成立，只是界面到不了了 -------
  // ⚠️ 这一段**直接打接口**：U10 之后那个对话框在这种情况下只给「前往撤销」，
  // 而 `delete_batch` 的半删语义（留下已填表的项、点名它的单据号、不碰已入账记录）
  // 仍然是 U07 定下的契约，没人守就会悄悄烂掉。
  findings.api_partial_delete = await api(`/api/intake-batches/${mixed}`, { method: 'DELETE' })
  assert(findings.api_partial_delete.removed_item_count === 1
    && findings.api_partial_delete.kept_items.length === 1
    && findings.api_partial_delete.kept_items[0].invoice_id === invoiceId,
    `留下来的那一项必须点名它的单据：${JSON.stringify(findings.api_partial_delete)}`)
  await cdp.eval(clickByText('单据库', '#workspace-sidebar .sidebar-link'))
  findings.kept_batch = {
    status: (await api(`/api/intake-batches/${mixed}`)).status,
    items: (await api(`/api/intake-batches/${mixed}/items`)).total,
    files: (await api(`/api/intake-batches/${mixed}`)).files.map((file) => file.original_name),
    invoice_voided_at: (await api(`/api/invoices/${invoiceId}`)).voided_at ?? null,
  }
  // 还剩一项，所以这一批没有作废；那张草稿一个字都没动。
  assert(findings.kept_batch.status === 'open' && findings.kept_batch.items === 1
    && findings.kept_batch.invoice_voided_at === null,
    `半删的批次要留着，入账记录一条都不能动：${JSON.stringify(findings.kept_batch)}`)
  // 切炸的那份文件一页都没有，所以它一并撤下了。
  assert(findings.kept_batch.files.join() === 'five.pdf',
    `一页不剩的文件要撤下：${JSON.stringify(findings.kept_batch.files)}`)
  findings.still_listed = await waitUntil(async () => await cdp.eval(
    `(() => { const card=[...document.querySelectorAll('.icon-folder')]
      .find((n)=>n.dataset.batchId===${JSON.stringify(String(mixed))});
      return card ? card.querySelector('.icon-subtitle').innerText.trim() : null })()`),
    'the half-deleted batch is still on the list')
  assert(findings.still_listed.startsWith('1 项 · 还剩 1 项 · '),
    `半删的批次写着「还剩 1 项」：${JSON.stringify(findings.still_listed)}`)

  // --- ③ 什么都没填的那一批，删完就真的没了 --------------------------------
  await cdp.eval(clickInRow(plain, '删除整个任务'))
  await waitUntil(async () => (await cdp.eval(
    `document.querySelector('.overlay .sheet-title')?.innerText.trim()`)) === `删除整个上传任务 #${plain}？`,
    'the second dialog')
  findings.plain_dialog_warning = await cdp.eval(
    `document.querySelector('.overlay .sheet .conflict-text')?.innerText.trim() ?? null`)
  assert(findings.plain_dialog_warning === null,
    `没有填表中的项就不该出现那条警告：${JSON.stringify(findings.plain_dialog_warning)}`)
  await cdp.eval(clickByText('确认删除', '.overlay button,.overlay uni-button'))
  await waitUntil(async () => (await cdp.eval(
    `document.querySelectorAll('.icon-folder').length`)) === 1, 'only the half-deleted task is left')
  findings.plain_deleted = {
    status: (await api(`/api/intake-batches/${plain}`)).status,
    notice: await cdp.eval(`document.querySelector('.batch-notice')?.innerText.trim()`),
    unfinished: (await api('/api/intake-batches/unfinished')).batch_total,
  }
  assert(findings.plain_deleted.status === 'discarded'
    && findings.plain_deleted.notice.includes('这个任务已经删掉')
    && findings.plain_deleted.unfinished === 1,
    `一项不剩的那一批要真的作废：${JSON.stringify(findings.plain_deleted)}`)
  // 删过的那一批没有东西可删了。
  const repeat = await fetch(`http://127.0.0.1:${API}/api/intake-batches/${plain}`,
    { method: 'DELETE' })
  findings.repeat_delete_status = repeat.status
  assert(repeat.status === 409, `再删一次是 409：${repeat.status}`)

  // --- 窄屏（390×844）：清单与它的新按钮都不横向溢出 ------------------------
  // 清单已经在屏幕上，所以只换视口、不重新加载页面。
  await cdp.send('Emulation.setDeviceMetricsOverride',
    { width: 390, height: 844, deviceScaleFactor: 1, mobile: true })
  await waitUntil(async () => (await cdp.eval(`innerWidth`)) === 390,
    'the narrow viewport took effect')
  findings.narrow = await cdp.eval(`({ pageWidth: document.documentElement.scrollWidth,
    viewportWidth: document.documentElement.clientWidth,
    actions: [...document.querySelectorAll('.icon-folder .icon-actions button,.icon-folder .icon-actions uni-button')]
      .map((b)=>b.innerText.trim()) })`)
  assert(findings.narrow.pageWidth === 390,
    `窄屏不许横向溢出：${JSON.stringify(findings.narrow)}`)
  assert(findings.narrow.actions.join() === '打开任务,删除整个任务',
    `窄屏上两个按钮都在：${JSON.stringify(findings.narrow.actions)}`)

  console.log(JSON.stringify({ passed: true, invoice_id: invoiceId, ...findings }, null, 2))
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
