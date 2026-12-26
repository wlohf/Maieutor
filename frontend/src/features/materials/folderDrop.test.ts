import { describe, expect, it } from 'vitest'
import {
  buildFolderListing,
  buildMaterialTree,
  buildNoteTree,
  buildMaterialTitle,
  compareNaturalText,
  formatUploadTitle,
  isIgnoredPath,
  isMaterialSortMode,
  parseMaterialPath,
  resolveFolderSortMode,
  sortMaterialsByMode,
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
    // Default natural sort orders ASCII Latin before CJK inside a folder
    expect(projects.children[1].files.map(f => f.id)).toEqual([3, 2])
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

describe('natural sorting and per-folder sort resolution', () => {
  it('sorts numeric prefixes, zero-padded indexes, and multi-digit sequences numerically', () => {
    expect(['003_c', '001_a', '002_b'].sort(compareNaturalText)).toEqual(['001_a', '002_b', '003_c'])
    expect(['10. 第十讲', '2. 第二讲', '1. 第一讲'].sort(compareNaturalText)).toEqual([
      '1. 第一讲',
      '2. 第二讲',
      '10. 第十讲',
    ])
    expect(['10_癸', '02_乙', '00_序', '01_甲'].sort(compareNaturalText)).toEqual([
      '00_序',
      '01_甲',
      '02_乙',
      '10_癸',
    ])
    expect(['1', '001', '01'].sort(compareNaturalText)).toEqual(['001', '01', '1'])
  })

  it('normalizes Chinese chapter and section numerals for natural ordering', () => {
    expect(['第10章', '第二章', '第十章', '第2章', '第一章'].sort(compareNaturalText)).toEqual([
      '第一章',
      '第2章',
      '第二章',
      '第10章',
      '第十章',
    ])
    expect(['第十二讲', '第二讲', '第十讲', '第一讲'].sort(compareNaturalText)).toEqual([
      '第一讲',
      '第二讲',
      '第十讲',
      '第十二讲',
    ])
    expect(['第十一部分', '第二部分', '第一部分'].sort(compareNaturalText)).toEqual([
      '第一部分',
      '第二部分',
      '第十一部分',
    ])
  })

  it('prioritizes numbers before ASCII Latin letters before Chinese text', () => {
    expect(['中文资料', 'B_beta', '2. guide', 'A_alpha', '01_intro'].sort(compareNaturalText)).toEqual([
      '01_intro',
      '2. guide',
      'A_alpha',
      'B_beta',
      '中文资料',
    ])
    expect(['b_file', 'A_file', 'a_file', 'a_beta', 'A_alpha'].sort(compareNaturalText)).toEqual([
      'A_alpha',
      'a_beta',
      'A_file',
      'a_file',
      'b_file',
    ])
  })

  it('validates all six material sort modes', () => {
    for (const mode of [
      'name_asc',
      'name_desc',
      'updated_desc',
      'updated_asc',
      'created_desc',
      'created_asc',
    ]) {
      expect(isMaterialSortMode(mode)).toBe(true)
    }
    expect(isMaterialSortMode('inherit')).toBe(false)
    expect(isMaterialSortMode('modified_desc')).toBe(false)
    expect(isMaterialSortMode(null)).toBe(false)
  })

  it('resolves per-folder sort mode with ancestor inheritance and default fallback', () => {
    const prefs = {
      default_sort: 'name_asc' as const,
      folder_sorts: {
        '课程': 'created_desc' as const,
        '课程 / 习题 / 历年真题': 'updated_desc' as const,
      },
    }
    expect(resolveFolderSortMode('', prefs)).toBe('name_asc')
    expect(resolveFolderSortMode('其他目录', prefs)).toBe('name_asc')
    expect(resolveFolderSortMode('课程', prefs)).toBe('created_desc')
    expect(resolveFolderSortMode('课程 / 习题', prefs)).toBe('created_desc')
    expect(resolveFolderSortMode('课程/习题/历年真题', prefs)).toBe('updated_desc')
    expect(resolveFolderSortMode('课程 / 习题 / 历年真题 / 2025', prefs)).toBe('updated_desc')
    expect(resolveFolderSortMode('任意目录')).toBe('name_asc')
  })

  it('sorts materials by all six modes using leaf filenames, edit time, created time, and stable id tie-breaks', () => {
    const items = [
      {
        id: 1,
        title: '课程 / 10. 第十讲.md',
        created_at: '2026-12-03T00:00:00Z',
        updated_at: '2026-12-04T00:00:00Z',
      },
      {
        id: 2,
        title: '课程 / 2. 第二讲.md',
        created_at: '2026-12-01T00:00:00Z',
        updated_at: '2026-12-09T00:00:00Z',
      },
      {
        id: 3,
        title: '课程 / 1. 第一讲.md',
        created_at: '2026-12-02T00:00:00Z',
        updated_at: '2026-12-06T00:00:00Z',
      },
    ]
    expect(sortMaterialsByMode(items, 'name_asc').map(i => i.id)).toEqual([3, 2, 1])
    expect(sortMaterialsByMode(items, 'name_desc').map(i => i.id)).toEqual([1, 2, 3])
    expect(sortMaterialsByMode(items, 'updated_desc').map(i => i.id)).toEqual([2, 3, 1])
    expect(sortMaterialsByMode(items, 'updated_asc').map(i => i.id)).toEqual([1, 3, 2])
    expect(sortMaterialsByMode(items, 'created_desc').map(i => i.id)).toEqual([1, 3, 2])
    expect(sortMaterialsByMode(items, 'created_asc').map(i => i.id)).toEqual([2, 3, 1])
  })

  it('falls back to created_at when updated_at is missing and breaks edit-time ties by id', () => {
    const items = [
      { id: 10, title: 'a.md', created_at: '2026-12-05T00:00:00Z' },
      { id: 20, title: 'b.md', created_at: '2026-12-01T00:00:00Z', updated_at: '2026-12-05T00:00:00Z' },
      { id: 30, title: 'c.md', created_at: '2026-12-08T00:00:00Z', updated_at: '' },
      { id: 40, title: 'd.md' },
    ]
    // effective timestamps: id 30 -> 12-08, id 20 & id 10 -> 12-05 (tie), id 40 -> ''
    expect(sortMaterialsByMode(items, 'updated_desc').map(i => i.id)).toEqual([30, 20, 10, 40])
    expect(sortMaterialsByMode(items, 'updated_asc').map(i => i.id)).toEqual([40, 10, 20, 30])
  })

  it('applies natural default sorting and independent per-folder overrides in buildMaterialTree', () => {
    const items = [
      { id: 1, title: '2. 顶层二.md', created_at: '2026-12-01T00:00:00Z', updated_at: '2026-12-01T00:00:00Z' },
      { id: 2, title: '10. 顶层十.md', created_at: '2026-12-03T00:00:00Z', updated_at: '2026-12-03T00:00:00Z' },
      { id: 3, title: '1. 顶层一.md', created_at: '2026-12-02T00:00:00Z', updated_at: '2026-12-02T00:00:00Z' },
      { id: 4, title: 'A课程 / 第10章 / 01_甲.md', created_at: '2026-12-01T00:00:00Z', updated_at: '2026-12-01T00:00:00Z' },
      { id: 5, title: 'A课程 / 第2章 / 02_乙.md', created_at: '2026-12-01T00:00:00Z', updated_at: '2026-12-01T00:00:00Z' },
      { id: 6, title: 'A课程 / 第2章 / 00_序.md', created_at: '2026-12-05T00:00:00Z', updated_at: '2026-12-05T00:00:00Z' },
      { id: 7, title: 'B日记 / 01_旧日记.md', created_at: '2026-12-01T00:00:00Z', updated_at: '2026-12-10T00:00:00Z' },
      { id: 8, title: 'B日记 / 02_新日记.md', created_at: '2026-12-09T00:00:00Z', updated_at: '2026-12-09T00:00:00Z' },
      { id: 9, title: 'B日记 / 子目录 / 01_早.md', created_at: '2026-12-01T00:00:00Z', updated_at: '2026-12-11T00:00:00Z' },
      { id: 10, title: 'B日记 / 子目录 / 02_晚.md', created_at: '2026-12-08T00:00:00Z' },
    ]
    const tree = buildMaterialTree(items, [], {
      default_sort: 'name_asc',
      folder_sorts: { 'B日记': 'updated_desc' },
    })

    expect(tree.files.map(f => f.id)).toEqual([3, 1, 2])
    expect(tree.folders.map(f => f.name)).toEqual(['A课程', 'B日记'])
    const course = tree.folders[0]
    expect(course.children.map(c => c.name)).toEqual(['第2章', '第10章'])
    expect(course.children[0].files.map(f => f.id)).toEqual([6, 5])

    const diary = tree.folders[1]
    // 01_旧日记 was edited more recently (12-10) than 02_新日记 (12-09)
    expect(diary.files.map(f => f.id)).toEqual([7, 8])
    // Child folder inherits B日记's updated_desc override (id 9 updated 12-11 vs id 10 fallback created 12-08)
    expect(diary.children[0].files.map(f => f.id)).toEqual([9, 10])
  })
})
