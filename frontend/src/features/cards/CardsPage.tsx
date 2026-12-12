import { useEffect, useMemo, useRef, useState } from 'react'
import { useNavigate, useSearchParams } from 'react-router-dom'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { ArrowUpDown, Check, ChevronDown, ChevronUp, CornerUpLeft, FolderOpen, Layers, MessageCircleQuestion, MessageSquareText, MoreHorizontal, Pencil, Play, Plus, Search, Tag, Trash2, X } from 'lucide-react'
import { Badge, Button, Chip, Confirm, Empty, IconButton, Input, Menu, Notice, Segmented, Skeleton, toast } from '../../ui'
import { useOfflineAnki } from '../../hooks/useOfflineAnki'
import { useSyncStatus } from '../../sync/useSyncStatus'
import { syncEngine } from '../../sync/SyncEngine'
import { db as studyDb } from '../../db/studyDb'
import { autoTagUnclassifiedAnkiCards, retractAnkiCard } from '../../services/ankiApi'
import { getConversationPath } from '../../services/conversationRoute'
import { getApiErrorMessage } from '../../services/apiClient'
import { convertSideThreadToAnki, listSideThreads, patchSideThread, type SideThreadItem } from '../../services/sideThreadsApi'
import { usePageChrome } from '../../app/shell/shellStore'
import { qk } from '../../app/queryClient'
import { parseServerTime } from '../../lib/dates'
import { tr, trf } from '../../i18n'
import {
  STATE_META,
  countDeck,
  filterDeck,
  groupedTaxonomy,
  isUnclassifiedCard,
  scheduleLabel,
  offlineSessionQueue,
  localStudyCard,
  type LocalStudyCard,
  stateOf,
  tagsOf,
  type DeckFilter,
} from './cardModel'
import { StudySession } from './StudySession'
import { CardDialog, CsvDialog } from './CardDialogs'
import s from './cards.module.css'

const PAGE = 40

// A live query may still show the pre-sync deck when syncAll resolves. Check the
// requested server ID and its local operations in the same post-sync snapshot.
async function readDueCard(db: typeof studyDb, id: number) {
  return db.transaction('r', db.ankiCards, db.opQueue, async () => {
    const card = await db.ankiCards.where('_serverId').equals(id).first()
    if (!card || card.retracted_at || card._syncStatus !== 'synced' || !card.front.trim() || !card.back.trim()) return
    const due = parseServerTime(card.due_at)
    if (!due || due.getTime() > Date.now()) return
    const pending = await db.opQueue.where({ module: 'ankiCards', localId: card._localId }).first()
    if (!pending) return localStudyCard(card, new Set())
  })
}

export function CardsPage() {
  const navigate = useNavigate()
  const [params, setParams] = useSearchParams()
  const targeted = params.get('start') === '1' && params.has('card_id')
  const [unavailable, setUnavailable] = useState(false)
  const qc = useQueryClient()
  const offline = useOfflineAnki()
  const sync = useSyncStatus()
  const [session, setSession] = useState<LocalStudyCard[] | null>(null)
  const syncedOnMount = useRef(false)
  useEffect(() => {
    if (session || (!targeted && syncedOnMount.current)) return
    syncedOnMount.current = true
    const db = studyDb
    const syncing = syncEngine.syncAll()
    if (!targeted) return

    let cancelled = false
    const open = async () => {
      await syncing
      const id = Number(params.get('card_id'))
      if (cancelled || syncEngine.getSnapshot().status === 'error' || params.getAll('card_id').length !== 1
        || !Number.isSafeInteger(id) || id <= 0 || String(id) !== params.get('card_id')) return
      return readDueCard(db, id)
    }
    void open().catch(() => undefined).then(card => {
      if (cancelled || db !== studyDb) return
      setUnavailable(!card)
      if (card) setSession([card])
      else void qc.invalidateQueries({ queryKey: ['today', 'primary-action'] })
      const next = new URLSearchParams(params)
      next.delete('start')
      next.delete('card_id')
      setParams(next, { replace: true })
    })
    return () => { cancelled = true }
  }, [params, qc, session, setParams, targeted])
  const [filter, setFilter] = useState<DeckFilter>('all')
  const [category, setCategory] = useState<string | null>(null)
  const [tag, setTag] = useState<string | null>(null)
  const [query, setQuery] = useState('')
  const [shown, setShown] = useState(PAGE)
  const [taxonomyOpen, setTaxonomyOpen] = useState(false)
  const [editing, setEditing] = useState<{ card: LocalStudyCard | null } | null>(null)
  const [csvOpen, setCsvOpen] = useState(false)
  const [busyBlindspotId, setBusyBlindspotId] = useState<number | null>(null)
  const silentBackfilledRef = useRef(false)
  const pendingBlindspots = useQuery({
    queryKey: ['side-threads', 'pending-anki'],
    queryFn: () => listSideThreads({ pendingAnki: true, limit: 8 }),
    enabled: sync.online,
    staleTime: 30_000,
    retry: false,
  })
  const blindspots = pendingBlindspots.data ?? []

  const makeCardFromBlindspot = async (item: SideThreadItem) => {
    setBusyBlindspotId(item.id)
    try {
      await convertSideThreadToAnki(item.id)
      qc.setQueryData<SideThreadItem[]>(['side-threads', 'pending-anki'], prev => (prev ?? []).filter(x => x.id !== item.id))
      await syncEngine.syncAll()
      toast.success(`已为「${item.term}」生成记忆卡`)
    } catch (error) {
      toast.error(getApiErrorMessage(error, '生成记忆卡失败'))
    } finally {
      setBusyBlindspotId(null)
    }
  }

  const dismissBlindspot = async (item: SideThreadItem) => {
    setBusyBlindspotId(item.id)
    try {
      await patchSideThread(item.id, { anki_dismissed: true })
      qc.setQueryData<SideThreadItem[]>(['side-threads', 'pending-anki'], prev => (prev ?? []).filter(x => x.id !== item.id))
    } catch (error) {
      toast.error(getApiErrorMessage(error, '操作失败'))
    } finally {
      setBusyBlindspotId(null)
    }
  }
  const [removing, setRemoving] = useState<LocalStudyCard | null>(null)

  const cards = useMemo(() => offline.cards.map(c => localStudyCard(c, offline.pendingReviews)), [offline.cards, offline.pendingReviews])
  const counts = useMemo(() => countDeck(cards), [cards])
  const taxonomyGroups = useMemo(() => groupedTaxonomy(cards), [cards])
  const activeGroup = useMemo(
    () => (category ? taxonomyGroups.find(g => !g.uncategorized && g.category === category) ?? null : null),
    [category, taxonomyGroups],
  )
  const unclassifiedCount = useMemo(() => cards.filter(c => c.serverId && isUnclassifiedCard(c)).length, [cards])
  const filtered = useMemo(() => filterDeck(cards, filter, tag, query, Date.now(), category), [cards, filter, tag, query, category])
  const today = useMemo(() => offlineSessionQueue(cards), [cards, sync.status])
  const dueCount = today.filter(c => stateOf(c) === 'due').length
  const newCount = today.length - dueCount
  const waiting = cards.filter(c => c.pendingReview).length
  const pendingChanges = cards.some(c => c.syncStatus !== 'synced')

  usePageChrome({ title: '记忆卡' })

  const refresh = () => {
    void syncEngine.syncAll()
    void qc.invalidateQueries({ queryKey: ['anki'] })
    void qc.invalidateQueries({ queryKey: ['coach', 'focus'] })
    void qc.invalidateQueries({ queryKey: ['auto-daily-handoff'] })
    void qc.invalidateQueries({ queryKey: ['today', 'primary-action'] })
    void qc.invalidateQueries({ queryKey: qk.dashboard })
  }

  // Silently classify unclassified auto-cards in the background without exposing manual buttons.
  useEffect(() => {
    if (!sync.online || unclassifiedCount === 0 || silentBackfilledRef.current) return
    silentBackfilledRef.current = true
    void autoTagUnclassifiedAnkiCards(30).then(res => {
      if (res && res.updated > 0) void syncEngine.syncAll()
    })
  }, [sync.online, unclassifiedCount])

  if (session) {
    return (
      <div className={s.page}>
        <StudySession
          queue={session}
          onReview={(card, quality) => offline.reviewCard(String(card.id), quality)}
          onExit={reviewed => {
            setSession(null)
            setUnavailable(false)
            refresh()
            if (reviewed > 0) void qc.invalidateQueries({ queryKey: ['review'] })
          }}
        />
      </div>
    )
  }

  if (targeted) return <div className={s.page}><Skeleton height={160} /></div>

  const loading = offline.loading
  return (
    <div className={s.page}>
      <header className={s.head}>
        <div>
          <h1 className={s.title}>记忆卡</h1>
          <p className={s.lead}>
            {cards.length === 0 ? (
              '把值得记住的东西写成一问一答，按间隔复习。'
            ) : (
              <>
                共 <strong>{counts.total}</strong> 张，<strong>{counts.mature}</strong> 张进入长间隔复习
                {counts.learning > 0 && (
                  <>
                    ，<strong>{counts.learning}</strong> 张在学习中
                  </>
                )}
                。
              </>
            )}
          </p>
        </div>
        <div className={s.headActions}>
          <Button variant="secondary" icon={<Plus />} onClick={() => setEditing({ card: null })}>
            写一张卡
          </Button>
          <Menu
            items={[{ key: 'csv', label: '导入 / 导出 CSV', icon: <ArrowUpDown />, onSelect: () => sync.online ? setCsvOpen(true) : toast.info('导入和导出 CSV 需要联网') }]}
            trigger={
              <IconButton label="更多">
                <MoreHorizontal />
              </IconButton>
            }
          />
        </div>
      </header>

      {unavailable && (
        <Notice role="status" tone="warning" title={tr('暂时无法开始这条建议')}
          actions={<Button size="sm" onClick={() => navigate('/today')}>{tr('回到今天')}</Button>} />
      )}
      {(!sync.online || pendingChanges || waiting > 0) && <Notice tone="ink" title={!sync.online ? '离线模式' : '本机改动等待同步'}>
        可以创建和复习本机卡片，联网后会自动同步。{waiting > 0 && trf('{0} 张卡的自评等待同步，暂不重复出题。', [waiting])}
      </Notice>}
      {(sync.status === 'error' || sync.failedCount > 0) && <Notice tone="warning" title="同步未完成" actions={<Button size="sm" loading={sync.status === 'syncing'} onClick={() => void syncEngine.retryFailed()}>重试同步</Button>}>
        {sync.lastError || '本机改动已保留，请重试。'}
      </Notice>}
      {cards.some(c => c.syncStatus === 'conflicted') && <Notice tone="warning">部分卡片有同步冲突，已暂停复习。请在账户菜单的同步冲突中选择保留的版本。</Notice>}
      {sync.online && blindspots.length > 0 && (
        <section className={s.blindspots} aria-label="对话中沉淀的待制卡概念">
          <div className={s.blindspotsHead}>
            <span className={s.blindspotsTitle}>
              <MessageCircleQuestion size={16} aria-hidden />
              你在对话小窗中问过 <strong>{blindspots.length}</strong> 个概念，可以顺手制成复习卡
            </span>
          </div>
          <ul className={s.blindspotList}>
            {blindspots.map(item => (
              <li key={item.id} className={s.blindspotItem}>
                <div className={s.blindspotText}>
                  <div className={s.blindspotTop}>
                    <strong>{item.term}</strong>
                    <Badge tone={item.status === 'needs_review' ? 'warning' : 'neutral'}>
                      {item.status === 'needs_review' ? '待巩固' : '已理清'}
                    </Badge>
                  </div>
                  <p>{item.review_prompt || item.resolution_summary}</p>
                </div>
                <div className={s.blindspotActions}>
                  <Button
                    size="sm"
                    variant="secondary"
                    loading={busyBlindspotId === item.id}
                    onClick={() => void makeCardFromBlindspot(item)}
                  >
                    一键制卡
                  </Button>
                  <Button
                    size="sm"
                    variant="ghost"
                    disabled={busyBlindspotId === item.id}
                    onClick={() => void dismissBlindspot(item)}
                  >
                    暂不需要
                  </Button>
                </div>
              </li>
            ))}
          </ul>
        </section>
      )}
      {loading ? (
        <Skeleton height={96} radius={14} style={{ marginBottom: 32 }} />
      ) : cards.length > 0 ? (
        <section className={s.today} data-empty={today.length === 0 || undefined} aria-label="今天的复习">
          <span className={s.stack} aria-hidden>
            <span />
            <span />
            <span>{today.length || <Check aria-label="已完成" />}</span>
          </span>
          <div className={s.todayText}>
            <h2 className={s.todayTitle}>{today.length > 0 ? `今天有 ${today.length} 张卡等你` : waiting > 0 ? '本机可复习的卡已完成' : '本机暂时没有到期卡'}</h2>
            <p className={s.todayMeta}>
              {today.length > 0
                ? [dueCount > 0 && `${dueCount} 张到期复习`, newCount > 0 && `${newCount} 张新卡`].filter(Boolean).join(' · ') + ' · 大约 ' + Math.max(1, Math.round(today.length * 0.4)) + ' 分钟'
                : waiting > 0 ? tr('同步后会按本次自评更新排期。') : '编辑或有冲突的卡需先完成同步，也可以写几张新卡。'}
            </p>
          </div>
          {today.length > 0 ? (
            <Button variant="primary" icon={<Play />} onClick={() => setSession(today)}>
              开始复习
            </Button>
          ) : (
            <Button variant="secondary" onClick={() => navigate('/wrong-questions')}>
              去看错题
            </Button>
          )}
        </section>
      ) : null}

      {offline.error ? (
        <Notice tone="danger" title="本机卡组没能读取">{offline.error}。请检查浏览器存储权限并刷新页面。</Notice>
      ) : !loading && cards.length === 0 ? (
        <Empty
          icon={<Layers />}
          title="还没有记忆卡"
          body="平时和教练对话时，薄弱知识点会在后台自动沉淀成记忆卡；你也可以随时手动补记。"
          actions={
            <>
              <Button variant="primary" icon={<Plus />} onClick={() => setEditing({ card: null })}>
                写第一张卡
              </Button>
              <Button variant="ghost" icon={<MessageSquareText />} onClick={() => navigate('/?ask=帮我把最近学的内容整理成几张一问一答的记忆卡，先给我草案')}>
                问教练
              </Button>
            </>
          }
        />
      ) : (
        !loading && (
          <section aria-labelledby="deck-title">
            <div className={s.deckHead}>
              <h2 id="deck-title" className={s.deckTitle}>
                卡组
              </h2>
              <Segmented
                ariaLabel="按状态筛选"
                size="sm"
                value={filter}
                onChange={v => {
                  setFilter(v)
                  setShown(PAGE)
                }}
                options={[
                  { value: 'all', label: `全部 ${counts.total}` },
                  { value: 'due', label: `到期 ${counts.due}` },
                  { value: 'new', label: `新卡 ${counts.new}` },
                  { value: 'learning', label: `学习中 ${counts.learning}` },
                  { value: 'mature', label: `长间隔 ${counts.mature}` },
                ]}
              />
              <div className={s.deckTools}>
                <Input
                  wrapperClassName={s.deckSearch}
                  size="sm"
                  prefix={<Search />}
                  placeholder="搜索卡片内容"
                  aria-label="搜索卡片"
                  value={query}
                  onChange={e => {
                    setQuery(e.target.value)
                    setShown(PAGE)
                  }}
                  suffix={
                    query ? (
                      <IconButton label="清除" size="sm" noTooltip onClick={() => setQuery('')}>
                        <X />
                      </IconButton>
                    ) : undefined
                  }
                />
              </div>
            </div>

            {taxonomyGroups.length > 0 && (
              <div className={s.taxonomyWrap}>
                <div className={s.taxonomyBar} role="group" aria-label={tr('按分类与标签筛选')}>
                  <button
                    type="button"
                    className={s.taxonomyToggle}
                    data-open={taxonomyOpen ? 'true' : undefined}
                    data-active={Boolean(category || tag) ? 'true' : undefined}
                    aria-expanded={taxonomyOpen}
                    onClick={() => setTaxonomyOpen(v => !v)}
                  >
                    <Tag aria-hidden />
                    <span>{tr('分类与标签')}</span>
                    {taxonomyOpen ? <ChevronUp aria-hidden /> : <ChevronDown aria-hidden />}
                  </button>
                  {taxonomyGroups
                    .filter(g => !g.uncategorized)
                    .slice(0, 6)
                    .map(g => (
                      <Chip
                        key={`cat:${g.category}`}
                        selected={category === g.category}
                        onClick={() => {
                          setCategory(prev => (prev === g.category ? null : g.category))
                          setTag(null)
                          setShown(PAGE)
                        }}
                      >
                        {g.category}
                      </Chip>
                    ))}
                  {tag && (
                    <span className={s.activeFilterPill}>
                      <span>{tag}</span>
                      <button
                        type="button"
                        aria-label={tr('清除标签筛选')}
                        onClick={() => setTag(null)}
                      >
                        <X aria-hidden />
                      </button>
                    </span>
                  )}
                  {(category || tag) && (
                    <button
                      type="button"
                      className={s.clearTaxoBtn}
                      onClick={() => {
                        setCategory(null)
                        setTag(null)
                      }}
                    >
                      {tr('全部主题')}
                    </button>
                  )}
                </div>

                {!taxonomyOpen && activeGroup && activeGroup.tags.length > 0 && (
                  <div className={s.subTagRow} role="group" aria-label={tr('当前分类下的标签')}>
                    {activeGroup.tags.map(t => (
                      <Chip
                        key={`sub:${t.tag}`}
                        selected={tag === t.tag}
                        onClick={() => {
                          setTag(prev => (prev === t.tag ? null : t.tag))
                          setShown(PAGE)
                        }}
                      >
                        {t.tag}
                      </Chip>
                    ))}
                  </div>
                )}

                {taxonomyOpen && (
                  <div className={s.taxonomyPanel} role="region" aria-label={tr('按类别查看全部标签')}>
                    {taxonomyGroups.map(group => (
                      <div key={group.uncategorized ? '__uncat__' : group.category} className={s.taxonomyGroup}>
                        <button
                          type="button"
                          className={s.taxonomyGroupTitle}
                          data-selected={!group.uncategorized && category === group.category ? 'true' : undefined}
                          disabled={group.uncategorized}
                          onClick={() => {
                            if (group.uncategorized) return
                            setCategory(prev => (prev === group.category ? null : group.category))
                            setTag(null)
                            setShown(PAGE)
                          }}
                        >
                          <FolderOpen aria-hidden />
                          <span>{group.category}</span>
                        </button>
                        <div className={s.taxonomyGroupTags}>
                          {group.tags.length > 0 ? (
                            group.tags.map(t => (
                              <Chip
                                key={`${group.category}:${t.tag}`}
                                selected={tag === t.tag && (group.uncategorized || category === null || category === group.category)}
                                onClick={() => {
                                  if (!group.uncategorized) setCategory(group.category)
                                  setTag(prev => (prev === t.tag ? null : t.tag))
                                  setShown(PAGE)
                                }}
                              >
                                {t.tag}
                              </Chip>
                            ))
                          ) : (
                            <span className={s.taxonomyEmptyHint}>{tr('暂无子标签')}</span>
                          )}
                        </div>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            )}

            {filtered.length === 0 ? (
              <Empty
                icon={<Search />}
                title="没有符合条件的卡片"
                body="换一个筛选条件看看。"
                actions={
                  <Button
                    size="sm"
                    variant="secondary"
                    onClick={() => {
                      setFilter('all')
                      setCategory(null)
                      setTag(null)
                      setQuery('')
                    }}
                  >
                    清除筛选
                  </Button>
                }
              />
            ) : (
              <ul className={s.deck}>
                {filtered.slice(0, shown).map(c => {
                  const st = stateOf(c)
                  const cardTags = tagsOf(c)
                  return (
                    <li key={c.id} className={s.row}>
                      <span className={s.rowFrontWrap}>
                        <span className={s.rowFront} title={c.front}>
                          {c.front}
                        </span>
                        {(c.category || cardTags.length > 0) && (
                          <span className={s.rowTaxo}>
                            {c.category && (
                              <span
                                className={s.catPill}
                                data-auto={c.tags_source !== 'manual' ? 'true' : undefined}
                                title={c.tags_source === 'manual' ? '手动分类' : 'AI 自动归类'}
                              >
                                {c.category}
                              </span>
                            )}
                            {cardTags.slice(0, 3).map(t => (
                              <span key={t} className={s.tagPill}>
                                {t}
                              </span>
                            ))}
                          </span>
                        )}
                      </span>
                      <span className={s.rowBack} title={c.back}>
                        {c.back}
                      </span>
                      <span className={s.rowState}>
                        <Badge tone={STATE_META[st].tone}>{tr(STATE_META[st].label)}</Badge>
                        <span>{c.pendingReview ? '自评等待同步' : c.syncStatus === 'synced' ? scheduleLabel(c) : c.syncStatus === 'conflicted' ? '需要处理冲突' : c.syncStatus === 'sync_failed' ? '同步失败，可重试' : '本机已保存，等待同步'}</span>
                        {c.syncError && <span>{c.syncError}</span>}
                      </span>
                      <span className={s.rowActions}>
                        {c.source_conversation_id && (
                          <IconButton
                            label="溯源原对话"
                            size="sm"
                            onClick={() => {
                              const firstMsg = c.evidence_message_ids?.[0]
                              navigate(
                                `${getConversationPath(c.source_conversation_id!)}${firstMsg ? `?highlight_msg=${firstMsg}` : ''}`,
                              )
                            }}
                          >
                            <CornerUpLeft />
                          </IconButton>
                        )}
                        {c.serverId && (c.source === 'ai' || c.source_conversation_id) && (
                          <IconButton
                            label="标为误判并移出"
                            size="sm"
                            onClick={async () => {
                              try {
                                await retractAnkiCard(c.serverId!, '卡片页手动标为误判')
                                await studyDb.ankiCards.delete(c.id)
                                void syncEngine.syncAll()
                                toast.success('已标记为误判并移出复习队列，后续不再重复沉淀')
                              } catch (error) {
                                toast.error(getApiErrorMessage(error, '移出失败，请稍后重试'))
                              }
                            }}
                          >
                            <X />
                          </IconButton>
                        )}
                        <IconButton label="编辑" disabled={c.pendingReview || c.syncStatus === 'conflicted'} size="sm" onClick={() => setEditing({ card: c })}>
                          <Pencil />
                        </IconButton>
                        <IconButton label="删除" size="sm" onClick={() => setRemoving(c)}>
                          <Trash2 />
                        </IconButton>
                      </span>
                    </li>
                  )
                })}
                {filtered.length > shown && (
                  <li className={s.more}>
                    <Button size="sm" variant="ghost" onClick={() => setShown(n => n + PAGE)}>
                      再显示 {Math.min(PAGE, filtered.length - shown)} 张
                    </Button>
                  </li>
                )}
              </ul>
            )}
          </section>
        )
      )}

      <CardDialog open={Boolean(editing)} onOpenChange={v => !v && setEditing(null)} card={editing?.card} onSave={async data => {
        if (editing?.card) await offline.updateCard(editing.card.id, data)
        else await offline.createCard(data)
      }} />
      <CsvDialog open={csvOpen} onOpenChange={setCsvOpen} onImported={refresh} />
      <Confirm
        open={Boolean(removing)}
        onOpenChange={v => !v && setRemoving(null)}
        tone="danger"
        title="删除这张卡？"
        description={removing ? `「${removing.front}」和它的复习记录会一起删除。` : undefined}
        confirmLabel="删除"
        onConfirm={async () => {
          if (!removing) return
          try {
            await offline.deleteCard(removing.id)
            toast.success('已删除')
          } catch (error) {
            toast.error(getApiErrorMessage(error, '删除失败'))
            throw error
          }
        }}
      />
    </div>
  )
}

