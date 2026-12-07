/**
 * Isolated H5 smoke for the 2026-12-05 update (U01a / U01b / U02 / U03).
 * Run from the repo root:
 *
 *   node backend/tools/smoke_update_u01_u03.mjs
 *
 * Covers, with real clicks in a real browser against a real server:
 *   U01a 「这不是进货单」 archives a draft without voiding it, and the undo brings
 *        it back; the organizer side archives one page off the board into 已归档.
 *   U01b the hint 「本页可能不是进货单，请核实」 shows and **blocks nothing**.
 *   U02  a page that reconciles has its number cells **already filled on open**
 *        (2026-12-06: no button asks first), and a page that does not reconcile
 *        locates the single cell that explains the difference (R01 的那一格:
 *        3.5 × 10 = 35, not 75). A no-total page fills all five line fields
 *        when two models agreed on their readings.
 *   U03  the food-item page lists only first-time descriptions, deduplicated,
 *        and booking does not block the rest.
 *
 * ⚠️ Model answers are **injected into the stored evidence**, not fetched:
 * `OCR_PROVIDER=fake`, so this run costs 0 model calls. The numbers come from
 * `backend/tests/fixtures_second_batch.py` (hand-checked against the 8 real
 * invoices), so the arithmetic here is the arithmetic on the paper.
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
const API = 5331
const WEB = 5332
const CDP = 9353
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

/**
 * Writes a draft straight into the database: the number cells are empty and the
 * paper text lives in `raw_fields`, exactly the shape a handwritten page comes
 * out of extraction in (08.3h suppresses the prefill).
 */
function seedInvoice({ amounts, total, quantities = [], prices = [], descriptions = [],
  agreedFields = [], purchaseDoc = null }) {
  const script = `
import json, sqlite3, sys
from datetime import datetime, timezone
db, payload = sys.argv[1], json.loads(sys.argv[2])
now = datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')

def cell(raw, agreed=False):
    if raw is None:
        return {"status": "unreadable", "raw_text": None}
    result = {"status": "recognized", "raw_text": raw, "confidence": None, "page": 1, "box": None}
    if agreed:
        result["agreement"] = "多模型一致"
    return result

connection = sqlite3.connect(db)
header = {"provider": "smoke", "fields": {"invoice_total": cell(payload["total"])},
          "purchase_doc": payload["purchase_doc"]}
cursor = connection.execute(
    "insert into invoices (entry_source, currency, recognized_at, recognition_provider,"
    " recognition_is_fake, raw_document_fields, header_reviewed_fields, created_at, updated_at)"
    " values ('invoice','USD',?, 'smoke', 0, ?, '[]', ?, ?)",
    (now, json.dumps(header, ensure_ascii=False), now, now))
invoice_id = cursor.lastrowid
for index, amount in enumerate(payload["amounts"], start=1):
    agreed = payload["agreed_fields"][index - 1] if index - 1 < len(payload["agreed_fields"]) else {}
    raw = {"fields": {"line_amount": cell(amount, "line_amount" in agreed),
                      "quantity": cell(payload["quantities"][index - 1] if index - 1 < len(payload["quantities"]) else None, "quantity" in agreed),
                      "unit_price": cell(payload["prices"][index - 1] if index - 1 < len(payload["prices"]) else None, "unit_price" in agreed),
                      "item_description": cell(agreed.get("item_description"), "item_description" in agreed),
                      "unit": cell(agreed.get("unit"), "unit" in agreed)}}
    description = payload["descriptions"][index - 1] if index - 1 < len(payload["descriptions"]) else None
    connection.execute(
        "insert into invoice_lines (invoice_id, line_no, status, line_kind, description,"
        " raw_fields, version, created_at, updated_at)"
        " values (?,?,'pending','purchase',?,?,1,?,?)",
        (invoice_id, index, description, json.dumps(raw, ensure_ascii=False), now, now))
connection.commit()
print(invoice_id)
`
  return Number(runPython(['-c', script, db, JSON.stringify(
    { amounts, total, quantities, prices, descriptions,
      agreed_fields: agreedFields, purchase_doc: purchaseDoc })]).trim())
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

  // --- U02 ①：R01 对得平（60 + 35 + 23.99 = 118.99），数字格一次放行 --------
  const balanced = seedInvoice({
    amounts: ['60', '35', '23.99'], quantities: [null, '10', null],
    prices: [null, '3.5', null], total: '118.99',
    descriptions: ['Spring Roll', 'Lychee Jelly', 'Mixed Juice'],
  })
  findings.balanced_check = (await api(`/api/invoices/${balanced}`)).page_check
  assert(findings.balanced_check.status === 'balanced',
    `R01 应该对得平：${JSON.stringify(findings.balanced_check)}`)

  start(edge, ['--headless=new', '--disable-gpu', '--no-first-run', '--remote-allow-origins=*',
    `--remote-debugging-port=${CDP}`, `--user-data-dir=${path.join(work, 'edge')}`,
    '--window-size=1280,900', `http://127.0.0.1:${WEB}/?view=review&invoice=${balanced}`])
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

  await waitUntil(async () => (await cdp.eval('document.body.innerText')).includes('整页对账通过'),
    `整页对账那句话：${await cdp.eval('document.body.innerText')}`)
  findings.release_line = await cdp.eval(`document.querySelector('.page-check-line').innerText.trim()`)

  // 2026-12-06：放行**不再问一句**。打开这一页的时候数字就该已经填好了，而且
  // 「一次填好」那个按钮一个都不许剩——它问的是人还没看原件就答不上来的问题。
  await waitUntil(async () => {
    const stored = await api(`/api/invoices/${balanced}`)
    return stored.lines.every((line) => line.line_amount !== null)
  }, 'opening the page filled every amount')
  findings.release_button = await cdp.eval(
    `[...document.querySelectorAll('.page-check button,.page-check uni-button')].map((n)=>n.innerText.trim())`)
  assert(!findings.release_button.some((text) => text.includes('一次填好')),
    `放行按钮应该没有了：${JSON.stringify(findings.release_button)}`)
  const released = await api(`/api/invoices/${balanced}`)
  findings.released_amounts = released.lines.map((line) => line.line_amount)
  findings.released_row = released.lines[1]
  assert(JSON.stringify(findings.released_amounts) === JSON.stringify(['60.00', '35.00', '23.99']),
    `自动写进草稿的金额：${JSON.stringify(findings.released_amounts)}`)
  assert(findings.released_row.quantity === '10' && findings.released_row.unit_price === '3.50',
    `行内算术也算得平的那一行要连数量单价一起放行：${JSON.stringify(findings.released_row)}`)
  // 自动填完之后落点：第一个还要人自己填的格子（这里是没有商品名称的那一行）。
  findings.auto_fill_note = await cdp.eval(
    `(document.querySelector('.auto-filled')||{innerText:''}).innerText.trim()`)
  assert(findings.auto_fill_note.includes('自动填好'),
    `自动填那一句说明：${JSON.stringify(findings.auto_fill_note)}`)

  // 「去看第 N 行」必须**真的把人送到那一格**：那一行往往已经展开着，只改选中行
  // 等于页面一动不动，按钮看起来是坏的（2026-12-06 实跑撞到过）。
  await cdp.eval(clickByText('去看第', '.page-confirm button,.page-confirm uni-button'))
  findings.jump_to_gap = await waitUntil(async () => {
    const state = await cdp.eval(`({
      tag: document.activeElement?.tagName,
      inActiveLine: !!document.activeElement?.closest?.('.line-wrap.active'),
      label: document.activeElement?.closest?.('.field')?.innerText?.trim().split('\\n')[0] ?? ''
    })`)
    return state.inActiveLine ? state : null
  }, 'jump focuses the first empty cell')
  assert(findings.jump_to_gap.tag === 'INPUT',
    `光标要落在那一格的输入框里：${JSON.stringify(findings.jump_to_gap)}`)

  // 纸上没有总额时，五格都靠双模型一致放行，界面不能声称整页对账通过。
  const noTotalText = seedInvoice({
    amounts: ['12'], quantities: ['2'], prices: ['6'], total: null, descriptions: [null],
    agreedFields: [{ item_description: 'Ｒｉｃｅ', unit: 'ｌｂｓ．',
      quantity: '2', unit_price: '6', line_amount: '12' }],
  })
  const noTotalBefore = await api(`/api/invoices/${noTotalText}`)
  assert(noTotalBefore.page_check.status === 'no_total'
    && noTotalBefore.page_check.released.length === 5
    && noTotalBefore.page_check.released.every((cell) => cell.basis === 'model_agreement'),
    `无总额页应放行双模型一致的五格：${JSON.stringify(noTotalBefore.page_check)}`)
  await cdp.eval(`location.href='http://127.0.0.1:${WEB}/?view=review&invoice=${noTotalText}'`)
  const noTotalAfter = await waitUntil(async () => {
    const stored = await api(`/api/invoices/${noTotalText}`)
    return stored.lines[0].description === 'Rice' && stored.lines[0].purchase_unit === 'lbs.'
      && stored.lines[0].quantity === '2' && stored.lines[0].unit_price === '6.00'
      && stored.lines[0].line_amount === '12.00' ? stored : null
  }, 'opening a no-total page filled all five agreed fields')
  findings.no_total_text = {
    status: noTotalAfter.page_check.status,
    description: noTotalAfter.lines[0].description,
    unit: noTotalAfter.lines[0].purchase_unit,
    amount: noTotalAfter.lines[0].line_amount,
  }
  assert(findings.no_total_text.status === 'no_total' && findings.no_total_text.amount === '12.00',
    `没有总额时可按双模型一致放行金额：${JSON.stringify(findings.no_total_text)}`)
  // ⚠️ 这句提示 2026-12-07 起**不说依据**（`InvoiceDetail.autoFillChecked()` 里写了
  // 理由：放行分几类证据是实现的事，站在这一页前的人要知道的只有「哪些已经填好了」）。
  // 这里原先等的是「商品名称或采购单位两个模型读法一致」那一长串，代码改了之后它
  // 再也等不到——这条断言在本次改动之前就已经是红的。真正拦得住事故的是下面那一条：
  // 无总额页**不许**把这一下说成整页对账通过。
  findings.no_total_note = await waitUntil(async () => {
    const note = await cdp.eval(`(document.querySelector('.auto-filled')||{innerText:''}).innerText.trim()`)
    return note.includes('已自动填好') ? note : null
  }, 'agreed-description auto-fill note')
  assert(!findings.no_total_note.includes('整页对账通过'),
    `无总额页的提示不能声称整页对账通过：${findings.no_total_note}`)

  // --- U02 ②：差额定位到单独一格（75 应该是 35）---------------------------
  const misread = seedInvoice({
    amounts: ['60', '75', '23.99'], quantities: [null, '10', null],
    prices: [null, '3.5', null], total: '118.99',
  })
  findings.located = (await api(`/api/invoices/${misread}`)).page_check.located
  assert(findings.located && findings.located.line_no === 2
    && findings.located.suggested === '35.00' && findings.located.reason === 'row_arithmetic',
    `差额要定位到第 2 行：${JSON.stringify(findings.located)}`)

  // 多格同时错时只标整页，不猜。
  const ambiguous = seedInvoice({ amounts: ['60', '23', '23'], total: '83' })
  const ambiguousCheck = (await api(`/api/invoices/${ambiguous}`)).page_check
  findings.ambiguous_located = ambiguousCheck.located
  assert(ambiguousCheck.located === null && ambiguousCheck.notes.some((n) => n.includes('没有唯一解')),
    `无唯一解时不猜：${JSON.stringify(ambiguousCheck)}`)

  // --- U01b + U01a：R08 外卖出餐单 ---------------------------------------
  const delivery = seedInvoice({
    amounts: ['203.40', '18.04'], total: '221.44',
    descriptions: ['Miso Ramen', 'Tax'],
    purchaseDoc: { money_direction: 'we_receive', goods_kind: 'prepared_food',
      evidence: 'Miso Ramen', prompt_sha12: 'smoke' },
  })
  const deliveryView = await api(`/api/invoices/${delivery}`)
  findings.hint = deliveryView.purchase_doc_hint
  // ⚠️ 它整页对账是**通过**的：U02 抓不到这种形状，所以才需要 U01。
  assert(deliveryView.page_check.status === 'balanced', 'R08 整页对账通过')
  assert(findings.hint && findings.hint.message === '本页可能不是进货单，请核实',
    `提示：${JSON.stringify(findings.hint)}`)
  assert(deliveryView.not_purchase_at === null && deliveryView.status !== 'not_purchase',
    '⚠️ 只提示，不自动归档')

  await cdp.eval(`location.href='http://127.0.0.1:${WEB}/?view=review&invoice=${delivery}'`)
  await waitUntil(async () => (await cdp.eval('document.body.innerText')).includes('本页可能不是进货单'),
    '提示要显示在填表页上')
  findings.hint_text = await cdp.eval(`document.querySelector('.hint-card').innerText.trim()`)

  await cdp.eval(clickByText('这不是进货单', '.more-actions button,.more-actions uni-button'))
  // `uni.showModal` 的确认按钮写的是「继续」，标题才是「这不是进货单」。
  findings.archive_dialog = await waitUntil(async () => {
    const text = await cdp.eval('document.body.innerText')
    if (!text.includes('归档为「不是进货单」')) return null
    return text.split(String.fromCharCode(10))
      .filter((row) => row.includes('归档为「不是进货单」')).join(' ')
  }, '归档前问一次')
  await cdp.eval(clickByText('继续', '.uni-modal__btn,button,uni-button'))
  await waitUntil(async () => (await api(`/api/invoices/${delivery}`)).status === 'not_purchase',
    'archived')
  const archivedView = await api(`/api/invoices/${delivery}`)
  findings.archived = { status: archivedView.status, voided_at: archivedView.voided_at,
    lines: archivedView.lines.length, files: archivedView.files.length }
  assert(archivedView.voided_at === null && archivedView.lines.length === 2,
    `归档不是作废，行和原件都留着：${JSON.stringify(findings.archived)}`)

  await waitUntil(async () => (await cdp.eval('document.body.innerText')).includes('已归档为「不是进货单」'),
    '归档之后页面上要说得出来')
  await cdp.eval(clickByText('撤销归档', '.archived-card button,.archived-card uni-button'))
  await waitUntil(async () => (await api(`/api/invoices/${delivery}`)).not_purchase_at === null,
    'undo archive')
  findings.undo_status = (await api(`/api/invoices/${delivery}`)).status

  // --- U03：入库前的食材页 ------------------------------------------------
  const category = (await api('/api/categories')).items[0]
  const known = await api('/api/food-items', json('POST',
    { name: 'Spring Roll', category_id: category.id, base_unit: 'each' }))

  // ⚠️ **整页放行只填纸面上读得出来的数字格。** 这张纸只有第 2 行写了價格與數量，
  // 所以另外两行的数量/单价仍然是空的；采购单位与日期纸面上也没有。四个必填值缺
  // 一个这一行就还没定稿，也就不会出现在食材页上——这一段把它们补齐，为的是让
  // 下面那一段真的测到 U03，而不是测到「还没填完」。
  for (const line of (await api(`/api/invoices/${balanced}`)).lines) {
    await api(`/api/invoices/${balanced}/lines/${line.id}`, json('PATCH', {
      purchase_unit: 'each', purchase_date: '2026-09-21',
      ...(line.quantity === null ? { quantity: '1' } : {}),
      ...(line.unit_price === null ? { unit_price: line.line_amount } : {}),
    }))
  }
  findings.intake_before = await api(`/api/invoices/${balanced}/food-item-intake`)
  assert(findings.intake_before.entries.length === 3,
    `三句描述都是初次入库：${JSON.stringify(findings.intake_before.entries.map((e) => e.description))}`)

  await cdp.eval(`location.href='http://127.0.0.1:${WEB}/?view=review&invoice=${balanced}'`)
  // ⚠️ 2026-12-07：食材页**只从整张单据最后那一下进**。右上角那个常驻的
  // 「确认食材并入库」撤掉了，逐行那个按钮也不再把人弹过去——那两条路都让
  // 这一页在「碰到第一个新商品」时出现，一张单要弹好几次。
  await waitUntil(async () => (await cdp.eval('document.body.innerText')).includes('入账并完成'),
    '整页那一下')
  findings.original_tools = await cdp.eval(`({
    bottomCard: !!document.querySelector('.form-pane .fold'),
    manageButton: [...document.querySelectorAll('.document-pane button,.document-pane uni-button')]
      .some((button) => button.textContent.trim() === '管理原件')
  })`)
  assert(!findings.original_tools.bottomCard && findings.original_tools.manageButton,
    `底部不再有原件文件卡片，原件查看器保留管理入口：${JSON.stringify(findings.original_tools)}`)
  await cdp.eval(clickByText('管理原件', '.document-pane button,.document-pane uni-button'))
  await waitUntil(async () => !!(await cdp.eval(`document.querySelector('.files-sheet')`)),
    'original tools open')
  await cdp.eval(clickByText('关闭', '.files-sheet button,.files-sheet uni-button'))
  findings.no_standing_entry = await cdp.eval(
    `document.body.innerText.includes('确认食材并入库')`)
  assert(findings.no_standing_entry === false, '右上角没有常驻的食材页入口')
  // 填表页上**一格食材都不该有**：这一页只摆模型读得出来的格子。
  await cdp.eval(
    `(() => { if (!document.querySelector('.editor'))
       document.querySelector('.line-wrap .line')?.click() })()`)
  await waitUntil(async () => (await cdp.eval(
    `document.querySelectorAll('.editor').length`)) >= 1, '行编辑器打开')
  findings.editor_food_fields = await cdp.eval(`({
    labels: [...document.querySelectorAll('.editor .field-label')]
      .map((n)=>n.textContent.trim())
      .filter((t)=>t==='分类'||t==='食材名称'||t==='新食材名称'),
    buttons: [...document.querySelectorAll('.editor button,.editor uni-button')]
      .map((n)=>n.textContent.trim())
      .filter((t)=>t.includes('食材')||t.includes('分类'))
  })`)
  assert(findings.editor_food_fields.labels.length === 0
    && findings.editor_food_fields.buttons.length === 0,
    `填表页没有食材表单：${JSON.stringify(findings.editor_food_fields)}`)

  // --- U15 / U16：没有「保存这一行」，离开**那一格**就自动保存 ---------------
  //
  // ⚠️ 两条都要断言，少一条就白做：①按钮真的没了；②改动**真的落了库**。
  // 只查第 ① 条的话，一个「按钮撤了但没接自动保存」的实现照样能过。
  // ⚠️ U16（2026-12-07）把第 ② 条的时点提前了：验的是**还停在这一行上**就已经
  // 存下去了，不能再靠「点另一行」把它顺带存掉——那样 U15 的实现也能过 U16。
  findings.no_save_button = await cdp.eval(
    `[...document.querySelectorAll('.editor button,.editor uni-button')]
       .map((n)=>n.textContent.trim()).filter((t)=>t.includes('保存'))`)
  assert(findings.no_save_button.length === 0,
    `填表页不该有保存按钮：${JSON.stringify(findings.no_save_button)}`)

  await cdp.eval(`(() => { const found = document.querySelector('.editor [aria-label="采购单位"]');
    const node = found.tagName === 'INPUT' ? found : found.querySelector('input');
    node.value = 'ea'; node.dispatchEvent(new Event('input', { bubbles: true }));
    node.dispatchEvent(new Event('change', { bubbles: true })); return true })()`)
  // ⚠️ U18（2026-12-07）：改了还没存下去的这一刻，这一行**一个字都不说**。
  // 那句「改了 N 项，光标离开这一格就会自动保存」撤掉了（人正在打字时讲一件他不用
  // 管的事），而且不许退回去挂着上一次那句「已保存」——一句过时的「已保存」比没有
  // 话说糟，它正好在人以为自己存上了的那一刻骗他。
  findings.dirty_note = await cdp.eval(
    `document.querySelector('.editor > .saved-note')?.innerText.trim() ?? ''`)
  assert(findings.dirty_note === '',
    `改了还没存下去时这一行不该说话：${JSON.stringify(findings.dirty_note)}`)

  // 离开那一格 = 这一格失焦。**没有换行、没有点过任何按钮。**
  await cdp.eval(`(() => { const found = document.querySelector('.editor [aria-label="采购单位"]');
    const node = found.tagName === 'INPUT' ? found : found.querySelector('input');
    node.dispatchEvent(new Event('blur', { bubbles: true })); return true })()`)
  await waitUntil(async () => (await api(`/api/invoices/${balanced}`))
    .lines.some((line) => line.purchase_unit === 'ea'), '这一格失焦之后服务端就存下了它')
  findings.autosaved_unit = (await api(`/api/invoices/${balanced}`))
    .lines.map((line) => line.purchase_unit)
  findings.autosaved_still_on_line = await cdp.eval(
    `!!document.querySelector('.line-wrap.active .editor')`)
  assert(findings.autosaved_still_on_line, '存下去的时候人还在这一行上')

  // ⚠️ 结果照旧要说出来：撤掉的是「正在改」那句过程话，不是「已保存」。
  // 不验这一条的话，一个把 `.saved-note` 整块删掉的实现也能过上面那条。
  // ⚠️ 这里要等一拍：上面那条 waitUntil 问的是**服务端**，而这句话要等 PATCH 的回包
  // 走回组件。直接断言会在「落库了但还没渲染」的那几十毫秒里偶发失败。
  findings.saved_note = await waitUntil(async () => await cdp.eval(
    `(document.querySelector('.editor > .saved-note')?.innerText.trim() ?? '').includes('保存')
       ? document.querySelector('.editor > .saved-note').innerText.trim() : ''`),
    '存下去之后要说一句已保存')

  // 换行本身照旧要能走（最后一格没失焦就要走的那种），顺手留着这一步。
  await cdp.eval(`(() => { const open = document.querySelector('.line-wrap.active');
    const other = [...document.querySelectorAll('.line-wrap')].find((n)=>n!==open);
    if(!other) throw new Error('只有一行，验不了离开'); other.querySelector('.line').click();
    return true })()`)

  // ⚠️ 2026-12-07：「确认此行」**一分钱都不入账**。按钮上写的是「确认此行」
  // （不是「确认此行并入账」），点下去之后采购记录条数**一条都不能多**。
  findings.per_line_button = await cdp.eval(
    `[...document.querySelectorAll('.status-buttons button,.status-buttons uni-button')]
       .map((n)=>n.textContent.trim())`)
  assert(findings.per_line_button.includes('确认此行')
    && !findings.per_line_button.some((text) => text.includes('入账')),
    `逐行按钮不提入账：${JSON.stringify(findings.per_line_button)}`)
  const beforePerLine = (await api('/api/purchases?limit=50')).total
  await cdp.eval(clickByText('确认此行', '.status-buttons button,.status-buttons uni-button'))
  await waitUntil(async () => (await cdp.eval(
    `document.querySelectorAll('.editor').length`)) >= 0, 'per-line confirm settles')
  findings.per_line_books_nothing = {
    before: beforePerLine,
    after: (await api('/api/purchases?limit=50')).total,
    lineStatuses: (await api(`/api/invoices/${balanced}`)).lines.map((line) => line.status)
  }
  assert(findings.per_line_books_nothing.after === beforePerLine,
    `「确认此行」不写采购记录：${JSON.stringify(findings.per_line_books_nothing)}`)
  assert(findings.per_line_books_nothing.lineStatuses.every((status) => status === 'pending'),
    `「确认此行」不改行状态：${JSON.stringify(findings.per_line_books_nothing)}`)

  await cdp.eval(clickByText('入账并完成', '.page-finish button,.page-finish uni-button'))
  await waitUntil(async () => (await cdp.eval('document.body.innerText')).includes('个商品待确认'),
    '食材页')
  findings.intake_summary = await cdp.eval(`document.querySelector('.summary').innerText.trim()`)
  findings.intake_book_button = await cdp.eval(
    `[...document.querySelectorAll('.book button,.book uni-button')].map((n)=>n.innerText.trim())`)
  assert(findings.intake_book_button.some((text) => text.includes('没有可以入库的行')),
    `没挂食材之前入不了库：${JSON.stringify(findings.intake_book_button)}`)

  // 挂一句描述，再看这一页少一条、可入库多一行。
  await api(`/api/invoices/${balanced}/food-item-intake/assign`, json('POST',
    { description_normalized: 'spring roll', food_item_id: known.id }))
  const afterAssign = await api(`/api/invoices/${balanced}/food-item-intake`)
  findings.intake_after_assign = { entries: afterAssign.entries.length,
    ready: afterAssign.ready_line_count, waiting: afterAssign.needs_food_item_line_count }
  assert(afterAssign.entries.length === 2 && afterAssign.ready_line_count === 1,
    `挂上之后：${JSON.stringify(findings.intake_after_assign)}`)

  // ⚠️ 不阻断：入库只带走挂好食材的那一行，其余留在原地、不进价格历史。
  const booked = await api(`/api/invoices/${balanced}/food-item-intake/book`, { method: 'POST' })
  findings.booked = { booked: booked.booked, failed: booked.failed,
    still_waiting: booked.intake.needs_food_item_line_count }
  assert(booked.booked === 1 && booked.intake.needs_food_item_line_count === 2,
    `不阻断：${JSON.stringify(findings.booked)}`)
  const purchases = await api('/api/purchases?limit=50')
  findings.purchase_count = purchases.total
  assert(purchases.total === 1, `只有挂好食材的那一行进了价格历史：${purchases.total}`)

  // 第二张单据写着同一句描述：这一页不再问它。**判据随使用次数单调递减。**
  const repeat = seedInvoice({ amounts: ['60'], total: '60', descriptions: ['Spring Roll'] })
  await api(`/api/invoices/${repeat}/page-numbers/accept`, { method: 'POST' })
  await api(`/api/invoices/${repeat}/lines/${(await api(`/api/invoices/${repeat}`)).lines[0].id}`,
    json('PATCH', { quantity: '1', purchase_unit: 'each', unit_price: '60', purchase_date: '2026-09-21' }))
  findings.repeat_intake = await api(`/api/invoices/${repeat}/food-item-intake`)
  assert(findings.repeat_intake.entries.length === 0 && findings.repeat_intake.ready_line_count === 1,
    `同一句描述第二次不再问：${JSON.stringify(findings.repeat_intake)}`)

  // 单张入口：浏览器真正填完「建一个新食材」的表单，再入库。
  await cdp.eval(`location.href='http://127.0.0.1:${WEB}/?view=review&invoice=${balanced}'`)
  await waitUntil(async () => (await cdp.eval('document.body.innerText')).includes('入账并完成'),
    'return to single invoice')
  await cdp.eval(clickByText('入账并完成', '.page-finish button,.page-finish uni-button'))
  await waitUntil(async () => (await cdp.eval(`document.querySelectorAll('.intake-page .entry button,.intake-page .entry uni-button').length`)) >= 2,
    'first-time entry')
  await cdp.eval(`document.querySelector('.intake-page .entry .browse-button').click()`)
  await waitUntil(async () => (await cdp.eval(`!![...document.querySelectorAll('.picker-dialog .picker-row')]
    .find((row) => row.textContent.includes('Spring Roll'))`)), 'library picker')
  await cdp.eval(`[...document.querySelectorAll('.picker-dialog .picker-row')]
    .find((row) => row.textContent.includes('Spring Roll')).querySelector('button,uni-button').click()`)
  await waitUntil(async () => (await api(`/api/invoices/${balanced}/food-item-intake`)).ready_line_count === 1,
    'library item selected')
  findings.library_choice = await cdp.eval(`document.querySelector('.intake-page .entry .candidate-button.selected')?.textContent.trim()`)
  assert(findings.library_choice?.includes('已选定') && findings.library_choice?.includes('Spring Roll'),
    `食材库选择后保留绿色按钮：${findings.library_choice}`)
  await cdp.eval(`document.querySelector('.intake-page .back-link').click()`)
  await waitUntil(async () => !(await cdp.eval(`!!document.querySelector('.intake-page')`)),
    'leave food page')
  await cdp.eval(clickByText('入账并完成', '.page-finish button,.page-finish uni-button'))
  await waitUntil(async () => (await cdp.eval(`[...document.querySelectorAll('.intake-page .entry')]
    .find((card) => card.textContent.includes('Lychee Jelly'))
    ?.querySelector('.candidate-button.selected')?.textContent.trim()`))?.includes('Spring Roll'),
    'selected choice restored on reopen')
  await cdp.eval(`[...document.querySelectorAll('.intake-page .entry')]
    .find((card) => card.textContent.includes('Lychee Jelly'))
    .querySelector('.candidate-button.selected').click()`)
  await waitUntil(async () => (await api(`/api/invoices/${balanced}/food-item-intake`)).ready_line_count === 0,
    'library choice cancelled')
  findings.library_choice_cancelled = await cdp.eval(`({
    card: [...document.querySelectorAll('.intake-page .entry')]
      .some((card) => card.textContent.includes('Lychee Jelly')),
    selected: !![...document.querySelectorAll('.intake-page .entry')]
      .find((card) => card.textContent.includes('Lychee Jelly'))
      ?.querySelector('.candidate-button.selected')
  })`)
  assert(findings.library_choice_cancelled.card && !findings.library_choice_cancelled.selected,
    `再按一次取消选择但保留卡片：${JSON.stringify(findings.library_choice_cancelled)}`)
  await cdp.eval(`[...document.querySelectorAll('.intake-page .entry')]
    .find((card) => card.textContent.includes('Lychee Jelly'))
    .querySelector('.create-toggle').click()`)
  await waitUntil(async () => (await cdp.eval('document.body.innerText')).includes('请选择分类'),
    'create form')
  // 原件上的单位**对得上单位目录时照样预填**（这一行是 each）。单位目录是异步读的，
  // 所以等它落下来再看。对不上的那一类（「箱」）在脚本最后的 U19 一段里单独验。
  findings.create_form = await waitUntil(async () => {
    const seen = await cdp.eval(`({
      name: document.querySelector('.create-form [aria-label="食材名称"] input')?.value,
      unit: document.querySelector('.create-form .unit-select .select-face')?.textContent.trim()
    })`)
    return seen.unit?.includes('each') ? seen : null
  }, '新建表单预填')
  assert(findings.create_form.name === 'Lychee Jelly',
    `新建表单预填：${JSON.stringify(findings.create_form)}`)

  // ⚠️ 2026-12-07：这摞表单要**看得出是「建一个新食材」那一下的结果**——按钮和表单
  // 在同一个框里（`.create-block.open` 同时装着两者），按钮自己报 `aria-expanded`。
  findings.create_block = await cdp.eval(`(() => {
    const block = document.querySelector('.intake-page .create-block.open');
    const toggle = block && block.querySelector('.create-toggle');
    return { toggleInside: !!toggle, formInside: !!(block && block.querySelector('.create-form')),
      expanded: toggle && toggle.getAttribute('aria-expanded') }
  })()`)
  assert(findings.create_block.toggleInside && findings.create_block.formInside
    && findings.create_block.expanded === 'true',
    `表单要和展开它的按钮在同一个框里：${JSON.stringify(findings.create_block)}`)

  // ⚠️ 2026-12-07：分类菜单**贴着那一格展开，不盖住整屏**。两条都验：不是全屏，
  // 而且就在那一格正下方。只验「不是全屏」的话，一个飘到页脚去的菜单照样能过。
  await cdp.eval(`document.querySelector('.create-form .category-select .select-face').click()`)
  await waitUntil(async () => (await cdp.eval(
    `!!document.querySelector('.create-form .category-select .select-menu')`)), '分类下拉展开')
  findings.category_menu = await cdp.eval(`(() => {
    const menu = document.querySelector('.create-form .category-select .select-menu').getBoundingClientRect();
    const face = document.querySelector('.create-form .category-select .select-face').getBoundingClientRect();
    return { coversScreen: menu.width >= innerWidth * 0.9 && menu.height >= innerHeight * 0.9,
      gapBelowFace: Math.round(menu.top - face.bottom), leftOffset: Math.round(menu.left - face.left) }
  })()`)
  assert(!findings.category_menu.coversScreen
    && Math.abs(findings.category_menu.gapBelowFace) <= 24
    && Math.abs(findings.category_menu.leftOffset) <= 4,
    `分类菜单要贴着那一格展开：${JSON.stringify(findings.category_menu)}`)

  // ⚠️ 2026-12-07：**当场建分类**。没有这一下，碰到现有分类装不下的商品，人要离开
  //    这一页去分类管理里建，回来之后这张表单填的东西全没了。
  //    类型要验到服务端：周报按它把食材和杂货分开统计，默认成食材是会算错的。
  const beforeCategories = (await api('/api/categories')).items.length
  await cdp.eval(clickByText('新建一个分类', '.select-foot button,.select-foot uni-button'))
  await cdp.eval(`(() => { const found = document.querySelector('.new-category [aria-label="新分类名称"]');
    const node = found.tagName === 'INPUT' ? found : found.querySelector('input');
    node.value = '一次性餐具'; node.dispatchEvent(new Event('input', { bubbles: true })); return true })()`)
  await cdp.eval(clickByText('杂货', '.kind-row button,.kind-row uni-button'))
  await cdp.eval(clickByText('建好并选上', '.new-category button,.new-category uni-button'))
  const madeCategory = await waitUntil(async () => (await api('/api/categories')).items
    .find((row) => row.name === '一次性餐具'), '当场建出来的分类')
  findings.inline_category = { kind: madeCategory.kind,
    added: (await api('/api/categories')).items.length - beforeCategories,
    face: await cdp.eval(`document.querySelector('.create-form .category-select .select-face').textContent.trim()`),
    menuClosed: await cdp.eval(`!document.querySelector('.create-form .category-select .select-menu')`) }
  assert(findings.inline_category.kind === 'supplies' && findings.inline_category.added === 1
    && findings.inline_category.face.includes('一次性餐具') && findings.inline_category.menuClosed,
    `当场建的分类要按选的类型存下并直接选上：${JSON.stringify(findings.inline_category)}`)

  // 回到原来那条路：选「未分类」再建食材。
  await cdp.eval(`document.querySelector('.create-form .category-select .select-face').click()`)
  await waitUntil(async () => (await cdp.eval(
    `!!document.querySelector('.create-form .category-select .select-menu')`)), '分类下拉再次展开')
  await cdp.eval(`[...document.querySelectorAll('.create-form .category-select .select-option')]
    .find((n)=>n.textContent.trim().startsWith('未分类')).click()`)
  await waitUntil(async () => (await cdp.eval(
    `document.querySelector('.create-form .category-select .select-face')?.textContent.trim()`))?.includes('未分类'),
    'category selected')
  await cdp.eval(clickByText('新建并使用', '.create-form button,.create-form uni-button'))
  const afterCreate = await waitUntil(async () => {
    const current = await api(`/api/invoices/${balanced}/food-item-intake`)
    return current.ready_line_count === 1 ? current : null
  }, 'new food item assigned')
  findings.created_and_assigned = { ready: afterCreate.ready_line_count,
    waiting: afterCreate.needs_food_item_line_count }
  assert(afterCreate.needs_food_item_line_count === 1, '新建并挂上只带走一条描述')
  const selectedCard = await cdp.eval(`[...document.querySelectorAll('.intake-page .entry')]
    .find((card) => card.textContent.includes('Lychee Jelly'))
    ?.querySelector('.candidate-button.selected')?.textContent.trim()`)
  assert(selectedCard?.includes('已选定') && selectedCard?.includes('Lychee Jelly'),
    `选定后卡片和绿色选中态要留在页面上：${selectedCard}`)
  await cdp.eval(clickByText('入库这 1 行', '.book button,.book uni-button'))
  await waitUntil(async () => (await api('/api/purchases?limit=50')).total === 2,
    'new food item booked')
  findings.single_create_purchases = (await api('/api/purchases?limit=50')).total

  // --- U01a 的整理页一侧 ---------------------------------------------------
  const batch = await api('/api/intake-batches', { method: 'POST' })
  const pdf = path.join(work, 'mixed.pdf')
  runPython(['-c',
    'from pypdf import PdfWriter; import sys; w=PdfWriter(); [w.add_blank_page(width=612,height=792) for _ in range(2)]; w.write(sys.argv[1])',
    pdf])
  const form = new FormData()
  form.append('file', new Blob([fs.readFileSync(pdf)], { type: 'application/pdf' }), 'mixed.pdf')
  await api(`/api/intake-batches/${batch.id}/files`, { method: 'POST', body: form })
  const pages = await waitUntil(async () => {
    const result = await api(`/api/intake-batches/${batch.id}/items`)
    return result.total === 2 ? result.items : null
  }, 'two pages')

  await cdp.eval(`location.href='http://127.0.0.1:${WEB}/?view=organize&batch=${batch.id}'`)
  await waitUntil(async () => (await cdp.eval('document.body.innerText')).includes('待归类'), 'organizer')
  // ⚠️ 等的是**那张卡**，不是「待归类」那几个字：标题先渲染、卡片后到，
  // 只等标题会偶发地在卡片还没出来时就往下走（实跑撞到过一次）。
  await waitUntil(async () => (await cdp.eval(
    `[...document.querySelectorAll('.card')].some((n)=>n.textContent.includes('第 2 页'))`)),
    '第 2 页那张卡')
  await cdp.eval(`(() => { const card=[...document.querySelectorAll('.card')]
    .find((n)=>n.textContent.includes('第 2 页'));
    [...card.querySelectorAll('button,uni-button')].find((b)=>b.textContent.trim()==='更多').click() })()`)
  await cdp.eval(clickByText('这不是进货单', '.overlay button,.overlay uni-button'))
  await waitUntil(async () => (await api(
    `/api/intake-batches/${batch.id}/items?not_purchase=true`)).total === 1, 'page archived')
  findings.board_after_archive = {
    on_board: (await api(`/api/intake-batches/${batch.id}/items`)).total,
    archived: (await api(`/api/intake-batches/${batch.id}/items?not_purchase=true`)).total,
    pending_group: (await api(`/api/intake-batches/${batch.id}/groups?suggested=true`)).groups
      .find((group) => group.purchase_date === null && group.source_name === null)?.item_count,
  }
  assert(findings.board_after_archive.on_board === 1
    && findings.board_after_archive.pending_group === 1,
    `归档的那一页要从板上下来：${JSON.stringify(findings.board_after_archive)}`)

  await waitUntil(async () => (await cdp.eval('document.body.innerText')).includes('不是进货单 · 1 项'),
    `已归档那一折：${await cdp.eval('document.body.innerText')}`)
  // 归档那一下会把这一折展开（否则刚归档的那一张就消失得无影无踪），所以直接点撤销。
  await cdp.eval(clickByText('撤销归档', '.archived button,.archived uni-button'))
  await waitUntil(async () => (await api(`/api/intake-batches/${batch.id}/items`)).total === 2,
    'archive undone on the board')
  findings.board_after_undo = (await api(`/api/intake-batches/${batch.id}/items`)).total

  // 整批入口：上传的两页 → 分组 → 送审 → 人工补齐草稿 → 食材页 → 入库。
  const ungrouped = (await api(`/api/intake-batches/${batch.id}/items`)).items
  await api(`/api/intake-batches/${batch.id}/moves`, json('POST', {
    request_key: 'u03-batch-acceptance', action: 'group',
    items: ungrouped.map((item) => ({ id: item.id, version: item.version })),
    purchase_date: '2026-12-04', source_name: 'Acceptance Market',
  }))
  const grouped = (await api(`/api/intake-batches/${batch.id}/items`)).items
  const sent = await api(`/api/intake-batches/${batch.id}/reviews/selection`, json('POST', {
    items: grouped.map((item) => ({ id: item.id, version: item.version })),
    suggested_group: { purchase_date: '2026-12-04', source_name: 'Acceptance Market' },
  }))
  assert(sent.invoice_ids.length === 2, `两页送审应有两张草稿：${JSON.stringify(sent)}`)
  const [firstDraft, secondDraft] = sent.invoice_ids
  const addBatchLine = (invoiceId, description, amount) => api(`/api/invoices/${invoiceId}/lines`,
    json('POST', { description, quantity: '1', purchase_unit: 'each',
      unit_price: amount, line_amount: amount, purchase_date: '2026-12-04' }))
  await addBatchLine(firstDraft, 'Spring Roll', '60')
  await addBatchLine(secondDraft, 'Batch New Herb', '35')
  await addBatchLine(secondDraft, 'Batch Pending', '23.99')
  const batchIntake = await api(`/api/intake-batches/${batch.id}/food-item-intake`)
  findings.batch_before = { invoices: batchIntake.invoice_ids.length,
    ready: batchIntake.ready_line_count, waiting: batchIntake.needs_food_item_line_count,
    entries: batchIntake.entries.length }
  assert(batchIntake.ready_line_count === 1 && batchIntake.needs_food_item_line_count === 2,
    `整批食材页应包含历史命中和待建：${JSON.stringify(findings.batch_before)}`)

  await cdp.send('Emulation.setDeviceMetricsOverride',
    { width: 390, height: 844, deviceScaleFactor: 1, mobile: true })
  await cdp.eval(`location.href='http://127.0.0.1:${WEB}/?view=organize&batch=${batch.id}'`)
  await waitUntil(async () => (await cdp.eval('document.body.innerText')).includes('入库前确认食材'),
    'batch intake entry on narrow viewport')
  await cdp.eval(clickByText('入库前确认食材'))
  await waitUntil(async () => (await cdp.eval(`document.querySelector('.food-intake-sheet .book-all')?.textContent.trim()`))?.includes('入库这 1 行'),
    'batch food page on narrow viewport')
  findings.narrow = await cdp.eval(`({ width: innerWidth,
    pageWidth: document.documentElement.scrollWidth,
    viewportWidth: document.documentElement.clientWidth,
    sheetVisible: !!document.querySelector('.food-intake-sheet') })`)
  assert(findings.narrow.width === 390 && findings.narrow.sheetVisible,
    `窄屏食材页未打开：${JSON.stringify(findings.narrow)}`)
  await cdp.eval(clickByText('入库这 1 行', '.food-intake-sheet .book button,.food-intake-sheet .book uni-button'))
  await waitUntil(async () => (await api('/api/purchases?limit=50')).total === 3,
    'batch known item booked')
  const stillWaiting = await api(`/api/intake-batches/${batch.id}/food-item-intake`)
  assert(stillWaiting.needs_food_item_line_count === 2 && stillWaiting.ready_line_count === 0,
    '待建食材没有进入价格历史')
  await api(`/api/intake-batches/${batch.id}/food-item-intake/assign`, json('POST',
    { description_normalized: 'batch new herb', food_item_id: known.id }))
  const batchUndone = await api(`/api/intake-batches/${batch.id}/food-item-intake/unassign`,
    json('POST', { description_normalized: 'batch new herb' }))
  assert(batchUndone.ready_line_count === 0 && batchUndone.needs_food_item_line_count === 2,
    '整批入口取消后恢复待确认')
  await api(`/api/intake-batches/${batch.id}/food-item-intake/assign`, json('POST',
    { description_normalized: 'batch new herb', food_item_id: known.id }))
  const batchBooked = await api(`/api/intake-batches/${batch.id}/food-item-intake/book`, { method: 'POST' })
  findings.batch_after = { booked: batchBooked.booked,
    waiting: batchBooked.intake.needs_food_item_line_count,
    purchases: (await api('/api/purchases?limit=50')).total }
  assert(batchBooked.booked === 1 && findings.batch_after.waiting === 1
    && findings.batch_after.purchases === 4,
  `整批入库与待建隔离：${JSON.stringify(findings.batch_after)}`)

  // --- 最后那一下（2026-12-06）：整页一次入账并完成 -------------------------
  //
  // `repeat` 那一张正是**稳定态**：数字全部定稿、食材由历史精确命中，所以这一页上
  // 没有一格要人填。要证的就是导师第 1 条那句话——这时候人只点**一下**。
  // ⚠️ 放在整个脚本最后：它会多写一条采购记录，插在前面会把别的段落里
  //「价格历史里有几条」的绝对数全部顶掉一位。
  await cdp.send('Emulation.clearDeviceMetricsOverride', {})
  await api(`/api/invoices/${repeat}`, json('PATCH', { invoice_date: '2026-09-21' }))
  await cdp.eval(`location.href='http://127.0.0.1:${WEB}/?view=review&invoice=${repeat}'`)
  await waitUntil(async () => (await cdp.eval('document.body.innerText')).includes('全部正确，入账并完成'),
    'one-click confirm')
  // ⚠️ 2026-12-07：主动作在**页面底部那张「完成单据」卡**上，而且整页**只有这一个**。
  // 之前上面还有一个同样的绿按钮，底下那个因为「还有 N 行待核对」永远是灰的——
  // 入账已经不在逐行那一下了，人在任何一行上都没办法把那句话消掉。
  findings.one_click = await cdp.eval(`({
    label: [...document.querySelectorAll('.page-finish button,.page-finish uni-button')]
      .map((n)=>n.textContent.trim()),
    disabled: [...document.querySelectorAll('.page-finish button,.page-finish uni-button')]
      .filter((n)=>n.disabled || n.getAttribute('aria-disabled')==='true').length,
    blockedReason: (document.querySelector('.page-finish .blocked-reason')||{innerText:''}).innerText.trim(),
    secondAction: document.querySelectorAll('.page-confirm button,.page-confirm uni-button').length,
    needsTyping: document.body.innerText.includes('要你自己填'),
    perCell: [...document.querySelectorAll('button,uni-button')]
      .filter((n)=>n.textContent.trim()==='此数据正确').length
  })`)
  assert(findings.one_click.label.length === 1
    && findings.one_click.label[0].includes('（1 行）'),
    `整页只有一个主动作：${JSON.stringify(findings.one_click)}`)
  assert(findings.one_click.disabled === 0,
    `那一下必须按得动，不能是灰的：${JSON.stringify(findings.one_click)}`)
  assert(!findings.one_click.blockedReason.includes('待核对'),
    `不该再写「还有 N 行待核对」：${JSON.stringify(findings.one_click)}`)
  assert(findings.one_click.secondAction === 0,
    `上面那张卡不再提供第二个「完成」：${JSON.stringify(findings.one_click)}`)
  assert(!findings.one_click.needsTyping && findings.one_click.perCell === 0,
    `没有要人填的格子，也没有逐格「此数据正确」：${JSON.stringify(findings.one_click)}`)
  const beforeOneClick = (await api('/api/purchases?limit=50')).total
  await cdp.eval(clickByText('全部正确，入账并完成', '.page-finish button,.page-finish uni-button'))
  const oneClick = await waitUntil(async () => {
    const current = await api(`/api/invoices/${repeat}`)
    return current.status === 'completed' ? current : null
  }, 'one click books and completes')
  findings.one_click.after = { status: oneClick.status,
    lines: oneClick.lines.map((line) => line.status),
    purchases: (await api('/api/purchases?limit=50')).total,
    // ⚠️ 2026-12-07：`repeat` 那一张上**没有**初次入库的商品（同一句描述前面
    // 已经确认过食材），所以整页那一下**一次都不该弹食材页**。原先它照样弹，
    // 只为给人看一句「没有要建的食材」——那是一次白点。
    foodSheets: await cdp.eval(`document.querySelectorAll('.food-intake-sheet').length`) }
  assert(findings.one_click.after.lines.every((status) => status === 'confirmed'),
    `一下把整页入账：${JSON.stringify(findings.one_click.after)}`)
  assert(findings.one_click.after.foodSheets === 0,
    `没有初次入库的商品时食材页不出现：${JSON.stringify(findings.one_click.after)}`)
  assert(findings.one_click.after.purchases === beforeOneClick + 1,
    `那一行进了价格历史：${JSON.stringify(findings.one_click.after)}`)

  // --- 行内算术在**填的时候**就说（2026-12-07）------------------------------
  //
  // ⚠️ 这条算术 2026-12-07 之前就在算（`_released_cells()` 用的是同一个乘法），
  // 只是算不平就 `continue`，结果被丢掉了一半。入账收口到整张单据之后，
  // 那意味着一张单填完了才在 `create_purchase` 里撞上一个 400。
  // ⚠️ 这张纸**没有总额**（手写单的常态），整页对账是 `no_total`——行内这条算术
  // 是这里**唯一**说得出话的东西，这正是它必须自己出声的理由。
  // ⚠️ 放在整个脚本最后，和上面那一段同一个理由：它也会多写一条采购记录。
  const rowOff = seedInvoice({
    amounts: ['78'], quantities: ['4'], prices: ['19'], total: null,
    descriptions: ['Spring Roll'],
  })
  const rowOffLine = (await api(`/api/invoices/${rowOff}`)).lines[0]
  await api(`/api/invoices/${rowOff}/lines/${rowOffLine.id}`, json('PATCH', {
    quantity: '4', unit_price: '19', line_amount: '78',
    purchase_unit: 'each', purchase_date: '2026-09-21',
  }))
  findings.row_check = {
    page: (await api(`/api/invoices/${rowOff}`)).page_check.status,
    line: (await api(`/api/invoices/${rowOff}`)).lines[0].amount_check,
  }
  assert(findings.row_check.page === 'no_total',
    `这张纸上没有总额：${JSON.stringify(findings.row_check)}`)
  assert(findings.row_check.line.status === 'mismatch'
    && findings.row_check.line.expected === '76.00'
    && findings.row_check.line.difference === '-2.00',
    `行内算术要自己说出来：${JSON.stringify(findings.row_check)}`)

  await cdp.eval(`location.href='http://127.0.0.1:${WEB}/?view=review&invoice=${rowOff}'`)
  // ① 合着的那一行上就看得见，不用展开——入账在最后那一下，没人会为了找问题
  //    把每一行都点开一遍。
  await waitUntil(async () => (await cdp.eval(
    `document.body.innerText.includes('数字对不上')`)), '行表上的标记')
  // ② 还没能入账时，**底部那张卡也得是按得动的**——它说「去看第 1 行」，
  //    不是一个灰着的「完成单据」加一句人消不掉的「还有 N 行待核对」。
  findings.row_off_banner = await cdp.eval(`({
    top: (document.querySelector('.page-confirm')||{innerText:''}).innerText.trim(),
    bottom: (document.querySelector('.page-finish')||{innerText:''}).innerText.trim(),
    bottomDisabled: [...document.querySelectorAll('.page-finish button,.page-finish uni-button')]
      .filter((n)=>n.disabled || n.getAttribute('aria-disabled')==='true').length
  })`)
  assert(findings.row_off_banner.top.includes('数量 × 单价 和金额对不上')
    && findings.row_off_banner.top.includes('去看第 1 行'),
    `横幅要说清是哪一种：${JSON.stringify(findings.row_off_banner)}`)
  assert(findings.row_off_banner.bottom.includes('去看第 1 行')
    && !findings.row_off_banner.bottom.includes('待核对')
    && findings.row_off_banner.bottomDisabled === 0,
    `底部那张卡不能是死胡同：${JSON.stringify(findings.row_off_banner)}`)
  await cdp.eval(clickByText('去看第', '.page-finish button,.page-finish uni-button'))
  await waitUntil(async () => (await cdp.eval(
    `document.querySelectorAll('.editor .mismatch').length`)) === 1, '行内那块提示')
  findings.row_off_panel = await cdp.eval(
    `document.querySelector('.editor .mismatch').innerText.trim()`)
  assert(findings.row_off_panel.includes('数量 × 单价 = 76.00')
    && findings.row_off_panel.includes('金额填的是 78.00'),
    `面板要写出两个数：${JSON.stringify(findings.row_off_panel)}`)

  // ②b U16（2026-12-07）：**改完一格就重新算一遍对不对**，不等换行、不等入账。
  // ⚠️ 这一条验的是结论会变，不是面板会消失：先把金额改成算得平的 76（面板该没了、
  // 服务端该说 balanced），再改回纸面上的 78（面板该回来）。只验前一半的话，一个
  // 「把面板藏起来但没重算」的实现照样能过。
  const blurMoney = (label, value) => `(() => {
    const found = document.querySelector('.editor [aria-label="${label}"]');
    const node = found.tagName === 'INPUT' ? found : found.querySelector('input');
    node.value = '${value}'; node.dispatchEvent(new Event('input', { bubbles: true }));
    node.dispatchEvent(new Event('blur', { bubbles: true })); return true })()`
  await cdp.eval(blurMoney('金额', '76'))
  await waitUntil(async () => (await api(`/api/invoices/${rowOff}`))
    .lines[0].amount_check.status === 'balanced', '离开那一格就存下并重算')
  await waitUntil(async () => (await cdp.eval(
    `document.querySelectorAll('.editor .mismatch').length`)) === 0, '算得平了，面板自己没了')
  findings.row_off_recheck = { after_fix: 'balanced' }
  // 改回纸面上写的那个数——下面第 ③ 步要的还是「对不上」。
  await cdp.eval(blurMoney('金额', '78'))
  // 先等服务端重新算成「对不上」，再等界面跟上。分成两步是为了让失败说得清是哪一头：
  // 没存下去（服务端还说 balanced）和存下去了但界面没跟上，是两件完全不同的事。
  findings.row_off_recheck.after_restore = (await waitUntil(async () => {
    const check = (await api(`/api/invoices/${rowOff}`)).lines[0].amount_check
    return check.status === 'mismatch' ? check : null
  }, '改回去之后服务端重新算成对不上')).status
  // ⚠️ 等的是**那个按钮回来**，不是「面板在那儿」：改动还没存下去的时候面板也在，
  // 只是写着「正在重新核对」、按钮收着——这时候点第 ③ 步会点空。
  try {
    await waitUntil(async () => (await cdp.eval(
      `[...document.querySelectorAll('.editor .mismatch button,.editor .mismatch uni-button')]
         .some((n)=>n.textContent.includes('原件上就是这个数'))`)), '改回去又说对不上')
  } catch (error) {
    throw new Error(`${error.message}；当时页面上是：${JSON.stringify(await cdp.eval(
      `({ panel: (document.querySelector('.editor .mismatch')||{innerText:''}).innerText.trim(),
          note: (document.querySelector('.editor .saved-note')||{innerText:''}).innerText.trim(),
          error: (document.querySelector('.editor .error-text')||{innerText:''}).innerText.trim(),
          amount: (document.querySelector('.editor [aria-label="金额"] input')||{value:''}).value })`))
    }；服务端：${JSON.stringify((await api(`/api/invoices/${rowOff}`)).lines[0].amount_check)}`)
  }
  assert(findings.row_off_recheck.after_restore === 'mismatch',
    `改回去要重新算成对不上：${JSON.stringify(findings.row_off_recheck)}`)

  // ③ 人点过「原件上就是这个数」之后，整页那一下才带着 accept 入账。
  //    ⚠️ 闸门仍在服务端：没有那个 flag，`create_purchase` 就是 400。
  const beforeAccept = (await api('/api/purchases?limit=50')).total
  await cdp.eval(clickByText('原件上就是这个数', '.editor .mismatch button,.editor .mismatch uni-button'))
  await waitUntil(async () => (await cdp.eval(
    `document.body.innerText.includes('全部正确，入账并完成')`)), '认了之后整页那一下亮起来')
  await cdp.eval(clickByText('全部正确，入账并完成', '.page-finish button,.page-finish uni-button'))
  const rowOffBooked = await waitUntil(async () => {
    const current = await api('/api/purchases?limit=50')
    return current.total === beforeAccept + 1 ? current : null
  }, 'accepted mismatch books')
  findings.row_off_booked = rowOffBooked.items
    .filter((row) => row.amount_mismatch).map((row) => row.line_amount)
  assert(findings.row_off_booked.includes('78.00'),
    `按纸面金额入账并标成金额异常：${JSON.stringify(findings.row_off_booked)}`)

  // --- U19 + U21：原件写「箱」时，这一格要填得上，那一下要点得动 -------------
  //
  // 2026-12-07 用户实跑撞到的：原件单位是「箱」，表单照抄过来当基础单位，点「新建
  // 并使用」被服务端拒绝，而那句解释被前端的「这句话像不像内部报错」误伤掉，
  // 人只看到一句「暂时无法完成操作」，对着一个怎么点都不动的按钮。
  //
  // ⚠️ **U21 把被拒绝的那条规则本身改掉了**：瓶 / 罐 / 箱这类计件单位现在就是合法的
  // 基础单位（可乐按箱入账不该被要求折成 ml）。所以这一段的三条断言跟着翻了方向
  // ——验的不再是「拦得住、解释得清」，而是**填得上、选得到、点得动**：
  //   ① 服务端直接收下 `base_unit: '箱'`，并归一成 `case`；
  //   ② 表单**预填**上 `case`（不再留空，也不再有那句「箱用不了」的说明）；
  //   ③ 单位目录里**有** case / bottle，而且 `each` / `lb` 照旧在；
  //   ④ 不改这一格直接点「新建并使用」→ **真的成了**，一条红字都不剩。
  // ⚠️ ④ 仍然是最重要的那条：少了它就只是「界面好看了但还是点不动」。
  const packUnit = seedInvoice({
    amounts: ['35'], quantities: ['1'], prices: ['35'], total: '35',
    descriptions: ['响铃卷'],
  })
  const packLine = (await api(`/api/invoices/${packUnit}`)).lines[0]
  await api(`/api/invoices/${packUnit}/lines/${packLine.id}`, json('PATCH', {
    description: '响铃卷', quantity: '1', unit_price: '35', line_amount: '35',
    purchase_unit: '箱', purchase_date: '2026-09-21',
  }))
  // ① 服务端收下「箱」并归一成 `case`。⚠️ 名字和这张单上那个商品**刻意不同**：
  // 同名会被下面那一下当成「已有食材」直接复用，于是 ②③④ 什么都验不到。
  const packAccept = await fetch(`http://127.0.0.1:${API}/api/food-items`, json('POST', {
    name: 'Pack Unit Probe', name_zh: null, specification: null,
    category_id: (await api('/api/categories')).items[0].id, base_unit: '箱',
  }))
  findings.pack_unit_accepted = { status: packAccept.status,
    base_unit: (await packAccept.json()).base_unit ?? '' }
  assert(findings.pack_unit_accepted.status === 201
    && findings.pack_unit_accepted.base_unit === 'case',
    `服务端要收下「箱」并归一成 case：${JSON.stringify(findings.pack_unit_accepted)}`)

  await cdp.eval(`location.href='http://127.0.0.1:${WEB}/?view=review&invoice=${packUnit}'`)
  await waitUntil(async () => (await cdp.eval(
    `document.body.innerText`)).includes('入账并完成'), '回到这张单')
  await cdp.eval(clickByText('入账并完成', '.page-finish button,.page-finish uni-button'))
  await waitUntil(async () => (await cdp.eval(
    `!!document.querySelector('.intake-page .create-toggle')`)), '食材页')
  await cdp.eval(`document.querySelector('.intake-page .create-toggle').click()`)
  await waitUntil(async () => (await cdp.eval(
    `!!document.querySelector('.create-form .unit-select .select-face')`)), '新建食材表单')
  // ② ⚠️ 等的是**那一格填上了**：这一格一开始是空的（`openCreate` 先清空，单位目录
  // 回来之后才按别名把原件上的「箱」归到 `case`），所以不能拿「空着」或「有没有那句
  // 说明」当条件——第一次轮询就过了，验不到任何东西。
  findings.pack_unit_form = await waitUntil(async () => {
    const face = await cdp.eval(
      `document.querySelector('.create-form .unit-select .select-face').textContent.trim()`)
    return face.includes('case') ? { face, hint: await cdp.eval(
      `document.querySelector('.create-form .unit-select .unit-hint')?.innerText.trim() ?? ''`) } : null
  }, '原件上的「箱」预填成 case')
  // 填上了就不该再有那句「这个写法认不出来」——它只留给真正认不出来的写法。
  assert(findings.pack_unit_form.hint === '',
    `「箱」既然填得上，就不该再解释它为什么填不上：${JSON.stringify(findings.pack_unit_form)}`)

  await cdp.eval(`document.querySelector('.create-form .unit-select .select-face').click()`)
  await waitUntil(async () => (await cdp.eval(
    `!!document.querySelector('.create-form .unit-select .select-menu')`)), '单位目录展开')
  findings.unit_options = await cdp.eval(
    `[...document.querySelectorAll('.create-form .unit-select .select-option')]
       .map((n)=>n.textContent.trim())`)
  // ③ 计量单位和计件单位**都要在**：少了前者是回归，少了后者就是 U21 没落地
  // ——后端认了「箱」而界面上选不到，等于什么都没改。
  assert(findings.unit_options.includes('each') && findings.unit_options.includes('lb')
    && findings.unit_options.includes('case') && findings.unit_options.includes('bottle'),
    `单位目录要同时有计量单位和计件单位：${JSON.stringify(findings.unit_options)}`)

  await cdp.eval(`document.querySelector('.create-form .unit-select .select-face').click()`)
  await cdp.eval(`document.querySelector('.create-form .category-select .select-face').click()`)
  await waitUntil(async () => (await cdp.eval(
    `!!document.querySelector('.create-form .category-select .select-menu')`)), '分类展开')
  await cdp.eval(`document.querySelector('.create-form .category-select .select-option').click()`)
  await cdp.eval(clickByText('新建并使用', '.create-form button,.create-form uni-button'))
  // ④ **不改那一格**（就用预填的 `case`）点下去，这一下真的成了：不再是一句
  // 「暂时无法完成操作」，也不用人先去想一箱折合多少。
  findings.pack_unit_created = await waitUntil(async () => {
    const current = await api(`/api/invoices/${packUnit}/food-item-intake`)
    return current.ready_line_count === 1 ? {
      ready: current.ready_line_count,
      error: await cdp.eval(
        `document.querySelector('.intake-page .field-error')?.textContent.trim() ?? ''`)
    } : null
  }, '按目录选了单位之后新建成功')
  assert(findings.pack_unit_created.error === '',
    `建成了就不该还挂着一条红字：${JSON.stringify(findings.pack_unit_created)}`)

  // --- U20：「新建并使用」失败时，话要落在那个按钮旁边 ---------------------
  //
  // 2026-12-07 用户实跑：一张单上两个新商品，两个都填了，结果只入库了一项。
  // 原因是这一下的错误只写在**页顶**，而表单展开之后按钮在屏幕中间、页顶早滚出了
  // 视口（实测错误框 top = -87，按钮 top = 611）——人点下去什么都没看见，表单还开着、
  // 字也还在，他当成建好了，接着去点「入库这 N 行」，只进去了另一条。
  await cdp.eval(`document.querySelector('.intake-page .create-toggle').click()`)
  await waitUntil(async () => (await cdp.eval(
    `!!document.querySelector('.create-form .unit-select .select-face')`)), '表单重新展开')
  await cdp.eval(clickByText('新建并使用', '.create-form button,.create-form uni-button'))
  findings.create_error_near_button = await waitUntil(async () => await cdp.eval(`(() => {
    const error = document.querySelector('.create-form .field-error')
    if (!error) return null
    const button = [...document.querySelectorAll('.create-form button,.create-form uni-button')]
      .find((node) => node.textContent.includes('新建并使用'))
    const box = error.getBoundingClientRect()
    return { message: error.textContent.trim(),
      visible: box.bottom > 0 && box.top < window.innerHeight,
      belowButton: box.top >= button.getBoundingClientRect().top }
  })()`), '失败的那一下要在按钮旁边说话')
  assert(findings.create_error_near_button.visible
    && findings.create_error_near_button.belowButton,
    `错误要落在「新建并使用」旁边：${JSON.stringify(findings.create_error_near_button)}`)
  // ⚠️ 顺带钉住「它不再只写在页顶」：页顶那一条是给 assign / book 用的，这一下不该
  // 污染它——不验这条的话，一个两边都写的实现照样能过上面那条，而人会看见两遍。
  findings.create_error_not_at_top = await cdp.eval(
    `document.querySelector('.intake-page > .field-error')?.textContent.trim() ?? ''`)
  assert(findings.create_error_not_at_top === '',
    `页顶不该跟着再说一遍：${JSON.stringify(findings.create_error_not_at_top)}`)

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
