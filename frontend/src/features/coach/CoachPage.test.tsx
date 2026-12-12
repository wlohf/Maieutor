import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, Route, Routes, useLocation, useNavigate } from 'react-router-dom'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { TooltipProvider } from '../../ui'
import { CoachPage } from './CoachPage'

const mocks = vi.hoisted(() => ({
  listConversations: vi.fn(async (): Promise<{ id: number; chapter_id: number; material_id: number }[]> => []),
  sendDraft: vi.fn(async () => true),
  enqueue: vi.fn(() => true),
  steer: vi.fn(async () => true),
  listProjects: vi.fn(async () => [
    {
      id: 7,
      name: '深度学习项目',
      description: '反向传播与优化',
      color: null,
      is_archived: false,
      material_ids: [],
      default_instructions: null,
    },
  ]),
  chatState: {
    messages: [] as Array<any>,
    busy: false,
    writeBusy: false,
    loadingConversation: false,
    streaming: '',
    conversationTitle: '',
    queue: [] as Array<any>,
    queuePaused: false,
    questionSetsAvailable: false,
    writeDraft: null,
    turn: { memories: [], notes: [], web: [], materials: [], process: [], drafts: [] },
  },
  lastComposerProps: null as Record<string, any> | null,
  lastChrome: null as Record<string, any> | null,
  useRightRailObstruction: vi.fn(),
  getCurrentStudySession: vi.fn<() => Promise<any>>(async () => ({ session: null })),
}))

vi.mock('../../app/shell/shellStore', () => ({
  usePageChrome: (chrome: Record<string, any>) => {
    mocks.lastChrome = chrome
  },
  useRightRailObstruction: (active: boolean) => mocks.useRightRailObstruction(active),
  useShell: (sel: (st: any) => unknown) => sel({ openSettings: vi.fn(), openAISettings: vi.fn() }),
}))
vi.mock('../../stores/authStore', () => ({
  useAuthStore: (sel: (st: any) => unknown) => sel({ user: { id: 1, username: 'tester' } }),
}))
vi.mock('../../services/conversationApi', () => ({
  listProjects: mocks.listProjects,
  getProject: vi.fn(async () => null),
  listConversations: mocks.listConversations,
  addProjectMaterial: vi.fn(),
  batchUpdateProjectMaterials: vi.fn(),
  removeProjectMaterial: vi.fn(),
}))
vi.mock('../../services/materialApi', () => ({
  listMaterials: vi.fn(async () => []),
  uploadMaterial: vi.fn(),
}))
vi.mock('../../services/coachApi', () => ({
  getLearningFocus: vi.fn(async () => ({ starter_hooks: [] })),
}))
vi.mock('../../services/studySessionApi', () => ({
  getCurrentStudySession: () => mocks.getCurrentStudySession(),
}))
vi.mock('../../services/sideThreadsApi', () => ({
  createSideThread: vi.fn(),
  relevantParkedThread: vi.fn(async () => null),
}))
vi.mock('./CoachPersona', () => ({
  CoachPersonaGreeting: () => <span>你好</span>,
  CoachPersonaName: () => <span>教练</span>,
}))
vi.mock('./CoachBreakNotice', () => ({ CoachBreakNotice: () => null }))
vi.mock('./CoachDependencyNotice', () => ({ CoachDependencyNotice: () => null }))
vi.mock('./ProjectDialog', () => ({ ProjectDialog: () => null }))
vi.mock('./WriteDraftDialog', () => ({ WriteDraftDialog: () => null }))
vi.mock('./SourceReaderPanel', () => ({
  SourceReaderPanel: ({ onClose }: { onClose: () => void }) => (
    <aside data-mock-reader="true">
      <button type="button" onClick={onClose}>关闭原文</button>
    </aside>
  ),
}))
vi.mock('./ProjectWorkspace', () => ({
  ProjectWorkspace: ({ project, composer }: { project: { name: string }; composer: React.ReactNode }) => (
    <section data-mock-project-workspace={project.name}>
      <h1>{project.name}</h1>
      {composer}
    </section>
  ),
}))
vi.mock('./Composer', async () => {
  const React = await import('react')
  return {
    Composer: React.forwardRef(function MockComposer(props: Record<string, any>, ref: React.ForwardedRef<any>) {
      mocks.lastComposerProps = props
      const [val, setVal] = React.useState('')
      React.useImperativeHandle(ref, () => ({
        fill: (v: string) => setVal(v),
        appendDraft: () => true,
        focus: () => {},
      }))
      return (
        <div data-mock-composer="true" data-placeholder={props.placeholder ?? ''}>
          <textarea
            aria-label="mock-composer-input"
            value={val}
            onChange={e => {
              setVal(e.target.value)
              props.onDraftChange?.(e.target.value.trim().length > 0)
            }}
          />
          <button
            type="button"
            data-mock-submit="true"
            onClick={() => void props.onSubmit({ text: val || '我的回答', images: [], webSearch: true })}
          >
            提交测试消息
          </button>
        </div>
      )
    }),
  }
})
vi.mock('./useChatController', () => ({
  useChatController: () => ({
    ...mocks.chatState,
    send: mocks.sendDraft,
    sendDraft: mocks.sendDraft,
    enqueue: mocks.enqueue,
    steer: mocks.steer,
    steerQueued: vi.fn(),
    promoteQueued: vi.fn(),
    removeQueued: vi.fn(),
    resumeQueue: vi.fn(),
    clearQueue: vi.fn(),
    stop: vi.fn(),
    regenerate: vi.fn(),
    branchAt: vi.fn(),
    editAndResend: vi.fn(),
    refreshConversation: vi.fn(),
    setWriteDraft: vi.fn(),
    cancelWrite: vi.fn(),
    confirmWrite: vi.fn(),
  }),
}))

let host: HTMLDivElement
let root: Root
let client: QueryClient
let navigateFn: ReturnType<typeof useNavigate>
let currentPath: string

function NavCapture() {
  navigateFn = useNavigate()
  currentPath = useLocation().pathname
  return null
}

const settle = () => act(async () => { await new Promise(r => setTimeout(r, 0)) })

async function renderPage(url: string) {
  await act(async () => {
    root.render(
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={[url]}>
          <TooltipProvider>
            <NavCapture />
            <Routes>
              <Route path="/" element={<CoachPage />} />
              <Route path="/conversations/:conversationId" element={<CoachPage />} />
            </Routes>
          </TooltipProvider>
        </MemoryRouter>
      </QueryClientProvider>,
    )
  })
  await settle()
  await settle()
}

beforeEach(() => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  localStorage.clear()
  mocks.sendDraft.mockClear()
  mocks.enqueue.mockClear()
  mocks.steer.mockClear()
  mocks.lastComposerProps = null
  mocks.lastChrome = null
  mocks.useRightRailObstruction.mockReset()
  mocks.getCurrentStudySession.mockReset().mockResolvedValue({ session: null })
  mocks.chatState = {
    messages: [],
    busy: false,
    writeBusy: false,
    loadingConversation: false,
    streaming: '',
    conversationTitle: '',
    queue: [],
    queuePaused: false,
    questionSetsAvailable: false,
    writeDraft: null,
    turn: { memories: [], notes: [], web: [], materials: [], process: [], drafts: [] },
  }
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  host = document.createElement('div')
  document.body.appendChild(host)
  root = createRoot(host)
})

afterEach(async () => {
  await act(async () => root.unmount())
  host.remove()
  client.clear()
  document.querySelectorAll('[data-side-pick-popover]').forEach(n => n.remove())
  vi.restoreAllMocks()
})

it('waits for the chapter lookup before consuming a resume link and never sends a message for the user', async () => {
  let finish!: (rows: {id: number; chapter_id: number; material_id: number}[]) => void
  mocks.listConversations.mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
  await renderPage('/?material_id=20&chapter_id=14')
  await act(async () => finish([{ id: 99, chapter_id: 14, material_id: 20 }]))
  expect(currentPath).toBe('/conversations/99')
  expect(mocks.sendDraft).not.toHaveBeenCalled()
})

it('prioritizes ?probe= over stale localStorage chat_activeProjectId and clears active project', async () => {
  localStorage.setItem('chat_activeProjectId', '7')
  await renderPage('/?probe=%E4%BB%80%E4%B9%88%E6%98%AF%E6%A2%AF%E5%BA%A6%E6%B6%88%E5%A4%B1%EF%BC%9F&context=%E5%8F%8D%E5%90%91%E4%BC%A0%E6%92%AD')

  expect(host.querySelector('[data-mock-project-workspace]')).toBeNull()
  expect(host.querySelector('[aria-label="教练开场微探针"]')).not.toBeNull()
  expect(host.textContent).toContain('什么是梯度消失？')
  expect(localStorage.getItem('chat_activeProjectId')).toBeNull()

  const submitBtn = host.querySelector<HTMLButtonElement>('[data-mock-submit="true"]')!
  await act(async () => { submitBtn.click() })
  expect(mocks.sendDraft).toHaveBeenCalledWith(
    expect.stringContaining('> 教练开场问题：什么是梯度消失？'),
    expect.objectContaining({ projectId: null }),
  )
})

it('clears stale localStorage chat_activeProjectId on ?ask= without explicit project_id and prefills composer', async () => {
  localStorage.setItem('chat_activeProjectId', '7')
  await renderPage('/?ask=%E5%B8%AE%E6%88%91%E6%9F%A5%E7%9C%8B%E4%BB%8A%E5%A4%A9%E8%AE%A1%E5%88%92')

  expect(host.querySelector('[data-mock-project-workspace]')).toBeNull()
  const textarea = host.querySelector<HTMLTextAreaElement>('textarea[aria-label="mock-composer-input"]')!
  expect(textarea.value).toBe('帮我查看今天计划')
})

it('shares quote/draft composerProps and formatOutgoingWithQuote inside ProjectWorkspace', async () => {
  await renderPage('/?project_id=7')
  expect(host.querySelector('[data-mock-project-workspace="深度学习项目"]')).not.toBeNull()

  expect(mocks.lastComposerProps).not.toBeNull()
  expect(Array.isArray(mocks.lastComposerProps?.quotes)).toBe(true)
  expect(typeof mocks.lastComposerProps?.onUpdateQuoteComment).toBe('function')
  expect(typeof mocks.lastComposerProps?.onRemoveQuote).toBe('function')
  expect(typeof mocks.lastComposerProps?.onClearQuotes).toBe('function')
  expect(typeof mocks.lastComposerProps?.onDraftChange).toBe('function')

  const submitBtn = host.querySelector<HTMLButtonElement>('[data-mock-submit="true"]')!
  await act(async () => { submitBtn.click() })
  expect(mocks.sendDraft).toHaveBeenCalledWith(
    '我的回答',
    expect.objectContaining({ projectId: 7 }),
  )
})

it('registers a single document selection listener across multiple CoachTurns and closes popover when SourceReaderPanel opens', async () => {
  const addSpy = vi.spyOn(document, 'addEventListener')
  const rafSpy = vi.spyOn(window, 'requestAnimationFrame').mockImplementation(cb => {
    cb(0)
    return 1
  })
  mocks.chatState.messages = [
    { id: 101, role: 'user', content: '问题一' },
    { id: 102, role: 'assistant', content: '第一轮教练回复正文，包含梯度裁剪概念。' },
    { id: 103, role: 'user', content: '问题二' },
    { id: 104, role: 'assistant', content: '第二轮教练回复正文，包含残差连接结构。' },
    { id: 105, role: 'user', content: '问题三' },
    { id: 106, role: 'assistant', content: '第三轮教练回复正文，包含层归一化机制。' },
  ]

  await renderPage('/conversations/9')

  const mouseupListeners = addSpy.mock.calls.filter(([type]) => type === 'mouseup')
  expect(mouseupListeners).toHaveLength(1)

  const proseBodies = host.querySelectorAll<HTMLElement>('[data-coach-prose-body="true"]')
  expect(proseBodies).toHaveLength(3)

  const textNode = proseBodies[1].querySelector('p')?.firstChild
  expect(textNode).toBeTruthy()
  const fakeRange = {
    startContainer: textNode!,
    endContainer: textNode!,
    cloneRange() { return this },
    toString: () => '残差连接结构',
    getBoundingClientRect: () => ({ top: 200, bottom: 220, left: 100, right: 200, width: 100, height: 20 } as DOMRect),
    getClientRects: () => [] as unknown as DOMRectList,
  } as unknown as Range
  vi.spyOn(window, 'getSelection').mockReturnValue({
    isCollapsed: false,
    rangeCount: 1,
    getRangeAt: () => fakeRange,
    removeAllRanges: vi.fn(),
  } as unknown as Selection)

  await act(async () => {
    document.dispatchEvent(new MouseEvent('mouseup', { bubbles: true }))
  })
  expect(document.body.querySelector('[data-side-pick-popover]')).not.toBeNull()

  // Opening SourceReaderPanel via URL handoff dismisses the floating selection popover
  await act(async () => {
    navigateFn('/conversations/9?material_id=3&reader=1')
  })
  await settle()
  expect(host.querySelector('[data-mock-reader="true"]')).not.toBeNull()
  const popover = document.body.querySelector('[data-side-pick-popover]')
  expect(popover === null || popover.getAttribute('data-state') === 'closing').toBe(true)

  rafSpy.mockRestore()
})

it('removes duplicate canvas readerEdgeTab, registers right-rail obstruction when reader opens, and hides footer hint once messages exist', async () => {
  mocks.getCurrentStudySession.mockResolvedValue({
    session: { id: 42 },
    task: { title: 'Attention 推导' },
    elapsed_seconds: 720,
  })

  await renderPage('/')

  // Duplicate vertical canvas edge tab is removed; source-reader action registers via chrome.railAction
  expect(host.querySelector('button[aria-label="打开精读原文"]')).toBeNull()
  expect(host.querySelector('aside[aria-label="学习进度"]')).toBeNull()
  expect(mocks.lastChrome?.titleActions).toBeTruthy()
  expect(mocks.lastChrome?.railAction).toMatchObject({
    id: 'source-reader',
    label: '对照原文',
    active: false,
  })
  expect(mocks.useRightRailObstruction).toHaveBeenLastCalledWith(false)
  expect(mocks.lastComposerProps?.showFooterHint).toBe(true)

  // Active study session context capsule shows clear label + editorial detach button (not bare ×)
  const statusBanner = host.querySelector('[role="status"]')
  expect(statusBanner?.textContent).toContain('计入「Attention 推导」· 12 分钟')
  const detachBtn = host.querySelector<HTMLButtonElement>('button[aria-label="这次对话不计入这段学习"]')!
  expect(detachBtn).not.toBeNull()
  expect(detachBtn.textContent?.trim()).toBe('暂不计入')
  await act(async () => { detachBtn.click() })
  expect(host.querySelector('[role="status"]')).toBeNull()

  // Opening reader via railAction registers right-rail obstruction for CoachOrb Edge-Peek
  await act(async () => {
    mocks.lastChrome?.railAction.onToggle()
  })
  await settle()
  expect(mocks.lastChrome?.railAction).toMatchObject({
    id: 'source-reader',
    label: '收起原文',
    active: true,
  })
  expect(mocks.useRightRailObstruction).toHaveBeenLastCalledWith(true)

  // Once messages arrive, composer footer hint quietly hides
  mocks.chatState.messages = [
    { id: 201, role: 'user', content: '你好' },
    { id: 202, role: 'assistant', content: '欢迎回来' },
  ]
  await renderPage('/conversations/12')
  expect(mocks.lastComposerProps?.showFooterHint).toBe(false)
})

it('supports customizable chat column width with drag resize, persistence, and reset', async () => {
  localStorage.setItem('mx_chat_column_width_px', '960')
  await renderPage('/')

  const rootEl = host.firstElementChild as HTMLElement
  expect(rootEl.style.getPropertyValue('--mx-chat-width')).toBe('960px')
  expect(rootEl.style.getPropertyValue('--mx-chat-composer-width')).toBe('928px')
  expect(typeof mocks.lastComposerProps?.onStartResizeWidth).toBe('function')
  expect(typeof mocks.lastComposerProps?.onResetWidth).toBe('function')

  // Simulate dragging right edge outward by +60px (centered column expands by +120px -> 1080px)
  await act(async () => {
    mocks.lastComposerProps!.onStartResizeWidth('right', 500)
    window.dispatchEvent(new MouseEvent('mousemove', { clientX: 560 }))
    window.dispatchEvent(new MouseEvent('mouseup', { clientX: 560 }))
  })
  await settle()
  expect(localStorage.getItem('mx_chat_column_width_px')).toBe('1080')
  expect(rootEl.style.getPropertyValue('--mx-chat-width')).toBe('1080px')

  // Double-click / reset restores default 768px
  await act(async () => {
    mocks.lastComposerProps!.onResetWidth()
  })
  await settle()
  expect(localStorage.getItem('mx_chat_column_width_px')).toBe('768')
  expect(rootEl.style.getPropertyValue('--mx-chat-width')).toBe('768px')
})
