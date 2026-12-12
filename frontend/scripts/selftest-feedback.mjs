// F1–F11 mobile acceptance: real built UI, an in-memory HTTP contract double.
// No backend, real account, model, or external host. Persistence and background
// scheduling remain backend-test responsibilities.
// Run: node frontend/scripts/selftest-feedback.mjs
import assert from 'node:assert/strict'
import { createServer } from 'node:http'
import { existsSync } from 'node:fs'
import { mkdir, mkdtemp, readFile, rm, writeFile } from 'node:fs/promises'
import { basename, extname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const repo = resolve(fileURLToPath(new URL('../..', import.meta.url)))
const frontend = join(repo, 'frontend')
for (const name of ['MNEMOX_E2E_BASE_URL', 'MNEMOX_CORE_E2E_BASE_URL', 'MNEMOX_FEEDBACK_BASE_URL']) {
  if (process.env[name]) throw new Error('This runner accepts no existing application URL: ' + name)
}
process.env.PLAYWRIGHT_BROWSERS_PATH ||= join(repo, 'output/playwright-browsers')
process.env.GOMAXPROCS ||= '1'
process.env.RAYON_NUM_THREADS ||= '1'
const { chromium } = await import('playwright')
const { build } = await import('vite')
await mkdir(join(repo, 'output/feedback-browser'), { recursive: true })
const artifacts = await mkdtemp(join(repo, 'output/feedback-browser/run-'))
const harnessDir = await mkdtemp(join(frontend, '.feedback-selftest-'))
const buildDir = join(artifacts, 'build')
let browser, server
const results = [], failures = []
// Optional exact case selection is for focused reruns, e.g. en-US:review,zh-CN:quiz.
const selectedCases = new Set((process.env.MNEMOX_FEEDBACK_CASES || '').split(',').map(x => x.trim()).filter(Boolean))
const mime = { '.html': 'text/html', '.js': 'text/javascript', '.css': 'text/css', '.json': 'application/json',
  '.png': 'image/png', '.svg': 'image/svg+xml', '.woff2': 'font/woff2' }

function fixture(locale) {
  const en = locale === 'en-US', now = new Date().toISOString(), title = en ? 'Vectors' : '向量'
  const task = { id: 101, user_id: 91001, title, task_type: 'learn', goal_id: null,
    chapter_id: 11, chapter_title: title, material_id: 1, material_title: title,
    status: 'in_progress', sync_version: 1, created_at: now, updated_at: now }
  const session = { id: 501, task_id: 101, chapter_id: 11, started_at: now, session_type: 'new_learning' }
  const review = { task_id: 301, item_type: 'question', item_id: 401, content: en ? 'How do you compute a dot product?' : '如何计算点积？',
    chapter_title: title, mastery_status: 'partial', wrong_count: 1, review_count: 0, status: 'pending',
    scheduled_date: now, next_review_at: now }
  const quiz = { id: 201, attempt_id: 'fixture-attempt', chapter_id: 11, study_session_id: null,
    chapter_title: title, status: 'generation_failed', questions: [], answers: {}, score: null,
    error_code: 'upstream_unavailable', wrong_question_ids: {}, next_review_at: null, result: null }
  const progress = { day: now.slice(0, 10), time_zone: 'UTC', focus_minutes: 1, pomodoros: 1,
    reviews: { done: 0, items: 0, remembered: 0 }, evaluations: [{ id: 701, task_title: title, score: 85, verdict: 'Pass' }],
    quizzes: [{ id: 201, chapter_title: title, score: 67 }], mastery_changes: [], tasks_done: 1, tasks_total: 1,
    has_activity: true, due_reviews: 1, tomorrow_reviews: 2, goal_changes: [], streak: 2,
    tomorrow_task: { id: 102, title }, completion_ready: true }
  return { en, title, task, session, review, quiz, progress, requests: [], unexpected: [], evalCalls: 0,
    quizStarts: 0, quizSubmits: 0, reviewCalls: 0, claimCalls: 0, snoozeCalls: 0, undoCalls: 0 }
}

async function installMock(context, state, origin) {
  await context.route('**/*', async route => {
    const req = route.request(), url = new URL(req.url())
    if (url.origin !== origin) { state.unexpected.push('External ' + req.url()); return route.abort('blockedbyclient') }
    if (!url.pathname.startsWith('/api/') && url.pathname !== '/health') return route.continue()
    const path = url.pathname, method = req.method()
    let body = {}
    try { body = req.postDataJSON() || {} } catch {}
    state.requests.push({ path, method, body })
    const reply = (data, status = 200) => route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(data) })
    const fail = () => reply({ detail: state.en ? 'Temporary model failure. Please retry.' : '模型暂时不可用，请重试。' }, 503)
    if (path === '/api/auth/me') return reply({ id: 91001, username: 'Feedback learner', locale: state.en ? 'en-US' : 'zh-CN' })
    if (path === '/api/study-sessions/start') return reply({ ...state.session, session: state.session, task: state.task })
    if (path === '/api/study-sessions/current') return reply({ session: state.session, task: state.task })
    if (/\/api\/study-sessions\/\d+\/(heartbeat|complete)$/.test(path)) return reply({ ...state.session, task: state.task })
    if (path === '/api/learning/evaluations') return reply({ evaluations: [] })
    if (path === '/api/learning/evaluate-output') {
      state.evalCalls++
      if (state.evalCalls === 1) return fail()
      const pass = state.evalCalls > 2
      if (pass) state.task = { ...state.task, status: 'completed', sync_version: 2 }
      return reply({ id: 700 + state.evalCalls, attempt_id: body.attempt_id, score: pass ? 85 : 72,
        passed: pass, task_completed: pass, verdict: state.en ? (pass ? 'Passed' : 'Almost there') : (pass ? '通过' : '接近通过'),
        strengths: [state.en ? 'The calculation is clear.' : '计算步骤清楚。'], gaps: pass ? [] : [state.en ? 'Explain why the terms are added.' : '补充相加的原因。'],
        next_actions: [state.en ? 'Try three practice questions.' : '做三道练习。'], grounding: 'chapter_text',
        chapter_title: state.title, output_text: body.output_text, rubric: body.rubric,
        task: state.task, day_progress: { done: pass ? 1 : 0, total: 1 }, concepts: [],
        mastery_before: null, mastery_after: null, mastery_reason: 'evidence_insufficient' })
    }
    if (path === '/api/quiz/chapters/11/latest') return reply({ attempt: state.quizStarts > 0 ? state.quiz : null })
    if (path === '/api/quiz/chapters/11/start') {
      state.quizStarts++; state.quiz.attempt_id = body.attempt_id
      if (state.quizStarts === 1) return reply(state.quiz, 503)
      state.quiz.status = 'ready'; state.quiz.error_code = null
      state.quiz.questions = [0, 1, 2].map(index => ({ index, question: state.en ? 'Question ' + (index + 1) + ': explain this vector fact.' : '第' + (index + 1) + '题：解释这个向量结论。' }))
      return reply(state.quiz)
    }
    if (path === '/api/quiz/attempts/201' && method === 'GET') return reply(state.quiz)
    if (path === '/api/quiz/attempts/201/answers') { state.quiz.answers = body.answers; return reply(state.quiz) }
    if (path === '/api/quiz/attempts/201/submit') {
      state.quizSubmits++; state.quiz.answers = body.answers
      if (state.quizSubmits === 1) { state.quiz.status = 'grading_failed'; return reply(state.quiz, 503) }
      state.quiz.status = 'completed'; state.quiz.score = 67; state.quiz.error_code = null
      state.quiz.result = { score: 67, feedback: state.en ? 'Check the final concept again.' : '再检查最后一个概念。',
        items: state.quiz.questions.map((q, index) => ({ ...q, verdict: ['correct', 'partial', 'wrong'][index],
          user_answer: body.answers[String(index)], reference_answer: state.en ? 'Multiply matching coordinates and add.' : '对应分量相乘再相加。',
          explanation: state.en ? 'Keep the coordinate pairs aligned.' : '注意坐标一一对应。', score: [100, 50, 0][index], concept_id: null })),
        mastery_before: null, mastery_after: null, mastery_reason: 'evidence_insufficient',
        mastery: { observed_concepts: 0, total_concepts: 3, confidence: 0, coverage: 0, model_version: 'fixture' }, next_steps: [] }
      return reply(state.quiz)
    }
    if (path === '/api/quiz/attempts/201/wrong-questions') {
      for (const index of body.indexes) state.quiz.wrong_question_ids[String(index)] = 800 + index
      return reply(state.quiz)
    }
    if (path === '/api/review/tasks') return reply([state.review])
    if (path === '/api/review/301/content') return reply({ questions: [], summary: [] })
    if (path === '/api/wrong-questions' || path === '/api/wrong-questions/') return reply([{ id: 401, question_id: 401,
      content: state.review.content, answer: 'Multiply matching coordinates and add.', explanation: 'Coordinate pairs stay aligned.',
      chapter_title: state.title, mastery_status: 'partial', wrong_count: 1, review_count: 0 }])
    if (path === '/api/review/tasks/301/complete') {
      state.reviewCalls++
      if (state.reviewCalls === 1) return fail()
      assert.equal(body.quality, 3)
      return reply({ ...state.review, quality: 3, next_review_at: '2026-11-01T12:00:00Z',
        honest_status: 'self_rated', mastery_status_before: 'not_mastered', mastery_status_after: 'partial' })
    }
    if (path === '/api/learning/day-progress') return reply(state.progress)
    if (path === '/api/learning/day-completion/claim') {
      state.claimCalls++; return reply({ claimed: state.claimCalls === 1, day: state.progress.day,
        progress: state.claimCalls === 1 ? state.progress : null })
    }
    if (path === '/api/learning/review-reminder/snooze') {
      state.snoozeCalls++
      if (state.snoozeCalls === 1) return fail()
      return reply({ scheduled: true, remind_at: '2026-10-15T15:00:00Z', reason: 'scheduled' })
    }
    if (path === '/api/learner-model/evidence/88') {
      state.undoCalls++; return reply({ revoked: true, recorded: false, event_id: 77, evidence_id: 88, verdict: 'partial' })
    }
    if (path === '/api/goals/tasks/101') return reply(state.task)
    if (path === '/api/pomodoro/start') return reply({ id: 601, task_name: 'Vectors', duration: 1, completed: false,
      study_session_id: 501, task_id: 101 })
    if (/^\/api\/pomodoro\/\d+\/complete$/.test(path)) return reply({ id: 601, completed: true, task_id: 101 })
    if (path.startsWith('/api/pomodoro')) return reply(path.endsWith('/stats') ? { today_count: 1, today_minutes: 1 } : [])
    if (path === '/api/coach/preferences') return reply({ timezone: 'UTC', focus_sound_enabled: false, notifications_enabled: false })
    if (path.startsWith('/api/sync/')) return reply({ entities: [], changes: [], results: [], server_time: new Date().toISOString(), has_more: false })
    if (path === '/api/auth/locale' || path === '/api/auth/timezone') return reply({ ok: true })
    state.unexpected.push(method + ' ' + path)
    return reply({ detail: 'Unmocked endpoint: ' + method + ' ' + path }, 501)
  })
}

async function feedbackParts(page, locator = page) {
  for (const part of ['result', 'change', 'next']) {
    const found = locator.locator('[data-feedback="' + part + '"]:visible')
    assert.ok(await found.count(), 'Missing visible data-feedback=' + part)
  }
}
async function mobileAndLanguage(page, locale) {
  const details = await page.evaluate((english) => {
    const root = document.scrollingElement, chinese = []
    const overflow = root.scrollWidth > innerWidth + 2 || [...document.querySelectorAll('[role="dialog"]')].some(el => {
      const box = el.getBoundingClientRect()
      return box.width > 0 && (box.left < -2 || box.right > innerWidth + 2)
    })
    if (!english) return { overflow, chinese }
    const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT)
    while (walker.nextNode()) {
      const node = walker.currentNode, el = node.parentElement
      if (!el || el.closest('script,style,textarea,input,code,pre,[data-user-content],[data-testid="language"]')) continue
      if (!/[\u3400-\u9fff]/.test(node.nodeValue || '')) continue
      const box = el.getBoundingClientRect(), style = getComputedStyle(el)
      if (box.width && box.height && style.visibility !== 'hidden' && style.display !== 'none') chinese.push(node.nodeValue.trim())
    }
    return { overflow, chinese: [...new Set(chinese)] }
  }, locale === 'en-US')
  assert.equal(details.overflow, false, 'Horizontal overflow at 390px')
  if (locale === 'en-US') assert.deepEqual(details.chinese, [], 'Untranslated visible UI: ' + details.chinese.join(' | '))
}
async function screenshot(page, name) {
  await page.screenshot({ path: join(artifacts, name + '.png'), fullPage: true, animations: 'disabled' })
}
async function checkScenario(base, entry, locale, scenario, test) {
  if (selectedCases.size && !selectedCases.has(locale + ':' + scenario)) return
  const context = await browser.newContext({ viewport: { width: 390, height: 844 }, timezoneId: 'UTC', serviceWorkers: 'block' })
  const state = fixture(locale)
  await installMock(context, state, base)
  await context.addInitScript(() => { localStorage.setItem('study_assistant_token', 'isolated-fixture-only') })
  const page = await context.newPage(), errors = []
  page.on('pageerror', error => errors.push(error.message))
  page.setDefaultTimeout(10_000)
  try {
    await page.goto(base + entry + '?scenario=' + scenario + '&locale=' + locale)
    await page.getByTestId('language').waitFor()
    await test(page, state, locale === 'en-US')
    await mobileAndLanguage(page, locale)
    assert.deepEqual(state.unexpected, [], 'Unexpected requests')
    assert.deepEqual(errors, [], 'Uncaught page errors')
    await screenshot(page, locale + '-' + scenario)
    results.push({ locale, scenario, status: 'passed', requests: state.requests })
    console.log('PASS', locale, scenario)
  } catch (error) {
    await screenshot(page, locale + '-' + scenario + '-FAILED').catch(() => {})
    await writeFile(join(artifacts, locale + '-' + scenario + '-FAILED.html'), await page.content())
    failures.push({ locale, scenario, error: error.message, errors, unexpected: state.unexpected })
    results.push({ locale, scenario, status: 'failed', requests: state.requests })
    console.error('FAIL', locale, scenario, error.message)
  } finally {
    await writeFile(join(artifacts, 'partial-results.json'), JSON.stringify({ results, failures }, null, 2))
    await context.close()
  }
}

try {
  await writeFile(join(harnessDir, 'index.html'), '<!doctype html><html><head><meta name="viewport" content="width=device-width,initial-scale=1"><title>Feedback acceptance</title></head><body><div id="root"></div><script type="module" src="./main.tsx"></script></body></html>')
  await writeFile(join(harnessDir, 'main.tsx'), await readFile(join(frontend, 'scripts/feedback-harness.tsx'), 'utf8'))
  await build({ configFile: join(frontend, 'vite.config.ts'), root: frontend, logLevel: 'warn',
    build: { outDir: buildDir, emptyOutDir: true, target: 'esnext', rollupOptions: { input: join(harnessDir, 'index.html') } } })
  const entry = '/' + basename(harnessDir) + '/index.html'
  server = createServer(async (req, res) => {
    const pathname = decodeURIComponent(new URL(req.url, 'http://127.0.0.1').pathname)
    const requested = resolve(buildDir, '.' + pathname)
    if (!requested.startsWith(buildDir + '/')) { res.writeHead(403); res.end(); return }
    try {
      const data = await readFile(requested)
      res.writeHead(200, { 'Content-Type': mime[extname(requested)] || 'application/octet-stream' }); res.end(data)
    } catch { res.writeHead(404); res.end('Not found') }
  })
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve))
  const base = 'http://127.0.0.1:' + server.address().port
  const executablePath = process.env.MNEMOX_FEEDBACK_CHROME_PATH
  if (executablePath && !existsSync(executablePath)) throw new Error('Missing Chromium: ' + executablePath)
  browser = await chromium.launch({ headless: true, ...(executablePath ? { executablePath } : {}),
    args: ['--renderer-process-limit=2', '--num-raster-threads=1', '--disable-gpu', '--no-sandbox'] })
  for (const locale of ['zh-CN', 'en-US']) {
    await checkScenario(base, entry, locale, 'study', async (page, state, en) => {
      await page.getByTestId('study-start').click()
      await page.getByRole('button', { name: en ? 'Done — let me explain' : '学完了，讲给我听' }).click()
      assert.match(await page.getByTestId('location').textContent(), /materials\?id=1&chapter=11&task=101/)
      const answer = 'Multiply matching coordinates, then add the products.'
      await page.locator('#eval-output').fill(answer)
      const evaluate = page.getByRole('button', { name: en ? 'Start evaluation' : '开始评估', exact: true })
      await evaluate.click()
      await page.getByText(en ? 'Temporary model failure. Please retry.' : '模型暂时不可用，请重试。').waitFor()
      assert.equal(await page.locator('#eval-output').inputValue(), answer)
      assert.equal(state.task.status, 'in_progress')
      await evaluate.click()
      await page.locator('[data-feedback="result"]').waitFor()
      await feedbackParts(page, page.getByRole('dialog'))
      assert.match(await page.getByRole('dialog').textContent(), /72/)
      assert.equal(state.task.status, 'in_progress')
      await screenshot(page, locale + '-evaluation-72')
      await page.getByRole('button', { name: en ? 'Edit and evaluate again' : '改一改再评', exact: true }).click()
      assert.equal(await page.locator('#eval-output').inputValue(), answer)
      await evaluate.click()
      await page.locator('[data-feedback="result"]').waitFor()
      assert.match(await page.getByRole('dialog').textContent(), /85/)
      assert.equal(state.task.status, 'completed')
      await feedbackParts(page, page.getByRole('dialog'))
      assert.doesNotMatch(await page.getByRole('dialog').textContent(), /\d+%/, 'One AI score must not become chapter mastery')
      const evalRequests = state.requests.filter(r => r.path.endsWith('/evaluate-output'))
      assert.equal(evalRequests[0].body.attempt_id, evalRequests[1].body.attempt_id, '503 retry preserves attempt identity')
    })
    await checkScenario(base, entry, locale, 'quiz', async (page, state, en) => {
      const retry = page.getByRole('button', { name: en ? 'Retry this attempt' : '重试本次练习', exact: true })
      await retry.click()
      for (let index = 0; index < 3; index++) {
        await page.getByText((index + 1) + ' / 3', { exact: true }).waitFor()
        await page.getByRole('textbox', { name: en ? 'Your answer' : '你的回答' }).fill('Synthetic answer ' + (index + 1))
        if (index === 1) {
          await page.reload()
          // The component resumes at the first unanswered item; the unsaved
          // second answer is restored from the account-scoped local draft.
          await page.getByText('3 / 3', { exact: true }).waitFor()
          await page.getByRole('button', { name: en ? 'Previous' : '上一题', exact: true }).click()
          await page.getByText('2 / 3', { exact: true }).waitFor()
          assert.equal(await page.getByRole('textbox', { name: en ? 'Your answer' : '你的回答' }).inputValue(), 'Synthetic answer 2')
        }
        await page.getByRole('button', { name: index < 2 ? (en ? 'Save and continue' : '保存并继续') : (en ? 'Submit answers' : '提交答案'), exact: true }).click()
      }
      await retry.waitFor()
      assert.deepEqual(Object.values(state.quiz.answers), ['Synthetic answer 1', 'Synthetic answer 2', 'Synthetic answer 3'])
      assert.equal(state.quiz.result, null)
      await screenshot(page, locale + '-quiz-grading-failed')
      await retry.click()
      await page.locator('[data-feedback="result"]').waitFor()
      await feedbackParts(page, page.getByRole('dialog'))
      assert.equal(await page.getByRole('dialog').locator('article').count(), 3)
      assert.doesNotMatch(await page.getByRole('dialog').textContent(), /\d+%/)
      await page.getByRole('button', { name: en ? 'Add all missed answers' : '把错题加入错题本', exact: true }).click()
      await page.getByRole('button', { name: en ? 'Added to wrong questions' : '已加入错题本', exact: true }).first().waitFor()
      assert.deepEqual(Object.keys(state.quiz.wrong_question_ids).sort(), ['1', '2'])
      assert.equal(state.requests.filter(r => r.path.startsWith('/api/review/')).length, 0)
      assert.equal(state.requests.filter(r => r.path.endsWith('/start'))[0].body.attempt_id,
        state.requests.filter(r => r.path.endsWith('/start'))[1].body.attempt_id)
    })
    await checkScenario(base, entry, locale, 'review', async (page, state, en) => {
      await page.getByRole('button', { name: /开始复习|Start review/ }).first().click()
      await page.getByRole('button', { name: /显示答案|Show answer|Reveal answer/ }).first().click()
      const hard = page.getByRole('button', { name: /勉强|Hard/ }).first()
      await hard.click()
      await page.getByText(en ? 'Temporary model failure. Please retry.' : '模型暂时不可用，请重试。').waitFor()
      assert.equal(state.reviewCalls, 1)
      await hard.click()
      await page.locator('[data-feedback="change"]').waitFor()
      await feedbackParts(page)
      await screenshot(page, locale + '-review-next-date')
      await page.getByRole('button', { name: /返回复习列表|Back to review list|Back to reviews/ }).waitFor()
      await feedbackParts(page)
      assert.match(await page.locator('[data-feedback="result"]').textContent(), en ? /Self-rating: recalled 1 of 1/ : /自评：1 项中想起了 1 项/)
      assert.doesNotMatch(await page.locator('[data-feedback="change"]').textContent(), /答对|独立掌握|correct|solved|independently mastered/i)
      const calls = state.requests.filter(r => r.path.endsWith('/complete'))
      assert.equal(calls[0].body.used_hint, false)
      assert.equal(calls[0].body.answer_revealed_before_attempt, true)
      assert.deepEqual(calls[0].body, calls[1].body)
    })
    await checkScenario(base, entry, locale, 'daily', async (page, state, en) => {
      await page.locator('[data-feedback="result"]').waitFor()
      await feedbackParts(page)
      await page.getByTestId('complete-last').click()
      await page.getByRole('dialog').waitFor()
      await feedbackParts(page, page.getByRole('dialog'))
      assert.match(await page.getByRole('dialog').textContent(), en ? /Review 1/ : /复习 1/)
      await screenshot(page, locale + '-day-complete')
      const snooze = page.getByRole('button', { name: /晚点提醒|remind.*later|Remind me later/i })
      await snooze.click()
      await page.getByText(en ? 'Temporary model failure. Please retry.' : '模型暂时不可用，请重试。').waitFor()
      assert.equal(await page.getByRole('dialog').count(), 1)
      await snooze.click()
      await page.getByRole('dialog').waitFor({ state: 'hidden' })
      await page.getByTestId('complete-last').click()
      await page.waitForTimeout(150)
      assert.equal(await page.getByRole('dialog').count(), 0)
      assert.equal(state.claimCalls, 2)
    })
    await checkScenario(base, entry, locale, 'daily-clear', async (page, state, en) => {
      state.progress.due_reviews = 0
      await page.getByTestId('complete-last').click()
      await page.getByRole('dialog').waitFor()
      await feedbackParts(page, page.getByRole('dialog'))
      assert.match(await page.getByRole('dialog').textContent(), en ? /2.*review|review.*2/i : /明天要复习 2/)
      await page.getByRole('button', { name: /今天就到这里|That.s enough for today|Done for today/i }).waitFor()
    })
    await checkScenario(base, entry, locale, 'coach', async (page, state, en) => {
      await feedbackParts(page)
      assert.match(await page.locator('main').textContent(), en ? /Partly correct/ : /部分正确/)
      assert.doesNotMatch(await page.locator('main').textContent(), /\d+%/)
      await page.getByRole('button', { name: en ? 'Undo' : '撤销', exact: true }).click()
      await page.getByText(en ? 'Practice record undone' : '已撤销这次练习记录', { exact: true }).waitFor()
      assert.equal(state.undoCalls, 1)
      await page.getByTestId('language').click()
      await page.getByText(en ? '已撤销这次练习记录' : 'Practice record undone', { exact: true }).waitFor()
      await page.getByTestId('language').click()
    })
    await checkScenario(base, entry, locale, 'focus', async (page, state, en) => {
      await page.clock.install()
      const started = page.waitForResponse(r => r.url().endsWith('/api/pomodoro/start'))
      await page.getByTestId('focus-start').click()
      await started
      await page.clock.fastForward(61_000)
      await page.getByRole('dialog').waitFor()
      await feedbackParts(page, page.getByRole('dialog'))
      assert.match(await page.title(), en ? /Focus done/ : /专注完成/)
      assert.match(await page.getByRole('dialog').textContent(), en ? /1.*min|1-minute/ : /1.*分钟/)
      assert.match(await page.getByRole('dialog').textContent(), /Vectors/)
      assert.equal(state.requests.filter(r => r.path === '/api/pomodoro/start')[0].body.task_id, 101)
      assert.equal(state.task.status, 'in_progress', 'Focus time alone cannot complete the learning task')
      await page.clock.resume()
    })
  }
  await writeFile(join(artifacts, 'results.json'), JSON.stringify({
    selected_cases: [...selectedCases], viewport: { width: 390, height: 844 }, isolation: 'production component build with in-memory API mocks; no backend or model',
    coverage: {
      F1: 'shared study route and real StudyBar -> EvalDialog', F2: '503 retry, 72 revise, 85 complete',
      F3: 'generation/grading recovery, 3 answers, explicit mistakes, no review calls',
      F4: 'quality=3 remembered and next due', F5: 'real timer/ticker natural completion, title and linked task',
      F6: 'insufficient mastery never invents percentages', F7: 'daily progress',
      F8: 'verdict and undo', F9: 'locale switch, English copy, 390px overflow',
      F10: 'claim rendering and rejected duplicate claim', F11: 'snooze failure/retry UI; scanner is backend-tested',
      A08: '503 evaluation/quiz/review with preserved answer and attempt',
    }, results, failures,
  }, null, 2))
  assert.ok(results.length, 'Case selection matched no scenarios')
  if (failures.length) throw new Error(failures.length + ' scenarios failed; see ' + artifacts)
  console.log('FEEDBACK_BROWSER_PASS', results.length, 'scenarios')
} finally {
  await browser?.close().catch(() => {})
  if (server) await new Promise(resolve => server.close(resolve))
  await rm(harnessDir, { recursive: true, force: true })
  console.log('Feedback browser artifacts: ' + artifacts)
}
