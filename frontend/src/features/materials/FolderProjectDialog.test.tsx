import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { FolderProjectDialog } from './FolderProjectDialog'
import type { ChatProject } from '../../services/conversationApi'

const mocks = vi.hoisted(() => ({
  updateProjectFolders: vi.fn(),
  assignFolderOnceToProject: vi.fn(),
}))

vi.mock('../../services/conversationApi', async importOriginal => {
  const actual = await importOriginal<typeof import('../../services/conversationApi')>()
  return {
    ...actual,
    updateProjectFolders: (...args: unknown[]) => mocks.updateProjectFolders(...args),
    assignFolderOnceToProject: (...args: unknown[]) => mocks.assignFolderOnceToProject(...args),
  }
})

const projects: ChatProject[] = [
  {
    id: 1,
    name: 'Agent 深度学习',
    description: null,
    default_instructions: null,
    color: '#1890ff',
    is_archived: false,
    conversation_count: 2,
    folder_paths: ['深入理解agent'],
    created_at: '2026-12-01T00:00:00Z',
    updated_at: '2026-12-01T00:00:00Z',
  },
  {
    id: 2,
    name: '工程实践',
    description: null,
    default_instructions: null,
    color: '#16a34a',
    is_archived: false,
    conversation_count: 1,
    folder_paths: [],
    created_at: '2026-12-01T00:00:00Z',
    updated_at: '2026-12-01T00:00:00Z',
  },
]

let host: HTMLDivElement
let root: Root
let qc: QueryClient

async function settle() {
  await act(async () => {
    await new Promise(resolve => setTimeout(resolve, 20))
  })
}

beforeEach(() => {
  Object.assign(globalThis, {
    IS_REACT_ACT_ENVIRONMENT: true,
    ResizeObserver: class ResizeObserver {
      observe() {}
      unobserve() {}
      disconnect() {}
    },
  })
  mocks.updateProjectFolders.mockReset().mockResolvedValue({
    ok: true,
    project_id: 2,
    folder_paths: ['深入理解agent'],
    added_materials: 3,
    removed_materials: 0,
  })
  mocks.assignFolderOnceToProject.mockReset().mockResolvedValue({
    ok: true,
    project_id: 2,
    folder_path: '深入理解agent',
    added_materials: 3,
    total_matched: 3,
  })
  host = document.createElement('div')
  document.body.append(host)
  root = createRoot(host)
  qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
})

afterEach(async () => {
  await act(async () => root.unmount())
  host.remove()
  qc.clear()
})

it('updates dynamic folder bindings across multiple projects and supports one-time assign mode', async () => {
  const onClose = vi.fn()
  await act(async () => {
    root.render(
      <QueryClientProvider client={qc}>
        <FolderProjectDialog
          folderPath="深入理解agent"
          fileCount={3}
          projects={projects}
          onClose={onClose}
        />
      </QueryClientProvider>,
    )
  })
  await settle()

  const checkboxes = [...document.body.querySelectorAll<HTMLInputElement>('input[type="checkbox"]')]
  // Project 1 is pre-checked (already bound), Project 2 is unchecked
  expect(checkboxes[0].checked).toBe(true)
  expect(checkboxes[1].checked).toBe(false)

  // Check Project 2 as well so folder syncs dynamically to both projects
  await act(async () => { checkboxes[1].click() })

  const saveDynamicBtn = [...document.body.querySelectorAll<HTMLButtonElement>('button')].find(b =>
    b.textContent?.includes('保存动态绑定'),
  )!
  await act(async () => { saveDynamicBtn.click() })
  await settle()

  expect(mocks.updateProjectFolders).toHaveBeenCalledWith(2, { add_folders: ['深入理解agent'] })
  expect(mocks.updateProjectFolders).toHaveBeenCalledWith(1, { add_folders: ['深入理解agent'] })
  expect(onClose).toHaveBeenCalledTimes(1)

  // Switch to one-time mode and assign to Project 2
  const onceTab = [...document.body.querySelectorAll<HTMLButtonElement>('button')].find(b =>
    b.textContent?.includes('仅一次性加入当前文件'),
  )!
  await act(async () => { onceTab.click() })
  await settle()

  const onceBoxes = [...document.body.querySelectorAll<HTMLInputElement>('input[type="checkbox"]')]
  await act(async () => { onceBoxes[1].click() })
  const saveOnceBtn = [...document.body.querySelectorAll<HTMLButtonElement>('button')].find(b =>
    b.textContent?.includes('一次性加入所选项目'),
  )!
  await act(async () => { saveOnceBtn.click() })
  await settle()

  expect(mocks.assignFolderOnceToProject).toHaveBeenCalledWith(2, '深入理解agent', true)
})
