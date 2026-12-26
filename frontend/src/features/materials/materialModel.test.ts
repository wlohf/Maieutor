import { describe, expect, it } from 'vitest'
import type { MaterialItem } from '../../services/materialApi'
import {
  checkUpload,
  displayTitle,
  filterMaterials,
  kindOf,
  outlineOf,
  readinessOf,
  readingMinutes,
  sortMaterials,
  snippetAround,
  splitHighlight,
  stripLeadingTitle,
  textLength,
} from './materialModel'

function mat(p: Partial<MaterialItem> & { id: number }): MaterialItem {
  return {
    title: `资料 ${p.id}.md`,
    created_at: `2026-09-0${Math.min(p.id, 9)}T00:00:00`,
    updated_at: `2026-09-0${Math.min(p.id, 9)}T00:00:00`,
    ...p,
  }
}

describe('file kinds and titles', () => {
  it('reads the kind from file_type, then from the title', () => {
    expect(kindOf({ file_type: 'PDF', title: 'x' })).toBe('pdf')
    expect(kindOf({ file_type: null, title: '笔记.markdown' })).toBe('md')
    expect(kindOf({ file_type: 'pptx', title: 'deck' })).toBe('pptx')
    expect(kindOf({ file_type: 'epub', title: 'book' })).toBe('epub')
    expect(kindOf({ file_type: 'rtf', title: 'x' })).toBe('other')
  })
  it('drops the upload extension from titles', () => {
    expect(displayTitle('线性代数讲义.pdf')).toBe('线性代数讲义')
    expect(displayTitle('课程课件.pptx')).toBe('课程课件')
    expect(displayTitle('机器学习导论.epub')).toBe('机器学习导论')
    expect(displayTitle('v1.2 notes')).toBe('v1.2 notes')
  })
})

describe('readinessOf', () => {
  it('puts extraction failure first and forbids retry', () => {
    const r = readinessOf({ content_status: 'failed', retrieval_projection: null })
    expect(r.key).toBe('extract_failed')
    expect(r.canRetry).toBe(false)
  })
  it('maps projection states', () => {
    const base = { source_type: 'material', source_id: 1, backend: 'chroma', operation: 'upsert', source_version: 1, attempt_count: 1 }
    expect(readinessOf({ retrieval_projection: { ...base, status: 'ready', chunk_count: 4, vector_chunk_count: 4 } }).key).toBe('ready')
    expect(readinessOf({ retrieval_projection: { ...base, status: 'failed', chunk_count: 0, vector_chunk_count: 0, last_error: 'timeout' } }).detail).toContain('timeout')
    expect(readinessOf({ retrieval_projection: { ...base, status: 'degraded', chunk_count: 3, vector_chunk_count: 0 } }).canRetry).toBe(true)
    expect(readinessOf({ retrieval_projection: { ...base, status: 'degraded', chunk_count: 3, vector_chunk_count: 0 } }, false).canRetry).toBe(false)
    expect(readinessOf({ retrieval_projection: null }).key).toBe('none')
  })
})

describe('outlineOf', () => {
  it('collects markdown headings and ignores code fences', () => {
    const text = '# 标题\n正文\n```\n# 不是标题\n```\n## 小节 ##\n第三章 导数'
    expect(outlineOf(text).map(o => [o.level, o.text])).toEqual([
      [1, '标题'],
      [2, '小节'],
      [2, '第三章 导数'],
    ])
  })
  it('is empty for missing content', () => {
    expect(outlineOf(null)).toEqual([])
  })
  it('records exact character offsets and keeps headingIndex strictly aligned with markdown headings', () => {
    const text = '# 标题\r\n第一章 概览\r\n正文\r\n## 小节一\r\n第二章 深入\r\n### 子节'
    const items = outlineOf(text)
    expect(items.map(o => ({ text: o.text, headingIndex: o.headingIndex }))).toEqual([
      { text: '标题', headingIndex: 0 },
      { text: '第一章 概览', headingIndex: null },
      { text: '小节一', headingIndex: 1 },
      { text: '第二章 深入', headingIndex: null },
      { text: '子节', headingIndex: 2 },
    ])
    for (const item of items) {
      expect(text.slice(item.offset)).toMatch(new RegExp(`^(?:#{1,4}\\s+)?${item.text.split(' ')[0]}`))
    }
  })
})

describe('length helpers', () => {
  it('counts CJK characters and Latin words', () => {
    expect(textLength('费曼复盘 is useful')).toBe(4 + 2)
    expect(readingMinutes('字'.repeat(1200))).toBe(3)
    expect(readingMinutes('')).toBe(0)
  })
})

describe('checkUpload', () => {
  it('accepts supported files including txt and images, and explains rejections', () => {
    expect(checkUpload({ name: 'a.PDF', size: 10 }).ok).toBe(true)
    expect(checkUpload({ name: 'notes.txt', size: 10 }).ok).toBe(true)
    expect(checkUpload({ name: 'diagram.png', size: 10 }).ok).toBe(true)
    expect(checkUpload({ name: 'old.doc', size: 10 }).reason).toContain('.docx')
    expect(checkUpload({ name: 'app.exe', size: 10 }).ok).toBe(false)
    expect(checkUpload({ name: 'e.md', size: 0 }).reason).toContain('空文件')
    expect(checkUpload({ name: 'big.pdf', size: 201 * 1024 * 1024 }).reason).toContain('200 MB')
    expect(checkUpload({ name: 'huge.png', size: 51 * 1024 * 1024 }).reason).toContain('50 MB')
  })
})

describe('filter and sort', () => {
  const items = [
    mat({ id: 1, title: '线性代数.pdf', file_type: 'pdf', project_ids: [7] }),
    mat({ id: 2, title: '费曼笔记.md', file_type: 'md', project_ids: [] }),
    mat({ id: 3, title: '概率论.pdf', file_type: 'pdf' }),
  ]
  it('filters by kind, project and title', () => {
    expect(filterMaterials(items, { query: '', kind: 'pdf', projectId: 'all' }).map(m => m.id)).toEqual([1, 3])
    expect(filterMaterials(items, { query: '', kind: 'all', projectId: 7 }).map(m => m.id)).toEqual([1])
    expect(filterMaterials(items, { query: '', kind: 'all', projectId: 'none' }).map(m => m.id)).toEqual([2, 3])
    expect(filterMaterials(items, { query: '费曼', kind: 'all', projectId: 'all' }).map(m => m.id)).toEqual([2])
  })
  it('sorts newest first by default and by title on request', () => {
    expect(sortMaterials(items, 'recent').map(m => m.id)).toEqual([3, 2, 1])
    expect(sortMaterials(items, 'title').map(m => m.id)).toHaveLength(3)
  })
  it('supports natural name_asc/name_desc, updated_desc/updated_asc, and created_desc/created_asc sort keys', () => {
    const naturalItems = [
      mat({ id: 10, title: '10. 第十讲.md', created_at: '2026-09-01T00:00:00Z', updated_at: '2026-09-09T00:00:00Z' }),
      mat({ id: 2, title: '2. 第二讲.md', created_at: '2026-09-04T00:00:00Z', updated_at: '2026-09-06T00:00:00Z' }),
      mat({ id: 1, title: '1. 第一讲.md', created_at: '2026-09-02T00:00:00Z', updated_at: '' }),
      mat({ id: 4, title: 'A_intro.md', created_at: '2026-09-03T00:00:00Z', updated_at: '2026-09-08T00:00:00Z' }),
      mat({ id: 5, title: '中文讲义.md', created_at: '2026-09-05T00:00:00Z', updated_at: '2026-09-05T00:00:00Z' }),
    ]
    expect(sortMaterials(naturalItems, 'name_asc').map(m => m.id)).toEqual([1, 2, 10, 4, 5])
    expect(sortMaterials(naturalItems, 'title').map(m => m.id)).toEqual([1, 2, 10, 4, 5])
    expect(sortMaterials(naturalItems, 'name_desc').map(m => m.id)).toEqual([5, 4, 10, 2, 1])
    // id 1 has empty updated_at -> falls back to created_at (2026-09-02)
    expect(sortMaterials(naturalItems, 'updated_desc').map(m => m.id)).toEqual([10, 4, 2, 5, 1])
    expect(sortMaterials(naturalItems, 'updated_asc').map(m => m.id)).toEqual([1, 5, 2, 4, 10])
    expect(sortMaterials(naturalItems, 'created_desc').map(m => m.id)).toEqual([5, 2, 4, 1, 10])
    expect(sortMaterials(naturalItems, 'recent').map(m => m.id)).toEqual([5, 2, 4, 1, 10])
    expect(sortMaterials(naturalItems, 'created_asc').map(m => m.id)).toEqual([10, 1, 4, 2, 5])
  })
})

describe('splitHighlight', () => {
  it('marks every occurrence of every term', () => {
    expect(splitHighlight('费曼复盘和费曼技巧', '费曼')).toEqual([
      { text: '费曼', hit: true },
      { text: '复盘和', hit: false },
      { text: '费曼', hit: true },
      { text: '技巧', hit: false },
    ])
  })
  it('escapes regex characters and handles an empty query', () => {
    expect(splitHighlight('a+b', 'a+')).toEqual([
      { text: 'a+', hit: true },
      { text: 'b', hit: false },
    ])
    expect(splitHighlight('text', '  ')).toEqual([{ text: 'text', hit: false }])
  })
})

describe('snippetAround', () => {
  it('centres on the first match and strips markdown', () => {
    const text = '# 标题\n' + '甲'.repeat(300) + '费曼复盘的关键' + '乙'.repeat(300)
    const snip = snippetAround(text, '费曼', 20, 40)
    expect(snip.startsWith('…')).toBe(true)
    expect(snip).toContain('费曼复盘')
    expect(snip).not.toContain('#')
  })
  it('falls back to the start when nothing matches', () => {
    expect(snippetAround('## 小节\n正文内容', '不存在', 50)).toBe('小节 正文内容')
  })
})

describe('stripLeadingTitle', () => {
  it('removes a first heading that repeats the title', () => {
    expect(stripLeadingTitle('# 间隔复习讲义\n\n## 1. 为什么', '间隔复习讲义.md')).toBe('## 1. 为什么')
    expect(stripLeadingTitle('# 主动学习与记忆方法速览\n正文', 'Demo：主动学习与记忆方法速览')).toBe('正文')
  })
  it('keeps unrelated headings', () => {
    expect(stripLeadingTitle('# 第一章\n正文', '线性代数讲义')).toBe('# 第一章\n正文')
  })
})


describe('LP4 backend/frontend outline parity', () => {
  it('detects all thirty chapter titles in a long Markdown source', () => {
    const chapters = Array.from({ length: 30 }, (_, i) => 'Chapter ' + (i + 1))
    const source = '# Book title\n' + chapters.map(title =>
      '## ' + title + '\n' + 'lesson body '.repeat(350)
    ).join('\n')
    const detected = outlineOf(source)
      .filter(entry => entry.level === 2)
      .map(entry => entry.text)
    expect(detected).toEqual(chapters)
  })
  it('recognizes Chinese part headings consistently', () => {
    const source = '第一部分 导论\n内容\n第二部分 理论\n内容\n第三部分 实践'
    expect(outlineOf(source).map(item => item.text)).toEqual(
      ['第一部分 导论', '第二部分 理论', '第三部分 实践'],
    )
  })
})
