import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { SessionSettlementBar } from './SessionSettlementBar'
import { ChapterContinuationBanner } from './ChapterContinuationBanner'

const mocks = vi.hoisted(() => ({
  navigate: vi.fn(),
  getConversationSettlement: vi.fn(),
  settleConversation: vi.fn(),
  getChapterHandoff: vi.fn(),
  continueChapterInNewWindow: vi.fn(),
  retractAnkiCard: vi.fn(),
  retractWrongQuestion: vi.fn(),
}))

vi.mock('react-router-dom', async () => {
  const actual = await vi.importActual<typeof import('react-router-dom')>('react-router-dom')
  return {
    ...actual,
    useNavigate: () => mocks.navigate,
  }
})

vi.mock('../../services/conversationApi', () => ({
  getConversationSettlement: (...args: unknown[]) => mocks.getConversationSettlement(...args),
  settleConversation: (...args: unknown[]) => mocks.settleConversation(...args),
  getChapterHandoff: (...args: unknown[]) => mocks.getChapterHandoff(...args),
  continueChapterInNewWindow: (...args: unknown[]) => mocks.continueChapterInNewWindow(...args),
}))

vi.mock('../../services/ankiApi', () => ({
  retractAnkiCard: (...args: unknown[]) => mocks.retractAnkiCard(...args),
}))

vi.mock('../../services/wrongQuestionApi', () => ({
  retractWrongQuestion: (...args: unknown[]) => mocks.retractWrongQuestion(...args),
}))

vi.mock('../../sync/SyncEngine', () => ({
  syncEngine: { syncAll: vi.fn() },
}))

let container: HTMLDivElement | null = null
let root: Root | null = null

async function renderWrapped(ui: React.ReactNode) {
  container = document.createElement('div')
  document.body.appendChild(container)
  root = createRoot(container)
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  })
  await act(async () => {
    root!.render(
      <QueryClientProvider client={qc}>
        <MemoryRouter>{ui}</MemoryRouter>
      </QueryClientProvider>,
    )
  })
  await act(async () => {
    await new Promise(resolve => setTimeout(resolve, 10))
  })
}

function findButton(label: string): HTMLButtonElement {
  const buttons = Array.from(container!.querySelectorAll('button'))
  const match = buttons.find(btn => (btn.textContent ?? '').includes(label))
  if (!match) throw new Error(`Button not found: ${label}`)
  return match
}

describe('Phase 3 SessionSettlementBar & ChapterContinuationBanner', () => {
  beforeEach(() => {
    ;(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true
    vi.clearAllMocks()
  })

  afterEach(async () => {
    if (root) {
      await act(async () => root!.unmount())
      root = null
    }
    container?.remove()
    container = null
  })

  it('triggers lossless settlement, jumps to evidence message, and retracts misjudged card', async () => {
    mocks.getConversationSettlement.mockResolvedValue({
      conversation_id: 42,
      settled_until_message_id: 10,
      unsettled_message_count: 2,
      cards: [
        {
          id: 7,
          front: '梯度消失与梯度爆炸有何区别？',
          back: '常见直觉误区：混为一谈\n正确本质：特征值小于1衰减，大于1发散',
          distill_tier: 'explicit_self_report',
          source_conversation_id: 42,
          evidence_message_ids: [101, 102],
        },
      ],
      wrong_questions: [],
      retracted_count: 0,
    })
    mocks.settleConversation.mockResolvedValue({
      status: 'settled',
      conversation_id: 42,
      scanned_messages: 2,
      settled_until_message_id: 102,
      created_cards: [],
      created_wrong_questions: [],
      retracted_card_ids: [5],
      retracted_wrong_question_ids: [],
      retract_reason: '用户澄清了上午的误判',
    })
    mocks.retractAnkiCard.mockResolvedValue({ ok: true })

    const onJump = vi.fn()
    await renderWrapped(
      <SessionSettlementBar
        conversationId={42}
        messageCount={6}
        onJumpToMessage={onJump}
      />,
    )

    expect(container!.textContent).toContain('梯度消失与梯度爆炸有何区别？')
    expect(container!.textContent).toContain('自述误区对比')

    // Click provenance button -> jumps to evidence message 101
    await act(async () => {
      findButton('溯源原话').click()
    })
    expect(onJump).toHaveBeenCalledWith(101)

    // Click manual settle button -> shows auto-retraction status banner
    await act(async () => {
      findButton('本节学完了 · 生成小结').click()
      await new Promise(resolve => setTimeout(resolve, 10))
    })
    expect(mocks.settleConversation).toHaveBeenCalledWith(42)
    expect(container!.textContent).toContain('已根据后续澄清自动撤回 1 张早先误判卡')

    // Click retract button -> calls retractAnkiCard(7)
    await act(async () => {
      findButton('误判，移出').click()
      await new Promise(resolve => setTimeout(resolve, 10))
    })
    expect(mocks.retractAnkiCard).toHaveBeenCalledWith(7, expect.any(String))
  })

  it('hides the idle bottom settlement banner when hideIdleBar is set and no cards exist yet', async () => {
    mocks.getConversationSettlement.mockResolvedValue({
      conversation_id: 99,
      settled_until_message_id: null,
      unsettled_message_count: 4,
      cards: [],
      wrong_questions: [],
    })

    await renderWrapped(
      <SessionSettlementBar
        conversationId={99}
        messageCount={4}
        hideIdleBar
        onJumpToMessage={vi.fn()}
      />,
    )

    expect(container!.textContent).toBe('')
  })

  it('shows collapsible handoff progress and opens fresh chapter window on long conversation', async () => {
    mocks.getChapterHandoff.mockResolvedValue({
      conversation_id: 42,
      chapter_id: 9,
      material_id: 3,
      message_count: 44,
      spans_prior_day: false,
      should_suggest_fresh_window: true,
      has_handoff: true,
      source_conversation_id: 41,
      source_conversation_title: '第3章 窗口A',
      verbatim_tail_count: 10,
      handoff: {
        id: 1,
        chapter_id: 9,
        mastered_points: ['链式法则推导'],
        current_stop_point: '刚讲完梯度累积案例',
        unresolved_confusions: [
          { topic: 'zero_grad 放置时机', conversation_id: 41, message_ids: [88] },
        ],
        pending_checks: ['解释默认梯度累加原因'],
        preferred_example_style: 'PyTorch 最小代码案例',
        last_conversation_id: 41,
      },
    })
    mocks.continueChapterInNewWindow.mockResolvedValue({
      status: 'created',
      conversation: { id: 43, title: '第3章 · 续学' },
    })

    await renderWrapped(
      <ChapterContinuationBanner
        conversationId={42}
        chapterId={9}
        messageCount={44}
      />,
    )

    expect(container!.textContent).toContain('当前对话较长，开启清爽新窗口继续学本章')
    expect(container!.textContent).toContain('已自动衔接上次进度')

    // Expand collapsible handoff banner and click confusion provenance link
    await act(async () => {
      findButton('已自动衔接上次进度').click()
    })
    expect(container!.textContent).toContain('链式法则推导')

    await act(async () => {
      findButton('zero_grad 放置时机').click()
    })
    expect(mocks.navigate).toHaveBeenCalledWith('/conversations/41?highlight_msg=88')

    // Click open fresh window -> creates conv 43 and navigates
    await act(async () => {
      findButton('开启清爽新窗口').click()
      await new Promise(resolve => setTimeout(resolve, 10))
    })
    expect(mocks.continueChapterInNewWindow).toHaveBeenCalledWith(42)
    expect(mocks.navigate).toHaveBeenCalledWith('/conversations/43')
  })
})
