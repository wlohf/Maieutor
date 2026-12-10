import { describe, expect, it } from 'vitest'
import {
  buildFolderListing,
  buildMaterialTree,
  buildNoteTree,
  buildMaterialTitle,
  formatUploadTitle,
  isIgnoredPath,
  parseMaterialPath,
} from './folderDrop'

describe('folderDrop helpers', () => {
  it('filters hidden files and macOS metadata paths', () => {
    expect(isIgnoredPath('__MACOSX/course/._note.md')).toBe(true)
    expect(isIgnoredPath('.DS_Store')).toBe(true)
    expect(isIgnoredPath('week1/.hidden.md')).toBe(true)
    expect(isIgnoredPath('week1/attention.pdf')).toBe(false)
  })

  it('preserves full nested folder hierarchy and optional base folder on upload', () => {
    const f = new File(['hello'], 'ch1.md', { type: 'text/markdown' })
    expect(formatUploadTitle(f, 'ch1.md')).toBe('ch1.md')
    expect(formatUploadTitle(f, 'ml-notes/week1/ch1.md')).toBe('ml-notes / week1 / ch1.md')
    expect(formatUploadTitle(f, 'nanoagent/agent.py', 'Agent 学习')).toBe('Agent 学习 / nanoagent / agent.py')
  })

  it('builds hierarchical folder listing with breadcrumbs, counts, and empty custom folders', () => {
    const materials = [
      { id: 1, title: '顶层笔记.md' },
      { id: 2, title: 'nanoagent / agent.py' },
      { id: 3, title: 'nanoagent / tools / search.py' },
      { id: 4, title: 'Agent 学习 / LangGraph.md' },
    ]
    const root = buildFolderListing(materials, '', ['待整理'])
    expect(root.files.map(m => m.id)).toEqual([1])
    expect(root.subfolders.map(f => [f.name, f.count, f.isCustom])).toEqual([
      ['待整理', 0, true],
      ['Agent 学习', 1, false],
      ['nanoagent', 2, false],
    ])

    const nano = buildFolderListing(materials, 'nanoagent', [])
    expect(nano.breadcrumbs.map(b => b.label)).toEqual(['全部资料', 'nanoagent'])
    expect(nano.files.map(m => m.id)).toEqual([2])
    expect(nano.subfolders.map(f => [f.name, f.path, f.count])).toEqual([['tools', 'nanoagent / tools', 1]])

    expect(parseMaterialPath('nanoagent / tools / search.py')).toEqual({
      folder: 'nanoagent / tools',
      name: 'search.py',
      segments: ['nanoagent', 'tools'],
    })
    expect(buildMaterialTitle('Agent 学习', 'search.py')).toBe('Agent 学习 / search.py')
  })

  it('builds a recursive Obsidian-style tree with nested counts and custom empty folders', () => {
    const materials = [
      { id: 1, title: '顶层笔记.md' },
      { id: 2, title: 'Projects / 中转站 / 金钱计算.md' },
      { id: 3, title: 'Projects / 中转站 / codex配置文件.md' },
      { id: 4, title: 'Projects / 成功日记 / Day1.md' },
      { id: 5, title: 'VPS学习 / 笔记.md' },
    ]
    const tree = buildMaterialTree(materials, ['pdf'])
    expect(tree.files.map(m => m.id)).toEqual([1])
    expect(tree.folders.map(f => [f.name, f.totalCount, f.isCustom])).toEqual([
      ['pdf', 0, true],
      ['Projects', 3, false],
      ['VPS学习', 1, false],
    ])
    const projects = tree.folders.find(f => f.name === 'Projects')!
    expect(projects.children.map(c => [c.name, c.totalCount])).toEqual([
      ['成功日记', 1],
      ['中转站', 2],
    ])
    expect(projects.children[1].files.map(f => f.id)).toEqual([2, 3])
  })

  it('builds an identical recursive Obsidian-style folder tree for personal Notes via folder_path', () => {
    const notes = [
      { _localId: 'n1', title: '根目录随手记', folder_path: null },
      { _localId: 'n2', title: 'KV Cache 复盘', folder_path: 'Agent工程 / 第2章' },
      { _localId: 'n3', title: '压缩策略笔记', folder_path: 'Agent工程/第2章' },
      { _localId: 'n4', title: 'Tool Calling 笔记', folder_path: 'Agent工程 / 第3章' },
    ]
    const tree = buildNoteTree(notes, ['待整理'])
    expect(tree.files.map(n => n._localId)).toEqual(['n1'])
    expect(tree.folders.map(f => [f.name, f.totalCount, f.isCustom])).toEqual([
      ['待整理', 0, true],
      ['Agent工程', 3, false],
    ])
    const agent = tree.folders.find(f => f.name === 'Agent工程')!
    expect(agent.children.map(c => [c.name, c.totalCount])).toEqual([
      ['第2章', 2],
      ['第3章', 1],
    ])
    expect(agent.children[0].files.map(n => n._localId)).toEqual(['n2', 'n3'])
  })
})
