import { act, createRef } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { TooltipProvider } from '@radix-ui/react-tooltip'
import { beforeEach, afterEach, expect, it, vi } from 'vitest'
import { Composer, type ComposerHandle } from './Composer'

const skills=vi.hoisted(()=>({getChatSkills:vi.fn()}))
const ai=vi.hoisted(()=>({getAllProviders:vi.fn(),AI_PROVIDERS_UPDATED_EVENT:'ai-providers-updated'}))
vi.mock('../../services/chatSkillsApi',()=>skills)
vi.mock('../../services/aiSettingsApi',()=>ai)
const catalog={items:[
  {id:'roadmap',command:'/roadmap',name:'路线规划',description:'规划路线',enabled:true},
  {id:'custom:7',command:'/interview',name:'模拟面试',description:'逐题问答',enabled:true},
  {id:'custom:8',command:'/disabled',name:'已停用',description:'不可调用',enabled:false},
],max_custom:30}
let root:Root
let host:HTMLDivElement
let queryClient:QueryClient
let composer: ReturnType<typeof createRef<ComposerHandle>>
const onSubmit=vi.fn().mockResolvedValue(true)
beforeEach(()=>{
  Object.assign(globalThis,{IS_REACT_ACT_ENVIRONMENT:true})
  skills.getChatSkills.mockReset().mockResolvedValue(catalog)
  ai.getAllProviders.mockReset().mockResolvedValue([])
  onSubmit.mockReset().mockResolvedValue(true)
  host=document.createElement('div');document.body.appendChild(host)
  root=createRoot(host)
  composer=createRef<ComposerHandle>()
  queryClient=new QueryClient({defaultOptions:{queries:{retry:false}}})
})
afterEach(async()=>{
  await act(async()=>root.unmount());host.remove();queryClient.clear()
  for (const k of Object.keys(localStorage)) {
    if (k.startsWith('mx_composer_draft:')) localStorage.removeItem(k)
  }
})
async function render(conversationId = 1){
  await act(async()=>root.render(<QueryClientProvider client={queryClient}><TooltipProvider><Composer
    ref={composer} busy={false} streaming={false} onSubmit={onSubmit} onStop={vi.fn()} conversationId={conversationId}/></TooltipProvider></QueryClientProvider>))
  await act(async()=>{await new Promise(resolve=>setTimeout(resolve,30))})
}
async function type(value:string){
  const el=host.querySelector<HTMLTextAreaElement>('textarea')!
  await act(async()=>{
    Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype,'value')?.set?.call(el,value)
    el.dispatchEvent(new Event('input',{bubbles:true}))
    el.dispatchEvent(new Event('change',{bubbles:true}))
  })
}
it('slash picker lists active custom Skills but not disabled commands',async()=>{
  await render()
  await type('/')
  expect(host.textContent).toContain('/interview')
  expect(host.textContent).toContain('/roadmap')
  expect(host.textContent).not.toContain('/disabled')
})
it('invoking a custom Skill sends its owner-scoped stable ID to chat, not its prompt text',async()=>{
  await render()
  await type('/')
  const choose=[...host.querySelectorAll<HTMLButtonElement>('button')].find(b=>b.textContent?.includes('/interview'))!
  expect(choose).toBeTruthy()
  await act(async()=>choose.click())
  expect(host.textContent).toContain('已启用 /interview')
  const send=host.querySelector<HTMLButtonElement>('button[aria-label="发送"]')!
  expect(send.disabled).toBe(false)
  await act(async()=>{send.click();await new Promise(r=>setTimeout(r,25))})
  expect(onSubmit).toHaveBeenCalledWith(expect.objectContaining({
    skillId:'custom:7',
    text:'请帮我开始规划。',
  }))
})

async function key(key: string, options: KeyboardEventInit = {}) {
  await act(async () => {
    host.querySelector('textarea')!.dispatchEvent(new KeyboardEvent('keydown', { key, bubbles: true, cancelable: true, ...options }))
  })
}

it('navigates the picker, blocks composing Enter and sends the selected Skill once', async () => {
  await render()
  await type('/')
  await key('ArrowDown')
  await key('Enter', { isComposing: true })
  expect(host.querySelector('button[data-active]')?.textContent).toContain('/interview')
  expect(onSubmit).not.toHaveBeenCalled()
  await key('Enter')
  expect(host.textContent).toContain('已启用 /interview')
  expect(onSubmit).not.toHaveBeenCalled()
  await type('说说异常处理')
  await key('Enter', { shiftKey: true })
  expect(onSubmit).not.toHaveBeenCalled()
  await key('Enter')
  expect(onSubmit).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ skillId: 'custom:7', text: '说说异常处理' }))
})

it('dismisses the picker with Escape without changing the query', async () => {
  await render()
  await type('/ro')
  await key('Escape')
  expect(host.querySelector('[aria-label="选择聊天 Skill"]')).toBeNull()
  expect(host.querySelector('textarea')?.value).toBe('/ro')
  expect(onSubmit).not.toHaveBeenCalled()
})

it('appends once, supports undo and retains manual text after a failed send', async () => {
  await render()
  await type('我的草稿')
  await act(async () => {
    expect(composer.current?.appendDraft('Q1\n我的回答', 'source')).toBe(true)
    expect(composer.current?.appendDraft('Q1\n我的回答', 'source')).toBe(false)
  })
  const input = host.querySelector('textarea')!
  expect(input.value).toBe('我的草稿\n\nQ1\n我的回答')
  expect(document.activeElement).toBe(input)
  await key('z', { ctrlKey: true })
  expect(input.value).toBe('我的草稿')
  onSubmit.mockResolvedValueOnce(false)
  await key('Enter')
  expect(input.value).toBe('我的草稿')
  await render(2)
  expect(input.value).toBe('')
  await render(1)
  expect(input.value).toBe('我的草稿')
  localStorage.removeItem('mx_composer_draft:anon:main:c1')
})


it('exposes the liquid reasoning effort slider in the model popover and submits the chosen level', async () => {
  const previous = localStorage.getItem('mx_chat_depth_level')
  try {
    localStorage.setItem('mx_chat_depth_level', '2')
    await render()
    const trigger = host.querySelector<HTMLButtonElement>('button[aria-label^="聊天模型"]')!
    expect(trigger.getAttribute('aria-label')).toBe('聊天模型：自动选择模型 · 思考强度：深入')
    expect(trigger.textContent).toContain('自动选择模型')
    expect(trigger.textContent).toContain('high')
    await act(async () => { trigger.click() })
    expect(document.body.textContent).toContain('思考强度')
    expect(document.body.textContent).not.toContain('展示预览')
    const xhighStop = Array.from(document.body.querySelectorAll<HTMLButtonElement>('button')).find(
      btn => btn.textContent?.trim() === 'xhigh',
    )!
    expect(xhighStop).toBeTruthy()
    await act(async () => { xhighStop.click() })
    expect(localStorage.getItem('mx_chat_depth_level')).toBe('3')
    expect(trigger.textContent).toContain('xhigh')
    const maxStop = Array.from(document.body.querySelectorAll<HTMLButtonElement>('button')).find(
      btn => btn.textContent?.trim() === 'max',
    )!
    expect(maxStop).toBeTruthy()
    await act(async () => { maxStop.click() })
    expect(localStorage.getItem('mx_chat_depth_level')).toBe('4')
    expect(trigger.textContent).toContain('max')
    await type('解释贝叶斯定理')
    await act(async () => host.querySelector<HTMLButtonElement>('button[aria-label="发送"]')!.click())
    expect(onSubmit).toHaveBeenCalled()
    expect(onSubmit.mock.calls[0][0].text).toBe('解释贝叶斯定理')
    expect(onSubmit.mock.calls[0][0].reasoningEffort).toBe('max')
  } finally {
    if (previous === null) localStorage.removeItem('mx_chat_depth_level')
    else localStorage.setItem('mx_chat_depth_level', previous)
  }
})

it('supports Enter to enqueue, Ctrl+Enter to steer while streaming, and renders queue controls', async () => {
  const onEnqueue = vi.fn().mockReturnValue(true)
  const onSteer = vi.fn().mockResolvedValue(true)
  const onSteerQueued = vi.fn()
  const onRemoveQueued = vi.fn()
  const onPromoteQueued = vi.fn()

  await act(async () =>
    root.render(
      <QueryClientProvider client={queryClient}>
        <TooltipProvider>
          <Composer
            ref={composer}
            busy
            streaming
            onSubmit={onSubmit}
            onStop={vi.fn()}
            onEnqueue={onEnqueue}
            onSteer={onSteer}
            onSteerQueued={onSteerQueued}
            onPromoteQueued={onPromoteQueued}
            onRemoveQueued={onRemoveQueued}
            queue={[
              { id: 'q1', text: '排队问题一' },
              { id: 'q2', text: '排队问题二' },
            ]}
            conversationId={1}
          />
        </TooltipProvider>
      </QueryClientProvider>,
    ),
  )
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 30)) })

  // Queue tray is rendered with both items
  expect(host.textContent).toContain('待发送队列 · 2')
  expect(host.textContent).toContain('排队问题一')
  expect(host.textContent).toContain('排队问题二')

  // Enter while streaming queues and clears composer
  await type('提前准备的下一题')
  expect(host.querySelector('button[aria-label="加入发送队列"]')).not.toBeNull()
  expect(host.querySelector('button[aria-label="插队发送"]')).not.toBeNull()
  await key('Enter')
  expect(onEnqueue).toHaveBeenCalledWith(expect.objectContaining({ text: '提前准备的下一题' }))
  expect(host.querySelector('textarea')!.value).toBe('')

  // Ctrl+Enter while streaming triggers steer immediately and clears composer
  await type('方向偏了，请改用表格')
  await key('Enter', { ctrlKey: true })
  expect(onSteer).toHaveBeenCalledWith(expect.objectContaining({ text: '方向偏了，请改用表格' }))
  expect(host.querySelector('textarea')!.value).toBe('')

  // Clicking steer on a queued item invokes onSteerQueued
  await act(async () => {
    host.querySelector<HTMLButtonElement>('button[aria-label="立即插队发送：排队问题一"]')?.click()
  })
  expect(onSteerQueued).toHaveBeenCalledWith('q1')

  // Clicking edit pulls item back into composer and removes it from queue
  await act(async () => {
    host.querySelector<HTMLButtonElement>('button[aria-label="编辑排队消息：排队问题二"]')?.click()
  })
  expect(onRemoveQueued).toHaveBeenCalledWith('q2')
  expect(host.querySelector('textarea')!.value).toBe('排队问题二')
})

it('renders multi-quote cards with per-quote comment inputs and allows Enter submit with empty main box', async () => {
  const onUpdateQuoteComment = vi.fn()
  const onRemoveQuote = vi.fn()
  const onClearQuotes = vi.fn()

  await act(async () =>
    root.render(
      <QueryClientProvider client={queryClient}>
        <TooltipProvider>
          <Composer
            ref={composer}
            busy={false}
            streaming={false}
            onSubmit={onSubmit}
            onStop={vi.fn()}
            quotes={[
              { id: 'r1', excerpt: '引用段落一', comment: '针对第一段的说明' },
              { id: 'r2', excerpt: '引用段落二', comment: '针对第二段的说明' },
            ]}
            onUpdateQuoteComment={onUpdateQuoteComment}
            onRemoveQuote={onRemoveQuote}
            onClearQuotes={onClearQuotes}
            conversationId={1}
          />
        </TooltipProvider>
      </QueryClientProvider>,
    ),
  )
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 30)) })

  expect(host.textContent).toContain('已引用 2 段')
  expect(host.textContent).toContain('引用段落一')
  expect(host.textContent).toContain('引用段落二')

  // Send button is enabled even though main textarea is empty
  const sendBtn = host.querySelector<HTMLButtonElement>('button[aria-label="发送"]')!
  expect(sendBtn.disabled).toBe(false)

  // Typing inside quote 2 comment fires onUpdateQuoteComment
  const quote2Input = host.querySelector<HTMLTextAreaElement>('textarea[aria-label="针对引用 2 的补充说明"]')!
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value')?.set?.call(quote2Input, '修改后的说明')
    quote2Input.dispatchEvent(new Event('input', { bubbles: true }))
  })
  expect(onUpdateQuoteComment).toHaveBeenCalledWith('r2', '修改后的说明')

  // Pressing Enter inside quote 2 comment submits directly without injecting placeholder skill text
  await act(async () => {
    quote2Input.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true }))
  })
  expect(onSubmit).toHaveBeenCalledWith(expect.objectContaining({ text: '' }))
})

it('dims unavailable models in the chat picker and resets selection when AI settings dispatches resetChatModel', async () => {
  ai.getAllProviders.mockResolvedValue([
    {
      provider_name: 'xyleisure',
      display_name: 'XY Relay',
      api_protocol: 'chat_completions',
      api_key_masked: 'sk-****1234',
      base_url: 'https://relay.example/v1',
      model: 'gemini-4-neon-xhigh',
      available_models: ['gemini-4-neon-xhigh', 'gemini-4-neon'],
      model_statuses: {
        'gemini-4-neon-xhigh': { status: 'unavailable', reason: 'model_not_found' },
      },
      is_active: true,
      enabled: true,
    },
  ])
  localStorage.setItem('chat_model_override', 'xyleisure::gemini-4-neon')
  try {
    await render()
    const trigger = host.querySelector<HTMLButtonElement>('button[aria-label^="聊天模型"]')!
    expect(trigger.textContent).toContain('gemini-4-neon')

    await act(async () => { trigger.click() })
    const unavailableItem = [...document.body.querySelectorAll<HTMLButtonElement>('[role="radio"]')]
      .find(el => el.textContent?.includes('gemini-4-neon-xhigh'))!
    const healthyItem = [...document.body.querySelectorAll<HTMLButtonElement>('[role="radio"]')]
      .find(el => el.textContent?.includes('gemini-4-neon') && !el.textContent?.includes('xhigh'))!
    expect(unavailableItem.dataset.unavailable).toBe('true')
    expect(unavailableItem.textContent).toContain('当前不可用')
    expect(healthyItem.dataset.unavailable).toBeUndefined()

    await act(async () => {
      window.dispatchEvent(new CustomEvent(ai.AI_PROVIDERS_UPDATED_EVENT, { detail: { resetChatModel: true } }))
      await Promise.resolve()
    })
    expect(trigger.textContent).toContain('自动选择模型')
    expect(localStorage.getItem('chat_model_override')).toBe('__route__')
  } finally {
    localStorage.removeItem('chat_model_override')
  }
})

it('shows footer hint by default and hides it when showFooterHint is false', async () => {
  await render()
  expect(host.textContent).toContain('回答会标注参考来源')

  await act(async () => {
    root.render(
      <QueryClientProvider client={queryClient}>
        <TooltipProvider>
          <Composer
            ref={composer}
            busy={false}
            streaming={false}
            showFooterHint={false}
            onSubmit={onSubmit}
            onStop={vi.fn()}
            conversationId={1}
          />
        </TooltipProvider>
      </QueryClientProvider>,
    )
  })
  expect(host.textContent).not.toContain('回答会标注参考来源')
})

it('collapses built-in methodology skills under a toggle on bare slash and reveals matches when typing', async () => {
  skills.getChatSkills.mockResolvedValueOnce({
    items: [
      { id: 'roadmap', command: '/roadmap', name: '路线规划', description: '规划路线', enabled: true },
      { id: 'feynman', command: '/feynman', name: '费曼检验', description: '用自己的话讲清', enabled: true },
      { id: 'socratic', command: '/socratic', name: '苏格拉底追问', description: '逐步提问', enabled: true },
      { id: 'custom:7', command: '/interview', name: '模拟面试', description: '逐题问答', enabled: true },
    ],
    max_custom: 30,
  })
  await render()
  await type('/')
  const picker = host.querySelector('[aria-label="选择聊天 Skill"]')!
  expect(picker.textContent).toContain('/roadmap')
  expect(picker.textContent).toContain('/interview')
  expect(picker.textContent).not.toContain('/feynman')
  expect(picker.textContent).not.toContain('/socratic')

  const toggle = [...picker.querySelectorAll<HTMLButtonElement>('button')].find(btn =>
    btn.textContent?.includes('学习方法指令'),
  )!
  expect(toggle).toBeTruthy()
  await act(async () => { toggle.click() })
  expect(picker.textContent).toContain('/feynman')
  expect(picker.textContent).toContain('/socratic')

  // Typing a prefix auto-matches methodology skills without needing the toggle
  await type('/fey')
  expect(host.querySelector('[aria-label="选择聊天 Skill"]')?.textContent).toContain('/feynman')
})

it('overwrites an existing QuestionSetCard draft in-place when answers change without duplicating text', async () => {
  await render()
  await type('附注：请重点看第 2 题')
  await act(async () => {
    expect(composer.current?.appendDraft('1. A. 特征值', 'card-1')).toBe(true)
  })
  await act(async () => {
    expect(composer.current?.appendDraft('1. A. 特征值', 'card-1')).toBe(false)
  })
  await act(async () => {
    expect(composer.current?.appendDraft('1. B. 行列式', 'card-1')).toBe(true)
  })
  const input = host.querySelector('textarea')!
  expect(input.value).toBe('附注：请重点看第 2 题\n\n1. B. 行列式')
  expect(input.value).not.toContain('特征值')
  await key('z', { ctrlKey: true })
  expect(input.value).toBe('附注：请重点看第 2 题\n\n1. A. 特征值')
  localStorage.removeItem('mx_composer_draft:anon:main:c1')
})
