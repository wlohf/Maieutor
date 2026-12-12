// QA-only real Chromium test: isolated backend + current UI.
// Paid model responses are mocked at /api/chat/send; all other APIs are real.
import assert from 'node:assert/strict'
import { randomBytes } from 'node:crypto'
import { chromium } from 'playwright'

const base = process.env.MNEMOX_QA_BASE_URL || 'http://127.0.0.1:14733'
if (!base.startsWith('http://127.0.0.1:')) throw new Error('Refusing to run browser QA against a non-loopback origin')
const prefix = randomBytes(4).toString('hex')
const secret = 'Release_QA_Strong_Password_27!'
const notes = []
const browserErrors = []

async function register(label) {
  const username = label + prefix
  const email = username + '@example.com'
  const response = await fetch(base + '/api/auth/register', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ username, email, password: secret }),
  })
  const body = await response.text()
  assert.equal(response.status, 200, 'QA registration failed: ' + response.status + ' ' + body.slice(0, 300))
  const user = JSON.parse(body)
  assert.ok(user.id && user.username === username)
  return { username, id: user.id }
}

async function login(page, user) {
  await page.goto(base + '/login', { waitUntil: 'domcontentloaded' })
  await page.locator('#login-username').fill(user.username)
  await page.locator('#login-password').fill(secret)
  await page.locator('form button[type="submit"]').click()
  await page.waitForFunction(() => !location.pathname.startsWith('/login'), { timeout: 16000 })
  const me = await callApi(page, '/api/auth/me')
  assert.equal(me.status, 200, 'Authenticated API unavailable')
  assert.equal(me.json?.id, user.id, 'Wrong authenticated account')
  notes.push('Real browser login, HttpOnly cookie and /api/auth/me: PASS')
}

async function callApi(page, path, init = {}) {
  return page.evaluate(async ({ path, init }) => {
    const response = await fetch(path, {
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      ...init,
    })
    const raw = await response.text()
    let json
    try { json = JSON.parse(raw) } catch { json = raw }
    return { status: response.status, json }
  }, { path, init })
}

function frame(item) {
  return 'data: ' + (item === '[DONE]' ? item : JSON.stringify(item)) + '\n\n'
}

async function waitForText(page, value, timeout = 12000) {
  await page.getByText(value, { exact: false }).first().waitFor({ state: 'visible', timeout })
}

const owner = await register('qaowner')
const outsider = await register('qaother')
console.log('[E2E] Two temporary accounts registered')
const browser = await chromium.launch({ headless: true, channel: 'chromium', args: ['--no-sandbox', '--disable-dev-shm-usage', '--disable-gpu', '--single-process', '--no-zygote', '--renderer-process-limit=1', '--num-raster-threads=1'] })
console.log('[E2E] Chromium launched')
try {
  const ownerPage = await browser.newPage({ viewport: { width: 1440, height: 900 } })
  ownerPage.on('pageerror', error => browserErrors.push('owner: ' + error.message))
  ownerPage.on('response', response => {
    if (response.status() >= 500) browserErrors.push(`${response.status()} ${new URL(response.url()).pathname}`)
  })
  console.log('[E2E] Beginning first browser login')
  await login(ownerPage, owner)
  console.log('[E2E] First login complete')
  const goalTitle = 'QA Tool Calling ' + prefix
  const goal = await callApi(ownerPage, '/api/goals', {
    method: 'POST', body: JSON.stringify({ title: goalTitle, description: 'Synthetic release-test goal' }),
  })
  assert.ok([200, 201].includes(goal.status), 'Goal creation failed: ' + JSON.stringify(goal).slice(0, 450))
  const goalId = goal.json?.id
  assert.ok(goalId > 0, 'Synthetic goal ID missing')

  const yesterday = new Date(Date.now() - 86400_000).toISOString().slice(0, 10)
  const task = await callApi(ownerPage, '/api/goals/' + goalId + '/tasks', {
    method: 'POST', body: JSON.stringify({ title: 'QA missed-day carryover ' + prefix, planned_date: yesterday }),
  })
  assert.ok([200, 201].includes(task.status), 'Task creation failed: ' + JSON.stringify(task).slice(0, 400))
  notes.push('Authenticated goal + dated task written to isolated QA database only: PASS')

  const defaultPolicy = await callApi(ownerPage, '/api/learning/outcomes/goals/' + goalId + '/policy')
  assert.equal(defaultPolicy.status, 200, JSON.stringify(defaultPolicy).slice(0, 200))
  assert.equal(defaultPolicy.json.mode, 'goal_based', 'All new goals must default to goal-based assessment, not interview')
  assert.equal(defaultPolicy.json.auto_schedule, true)
  assert.equal(defaultPolicy.json.daily_remediation_limit, 2)
  const savedPolicy = await callApi(ownerPage, '/api/learning/outcomes/goals/' + goalId + '/policy', {
    method: 'PUT', body: JSON.stringify({
      mode: 'practice', source_material_id: null, daily_remediation_limit: 1,
      auto_schedule: false, retest_delay_days: 3,
    }),
  })
  assert.equal(savedPolicy.status, 200, JSON.stringify(savedPolicy).slice(0, 320))
  assert.equal(savedPolicy.json.daily_remediation_limit, 1)
  assert.equal(savedPolicy.json.mode, 'practice')
  assert.equal(savedPolicy.json.auto_schedule, false)
  const due = await callApi(ownerPage, '/api/learning/outcomes/retests?goal_id=' + goalId)
  assert.equal(due.status, 200)
  assert.deepEqual(due.json.retests, [])
  notes.push('Per-goal assessment defaults, opt-out and one-a-day remediation policy via real API: PASS')

  console.log('[E2E] Checking Today adjustments and practice deep link')
  await ownerPage.goto(base + '/today')
  const card = ownerPage.locator('section[aria-label="今日唯一主行动"]')
  await card.getByRole('button', { name: '调整', exact: true }).click()
  async function adjust(label, param, value) {
    const changed = ownerPage.waitForResponse(response => {
      const url = new URL(response.url())
      return url.pathname === '/api/today/primary-action' && url.searchParams.get(param) === value
    })
    await card.getByRole('button', { name: label, exact: true }).click()
    const response = await changed
    assert.equal(response.status(), 200)
    return response.json()
  }
  const ten = await adjust('只有 10 分钟', 'available_minutes', '10')
  assert.ok(ten.primary_action.estimated_minutes > 0 && ten.primary_action.estimated_minutes <= 10)
  assert.equal(ten.primary_action.estimated_minutes, ten.rolling_brief.estimated_minutes)
  const skip = await adjust('先不复习', 'skip_review_today', 'true')
  assert.equal(skip.adjustment_applied.skip_review_today, true)
  assert.equal(skip.primary_action.route, `/practice/${task.json.id}`)
  await card.getByRole('button', { name: skip.primary_action.cta, exact: true }).click()
  await ownerPage.locator('section[aria-label="任务练习"]').waitFor({ state: 'visible' })
  assert.equal(new URL(ownerPage.url()).pathname, skip.primary_action.route)
  await ownerPage.goto(base + '/plans')
  await ownerPage.locator('section[aria-label="计划编辑区"]').waitFor({ state: 'visible' })
  notes.push('Today time budget, skip review, carried task deep link and plans: PASS')

  console.log('[E2E] Navigating to roadmap')
  await ownerPage.goto(base + '/roadmap', { waitUntil: 'domcontentloaded' })
  const picker = ownerPage.locator('select[aria-label="切换目标或方向"]')
  await picker.waitFor({ state: 'visible' })
  assert.ok((await picker.innerText()).includes(goalTitle))
  await ownerPage.screenshot({ path: '/tmp/mnemox-release-roadmap-desktop.png', fullPage: true })
  notes.push('Roadmap renders in Chromium at 1440x900: PASS')

  await ownerPage.goto(base + '/roadmap?view=goal:' + goalId, { waitUntil: 'domcontentloaded' })
  await ownerPage.getByRole('button', { name: '管理', exact: true }).click()
  await ownerPage.getByText('验收方式', { exact: true }).click()
  const policyPanel = ownerPage.locator('section[aria-label="目标驱动验收"]')
  await policyPanel.waitFor({ state: 'visible', timeout: 14000 })
  await policyPanel.getByText('调整验收规则', { exact: true }).click()
  assert.equal(await policyPanel.getByRole('checkbox').isChecked(), false)
  const savedMode = await policyPanel.getByRole('combobox', { name: /本目标的验收方式/ }).inputValue()
  assert.equal(savedMode, 'practice', 'Roadmap must show goal-specific practice assessment, not a hardcoded interview')
  notes.push('Roadmap UI renders the active goal assessment mode and bounded remediation settings: PASS')

  await ownerPage.setViewportSize({ width: 390, height: 844 })
  await ownerPage.reload()
  await picker.waitFor({ state: 'visible' })
  const mobileMetrics = await ownerPage.evaluate(() => ({
    scrollWidth: document.documentElement.scrollWidth,
    viewportWidth: window.innerWidth,
  }))
  await ownerPage.screenshot({ path: '/tmp/mnemox-release-roadmap-mobile.png', fullPage: true })
  assert.ok(mobileMetrics.scrollWidth <= mobileMetrics.viewportWidth + 32,
    'Unexpected page-wide horizontal overflow: ' + JSON.stringify(mobileMetrics))
  notes.push('Roadmap renders at 390x844 without page-wide overflow: PASS')

  await ownerPage.evaluate(() => localStorage.setItem('mx_locale', 'en-US'))
  await ownerPage.reload()
  await ownerPage.locator('select[aria-label="Choose a goal or direction"]').waitFor({ state: 'visible' })
  await waitForText(ownerPage, 'Route Atlas')
  notes.push('English UI after switching locale: PASS')

  await ownerPage.evaluate(() => localStorage.setItem('mx_locale', 'zh-CN'))
  await ownerPage.setViewportSize({ width: 1440, height: 900 })
  console.log('[E2E] Navigating to coach chat')
  await ownerPage.goto(base + '/', { waitUntil: 'domcontentloaded' })
  await ownerPage.locator('textarea[aria-label="问教练"]').waitFor({ timeout: 15000 })

  let scenario = 'complete'
  let modelCalls = 0
  await ownerPage.route('**/api/chat/send', async route => {
    modelCalls += 1
    const posted = route.request().postDataJSON()
    const run = posted.turn_id
    assert.ok(run, 'Client did not supply durable turn_id')
    const stamp = new Date().toISOString()
    let seq = 0
    const event = (type, payload = {}) => {
      seq += 1
      return { type, run_id: run, seq, event_id: run + ':' + seq, timestamp: stamp, ...payload }
    }
    const frames = [
      event('run_started', { status: 'running' }),
      event('phase_started', { phase: 'tool_execution', status: 'running' }),
      event('tool_call_started', { step_id: 'qa-search-1', call_id: 'qa-search-1', tool: 'search_notes', label: '查询笔记', status: 'running' }),
    ]
    if (scenario === 'complete') {
      frames.push(event('tool_call_finished', { step_id: 'qa-search-1', call_id: 'qa-search-1', tool: 'search_notes',
        status: 'ok', summary: 'Synthetic test note found', duration_ms: 17 }))
      frames.push(event('text_delta', { content: 'QA synthetic reply: Tool Calling requests an external tool.' }))
      frames.push(event('run_completed', { status: 'completed' }))
    } else {
      frames.push(event('text_delta', { content: 'QA interrupted partial reply.' }))
    }
    const body = frames.map(frame).join('') + (scenario === 'complete' ? frame('[DONE]') : '')
    await route.fulfill({ status: 200, contentType: 'text/event-stream; charset=utf-8', body })
  })
  await ownerPage.locator('textarea[aria-label="问教练"]').fill('What is Tool Calling?')
  await ownerPage.getByRole('button', { name: '发送', exact: true }).click()
  await waitForText(ownerPage, 'QA synthetic reply')
  await waitForText(ownerPage, '1/1 步完成')
  await ownerPage.getByText('Agent 执行记录').first().click()
  await waitForText(ownerPage, 'Synthetic test note found')
  assert.equal(modelCalls, 1)
  notes.push('SSE run lifecycle and completed tool timeline in real UI, fake paid model: PASS')
  await ownerPage.screenshot({ path: '/tmp/mnemox-release-stage-e-desktop.png', fullPage: true })

  scenario = 'interrupted'
  await ownerPage.locator('textarea[aria-label="问教练"]').fill('Please explain failure recovery.')
  await ownerPage.getByRole('button', { name: '发送', exact: true }).click()
  await waitForText(ownerPage, 'QA interrupted partial reply')
  await waitForText(ownerPage, '执行已中断')
  assert.equal(modelCalls, 2)
  notes.push('Missing [DONE] stays interrupted rather than falsely completed: PASS')

  let resumeCalls = 0
  await ownerPage.route('**/api/chat/executions/**', async route => {
    const req = route.request()
    if (req.method() === 'GET' && new URL(req.url()).pathname.endsWith('/events')) {
      const sourceRun = new URL(req.url()).pathname.split('/').at(-2)
      await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({
        run_id: sourceRun, replay_mode: 'durable_metadata_only',
        events: [{ run_id: sourceRun, type: 'tool_call_finished', seq: 7,
          event_id: sourceRun + ':7', tool: 'search_notes', status: 'ok', duration_ms: 17 }],
        next_after_seq: 7, has_more: false, can_replay_model_tokens: false,
        can_auto_reexecute_tools: false,
      }) })
      return
    }
    if (req.method() === 'GET') {
      const sourceRun = new URL(req.url()).pathname.split('/').at(-1)
      await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({
        run_id: sourceRun, status: 'interrupted', stop_reason: null,
        updated_at: new Date().toISOString(), recovered_from: 'durable_receipts',
        steps: [{ call_id: 'qa-search-1', tool: 'search_notes', status: 'ok', duration_ms: 17 }],
        can_resume_model: false, can_continue_from_checkpoint: true,
        continuation_requires_confirmation: true, can_auto_reexecute_tools: false,
      }) })
      return
    }
    assert.equal(req.method(), 'POST')
    const posted = req.postDataJSON()
    assert.equal(posted.confirm_new_model_call, true)
    assert.ok(Number.isInteger(posted.conversation_id))
    resumeCalls += 1
    const resumedId = '22222222-2222-4222-8222-222222222222'
    const stamp = new Date().toISOString()
    const output = [
      { type: 'run_started', run_id: resumedId, seq: 1, event_id: resumedId + ':1', timestamp: stamp },
      { type: 'text_delta', run_id: resumedId, seq: 2, event_id: resumedId + ':2', content: 'QA read-only continuation result' },
      { type: 'run_completed', run_id: resumedId, seq: 3, event_id: resumedId + ':3', timestamp: stamp },
    ]
    await route.fulfill({ status: 200, contentType: 'text/event-stream; charset=utf-8',
      body: output.map(frame).join('') + frame('[DONE]') })
  })
  const reviewSaved = ownerPage.getByRole('button', { name: '查看已保存步骤' }).last()
  await reviewSaved.waitFor({ state: 'visible', timeout: 10000 })
  await reviewSaved.click()
  const inspectJournal = ownerPage.getByRole('button', { name: '查看持久化事件' }).last()
  await inspectJournal.waitFor({ state: 'visible', timeout: 10000 })
  assert.equal(resumeCalls, 0)
  await inspectJournal.click()
  await ownerPage.locator('ol[aria-label="持久化执行事件"]').waitFor({ state: 'visible' })
  assert.ok((await ownerPage.locator('ol[aria-label="持久化执行事件"]').innerText()).includes('#7'))
  assert.equal(resumeCalls, 0, 'Reading durable metadata must never call a model or tool')
  notes.push('Durable execution journal is readable without a new model call: PASS')
  const continueButton = ownerPage.getByRole('button', { name: '从检查点继续执行' }).last()
  await continueButton.waitFor({ state: 'visible', timeout: 10000 })
  assert.equal(await continueButton.isDisabled(), true, 'Continuation must require explicit consent')
  assert.equal(resumeCalls, 0)
  await ownerPage.locator('section[aria-label="Agent 执行时间线"] input[type="checkbox"]').last().check()
  await continueButton.click()
  await waitForText(ownerPage, 'QA read-only continuation result')
  assert.equal(resumeCalls, 1, 'User confirmation should start exactly one continuation request')
  notes.push('Agent checkpoint continuation requires opt-in, then starts one read-only SSE request: PASS')

  // Low-thread QA browsers should reuse their sole page rather than opening
  // a second Chromium renderer. This also verifies account switching.
  await ownerPage.evaluate(() => { localStorage.clear(); sessionStorage.clear() })
  // Unload the coach before clearing its cookie: an in-flight refresh could
  // otherwise receive a 401 and race the next account's login navigation.
  await ownerPage.goto('about:blank')
  await ownerPage.context().clearCookies()
  await login(ownerPage, outsider)
  const goalsOther = await callApi(ownerPage, '/api/goals')
  assert.equal(goalsOther.status, 200)
  assert.ok(!JSON.stringify(goalsOther.json).includes(goalTitle), 'Cross-user goal leaked')
  notes.push('Second account cannot see first account goal: PASS')
  const otherPolicy = await callApi(ownerPage, '/api/learning/outcomes/goals/' + goalId + '/policy')
  assert.equal(otherPolicy.status, 404, 'Assessment policy must not leak across accounts')
  notes.push('Goal assessment settings are owner-scoped across browser accounts: PASS')

  assert.equal(browserErrors.length, 0, 'Browser runtime errors: ' + browserErrors.join(' | '))
  console.log('[E2E] PASSED ' + notes.length + ' checks')
  for (const item of notes) console.log('[E2E] ' + item)
} finally {
  await browser.close()
}
