import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { createServer } from 'node:http'
import { cp, mkdir } from 'node:fs/promises'
import { fileURLToPath } from 'node:url'
import { chromium } from './browser/node_modules/playwright-core/index.mjs'

const web = fileURLToPath(new URL('../web/', import.meta.url))
const artifacts = fileURLToPath(new URL('./frontend-smoke/', import.meta.url))
await mkdir(artifacts, { recursive: true })
await cp(`${web}/public`, `${web}/.next/standalone/public`, { recursive: true })
await cp(`${web}/.next/static`, `${web}/.next/standalone/.next/static`, { recursive: true })

// Test upstream transport without touching the application's backend or data.
const calls = []
const upstream = createServer(async (req, res) => {
  calls.push(req.url)
  res.setHeader('Content-Type', 'application/json')
  if (req.url === '/console/api/account/profile' || req.url === '/console/api/refresh-token') {
    res.statusCode = 401
    res.end(JSON.stringify({ code: 'unauthorized', message: 'Not signed in' }))
    return
  }
  if (req.url === '/console/api/system-features') {
    res.end(JSON.stringify({
      sso_enforced_for_signin: false, sso_enforced_for_signin_protocol: '',
      enable_marketplace: true, enable_email_code_login: false, enable_email_password_login: true,
      enable_social_oauth_login: false, is_allow_register: false, is_allow_create_workspace: false,
      is_email_setup: false, license: { status: 'none', expired_at: '' },
      branding: { enabled: false, application_title: '', login_page_logo: '', workspace_logo: '', favicon: '' },
      webapp_auth: { enabled: false, allow_sso: false, sso_config: { protocol: '' }, allow_email_code_login: false, allow_email_password_login: false },
      plugin_installation_permission: { plugin_installation_scope: 'all', restrict_to_marketplace_only: false },
      enable_change_email: true, trial_models: [], enable_trial_app: false, enable_explore_banner: false,
      restricted_settings_tabs: ['provider', 'members', 'data-source', 'api-based-extension'],
    }))
    return
  }
  if (req.url === '/console/api/setup' || req.url === '/console/api/init') {
    res.end(JSON.stringify({ step: 'finished', status: 'finished' }))
    return
  }
  if (req.url === '/api/smoke-stream') {
    res.setHeader('Content-Type', 'text/event-stream')
    res.write('data: first\n\n')
    setTimeout(() => res.end('data: last\n\n'), 1200)
    return
  }
  let size = 0
  for await (const chunk of req) size += chunk.length
  res.setHeader('Set-Cookie', ['access_token=smoke; HttpOnly; Path=/; SameSite=Lax', 'csrf_token=smoke-csrf; Path=/; SameSite=Lax'])
  res.end(JSON.stringify({ url: req.url, method: req.method, cookie: req.headers.cookie, csrf: req.headers['x-csrf-token'], contentType: req.headers['content-type'], size }))
})
await new Promise(resolve => upstream.listen(0, '127.0.0.1', resolve))
const upstreamPort = upstream.address().port
const portProbe = createServer()
await new Promise(resolve => portProbe.listen(0, '127.0.0.1', resolve))
const port = portProbe.address().port
await new Promise(resolve => portProbe.close(resolve))
const app = spawn(process.execPath, ['.next/standalone/server.js'], {
  cwd: web,
  env: { ...process.env, PORT: String(port), HOSTNAME: '127.0.0.1', DIFY_API_URL: `http://127.0.0.1:${upstreamPort}`, NEXT_TELEMETRY_DISABLED: '1' },
  stdio: ['ignore', 'pipe', 'pipe'],
})
let output = ''
app.stdout.on('data', chunk => { output += chunk })
app.stderr.on('data', chunk => { output += chunk })
let browser
const origin = `http://127.0.0.1:${port}`
try {
  let ready = false
  for (let attempt = 0; attempt < 90; attempt++) {
    if (app.exitCode !== null) throw new Error(output)
    try {
      const response = await fetch(`${origin}/console/api/smoke-ready`)
      if (response.ok) { ready = true; break }
    } catch {}
    await new Promise(resolve => setTimeout(resolve, 500))
  }
  assert(ready, output)
  const response = await fetch(`${origin}/console/api/smoke?value=a%20b`, {
    method: 'POST', headers: { cookie: 'access_token=smoke', 'x-csrf-token': 'smoke-csrf', 'content-type': 'application/json' },
    body: JSON.stringify({ value: 'hello' }),
  })
  const echo = await response.json()
  assert.equal(echo.url, '/console/api/smoke?value=a%20b')
  assert.equal(echo.method, 'POST')
  assert.equal(echo.cookie, 'access_token=smoke')
  assert.equal(echo.csrf, 'smoke-csrf')
  assert.equal(response.headers.getSetCookie().length, 2)
  console.log('PASS: POST/query/Cookie/CSRF/Set-Cookie forwarding')

  const upload = new FormData()
  upload.set('file', new Blob([new Uint8Array(12 * 1024 * 1024)]), 'smoke.bin')
  const uploaded = await (await fetch(`${origin}/console/api/files/upload`, { method: 'POST', body: upload })).json()
  assert(uploaded.size > 12 * 1024 * 1024)
  assert(uploaded.contentType.startsWith('multipart/form-data; boundary='))
  assert.equal((await (await fetch(`${origin}/files/smoke`)).json()).url, '/files/smoke')
  console.log('PASS: 12 MiB multipart upload and file URL forwarding')

  const start = Date.now()
  const streamed = await fetch(`${origin}/api/smoke-stream`)
  const reader = streamed.body.getReader()
  const first = await reader.read()
  assert(new TextDecoder().decode(first.value).includes('first'))
  assert(Date.now() - start < 1100, 'SSE first chunk must arrive before completion')
  let rest = ''
  while (true) {
    const { value, done } = await reader.read()
    if (done) break
    rest += new TextDecoder().decode(value)
  }
  assert(rest.includes('last'))
  console.log('PASS: incremental SSE forwarding')

  browser = await chromium.launch({ executablePath: 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe', headless: true })
  const page = await browser.newPage({ viewport: { width: 1365, height: 900 }, locale: 'zh-CN' })
  const pageErrors = []
  page.on('pageerror', error => pageErrors.push(error.message))
  await page.goto(`${origin}/signin`, { waitUntil: 'networkidle' })
  await page.locator('input[type=email]').waitFor()
  await page.locator('input[type=password]').waitFor()
  assert(calls.includes('/console/api/system-features'))
  assert.equal(pageErrors.length, 0, pageErrors.join('\n'))
  await page.screenshot({ path: `${artifacts}/signin-desktop.png`, fullPage: true })
  await page.setViewportSize({ width: 390, height: 844 })
  await page.reload({ waitUntil: 'networkidle' })
  await page.locator('input[type=email]').waitFor()
  await page.screenshot({ path: `${artifacts}/signin-mobile.png`, fullPage: true })
  assert(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth))
  console.log('PASS: original sign-in UI in Edge, desktop/mobile, no JavaScript errors')
} catch (error) {
  console.error(output.slice(-5000))
  throw error
} finally {
  await browser?.close()
  app.kill()
  upstream.closeAllConnections()
  await new Promise(resolve => upstream.close(resolve))
}
