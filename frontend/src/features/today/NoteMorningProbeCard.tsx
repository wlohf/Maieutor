import { useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { ArrowRight, BookOpen, FileText, Sparkles, X } from 'lucide-react'
import { useAuthStore } from '../../stores/authStore'
import { apiFetch } from '../../services/apiClient'
import {
  dismissNoteDiagnosisProbe,
  listNoteDiagnosisProbes,
  type NoteDiagnosisProbe,
} from '../../services/noteApi'
import { Button, IconButton, toast } from '../../ui'
import s from './NoteMorningProbeCard.module.css'

export function NoteMorningProbeCard({ probe: selected }: { probe?: NoteDiagnosisProbe | null }) {
  const userId = useAuthStore(st => st.user?.id ?? null)
  const navigate = useNavigate()
  const qc = useQueryClient()
  const [busyId, setBusyId] = useState<number | null>(null)
  const [hiddenId, setHiddenId] = useState<number | null>(null)

  const query = useQuery({
    queryKey: ['today', 'note-diagnosis-probes', userId],
    queryFn: () => listNoteDiagnosisProbes(1),
    enabled: userId != null && selected === undefined,
    staleTime: 60_000,
    retry: false,
  })

  const probe = selected === undefined ? query.data?.[0] : selected
  if (!userId || !probe?.socratic_probe || probe.status !== 'probe_ready' || probe.id === hiddenId) return null

  const takeAction = async (discuss: boolean) => {
    setBusyId(probe.id)
    try {
      if (discuss) {
        const { item } = await apiFetch<{ item: NoteDiagnosisProbe }>(
          `/api/notes/diagnosis-probes/${probe.id}/surface`, { method: 'POST' },
        )
        if (item.id !== probe.id || item.status !== 'surfaced' || !item.socratic_probe) throw new Error()
        if (useAuthStore.getState().user?.id !== userId) return
        navigate(`/?${new URLSearchParams({
          probe: item.socratic_probe,
          probe_hook_id: `chk:note_diag:${item.id}`,
          probe_title: item.note_title,
          probe_badge: '来自昨日笔记的思考',
          probe_role: 'check',
        })}`)
      } else if (!await dismissNoteDiagnosisProbe(probe.id)) {
        throw new Error()
      }
      setHiddenId(probe.id)
      qc.setQueryData<NoteDiagnosisProbe[]>(
        ['today', 'note-diagnosis-probes', userId],
        prev => (prev ?? []).filter(item => item.id !== probe.id),
      )
      void qc.invalidateQueries({ queryKey: ['coach', 'focus'] })
      void qc.invalidateQueries({ queryKey: ['today', 'primary-action'] })
    } catch {
      toast.error('操作失败，请稍后重试')
    } finally {
      setBusyId(null)
    }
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
          onClick={() => void takeAction(false)}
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
        <Button size="sm" variant="primary" icon={<ArrowRight />} disabled={busyId === probe.id} onClick={() => void takeAction(true)}>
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
          onClick={() => void takeAction(false)}
        >
          先略过
        </Button>
      </footer>
    </section>
  )
}
