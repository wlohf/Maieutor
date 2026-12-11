import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { parseMermaidMindmapWithMeta } from './MindmapCanvas'
import {
  addChildMindmapNode,
  addSiblingMindmapNode,
  deleteMindmapNode,
  serializeMindmapToMermaid,
  updateMindmapNode,
} from './mindmapTree'
import { RichVisualBlock } from './RichVisualBlock'
import { MindmapBlockCard, type MindmapBlockPayload } from '../features/coach/MindmapBlockCard'

const updateMindmapUiBlockMock = vi.fn(async (_blockId: string, _payload: unknown) => ({
  ok: true,
  block_id: 'blk-1',
  version: 2,
  payload: {},
}))

vi.mock('../services/chatApi', () => ({
  updateMindmapUiBlock: (blockId: string, payload: unknown) =>
    updateMindmapUiBlockMock(blockId, payload),
}))

vi.mock('../services/noteApi', () => ({
  createNote: vi.fn(async () => ({ id: 1, title: 'saved' })),
}))

let host: HTMLDivElement
let root: Root

beforeEach(() => {
  ;(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true
  host = document.createElement('div')
  document.body.appendChild(host)
  root = createRoot(host)
  updateMindmapUiBlockMock.mockClear()
})

afterEach(() => {
  act(() => root.unmount())
  host.remove()
})

describe('mindmapTree pure operations and Mermaid round-trip', () => {
  it('supports add child, add sibling, update label/detail, delete node, and preserves meta annotations', () => {
    const src = [
      'mindmap',
      '  root((KV Cache))',
      '    Prefill',
      '      因果掩码',
      '    Decode',
      '  %% img: 因果掩码 | /api/materials/9/assets/mask.png | 掩码图',
      '  %% note: 因果掩码 | 屏蔽未来 token',
      '  %% link: Prefill -> Decode | 共享缓存',
    ].join('\n')
    const parsed = parseMermaidMindmapWithMeta(src)!
    expect(parsed).not.toBeNull()

    const prefill = parsed.root.children[0]
    const addedChild = addChildMindmapNode(parsed.root, prefill.id, '位置编码', parsed.relations)
    const addedSibling = addSiblingMindmapNode(addedChild.root, prefill.id, '前缀复用', addedChild.relations)
    const renamed = updateMindmapNode(addedSibling.root, addedChild.newNodeId, {
      label: 'RoPE 位置编码',
      detail: '旋转位置编码注入相对位置',
    })

    const serialized = serializeMindmapToMermaid(renamed, addedSibling.relations)
    expect(serialized).toContain('RoPE 位置编码')
    expect(serialized).toContain('前缀复用')
    expect(serialized).toContain('%% img: 因果掩码 | /api/materials/9/assets/mask.png | 掩码图')
    expect(serialized).toContain('%% note: RoPE 位置编码 | 旋转位置编码注入相对位置')
    expect(serialized).toContain('%% link: Prefill -> Decode | 共享缓存')

    // Deleting Decode also prunes the dangling relation pointing to Decode
    const decode = renamed.children.find(c => c.label === 'Decode')!
    const deleted = deleteMindmapNode(renamed, addedSibling.relations, decode.id)
    expect(deleted.root.children.some(c => c.label === 'Decode')).toBe(false)
    expect(deleted.relations).toHaveLength(0)
  })
})

describe('Graphical mindmap editing inside RichVisualBlock & MindmapBlockCard', () => {
  it('adds, renames, deletes, undoes, and saves nodes visually in RichVisualBlock', async () => {
    const onSaveMindmap = vi.fn(async (_nextSource: string) => undefined)
    await act(async () => {
      root.render(
        <RichVisualBlock
          lang="mindmap"
          kind="mermaid"
          autoPreview
          code={'mindmap\n  root((反向传播))\n    局部梯度\n    链式法则'}
          onSaveMindmap={onSaveMindmap}
        >
          <pre>mindmap</pre>
        </RichVisualBlock>,
      )
    })

    const findBtn = (text: string) =>
      [...host.querySelectorAll<HTMLButtonElement>('button')].find(b => b.textContent?.includes(text))

    // Enter visual edit mode (default tab is 图形编辑, no raw textarea visible)
    await act(async () => {
      findBtn('编辑导图')!.click()
    })
    expect(host.querySelector('textarea[aria-label="思维导图源码编辑"]')).toBeNull()

    // Select node "局部梯度" directly on SVG canvas
    const nodeGroup = host.querySelector<SVGGElement>('g[data-node-id="n1"]')!
    expect(nodeGroup).not.toBeNull()
    await act(async () => {
      nodeGroup.dispatchEvent(new MouseEvent('click', { bubbles: true }))
    })

    // Add child node via node-anchored micro-pill (opens in-place input directly on the node, zero modal dialog)
    await act(async () => {
      findBtn('子节点')!.click()
    })
    expect(host.querySelector('[role="dialog"]')).toBeNull()
    const input = host.querySelector<HTMLTextAreaElement>('textarea[aria-label="编辑节点文字"]')!
    expect(input).not.toBeNull()
    const setter = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value')!.set!
    await act(async () => {
      setter.call(input, '雅可比矩阵\n链式求导规则')
      input.dispatchEvent(new Event('input', { bubbles: true }))
    })
    await act(async () => {
      input.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }))
    })
    expect(host.textContent).toContain('雅可比矩阵')
    expect(host.textContent).toContain('链式求导规则')

    // Delete the newly added node via micro-pill trash icon, then Undo it back
    const delBtn = host.querySelector<HTMLButtonElement>('button[aria-label="删除"]')!
    await act(async () => {
      delBtn.click()
    })
    expect(host.textContent).not.toContain('雅可比矩阵')

    const undoBtn = host.querySelector<HTMLButtonElement>('button[aria-label="撤销"]')!
    await act(async () => {
      undoBtn.click()
    })
    expect(host.textContent).toContain('雅可比矩阵')

    // Save back via onSaveMindmap
    await act(async () => {
      findBtn('保存回本章导图')!.click()
    })
    expect(onSaveMindmap).toHaveBeenCalledTimes(1)
    expect(onSaveMindmap.mock.calls[0][0]).toContain('雅可比矩阵')
  })

  it('edits and persists structured Coach MindmapBlockCard via PATCH API', async () => {
    const block: MindmapBlockPayload = {
      kind: 'mindmap',
      block_id: 'blk-1',
      title: '上下文工程',
      mermaid_source: 'mindmap\n  root((上下文工程))\n    KV Cache',
      relations: [],
      root: {
        id: 'n0',
        label: '上下文工程',
        depth: 0,
        branchIndex: -1,
        children: [{ id: 'n1', label: 'KV Cache', depth: 1, branchIndex: 0, children: [] }],
      },
    }

    await act(async () => {
      root.render(<MindmapBlockCard block={block} />)
    })

    const findBtn = (text: string) =>
      [...host.querySelectorAll<HTMLButtonElement>('button')].find(b => b.textContent?.includes(text))

    await act(async () => {
      findBtn('编辑导图')!.click()
    })
    const node = host.querySelector<SVGGElement>('g[data-node-id="n1"]')!
    await act(async () => {
      node.dispatchEvent(new MouseEvent('click', { bubbles: true }))
    })
    await act(async () => {
      findBtn('同级')!.click()
    })
    const input = host.querySelector<HTMLTextAreaElement>('textarea[aria-label="编辑节点文字"]')!
    const setter = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value')!.set!
    await act(async () => {
      setter.call(input, '上下文裁剪')
      input.dispatchEvent(new Event('input', { bubbles: true }))
    })
    await act(async () => {
      input.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }))
    })

    await act(async () => {
      findBtn('保存修改')!.click()
    })
    expect(updateMindmapUiBlockMock).toHaveBeenCalledWith(
      'blk-1',
      expect.objectContaining({
        mermaid_source: expect.stringContaining('上下文裁剪'),
      }),
    )
  })

  it('does not call setPointerCapture on node click and enters visual edit directly on double-click', async () => {
    await act(async () => {
      root.render(
        <RichVisualBlock
          lang="mindmap"
          kind="mermaid"
          autoPreview
          code={'mindmap\n  root((注意力机制))\n    因果掩码\n    KV Cache'}
        >
          <pre>mindmap</pre>
        </RichVisualBlock>,
      )
    })

    const viewport = host.querySelector<HTMLDivElement>('div[class*="viewport"]')!
    expect(viewport).not.toBeNull()
    const setCap = vi.fn()
    const hasCap = vi.fn(() => false)
    const relCap = vi.fn()
    viewport.setPointerCapture = setCap
    viewport.hasPointerCapture = hasCap
    viewport.releasePointerCapture = relCap

    const node = host.querySelector<SVGGElement>('g[data-node-id="n1"]')!
    expect(node).not.toBeNull()

    // Simulate real browser pointerdown + pointerup + dblclick without moving >=4px
    await act(async () => {
      node.dispatchEvent(new MouseEvent('pointerdown', { bubbles: true, button: 0, clientX: 100, clientY: 100 }))
      node.dispatchEvent(new MouseEvent('pointerup', { bubbles: true, button: 0, clientX: 101, clientY: 100 }))
      node.dispatchEvent(new MouseEvent('dblclick', { bubbles: true }))
    })

    // setPointerCapture must NOT be called on a non-drag click/dblclick
    expect(setCap).not.toHaveBeenCalled()
    // Double-clicking a node even before clicking "编辑导图" opens the inline node editor directly
    const input = host.querySelector<HTMLTextAreaElement>('textarea[aria-label="编辑节点文字"]')
    expect(input).not.toBeNull()
    expect(input!.value).toBe('因果掩码')
  })

  it('renders valid CSS module classes on every MindmapBlockCard toolbar button', async () => {
    const payload: MindmapBlockPayload = {
      kind: 'mindmap',
      block_id: 'blk-style-1',
      title: '上下文工程',
      mermaid_source: 'mindmap\n  root((上下文工程))\n    提示工程\n    压缩',
      root: {
        id: 'root',
        label: '上下文工程',
        depth: 0,
        branchIndex: -1,
        children: [
          { id: 'c1', label: '提示工程', depth: 1, branchIndex: 0, children: [] },
          { id: 'c2', label: '压缩', depth: 1, branchIndex: 1, children: [] },
        ],
      },
      relations: [],
    }
    await act(async () => {
      root.render(<MindmapBlockCard block={payload} />)
    })
    const toolbar = host.querySelector('[class*="toolbar"]')
    expect(toolbar).not.toBeNull()
    const buttons = [...toolbar!.querySelectorAll('button')]
    expect(buttons.length).toBeGreaterThanOrEqual(8)
    for (const btn of buttons) {
      expect(btn.className.trim().length).toBeGreaterThan(0)
      expect(btn.className).not.toContain('undefined')
    }
  })
})
