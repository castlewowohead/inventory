/**
 * Isolated H5 acceptance for package specification confirmation.
 * Run from the repo root:
 *
 *   npm --prefix frontend run build:h5
 *   node backend/tools/smoke_pack_specs.mjs
 *
 * Real Edge clicks cover catalog creation with Chinese 袋 -> bag, invoice entry
 * in English bag, human confirmation of 500g after 600g, unchanged old price,
 * intake-time creation with CS -> case = 24 bottle, and unknown contents with
 * Chinese 袋. All prices are checked against the actual API after UI actions.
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
  const keep = (data) => { child.logs = (child.logs + String(data)).slice(-100000) }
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

// Packaging acceptance: real H5 controls, real Flask, isolated migrated SQLite.
const setInput = (label, value) => `(() => {
  const node = document.querySelector('uni-input[aria-label=${JSON.stringify(label)}] input');
  if (!node) throw new Error('missing input: ${label}');
  const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
  setter.call(node, ${JSON.stringify(value)});
  node.dispatchEvent(new Event('input', { bubbles: true }));
  node.dispatchEvent(new Event('change', { bubbles: true }));
  node.dispatchEvent(new Event('blur', { bubbles: true }));
  return true;
})()`
const selectValue = (label, value) => `(() => {
  const node = document.querySelector('select[aria-label=${JSON.stringify(label)}]');
  if (!node) throw new Error('missing select: ${label}');
  node.value = ${JSON.stringify(value)};
  node.dispatchEvent(new Event('change', { bubbles: true }));
  return true;
})()`

let server
let cdp
try {
  for (const port of [API, WEB, CDP]) await requireFreePort(port)
  runPython(['-m', 'alembic', 'upgrade', 'head'])
  start(python, ['app.py'], backend)
  await waitUntil(async () => (await fetch(`http://127.0.0.1:${API}/health`)).ok, 'Flask')
  server = staticServer()
  await waitUntil(async () => (await fetch(`http://127.0.0.1:${WEB}/`)).ok, 'H5 server')
  const category = await api('/api/categories', json('POST', { name: 'Packaging Smoke', kind: 'food' }))
  start(edge, ['--headless=new', '--disable-gpu', '--no-first-run', '--remote-allow-origins=*',
    `--remote-debugging-port=${CDP}`, `--user-data-dir=${path.join(work, 'edge')}`,
    '--window-size=1280,900', `http://127.0.0.1:${WEB}/?view=ingredients`])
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

  await waitUntil(async () => (await cdp.eval('document.body.innerText')).includes('新增食材'), 'ingredient list')
  await cdp.eval(clickByText('新增食材'))
  await waitUntil(async () => await cdp.eval(`!!document.querySelector(${JSON.stringify('uni-input[aria-label="英文名"] input')})`), 'ingredient form')
  await cdp.eval(setInput('英文名', 'Browser Sesame Oil'))
  await cdp.eval(clickByText('选择分类'))
  await cdp.eval(clickByText('Packaging Smoke', '.option-list button,.option-list uni-button'))
  await cdp.eval(clickByText('选择基础单位'))
  await cdp.eval(`(() => { const node=[...document.querySelectorAll('.unit-options button,.unit-options uni-button')].find(n=>n.textContent.trim()==='克'); if(!node) throw new Error('no 克 option'); node.click(); return true })()`)
  await cdp.eval(setInput('采购单位', '袋'))
  await waitUntil(async () => (await cdp.eval('document.body.innerText')).includes('发票按 袋 买'), 'Chinese purchase unit displayed')
  await cdp.eval(setInput('每包装内容量', '600'))
  await cdp.eval(selectValue('包装内容单位', 'g'))
  await cdp.eval(clickByText('确认本次规格'))
  assert((await cdp.eval('document.body.innerText')).includes('本次采用：1 袋 = 600 克'), 'confirmed preview')
  await cdp.eval(clickByText('保存食材'))
  const food = await waitUntil(async () => {
    const result = await api('/api/food-items?limit=100')
    return result.items.find(row => row.name === 'Browser Sesame Oil')
  }, 'ingredient saved with pack spec')
  findings.ingredient = { id: food.id, base_unit: food.base_unit,
    visible: await waitUntil(async () => (await cdp.eval('document.body.innerText')).includes('Browser Sesame Oil'),
      'saved ingredient visible') }
  assert(findings.ingredient.visible, 'saved ingredient appears in the real page')
  const preferred = await api(`/api/prices/pack-specs?food_item_id=${food.id}`)
  findings.preferred = preferred.items.map(row => ({ unit: row.purchase_unit, size: row.pack_size, inner: row.pack_unit }))
  assert(preferred.items.some(row => row.purchase_unit === 'bag' && row.pack_size === '600'),
    `ingredient's 600g spec persisted: ${JSON.stringify(preferred)}`)

  const old = await api('/api/purchases', json('POST', {
    food_item_id: food.id, quantity: '7', purchase_unit: 'bag', unit_price: '10',
    line_amount: '70', original_description: 'Browser Sesame Oil',
  }))
  const invoiceId = seedInvoice({ amounts: ['70'], total: '70',
    descriptions: ['Browser Sesame Oil 500g'] })
  await cdp.eval(`location.href='http://127.0.0.1:${WEB}/?view=review&invoice=${invoiceId}'`)
  await waitUntil(async () => (await cdp.eval('document.body.innerText')).includes('Browser Sesame Oil 500g'), 'invoice page')
  await waitUntil(async () => await cdp.eval(`!!document.querySelector(${JSON.stringify('uni-input[aria-label="数量"] input')})`), 'invoice inputs')
  for (const [label, value, field] of [
    ['数量', '7', 'quantity'], ['采购单位', 'bag', 'purchase_unit'], ['单价', '10', 'unit_price']
  ]) {
    await cdp.eval(setInput(label, value))
    await waitUntil(async () => (await api(`/api/invoices/${invoiceId}`)).lines[0][field] !== null,
      `invoice ${field} saved on blur`)
  }
  const filled = (await api(`/api/invoices/${invoiceId}`)).lines[0]
  findings.invoice_filled = { quantity: filled.quantity, unit: filled.purchase_unit,
    unit_price: filled.unit_price, line_amount: filled.line_amount }
  await cdp.eval(setInput('日期 *', '2026-12-07'))
  await waitUntil(async () => (await api(`/api/invoices/${invoiceId}`)).invoice_date === '2026-12-07', 'invoice date saved')
  await cdp.eval(clickByText('全部正确，入账并完成'))
  await waitUntil(async () => (await cdp.eval('document.body.innerText')).includes('入库前：确认食材'), 'food intake page')
  const splitOverlay = await cdp.eval(`(() => {
    const original = document.querySelector('.document-pane')
    const mask = document.querySelector('.food-intake-overlay')
    const zoom = [...original.querySelectorAll('button,uni-button')].find(node => node.textContent.trim() === '放大')
    if (!mask || !zoom) return null
    const paper = original.getBoundingClientRect()
    const shade = mask.getBoundingClientRect()
    const button = zoom.getBoundingClientRect()
    return { beside: shade.left >= paper.right - 1,
      zoomUncovered: zoom.contains(document.elementFromPoint(button.left + button.width / 2, button.top + button.height / 2)),
      formCovered: !!document.elementFromPoint(shade.left + shade.width / 2, shade.top + shade.height / 2)?.closest('.food-intake-overlay') }
  })()`)
  assert(splitOverlay?.beside && splitOverlay.zoomUncovered && splitOverlay.formCovered,
    `intake covers only the form: ${JSON.stringify(splitOverlay)}`)
  const zoomBefore = await cdp.eval(`document.querySelector('.document-pane .toolbar-text').textContent`)
  await cdp.eval(clickByText('放大', '.document-pane button,.document-pane uni-button'))
  assert((await cdp.eval(`document.querySelector('.document-pane .toolbar-text').textContent`)) !== zoomBefore,
    'original zoom remains interactive during pack confirmation')
  findings.original_access = true
  await cdp.send('Emulation.setDeviceMetricsOverride',
    { width: 390, height: 800, deviceScaleFactor: 1, mobile: false })
  await cdp.eval(`window.dispatchEvent(new Event('resize'))`)
  await waitUntil(async () => await cdp.eval(`document.querySelector('.detail-layout')?.classList.contains('narrow')`),
    'narrow review layout')
  await cdp.eval(clickByText('原件', '.panel-tabs button,.panel-tabs uni-button'))
  await waitUntil(async () => await cdp.eval(`getComputedStyle(document.querySelector('.document-pane')).display !== 'none'`),
    'narrow original tab')
  assert(await cdp.eval(`getComputedStyle(document.querySelector('.food-intake-overlay')).display === 'none'`),
    'intake panel hides while reading original on narrow screen')
  await cdp.eval(clickByText('填写', '.panel-tabs button,.panel-tabs uni-button'))
  await waitUntil(async () => await cdp.eval(`getComputedStyle(document.querySelector('.food-intake-overlay')).display !== 'none'`),
    'narrow intake tab')
  await cdp.send('Emulation.clearDeviceMetricsOverride')
  await cdp.eval(`window.dispatchEvent(new Event('resize'))`)
  await cdp.eval(clickByText('Browser Sesame Oil', '.candidates button,.candidates uni-button'))
  await waitUntil(async () => (await cdp.eval('document.body.innerText')).includes('原文候选'), '500g candidate')
  const intakeText = await cdp.eval('document.body.innerText')
  assert(intakeText.includes('现有适用规格：1 袋 = 600 克')
    && intakeText.includes('原文候选：500g'), 'shows existing and unconfirmed candidate')
  findings.candidate_displayed = true
  await cdp.eval(clickByText('确认本次规格'))
  assert((await cdp.eval('document.body.innerText')).includes('本次采用：1 袋 = 500 克'), '500g decision visible')
  await cdp.eval(clickByText('入库这 1 行'))
  await waitUntil(async () => (await cdp.eval('document.body.innerText')).includes('暂时无法完成操作')
    || (await api(`/api/invoices/${invoiceId}`)).lines[0].status === 'confirmed', 'booking response', 5000)
  await waitUntil(async () => (await api(`/api/invoices/${invoiceId}`)).lines[0].status === 'confirmed', 'invoice line booked')
  const booked = (await api(`/api/invoices/${invoiceId}`)).lines[0]
  findings.booked_line = { purchase_id: booked.purchase_id, status: booked.status }
  const priceRows = (await api(`/api/prices/food-items/${food.id}/history`)).items
  findings.prices = priceRows.map(row => ({ purchase_id: row.purchase.id,
    pack_size: row.purchase.pack_size, unit_price: row.purchase.unit_price,
    normalized: row.conversion.normalized_unit_price, status: row.conversion.status }))
  assert(findings.prices.some(row => row.purchase_id === old.id && row.pack_size === '600' && Number(row.normalized) === 0.0167),
    'historical 600g price unchanged')
  assert(findings.prices.some(row => row.purchase_id === findings.booked_line.purchase_id
    && row.pack_size === '500' && Number(row.normalized) === 0.02), 'new 500g price saved')
  findings.price_visible = await waitUntil(async () => (await cdp.eval('document.body.innerText')).includes('0.02/g'), 'normalized price visible')
  assert(findings.price_visible, 'normalized price visible after booking')

  const caseInvoice = seedInvoice({ amounts: ['24'], total: '24', descriptions: ['Browser Cola Case'] })
  await cdp.eval(`location.href='http://127.0.0.1:${WEB}/?view=review&invoice=${caseInvoice}'`)
  await waitUntil(async () => await cdp.eval(`!!document.querySelector(${JSON.stringify('uni-input[aria-label="数量"] input')})`), 'case invoice inputs')
  for (const [label, value, field] of [
    ['数量', '1', 'quantity'], ['采购单位', 'CS', 'purchase_unit'], ['单价', '24', 'unit_price']
  ]) {
    await cdp.eval(setInput(label, value))
    await waitUntil(async () => (await api(`/api/invoices/${caseInvoice}`)).lines[0][field] !== null,
      `case ${field} saved`)
  }
  await cdp.eval(setInput('日期 *', '2026-12-07'))
  await waitUntil(async () => (await api(`/api/invoices/${caseInvoice}`)).invoice_date === '2026-12-07', 'case date saved')
  await cdp.eval(clickByText('全部正确，入账并完成'))
  await waitUntil(async () => (await cdp.eval('document.body.innerText')).includes('入库前：确认食材'), 'case intake')
  await cdp.eval(clickByText('建一个新食材', '.create-block button,.create-block uni-button'))
  await waitUntil(async () => await cdp.eval(`!!document.querySelector(${JSON.stringify('uni-input[aria-label="食材名称"] input')})`), 'case new ingredient form')
  await cdp.eval(setInput('食材名称', 'Browser Cola'))
  await cdp.eval(`document.querySelector('.category-select [aria-label="分类"]').click()`)
  await cdp.eval(clickByText('Packaging Smoke', '.category-select .select-option'))
  await cdp.eval(`document.querySelector('.unit-select [aria-label="基础单位"]').click()`)
  await cdp.eval(`(() => { const node=[...document.querySelectorAll('.unit-select .select-option')].find(n=>n.textContent.trim()==='盒'); if(!node) throw new Error('no 盒 option'); node.click(); return true })()`)
  await waitUntil(async () => (await cdp.eval('document.body.innerText')).includes('比价单位选的是 盒'), 'box base displayed as 盒')
  await cdp.eval(setInput('每包装内容量', '24'))
  await cdp.eval(selectValue('包装内容单位', 'bottle'))
  await cdp.eval(clickByText('确认本次规格'))
  assert((await cdp.eval('document.body.innerText')).includes('内容单位是瓶，比价单位是盒'), 'incompatible units explained')
  await cdp.eval(`document.querySelector('.unit-select [aria-label="基础单位"]').click()`)
  await cdp.eval(`(() => { const node=[...document.querySelectorAll('.unit-select .select-option')].find(n=>n.textContent.trim()==='瓶'); if(!node) throw new Error('no 瓶 option'); node.click(); return true })()`)
  await waitUntil(async () => (await cdp.eval('document.body.innerText')).includes('发票按 CS 买'), 'original CS displayed')
  await waitUntil(async () => (await cdp.eval('document.body.innerText')).includes('比价单位选的是 瓶'), 'bottle base displayed')
  await cdp.eval(setInput('每包装内容量', '24'))
  await cdp.eval(selectValue('包装内容单位', 'bottle'))
  await cdp.eval(clickByText('确认本次规格'))
  assert((await cdp.eval('document.body.innerText')).includes('本次采用：1 CS = 24 瓶'), 'case bottle decision')
  await cdp.eval(clickByText('新建并使用'))
  await waitUntil(async () => (await cdp.eval('document.body.innerText')).includes('入库这 1 行'), 'case item assigned')
  assert(!(await cdp.eval('document.body.innerText')).includes('还需确认的采购包装'),
    'creation choice is not asked again before booking')
  await cdp.eval(clickByText('入库这 1 行'))
  await waitUntil(async () => (await api(`/api/invoices/${caseInvoice}`)).lines[0].status === 'confirmed', 'case booked')
  const caseFood = (await api('/api/food-items?limit=100')).items.find(row => row.name === 'Browser Cola')
  assert(caseFood?.base_unit === 'bottle', 'case ingredient created with bottle base')
  const casePrices = (await api(`/api/prices/food-items/${caseFood.id}/history`)).items
  assert(casePrices[0].purchase.purchase_unit === 'CS' && casePrices[0].purchase.pack_size === '24'
    && casePrices[0].purchase.pack_spec_provenance === 'confirmed'
    && casePrices[0].conversion.normalized_unit_price === '1.00', '1 case = 24 bottles price')
  findings.case_price = { invoice_unit: casePrices[0].purchase.purchase_unit,
    pack_size: casePrices[0].purchase.pack_size,
    normalized: casePrices[0].conversion.normalized_unit_price }

  const unknownInvoice = seedInvoice({ amounts: ['10'], total: '10', descriptions: ['Browser Sesame Oil 450g'] })
  await cdp.eval(`location.href='http://127.0.0.1:${WEB}/?view=review&invoice=${unknownInvoice}'`)
  await waitUntil(async () => await cdp.eval(`!!document.querySelector(${JSON.stringify('uni-input[aria-label="数量"] input')})`), 'unknown invoice inputs')
  for (const [label, value, field] of [
    ['数量', '1', 'quantity'], ['采购单位', '袋', 'purchase_unit'], ['单价', '10', 'unit_price']
  ]) {
    await cdp.eval(setInput(label, value))
    await waitUntil(async () => (await api(`/api/invoices/${unknownInvoice}`)).lines[0][field] !== null,
      `unknown ${field} saved`)
  }
  await cdp.eval(setInput('日期 *', '2026-12-07'))
  await waitUntil(async () => (await api(`/api/invoices/${unknownInvoice}`)).invoice_date === '2026-12-07', 'unknown date saved')
  await cdp.eval(clickByText('全部正确，入账并完成'))
  await waitUntil(async () => (await cdp.eval('document.body.innerText')).includes('入库前：确认食材'), 'unknown intake')
  await cdp.eval(clickByText('Browser Sesame Oil', '.candidates button,.candidates uni-button'))
  await waitUntil(async () => (await cdp.eval('document.body.innerText')).includes('原文候选：450g'), 'unknown candidate')
  await cdp.eval(clickByText('不知道，稍后补'))
  assert((await cdp.eval('document.body.innerText')).includes('本次内容量待补'), 'unknown decision visible')
  await cdp.eval(clickByText('入库这 1 行'))
  await waitUntil(async () => (await api(`/api/invoices/${unknownInvoice}`)).lines[0].status === 'confirmed', 'unknown booked')
  const unknownLine = (await api(`/api/invoices/${unknownInvoice}`)).lines[0]
  const allPrices = (await api(`/api/prices/food-items/${food.id}/history`)).items
  const unknownRow = allPrices.find(row => row.purchase.id === unknownLine.purchase_id)
  assert(unknownRow?.purchase.purchase_unit === '袋' && unknownRow.purchase.unit_price === '10.00'
    && unknownRow.conversion.status === 'pending_pack_spec'
    && unknownRow.conversion.normalized_unit_price === null, 'unknown preserves invoice unit price without inferred gram price')
  findings.unknown = { invoice_unit: unknownRow.purchase.purchase_unit,
    unit_price: unknownRow.purchase.unit_price, normalized: unknownRow.conversion.normalized_unit_price }
  assert(allPrices.find(row => row.purchase.id === old.id)?.conversion.normalized_unit_price === '0.0167',
    'unknown booking and preferred update left historical 600g price intact')

  await cdp.eval(`location.href='http://127.0.0.1:${WEB}/?view=prices&food_item=${food.id}'`)
  await waitUntil(async () => (await cdp.eval('document.body.innerText')).includes('价格历史'), 'price workspace')
  await cdp.eval(clickByText('采购历史', '.price-tabs button,.price-tabs uni-button'))
  await waitUntil(async () => (await cdp.eval('document.body.innerText')).includes('本笔包装内容量待补'), 'unknown price row')
  await cdp.eval(`(() => { const row=[...document.querySelectorAll('.history-row')].find(n=>n.textContent.includes('450g')); if(!row) throw new Error('missing unknown row'); const button=[...row.querySelectorAll('button,uni-button')].find(n=>n.textContent.includes('更正本笔包装规格')); if(!button) throw new Error('missing correction action'); button.click(); return true })()`)
  await waitUntil(async () => (await cdp.eval('document.body.innerText')).includes('原文候选：450g'), 'correction context')
  await cdp.eval(clickByText('确认本次规格', '.correction-form button,.correction-form uni-button'))
  await cdp.eval(setInput('更正原因', 'Checked original label: 450g'))
  await cdp.eval(clickByText('保存本笔更正'))
  await waitUntil(async () => {
    const rows = (await api(`/api/prices/food-items/${food.id}/history`)).items
    return rows.find(row => row.purchase.id === unknownLine.purchase_id)?.conversion.normalized_unit_price === '0.0222'
  }, 'audited correction changes one purchase')
  const correctionAudit = await api(`/api/purchases/${unknownLine.purchase_id}/revisions`)
  assert(correctionAudit.items.some(row => row.action === 'spec_correction'
    && row.reason.includes('450g')), 'correction reason audited')
  assert((await api(`/api/prices/food-items/${food.id}/history`)).items
    .find(row => row.purchase.id === old.id)?.conversion.normalized_unit_price === '0.0167',
    'correcting one purchase leaves old 600g price intact')
  await waitUntil(async () => (await cdp.eval('document.body.innerText')).includes('0.0222'), 'corrected price visible')
  findings.correction = { purchase_id: unknownLine.purchase_id, normalized: '0.0222', audited: true }

  console.log(JSON.stringify(findings, null, 2))
} catch (error) {
  console.error(error.stack || error)
  if (cdp) console.error('PAGE:', await cdp.eval('document.body.innerText').catch(() => '(unavailable)'))
  if (cdp) console.error('INPUTS:', await cdp.eval(`[...document.querySelectorAll('input,uni-input')].map(n=>({tag:n.tagName, label:n.getAttribute('aria-label'),html:n.outerHTML.slice(0,260)}))`).catch(() => '(unavailable)'))
  const log = children[0]?.logs || ''
  console.error('SERVER BOOK LOG:', log.slice(Math.max(0, log.lastIndexOf('POST /api/invoices/1/food-item-intake/book') - 4500), log.lastIndexOf('POST /api/invoices/1/food-item-intake/book') + 500))
  process.exitCode = 1
} finally {
  cdp?.socket.close()
  await new Promise((resolve) => server?.close(resolve) ?? resolve())
  for (const child of children) child.kill()
  await sleep(500)
  for (let attempt = 0; attempt < 5; attempt++) {
    try { fs.rmSync(work, { recursive: true, force: true }); break }
    catch (error) { if (attempt === 4) console.error('Temporary profile cleanup:', error.message); else await sleep(500) }
  }
}
