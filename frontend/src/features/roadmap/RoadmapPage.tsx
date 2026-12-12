import { useEffect, useMemo, useState } from 'react'
import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import { useLocation, useNavigate, useSearchParams } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import {
  ArrowRight, BookOpenCheck, CheckCircle2,
  CircleHelp, ClipboardCheck, Compass, Grid3x3, LockKeyhole,
  Network, RefreshCcw, Route as RouteIcon, ChevronDown, Settings2, Timer,
} from 'lucide-react'
import { Button, Dialog, Empty, Notice, Page, Segmented, Tabs } from '../../ui'
import { usePageChrome } from '../../app/shell/shellStore'
import { getApiErrorMessage } from '../../services/apiClient'
import {
  getLearningRoadmap, type LearningRoadmap, type RoadmapChoice,
  type RoadmapNode, type RoadmapStatus,
} from '../../services/learningRoadmapApi'
import { tr } from '../../i18n'
import s from './roadmap.module.css'
import { RoadmapSetupPanel } from './RoadmapSetupPanel'
import { RoadmapCanvas } from './RoadmapCanvas'
import { RoadmapMap } from './RoadmapMap'
import { AdaptivePlanPanel } from './AdaptivePlanPanel'
import { InterviewPracticePanel } from './InterviewPracticePanel'
import { confirmedAiCourseV2 } from './courseLabel'
import { DirectRetest, GoalOutcomePanel } from './GoalOutcomePanel'
import { MaterialMasteryPanel } from './MaterialMasteryPanel'
import { AnchorCaseCard } from './AnchorCaseCard'

const STATE_ICON: Record<RoadmapStatus, typeof CircleHelp> = {
  needs_diagnosis: CircleHelp,
  not_started: Compass,
  learning: BookOpenCheck,
  needs_validation: ClipboardCheck,
  mastered: CheckCircle2,
}
const SOURCE_CATEGORY: Record<string, string> = {
  direct: '直接练习', indirect: '间接行为', manual: '用户自述', legacy: '历史数据',
}

function isChoice(value: string | null): value is RoadmapChoice {
  return value === 'auto' || /^goal:[1-9]\d*$/.test(value ?? '')
}

export function findRoadmapNode(data: LearningRoadmap | undefined, key: string | null): RoadmapNode | undefined {
  const nodes = data?.stages.flatMap(stage => stage.nodes) ?? []
  return nodes.find(node => node.key === key) ??
    nodes.find(node => node.key === data?.summary.next_node_key) ??
    nodes[0]
}

function StateTag({ node }: { node: RoadmapNode }) {
  const Icon = STATE_ICON[node.status]
  return (
    <span className={s.stateTag} data-state={node.status}>
      <Icon size={14} aria-hidden="true" />
      {node.status_label}
      {node.review_due && <span className={s.due}>{tr('复习到期')}</span>}
    </span>
  )
}

function NodeDetails({ node, onNavigate }: { node: RoadmapNode; onNavigate: (path: string) => void }) {
  const dimEntries = Object.entries(node.dimensions ?? {})
  const provenDims = dimEntries.filter(([, d]) => d.direct_count > 0).length
  const primaryLabel = node.review_due ? tr('去复习') : tr(node.action.label)
  const primaryPath = node.review_due ? '/review' : node.action.path

  return (
    <section className={s.details} aria-label={tr('节点详情')} key={node.key}>
      <div className={s.detailsTitle}>
        <div className={s.detailsEyebrowRow}>
          <span className={s.eyebrow}>{tr('当前节点')}</span>
          <StateTag node={node} />
        </div>
        <h2>{node.title}</h2>
      </div>

      {/* Compact learner-facing signal: progress & prerequisite hint only (AI reasoning stays with the coach) */}
      <div className={s.nodeQuickMeta}>
        <span>{tr('能力实测')} <b>{provenDims}/{dimEntries.length || 5}</b></span>
        {node.suggested_prerequisites.length > 0 && (
          <span>{tr('先修')}：{node.suggested_prerequisites.slice(0, 2).join(' · ')}</span>
        )}
      </div>

      {/* Focused 1 primary + 1 secondary action */}
      <div className={s.nodePrimaryAction}>
        <Button variant="primary" size="sm" onClick={() => onNavigate(primaryPath)}>
          {primaryLabel} <ArrowRight size={15} aria-hidden="true" />
        </Button>
        <Button
          variant="secondary"
          size="sm"
          onClick={() => onNavigate(`/pomodoro?focus_title=${encodeURIComponent(node.title)}&quick=25`)}
        >
          <Timer size={14} aria-hidden="true" /> {tr('带此节点去专注')}
        </Button>
      </div>

      <details className={s.nodeDisclosure}>
        <summary><span>{tr('完成条件')}</span><ChevronDown size={15} aria-hidden="true" /></summary>
        <div className={s.markdownBody}><ReactMarkdown remarkPlugins={[remarkGfm]}>{node.assessment_criteria}</ReactMarkdown></div>
        <div className={s.detailsSection}>
          <h3>{tr('自测与验收')}</h3>
          <InterviewPracticePanel nodeKey={node.key} nodeTitle={node.title} />
        </div>
      </details>

      <details className={s.nodeDisclosure}>
        <summary><span>{tr('五维证据与知识星图')}</span><ChevronDown size={15} aria-hidden="true" /></summary>
        <div className={s.detailsSection}>
          <h3>{tr('五维能力证据')}</h3>
          <div className={s.dimensions}>
            {dimEntries.map(([key, dimension]) => (
              <div className={s.dimension} key={key}>
                <span>{dimension.label}</span>
                <strong>{dimension.direct_count > 0
                  ? tr('有直接证据') + ` · ${dimension.direct_count}`
                  : tr('待实测')}</strong>
              </div>
            ))}
          </div>
          <p className={s.smallPrint}>{tr('AI Coding 生成项目不算独立实现；证据不足时不推定掌握度。')}</p>
        </div>

        <div className={s.detailsSection}>
          <h3>{tr('可追溯学习证据')}</h3>
          {node.diagnostic_evidence && (
            <div className={s.diagnosticEvidence}>
              <strong>{tr('摸底回答')}</strong>
              <span>{node.diagnostic_evidence.feedback || tr('已记录摸底回答')}</span>
              <small>{tr('摸底不会单次认证“已掌握”')} · {node.diagnostic_evidence.hint_used ? tr('使用过提示') : tr('未记录提示')}</small>
            </div>
          )}
          {node.evidence.length === 0 ? (
            <div className={s.emptyEvidence}>
              <LockKeyhole size={16} aria-hidden="true" />
              <span>{tr('尚无与该节点准确匹配的个人概念练习证据。')}</span>
            </div>
          ) : (
            <ul className={s.evidenceList}>
              {node.evidence.map(item => (
                <li key={item.id}>
                  <strong>{tr(SOURCE_CATEGORY[item.category] || '其他来源')}</strong>
                  <span>{item.kind} · {item.source_type}
                    {item.source_id ? ` #${item.source_id}` : ''}
                  </span>
                  <small>{item.observed_at ? item.observed_at.slice(0, 10) : tr('时间未知')}
                    {' · '}{item.independent && item.hint_free
                      ? tr('记录为独立无提示') : tr('未证明独立无提示')}
                  </small>
                </li>
              ))}
            </ul>
          )}
          {node.confirmed_prerequisites.length > 0 && (
            <p className={s.muted}>
              <Network size={14} aria-hidden="true" /> {tr('已确认先修')}：{node.confirmed_prerequisites.join(' · ')}
            </p>
          )}
          <div className={s.actions}>
            <Button
              variant="secondary"
              size="sm"
              onClick={() => onNavigate(node.concept_ids[0] ? `/graph?concept=${node.concept_ids[0]}` : '/graph')}
            >
              {tr('在知识星图查看证据')}
            </Button>
          </div>
        </div>
      </details>
    </section>
  )
}

export function RoadmapPage() {
  usePageChrome({ title: '学习路线' })
  const [params] = useSearchParams()
  if (params.has('retest_id')) return <DirectRetest key={params.toString()} params={params} />
  return <RoadmapContent />
}

function RoadmapContent() {
  const navigate = useNavigate()
  const location = useLocation()
  const [params, setParams] = useSearchParams()
  const importedText = (location.state as { roadmapOutline?: unknown } | null)?.roadmapOutline
  const initialImport = typeof importedText === 'string' ? importedText : undefined
  const [canvasOpen, setCanvasOpen] = useState(() => Boolean(initialImport || params.get('draft')))
  const [manageOpen, setManageOpen] = useState(false)
  const [manageTab, setManageTab] = useState<'route' | 'schedule' | 'outcome'>('route')
  const storedDraftId = Number(params.get('draft')) || null
  useEffect(() => {
    if (initialImport || storedDraftId) {
      setCanvasOpen(true)
      setManageOpen(false)
    }
  }, [initialImport, storedDraftId])
  const closeCanvas = () => {
    setCanvasOpen(false)
    const next = new URLSearchParams(params)
    next.delete('draft')
    setParams(next, { replace: true })
    navigate({ pathname: location.pathname, search: next.toString() ? '?' + next.toString() : '' }, { replace: true, state: null })
  }
  const activeTab: 'route' | 'materials' = params.get('tab') === 'materials' ? 'materials' : 'route'
  const switchTab = (nextTab: 'route' | 'materials') => {
    const next = new URLSearchParams(params)
    if (nextTab === 'materials') next.set('tab', 'materials')
    else next.delete('tab')
    setParams(next, { replace: true })
  }
  const choice = isChoice(params.get('view')) ? params.get('view') as RoadmapChoice : 'auto'
  const [selected, setSelected] = useState<string | null>(null)
  const linkGoalId = Number(params.get('goal_id')) || undefined
  const query = useQuery({
    queryKey: ['learning-roadmap', 'current', choice, linkGoalId],
    queryFn: () => getLearningRoadmap(choice, linkGoalId),
    retry: false, staleTime: 30_000,
  })
  const data = query.data
  const activeNode = useMemo(() => findRoadmapNode(data, selected), [data, selected])

  const pickChoice = (value: RoadmapChoice) => {
    setParams(value === 'auto' ? {} : { view: value })
    setSelected(null)
  }

  return (
    <Page width="wide">
      <div className={s.page}>
        {/* Single clean top bar: route switcher + view toggle + single manage button */}
        <header className={s.compactBar}>
          <div className={s.compactLeft}>
            {data && activeTab === 'route' ? (
              <div className={s.routePickerWrap}>
                <select
                  className={s.routeTitleSelect}
                  aria-label={tr('切换目标或方向')}
                  value={choice}
                  onChange={event => pickChoice(event.target.value as RoadmapChoice)}
                >
                  <option value="auto">{data.direction.title}</option>
                  {data.goal_options.map(goal => (
                    <option key={goal.id} value={`goal:${goal.id}`}>
                      {goal.title}{goal.id === data.goal?.id && confirmedAiCourseV2(data) ? ' · ' + tr('课程 V2') : ''}
                    </option>
                  ))}
                </select>
                <span className={s.routeVersionTag}>
                  {data.confirmed && data.active_version
                    ? `${tr('已确认')} v${data.active_version.version}`
                    : tr('候选')}
                </span>
              </div>
            ) : (
              <h1 className={s.compactHeading}>{tr('学习路线图')}</h1>
            )}
          </div>

          <div className={s.compactRight}>
            <Segmented
              size="sm"
              ariaLabel={tr('学习地图视图')}
              value={activeTab}
              onChange={switchTab}
              options={[
                { value: 'route', label: tr('路线版图'), icon: <RouteIcon size={14} /> },
                { value: 'materials', label: tr('资料掌握谱'), icon: <Grid3x3 size={14} /> },
              ]}
            />
            {data && activeTab === 'route' && !canvasOpen && (
              <Button size="sm" variant="secondary" onClick={() => setManageOpen(true)}>
                <Settings2 size={14} aria-hidden="true" /> {tr('管理')}
              </Button>
            )}
          </div>
        </header>

        {activeTab === 'materials' ? (
          <MaterialMasteryPanel />
        ) : query.isLoading ? (
          <div className={s.loading} role="status">{tr('正在读取目标与学习证据…')}</div>
        ) : query.isError ? (
          <Notice tone="danger" title={tr('学习路线暂时不可用')}>
            <p>{getApiErrorMessage(query.error, '请稍后重试。')}</p>
            <Button size="sm" variant="secondary" onClick={() => void query.refetch()}>
              <RefreshCcw size={14} aria-hidden="true" /> {tr('重新加载')}
            </Button>
          </Notice>
        ) : data && !data.goal && !data.goal_options.length && !data.confirmed ? (
          <Notice title={tr('还没有学习路线')}>
            <p>{tr('创建学习目标后，可以使用教练 /roadmap 规划并确认自己的学习路线。')}</p>
            <Button size="sm" variant="secondary" onClick={() => navigate('/goals')}>
              {tr('创建学习目标')}
            </Button>
          </Notice>
        ) : data && canvasOpen ? (
          <RoadmapCanvas roadmap={data} initialImport={initialImport} initialDraftId={storedDraftId}
            onClose={closeCanvas}
            onDraft={id => { const next = new URLSearchParams(params); if (id) next.set('draft', String(id)); else next.delete('draft'); setParams(next, { replace: true }) }}
            onConfirmed={() => query.refetch()} />
        ) : data ? (
          <>
            <div className={s.columns}>
              <RoadmapMap
                stages={data.stages}
                selectedKey={activeNode?.key ?? null}
                currentKey={data.summary.next_node_key}
                onSelect={key => setSelected(key)}
              />
              <div className={s.detailColumn}>
                {activeNode && <NodeDetails node={activeNode} onNavigate={navigate} />}
              </div>
            </div>

            {data.goal?.id ? (
              <AnchorCaseCard key={data.goal.id} goalId={data.goal.id} goalTitle={data.goal.title} />
            ) : null}

            {/* Unified Management Dialog: keeps all low-frequency settings off the main stage */}
            <Dialog
              open={manageOpen}
              onOpenChange={setManageOpen}
              width={48}
              title={tr('路线与学习管理')}
              description={tr('编辑路线结构、调整每周时间预算或设置目标验收方式。')}
            >
              <div className={s.manageBody}>
                <Tabs
                  value={manageTab}
                  onValueChange={v => setManageTab(v as 'route' | 'schedule' | 'outcome')}
                  ariaLabel={tr('管理分类')}
                  items={[
                    { value: 'route', label: tr('路线规划') },
                    { value: 'schedule', label: tr('日程与预算') },
                    { value: 'outcome', label: tr('验收方式') },
                  ]}
                />

                {manageTab === 'route' && (
                  <div className={s.manageSection}>
                    <p className={s.headDescription}>{data.direction.reason}</p>
                    <div className={s.setupEntry}>
                      <RoadmapSetupPanel roadmap={data} onConfirmed={() => query.refetch()} />
                      <Button
                        size="sm"
                        variant="secondary"
                        onClick={() => {
                          setManageOpen(false)
                          setCanvasOpen(true)
                        }}
                      >
                        {tr('编辑路线 / 导入方案')}
                      </Button>
                    </div>
                    <p className={s.smallPrint}>
                      {tr('路线状态只从本人现有证据派生；学习时长、自述与 AI Coding 结果不自动证明掌握。')}
                      {' '}{data.summary.progress_denominator} · {data.summary.mastered_definition}
                    </p>
                  </div>
                )}

                {manageTab === 'schedule' && (
                  <AdaptivePlanPanel roadmap={data} onTasksChanged={() => query.refetch()} />
                )}

                {manageTab === 'outcome' && (
                  data.goal?.id ? (
                    <GoalOutcomePanel key={data.goal.id} goalId={data.goal.id} />
                  ) : (
                    <Empty
                      align="start"
                      icon={<ClipboardCheck size={18} aria-hidden="true" />}
                      title={tr('请先选择或创建学习目标')}
                      body={tr('验收方式需要绑定具体学习目标。请在顶部下拉框切换到一个已有目标，或前往目标页新建后再配置。')}
                      actions={
                        <Button
                          size="sm"
                          variant="secondary"
                          onClick={() => {
                            setManageOpen(false)
                            navigate('/goals')
                          }}
                        >
                          {tr('前往学习目标')}
                        </Button>
                      }
                    />
                  )
                )}
              </div>
            </Dialog>
          </>
        ) : null}
      </div>
    </Page>
  )
}
