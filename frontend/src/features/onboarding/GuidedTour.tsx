import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { useNavigate } from 'react-router-dom'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { ArrowLeft, ArrowRight, Check, Settings, Sparkles } from 'lucide-react'
import { BrandMark, Button, toast } from '../../ui'
import { getAllProviders } from '../../services/aiSettingsApi'
import { seedDemoWorkspace } from '../../services/systemApi'
import { completeProactivityOnboarding } from '../../services/coachApi'
import { getDesktopBridge } from '../../services/desktopBridge'
import { qk } from '../../app/queryClient'
import { useShell } from '../../app/shell/shellStore'
import s from './GuidedTour.module.css'

interface TourStep {
  id: string
  selector: string | null
  badge: string
  title: string
  description: string
  highlights: string[]
}

const DESKTOP_WELCOME_POINTS = [
  '所有资料、笔记与对话默认保存在你本机，不上传云端',
  '支持 OpenAI / Anthropic / Gemini 及本机 Ollama / LM Studio',
  '随时可以从左下角头像菜单重新打开这份功能导览',
]

const WEB_WELCOME_POINTS = [
  '把资料、对话教练、间隔复习与长期记忆连成一个学习闭环',
  '支持多种主流 AI 协议，也可以免配 Key 先体验示例工作区',
  '随时可以从左下角头像菜单重新打开这份功能导览',
]

function buildTourSteps(isDesktop: boolean): TourStep[] {
  return [
    {
      id: 'welcome',
      selector: null,
      badge: '欢迎使用',
      title: '你好，欢迎来到启问 Maieutor',
      description: '不替你学，教你会学。花 30 秒带你认一遍 5 个核心区域，不想看也可以随时点右上角「跳过引导」。',
      highlights: isDesktop ? DESKTOP_WELCOME_POINTS : WEB_WELCOME_POINTS,
    },
    {
      id: 'today',
      selector: '[data-nav-key="today"]',
      badge: '每日起点',
      title: '「今天」驾驶舱：打开就知道先做什么',
      description: '每天打开软件先看这里。系统会自动排好到期复习卡片和今天最重要的一件事，减少“不知道从哪开始”的内耗。',
      highlights: [
        '优先处理到期记忆卡与错题，再推进新任务',
        '支持按「学习路线」把大目标拆成 10–25 分钟小块',
      ],
    },
    {
      id: 'library',
      selector: '[data-nav-key="library"]',
      badge: '静默蒸馏',
      title: '「资料」：导入教材，自动长出整书认知骨架',
      description: '拖进 PDF、讲义或 Markdown 笔记，后台会静默蒸馏出每章心智模型、易混边界与反例，并附原文引文核验。',
      highlights: [
        '点开哪章优先精细蒸馏哪章，其余章节后台空闲队列补齐',
        '单章 / 整书 / 文件夹支持一键导出标准 SKILL.md 复用',
      ],
    },
    {
      id: 'coach',
      selector: '[data-nav-key="coach"]',
      badge: 'AI 教练',
      title: '「学习」：互动教学卡片 + 越聊越懂你的学习 DNA',
      description: 'AI 教练不会直接把答案甩给你，而是顺着你的思路一步步引导，并在讲抽象概念时按需现场生成可拖动的交互学习卡片。',
      highlights: [
        '按需查阅已蒸馏的书本骨架，提问更精准',
        '支持临时追问小窗与「引用这一步」继续深挖',
      ],
    },
    {
      id: 'review',
      selector: '[data-nav-key="review"]',
      badge: '巩固与记忆',
      title: '「复习」与「洞察」：防泄题复测 + 透明学习 DNA',
      description: '把讲不顺的知识点沉淀成错题本与 FSRS 记忆卡；48 小时后进行独立防泄题复测，真正检验是否学会。',
      highlights: [
        '下方「更多工具 → 洞察 → 长期记忆」可随时查看、微调或撤回「我的学习 DNA」',
        '按 Ctrl+K（或点左上角搜索栏）可全局快速跳转任何页面或资料',
      ],
    },
    {
      id: 'start',
      selector: '[data-account-tools="true"]',
      badge: '准备起航',
      title: '连上 AI 模型，或先用示例数据逛一圈',
      description: '点击左下角设置即可填入你的 API Key 或本机 Ollama 地址；暂时不想配 Key，也可以一键导入示例工作区先体验完整闭环。',
      highlights: [
        '设置中支持 OpenAI / Anthropic / Gemini / Ollama 等主流模型',
        '示例数据与你个人学习记录互不干扰，随时可清理',
      ],
    },
  ]
}

interface RectBox {
  top: number
  left: number
  width: number
  height: number
}

function measureTarget(selector: string | null): RectBox | null {
  if (!selector || typeof window === 'undefined') return null
  const el = document.querySelector<HTMLElement>(selector)
  if (!el) return null
  const rect = el.getBoundingClientRect()
  if (rect.width < 4 || rect.height < 4) return null
  // Ignore targets positioned off-screen (e.g. collapsed/hidden mobile drawer)
  if (rect.right <= 0 || rect.bottom <= 0 || rect.left >= window.innerWidth || rect.top >= window.innerHeight) {
    return null
  }
  const pad = 4
  return {
    top: Math.max(4, rect.top - pad),
    left: Math.max(4, rect.left - pad),
    width: rect.width + pad * 2,
    height: rect.height + pad * 2,
  }
}

export function GuidedTour() {
  const open = useShell(st => st.onboardingOpen && st.onboardingMode === 'tour')
  const setOpen = useShell(st => st.setOnboardingOpen)
  const openSettings = useShell(st => st.openSettings)
  const openQuickstart = useShell(st => st.openOnboardingQuickstart)
  const navigate = useNavigate()
  const qc = useQueryClient()
  const isDesktop = Boolean(getDesktopBridge())
  const steps = buildTourSteps(isDesktop)
  const [index, setIndex] = useState(0)
  const [targetRect, setTargetRect] = useState<RectBox | null>(null)
  const [seeding, setSeeding] = useState(false)
  const cardRef = useRef<HTMLDivElement | null>(null)
  const [cardHeight, setCardHeight] = useState(300)

  const providers = useQuery({
    queryKey: qk.providers,
    queryFn: getAllProviders,
    enabled: open,
    staleTime: 30_000,
  })
  const hasAI = (providers.data ?? []).some(
    p => p.enabled && !!p.model && !!p.api_key_masked && !p.requires_key_confirmation,
  )

  const step = steps[index] ?? steps[0]
  const isFirst = index === 0
  const isLast = index === steps.length - 1

  const closeTour = useCallback(
    (afterClose?: () => void) => {
      setOpen(false)
      setIndex(0)
      afterClose?.()
      void completeProactivityOnboarding()
        .then(() => qc.invalidateQueries({ queryKey: qk.coachPreferences }))
        .catch(() => {
          /* Preserve existing user preferences when offline */
        })
    },
    [qc, setOpen],
  )

  useEffect(() => {
    if (!open) {
      setIndex(0)
      setTargetRect(null)
    }
  }, [open])

  const syncRect = useCallback(() => {
    if (!open) return
    setTargetRect(measureTarget(step.selector))
    if (cardRef.current) {
      const h = cardRef.current.getBoundingClientRect().height
      if (h > 40) setCardHeight(h)
    }
  }, [open, step.selector])

  useLayoutEffect(() => {
    if (!open) return
    syncRect()
    const raf = window.requestAnimationFrame(syncRect)
    window.addEventListener('resize', syncRect)
    window.addEventListener('scroll', syncRect, true)
    return () => {
      window.cancelAnimationFrame(raf)
      window.removeEventListener('resize', syncRect)
      window.removeEventListener('scroll', syncRect, true)
    }
  }, [open, syncRect])

  useEffect(() => {
    if (!open) return
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.preventDefault()
        closeTour()
      } else if (event.key === 'ArrowRight') {
        event.preventDefault()
        if (!isLast) setIndex(i => Math.min(steps.length - 1, i + 1))
      } else if (event.key === 'ArrowLeft') {
        event.preventDefault()
        if (!isFirst) setIndex(i => Math.max(0, i - 1))
      }
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [open, isFirst, isLast, steps.length, closeTour])

  const handleSeedDemo = async () => {
    setSeeding(true)
    try {
      const res = await seedDemoWorkspace()
      toast.success(res.already_seeded ? '示例数据已经在你的工作台里了' : '示例学习闭环已准备好', {
        description: '从「今天」开始，按复习、任务、学习、复盘的顺序体验一遍。',
      })
      void qc.invalidateQueries({ predicate: query => query.queryKey[1] !== 'action-draft' })
      closeTour(() => navigate('/today'))
    } catch (error) {
      toast.error(error instanceof Error ? error.message : '导入示例数据失败，请稍后重试')
    } finally {
      setSeeding(false)
    }
  }

  if (!open || typeof document === 'undefined') return null

  const vw = window.innerWidth
  const vh = window.innerHeight
  const cardWidth = Math.min(400, vw - 32)
  const useAnchored = Boolean(targetRect && vw > 720)
  let cardStyle: React.CSSProperties | undefined
  if (useAnchored && targetRect) {
    const spaceRight = vw - (targetRect.left + targetRect.width) - 24
    const left = spaceRight >= cardWidth
      ? targetRect.left + targetRect.width + 16
      : Math.max(16, Math.min(targetRect.left, vw - cardWidth - 16))
    const preferredTop = spaceRight >= cardWidth
      ? targetRect.top - 12
      : targetRect.top - cardHeight - 16
    const top = Math.max(16, Math.min(preferredTop, vh - cardHeight - 16))
    cardStyle = { top, left }
  }

  return createPortal(
    <div className={s.overlay} role="dialog" aria-modal="true" aria-label="Maieutor 新手功能导览">
      {useAnchored && targetRect ? (
        <div
          className={s.spotlight}
          aria-hidden="true"
          style={{
            top: targetRect.top,
            left: targetRect.left,
            width: targetRect.width,
            height: targetRect.height,
          }}
        />
      ) : (
        <div className={s.scrimFull} aria-hidden="true" />
      )}

      <div
        ref={cardRef}
        className={useAnchored ? s.card : `${s.card} ${s.cardCentered}`}
        style={cardStyle}
        data-tour-step={step.id}
      >
        <div className={s.topRow}>
          <div className={s.stepMeta}>
            <span className={s.emblem} aria-hidden="true">
              <BrandMark size={17} spark sparkTone="live" />
            </span>
            <span className={s.stepBadge}>
              {step.badge} · {index + 1} / {steps.length}
            </span>
          </div>
          <button type="button" className={s.skipBtn} onClick={() => closeTour()}>
            跳过引导
          </button>
        </div>

        <h2 className={`${s.title} mx-serif`}>{step.title}</h2>
        <p className={s.desc}>{step.description}</p>

        {step.highlights.length > 0 && (
          <ul className={s.highlights}>
            {step.highlights.map(text => (
              <li key={text} className={s.highlightItem}>
                <span className={s.highlightDot} aria-hidden="true" />
                <span>{text}</span>
              </li>
            ))}
          </ul>
        )}

        {isLast && (
          <>
            <div className={s.finalActions}>
              <Button
                size="sm"
                variant={hasAI ? 'secondary' : 'primary'}
                icon={<Settings />}
                disabled={seeding}
                onClick={() => closeTour(() => openSettings('ai'))}
              >
                {hasAI ? '查看 AI 模型设置' : '去配置 AI 模型'}
              </Button>
              <Button
                size="sm"
                variant="secondary"
                icon={<Sparkles />}
                loading={seeding}
                onClick={() => void handleSeedDemo()}
              >
                {seeding ? '正在准备示例…' : '用示例数据体验'}
              </Button>
            </div>
            <button
              type="button"
              className={s.quickLink}
              onClick={() => openQuickstart()}
            >
              直接写学习目标或试做一道样题 →
            </button>
          </>
        )}

        <div className={s.footer}>
          <div className={s.dots} role="tablist" aria-label="引导步骤">
            {steps.map((item, i) => (
              <button
                key={item.id}
                type="button"
                className={s.dot}
                data-active={i === index || undefined}
                aria-label={`第 ${i + 1} 步：${item.badge}`}
                aria-current={i === index ? 'step' : undefined}
                onClick={() => setIndex(i)}
              />
            ))}
          </div>

          <div className={s.navBtns}>
            {!isFirst && (
              <Button
                size="sm"
                variant="ghost"
                icon={<ArrowLeft />}
                disabled={seeding}
                onClick={() => setIndex(i => Math.max(0, i - 1))}
              >
                上一步
              </Button>
            )}
            {isLast ? (
              <Button
                size="sm"
                variant={hasAI ? 'primary' : 'secondary'}
                icon={<Check />}
                disabled={seeding}
                onClick={() => closeTour()}
              >
                完成引导
              </Button>
            ) : (
              <Button
                size="sm"
                variant="primary"
                iconRight={<ArrowRight />}
                onClick={() => setIndex(i => Math.min(steps.length - 1, i + 1))}
              >
                下一步
              </Button>
            )}
          </div>
        </div>
      </div>
    </div>,
    document.body,
  )
}
