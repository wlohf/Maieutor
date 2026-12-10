import { useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { ArrowRight, BookOpen, FileText, Sparkles, X } from 'lucide-react'
import { useAuthStore } from '../../stores/authStore'
import {
  dismissNoteDiagnosisProbe,
  listNoteDiagnosisProbes,
  resolveNoteDiagnosisProbe,
  type NoteDiagnosisProbe,
} from '../../services/noteApi'
import { Button, IconButton, toast } from '../../ui'
import s from './NoteMorningProbeCard.module.css'

export function NoteMorningProbeCard() {
  const userId = useAuthStore(st => st.user?.id ?? null)
  const navigate = useNavigate()
  const qc = useQueryClient()
  const [busyId, setBusyId] = useState<number | null>(null)

  const query = useQuery({
    queryKey: ['today', 'note-diagnosis-probes', userId],
    queryFn: () => listNoteDiagnosisProbes(2),
    enabled: userId != null,
    staleTime: 60_000,
    retry: false,
  })

  const probe: NoteDiagnosisProbe | undefined = query.data?.[0]
  if (!probe || !probe.socratic_probe) return null

  const handleDismiss = async () => {
    setBusyId(probe.id)
    try {
      await dismissNoteDiagnosisProbe(probe.id)
      qc.setQueryData<NoteDiagnosisProbe[]>(
        ['today', 'note-diagnosis-probes', userId],
        prev => (prev ?? []).filter(item => item.id !== probe.id),
      )
      void qc.invalidateQueries({ queryKey: ['coach', 'focus'] })
    } catch {
      toast.error('操作失败，请稍后重试')
    } finally {
      setBusyId(null)
    }
  }

  const handleDiscuss = () => {
    void resolveNoteDiagnosisProbe(probe.id)
    const contextParts = [
      `来自昨日个人笔记《${probe.note_title || '未命名笔记'}》的思考`,
      probe.note_excerpt ? `笔记原句：「${probe.note_excerpt}」` : '',
      probe.material_title ? `关联权威资料：《${probe.material_title}》` : '',
    ].filter(Boolean)
    const askPrompt =
      `昨天我写了笔记《${probe.note_title || '个人笔记'}》，你提出了一个很有意思的反例/场景问题：「${probe.socratic_probe}」。`
      + '请先听我说说我的直觉，再用苏格拉底追问带我把边界理清楚，先别直接给答案。'
    navigate(`/?${new URLSearchParams({ ask: askPrompt, context: contextParts.join(' · ') })}`)
  }

  return (
    <section className={s.card} aria-label="来自昨日笔记的思考">
      <header className={s.head}>
        <span className={s.badge}>
          <Sparkles aria-hidden />
          来自昨日笔记的思考
        </span>
        <span className={s.meta}>
          {probe.note_title ? `《${probe.note_title}》` : '近期笔记'}
          {probe.material_title ? ` · 对照《${probe.material_title}》` : ''}
        </span>
        <IconButton
          label="暂不探讨"
          size="sm"
          disabled={busyId === probe.id}
          onClick={() => void handleDismiss()}
        >
          <X />
        </IconButton>
      </header>

      <p className={s.question}>{probe.socratic_probe}</p>

      {(probe.note_excerpt || probe.material_evidence) && (
        <details className={s.evidence}>
          <summary className={s.evidenceSummary}>展开查看笔记原句与资料依据（不剧透结论）</summary>
          <div className={s.evidenceBody}>
            {probe.note_excerpt && (
              <div className={s.evidenceItem}>
                <span className={s.evidenceLabel}>
                  <FileText aria-hidden />
                  你的笔记摘录
                </span>
                <p>{probe.note_excerpt}</p>
              </div>
            )}
            {probe.material_evidence && (
              <div className={s.evidenceItem}>
                <span className={s.evidenceLabel}>
                  <BookOpen aria-hidden />
                  权威资料依据
                </span>
                <p>{probe.material_evidence}</p>
              </div>
            )}
          </div>
        </details>
      )}

      <footer className={s.actions}>
        <Button size="sm" variant="primary" icon={<ArrowRight />} onClick={handleDiscuss}>
          和教练聊聊这个场景
        </Button>
        <Button
          size="sm"
          variant="ghost"
          disabled={busyId === probe.id}
          onClick={() => navigate(`/notes?noteId=${probe.note_id}`)}
        >
          打开原笔记
        </Button>
        <Button
          size="sm"
          variant="ghost"
          loading={busyId === probe.id}
          onClick={() => void handleDismiss()}
        >
          先略过
        </Button>
      </footer>
    </section>
  )
}
