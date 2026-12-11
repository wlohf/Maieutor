import { describe, expect, it } from 'vitest'
import {
  COACH_NOTE_INSERT_EVENT,
  clearChatBlockDragState,
  formatQuestionSetAsMarkdown,
  hasChatBlockDragData,
  readChatBlockDragData,
  requestInsertBlockToNotes,
  writeChatBlockDragData,
  type ChatDraggableBlock,
} from './chatBlockDrag'

function makeDataTransfer(): DataTransfer {
  const store = new Map<string, string>()
  return {
    effectAllowed: 'none',
    get types() {
      return [...store.keys()]
    },
    setData(type: string, value: string) {
      store.set(type, value)
    },
    getData(type: string) {
      return store.get(type) ?? ''
    },
  } as unknown as DataTransfer
}

describe('chatBlockDrag', () => {
  it('writes and reads structured drag payloads with plain-text fallback', () => {
    const dt = makeDataTransfer()
    const block: ChatDraggableBlock = {
      kind: 'mindmap',
      markdown: '```mindmap\nmindmap\n  root((上下文工程))\n```',
      title: '上下文工程',
    }
    writeChatBlockDragData(dt, block)
    expect(document.body.dataset.mxDraggingBlock).toBe('true')
    expect(hasChatBlockDragData(dt)).toBe(true)
    expect(dt.getData('text/plain')).toBe(block.markdown)

    const parsed = readChatBlockDragData(dt)
    expect(parsed).toMatchObject({
      kind: 'mindmap',
      markdown: block.markdown,
      title: '上下文工程',
    })

    clearChatBlockDragState()
    expect(document.body.dataset.mxDraggingBlock).toBeUndefined()
  })

  it('dispatches cancelable insert event for CoachPage split notes handler', () => {
    let received: ChatDraggableBlock | null = null
    const handler = (e: Event) => {
      e.preventDefault()
      received = (e as CustomEvent<ChatDraggableBlock>).detail
    }
    window.addEventListener(COACH_NOTE_INSERT_EVENT, handler)
    try {
      const handled = requestInsertBlockToNotes({
        kind: 'table',
        markdown: '| A | B |\n|---|---|\n| 1 | 2 |',
      })
      expect(handled).toBe(true)
      expect((received as ChatDraggableBlock | null)?.kind).toBe('table')
    } finally {
      window.removeEventListener(COACH_NOTE_INSERT_EVENT, handler)
    }
  })

  it('formats question sets cleanly as callout + numbered markdown', () => {
    const md = formatQuestionSetAsMarkdown({
      title: '注意力机制自测',
      intro: '先回忆再作答',
      questions: [
        { prompt: '为什么要除以 √d_k？', options: ['防止梯度消失', '加快分词'] },
      ],
    })
    expect(md).toContain('> [!NOTE] 注意力机制自测')
    expect(md).toContain('1. 为什么要除以 √d_k？')
    expect(md).toContain('A. 防止梯度消失')
  })
})
