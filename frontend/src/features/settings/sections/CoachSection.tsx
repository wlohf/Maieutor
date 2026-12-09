import { useRef, useState } from 'react'
import { ImagePlus, Trash2 } from 'lucide-react'
import { CoachPersonaSelector } from '../../coach/CoachPersona'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Button, Checkbox, Field, Input, Notice, Segmented, Select, Skeleton, SwitchField, toast } from '../../../ui'
import { getCoachPreferences, updateCoachPreferences, type CoachOrbStyle, type CoachPreferences } from '../../../services/coachApi'
import { uploadImageStrict } from '../../../services/imageApi'
import { getApiErrorMessage } from '../../../services/apiClient'
import { getAllProviders } from '../../../services/aiSettingsApi'
import { invalidateZoneQueries } from '../../../services/browserTimeZone'
import { isDesktopCoachNotificationAvailable } from '../../../services/desktopCoach'
import { qk } from '../../../app/queryClient'
import { Group, Row, Rows, settingsStyles as s } from '../SettingsDialog'
import { normalizeOrbStyle, useCompanion } from '../../companion/companionStore'
import { CompanionArtwork } from '../../companion/CompanionArtwork'
import { useShell } from '../../../app/shell/shellStore'
import { useAuthStore } from '../../../stores/authStore'
import { tr, trf } from '../../../i18n'
import { formatStamp, parseServerTime } from '../../../lib/dates'

const ORB_STYLES: Array<{ value: CoachOrbStyle; label: string; hint: string }> = [
  { value: 'lantern', label: '书斋提灯', hint: '悬空宣纸风灯' },
  { value: 'bearded_elder', label: '大胡子前辈', hint: '无框国风立绘' },
  { value: 'seal', label: '东方方印', hint: '圆角刻字石章' },
  { value: 'ember_jade', label: '墨玉凝珠', hint: '逆流星火圆珠' },
  { value: 'freeform', label: '透明立绘框', hint: '无框贴纸（SVG / 透明 PNG）' },
]

const CHANNELS = [
  { value: 'chat_inline', label: '对话里' },
  { value: 'in_app_nudge', label: '应用内提醒' },
  { value: 'agent_panel', label: '「今天」页面' },
  { value: 'desktop_notification', label: '桌面通知' },
]
const CAPS = { quiet: 0, medium: 3, active: 5 }
function deviceZone(): string {
  try { return Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC' } catch { return 'UTC' }
}

export function CoachSection() {
  const qc = useQueryClient()
  const userId = useAuthStore(st => st.user?.id ?? null)
  const orbEnabled = useCompanion(st => st.enabled)
  const setOrbEnabled = useCompanion(st => st.setEnabled)
  const setOrbAppearance = useCompanion(st => st.setAppearance)
  const q = useQuery({ queryKey: qk.coachPreferences, queryFn: getCoachPreferences })
  const providers = useQuery({ queryKey: qk.providers, queryFn: getAllProviders })
  const [draft, setDraft] = useState<Partial<CoachPreferences>>({})
  const [saving, setSaving] = useState(false)
  const [orbUploading, setOrbUploading] = useState(false)
  const [orbStyleSaving, setOrbStyleSaving] = useState(false)
  const [orbNameSaving, setOrbNameSaving] = useState(false)
  const [more, setMore] = useState(false)
  const orbFileRef = useRef<HTMLInputElement | null>(null)
  const savingOrbNameRef = useRef(false)
  const desktop = isDesktopCoachNotificationAvailable()
  if (q.isLoading) return <Skeleton height={320} radius={12} />
  if (!q.data) return <Notice tone="danger">没能读取教练设置，请确认本地服务已启动。</Notice>
  const p: CoachPreferences = { ...q.data, ...draft }
  const orbStyle: CoachOrbStyle = normalizeOrbStyle(p.orb_style)
  const orbAvatarUrl = p.orb_avatar_url ?? null
  const savedOrbName = q.data.orb_name ?? ''
  const orbNameValue = p.orb_name ?? ''
  const orbNameDirty = 'orb_name' in draft && orbNameValue.trim() !== savedOrbName.trim()
  const orbDisplayName = orbNameValue.trim() || '教练'
  const level = p.proactivity_level ?? (p.proactive_enabled ? 'medium' : 'quiet')
  const ceiling = CAPS[level]
  const set = (patch: Partial<CoachPreferences>) => setDraft(d => ({ ...d, ...patch }))
  const hasAI = (providers.data ?? []).some(item => item.enabled && !!item.model && !!item.api_key_masked && !item.requires_key_confirmation)
  const zones = Array.from(new Set([deviceZone(), 'Asia/Shanghai', 'UTC', 'Asia/Tokyo', 'Europe/London', 'America/New_York', 'America/Los_Angeles']))
  const nextTime = q.data.next_window_at ? new Intl.DateTimeFormat(undefined, { hour: '2-digit', minute: '2-digit', hour12: false, timeZone: p.time_zone }).format(parseServerTime(q.data.next_window_at)!) : '—'

  const mergePreferencesCache = (updated: CoachPreferences) => {
    qc.setQueryData<CoachPreferences | undefined>(qk.coachPreferences, previous => ({
      ...previous,
      ...updated,
      today_nudges_sent: previous?.today_nudges_sent,
      today_nudge_cap: previous?.today_nudge_cap,
      ai_model_call_cap: previous?.ai_model_call_cap,
      next_window_at: previous?.next_window_at,
      windows: previous?.windows,
      study_window_time: previous?.study_window_time,
      study_window_default: previous?.study_window_default,
      dependency_notice_due: previous?.dependency_notice_due,
      last_awakened_at: updated.last_awakened_at ?? previous?.last_awakened_at,
    }))
    setOrbAppearance({
      orbName: updated.orb_name ?? null,
      orbAvatarUrl: updated.orb_avatar_url ?? null,
      orbStyle: normalizeOrbStyle(updated.orb_style),
    }, userId)
  }

  const updateOrbImmediately = async (patch: Pick<Partial<CoachPreferences>, 'orb_avatar_url' | 'orb_style'>, successMsg: string) => {
    setOrbStyleSaving(true)
    try {
      const updated = await updateCoachPreferences(patch)
      if (!updated) throw new Error('保存教练球外观失败')
      mergePreferencesCache(updated)
      setDraft(prev => {
        const next = { ...prev }
        if ('orb_avatar_url' in patch) delete next.orb_avatar_url
        if ('orb_style' in patch) delete next.orb_style
        return next
      })
      toast.success(successMsg)
    } catch (e) {
      toast.error(getApiErrorMessage(e, '保存教练球外观失败'))
    } finally {
      setOrbStyleSaving(false)
    }
  }

  const saveOrbName = async () => {
    if (savingOrbNameRef.current) return
    const rawValue = orbNameValue
    const trimmed = rawValue.trim()
    if (trimmed === savedOrbName.trim()) {
      if ('orb_name' in draft) {
        setDraft(prev => {
          const next = { ...prev }
          delete next.orb_name
          return next
        })
      }
      return
    }
    savingOrbNameRef.current = true
    setOrbNameSaving(true)
    try {
      const updated = await updateCoachPreferences({ orb_name: trimmed })
      if (!updated) throw new Error('保存伙伴名称失败')
      mergePreferencesCache(updated)
      setDraft(prev => {
        if (prev.orb_name !== rawValue) return prev
        const next = { ...prev }
        delete next.orb_name
        return next
      })
      toast.success(tr('伙伴名称已保存'))
    } catch (e) {
      toast.error(getApiErrorMessage(e, '保存伙伴名称失败'))
    } finally {
      savingOrbNameRef.current = false
      setOrbNameSaving(false)
    }
  }

  const uploadOrbAvatar = async (file: File) => {
    const isSvg = file.type === 'image/svg+xml' || /\.svg$/i.test(file.name)
    if (!file.type.startsWith('image/') && !isSvg) {
      toast.warning('请选择图片文件')
      return
    }
    setOrbUploading(true)
    try {
      const res = await uploadImageStrict(file)
      const patch: Pick<Partial<CoachPreferences>, 'orb_avatar_url' | 'orb_style'> = { orb_avatar_url: res.raw_url }
      if (isSvg && orbStyle !== 'freeform') {
        patch.orb_style = 'freeform'
      }
      const updated = await updateCoachPreferences(patch)
      if (!updated) throw new Error('教练球头像保存失败')
      mergePreferencesCache(updated)
      setDraft(prev => {
        const next = { ...prev }
        delete next.orb_avatar_url
        if ('orb_style' in patch) delete next.orb_style
        return next
      })
      toast.success(isSvg ? '已上传 SVG 自由立绘' : '教练球头像已更新')
    } catch (e) {
      toast.error(getApiErrorMessage(e, '教练球头像上传失败'))
    } finally {
      setOrbUploading(false)
    }
  }

  const save = async () => {
    setSaving(true)
    try {
      if (Object.keys(draft).length > 0) {
        const next = await updateCoachPreferences(draft)
        if (!next) throw new Error('教练设置保存失败')
        setOrbAppearance({
          orbName: next.orb_name ?? null,
          orbAvatarUrl: next.orb_avatar_url ?? null,
          orbStyle: normalizeOrbStyle(next.orb_style),
        }, userId)
      }
      localStorage.setItem('coach_preferences_updated', String(Date.now()))
      window.dispatchEvent(new StorageEvent('storage', { key: 'coach_preferences_updated' }))
      setDraft({})
      await qc.invalidateQueries({ queryKey: qk.coachPreferences })
      if ('time_zone' in draft || 'time_zone_auto' in draft) invalidateZoneQueries()
      toast.success('教练设置已保存')
    } catch (e) { toast.error(e instanceof Error ? e.message : '保存失败') }
    finally { setSaving(false) }
  }
  const toggleChannel = (value: string, on: boolean) => {
    const cur = new Set(p.allowed_channels ?? [])
    if (on) cur.add(value)
    else cur.delete(value)
    set({ allowed_channels: Array.from(cur) })
  }
  return <>
    <Group title="教练性格" desc="只改变说话方式，不会改变教学原则和评分。"><CoachPersonaSelector /></Group>
    <Group title="主动开口频率与渠道" desc="只控制教练是否及多久主动开口提醒（今日卡片、伙伴气泡、桌面通知），不影响后台静默思考与记忆整理。">
      {!p.enabled && <Notice>教练已关闭主动提醒，只在你提问时回应；后台静默记忆整理不受影响。</Notice>}
      <fieldset aria-label="主动开口频率与渠道" disabled={!p.enabled || saving} style={{ border: 0, padding: 0, margin: 0, minWidth: 0 }}>
        <div className={s.stack}>
          <Segmented ariaLabel="主动开口频率" value={level} options={[{value:'quiet',label:'安静'},{value:'medium',label:'中等'},{value:'active',label:'积极'}]}
            onChange={v => set({proactivity_level:v, proactive_enabled:v !== 'quiet', max_nudges_per_day:CAPS[v]})} />
          <p style={{ margin: 0 }}>{level === 'quiet' ? tr('只保留晚上的复习提醒，教练不会主动找你；后台记忆整理与洞察仍可独立开启。')
            : level === 'medium' ? tr('每天最多 3 条 · 中午 12:30、学习前、晚上 21:30')
            : tr('每天最多 5 条 · 9:00、12:30、16:00、学习前、21:30')}</p>
          {level !== 'quiet' && <>
            <p style={{ margin: 0 }}>{trf(q.data.study_window_default ? '学习前（默认 {0}）' : '学习前（约 {0}）', [q.data.study_window_time || '19:00'])}</p>
            <p style={{ margin: 0 }}>没有值得说的事时，一条都不会发。</p>
            <SwitchField label="用 AI 判断该不该提醒" checked={p.ai_judgement_enabled ?? true} disabled={!hasAI}
              description={hasAI ? trf('每天最多调用模型 {0} 次，费用记在你配置的 Key 上。', [level === 'active' ? 7 : 4]) : '还没有连接模型，目前只用固定规则。'}
              onCheckedChange={v => set({ai_judgement_enabled:v})} />
            <p style={{margin:0}}>关掉后只用固定规则和模板，不花钱。</p>
            {!hasAI && <Button variant="ghost" onClick={() => useShell.getState().openSettings('ai')}>去连接 AI 模型</Button>}
            <p role="status" style={{margin:0}}>{trf('今天已提醒 {0} / {1} 次 · 下次查看 {2}', [
              q.data.today_nudges_sent ?? 0, q.data.today_nudge_cap ?? (q.data.proactive_enabled ? 3 : 0), nextTime])}</p>
            {Object.keys(draft).some(key => ['proactivity_level','time_zone','max_nudges_per_day'].includes(key)) &&
              <p style={{margin:0}}>保存后更新次数上限和下次查看时间。</p>}
          </>}
        </div>
      </fieldset>
    </Group>
    <Group title="后台静默思考与记忆整理" desc="即使关闭主动打扰，教练仍可在后台安静整理记忆与串联知识规律，随时供对话调用。">
      <Rows>
        <div className={s.row}>
          <SwitchField
            label="后台静默复盘与盲区洞察"
            description="会话结算与每日学习结束后，跨对话、错题、复测与番茄钟静默提炼薄弱模式，不弹窗打扰。"
            checked={p.silent_reflection_enabled ?? true}
            onCheckedChange={v => set({ silent_reflection_enabled: v })}
          />
        </div>
        <div className={s.row}>
          <div className={s.stack} style={{ flex: 1 }}>
            <Field
              label="记忆自动精简合并"
              hint="半自动模式会静默合并纯重复与细节补充（可随时一键撤销），冲突或弱点演进会先交给你拍板；手动锁定的记忆永远不动。"
            >
              <Segmented
                ariaLabel="记忆自动精简合并"
                value={p.memory_compaction_mode ?? 'semi_auto'}
                options={[
                  { value: 'semi_auto', label: '半自动精简' },
                  { value: 'manual', label: '仅生成提案' },
                  { value: 'off', label: '关闭' },
                ]}
                onChange={v => set({ memory_compaction_mode: v })}
              />
            </Field>
          </div>
        </div>
        <div className={s.row}>
          <SwitchField
            label="跨学科结构类比迁移"
            description="学习新概念时，自动关联你此前在其它学科已掌握的同构旧知，点清共通逻辑与差异边界。"
            checked={p.cross_domain_transfer_enabled ?? true}
            onCheckedChange={v => set({ cross_domain_transfer_enabled: v })}
          />
        </div>
        {p.last_awakened_at && (
          <div className={s.row}>
            <span className={s.rowHint} role="status">
              {trf('最近后台整理：{0}', [formatStamp(p.last_awakened_at)])}
            </span>
          </div>
        )}
      </Rows>
    </Group>
    <Group title="复习提醒"><Rows><div className={s.row}>
      <SwitchField label="每天晚上提醒我复习" description="还有到期复习时提醒，遵守免打扰时段。" checked={p.review_reminder_enabled} onCheckedChange={v => set({review_reminder_enabled:v})} />
      <Field label="提醒时间"><Input type="time" value={p.review_reminder_time || '20:00'} disabled={!p.review_reminder_enabled} onChange={e => set({review_reminder_time:e.target.value})} /></Field>
    </div></Rows></Group>
    <Group title="睡眠整理" desc="每天结束时整理真实学习记录。">
      <Rows><div className={s.row}><SwitchField label="睡眠整理" checked={p.sleep_consolidation_enabled ?? true}
        description={!(p.sleep_consolidation_enabled ?? true)
          ? '已关闭：晚上不整理，也不写手记。'
          : hasAI ? '每晚整理真实学习记录。只有另行授权开启模型功能时才会调用 AI；未开启时只生成模板手记。'
            : '当前没有配置模型：只写模板手记，不新增记忆。'}
        onCheckedChange={v => set({sleep_consolidation_enabled:v})} /></div></Rows>
      {!hasAI && <Button variant="ghost" size="sm" onClick={() => useShell.getState().openSettings('ai')}>去配置模型</Button>}
    </Group>
    <Group title="教练伙伴外观" desc="页面角落的陪学伙伴，不限于球形。支持书斋提灯、大胡子前辈无框立绘、刻字方印，或上传你自己的透明立绘/头像。">
      <Rows>
        <div className={s.row}>
          <SwitchField label="显示教练伙伴" description="可以拖到屏幕任意一边，提醒气泡始终在侧面不遮挡本体。关闭后可在通知铃铛查看提醒。" checked={orbEnabled} onCheckedChange={setOrbEnabled} />
        </div>
        <div className={s.orbPreviewStage}>
          <CompanionArtwork
            style={orbStyle}
            avatarUrl={orbAvatarUrl}
            displayName={orbDisplayName}
            size="preview"
          />
          <div className={s.orbPreviewMeta}>
            <strong>{orbDisplayName}</strong>
            <span>
              {orbAvatarUrl
                ? orbStyle === 'freeform'
                  ? '已启用透明自由轮廓，直接站立在页面角落'
                  : orbStyle === 'seal'
                    ? '已装裱为东方圆角方印，保留呼吸与思考动效'
                    : '已装裱为墨玉金丝圆章，保留呼吸与思考动效'
                : '提醒气泡会自动停在伙伴左侧，绝不遮挡形象'}
            </span>
          </div>
        </div>
        <Row label="伙伴名称" hint="将显示在悬停铭牌、侧边气泡和随手问标题里（最多 24 字），失焦或按回车立即保存。">
          <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
            <div style={{ width: 180 }}>
              <Input
                id="coach-orb-name"
                aria-label="教练球名称"
                maxLength={24}
                placeholder="教练"
                value={orbNameValue}
                disabled={orbNameSaving}
                onChange={e => set({ orb_name: e.target.value })}
                onBlur={() => {
                  if (orbNameDirty) void saveOrbName()
                }}
                onKeyDown={e => {
                  if (e.key === 'Enter' && !e.nativeEvent.isComposing) {
                    e.preventDefault()
                    if (orbNameDirty) void saveOrbName()
                  }
                }}
              />
            </div>
            <Button
              size="sm"
              loading={orbNameSaving}
              disabled={!orbNameDirty || orbNameSaving}
              onMouseDown={e => e.preventDefault()}
              onClick={() => void saveOrbName()}
            >
              {tr('保存名称')}
            </Button>
          </div>
        </Row>
        <Row label="自定义立绘 / 头像" hint="支持 SVG / 透明 PNG（如人形、小狗、自由图形，上传 SVG 自动启用无框立绘）、JPG、WebP、GIF。">
          <input
            ref={orbFileRef}
            type="file"
            accept="image/*,.svg"
            hidden
            onChange={e => {
              const f = e.target.files?.[0]
              if (f) void uploadOrbAvatar(f)
              e.target.value = ''
            }}
          />
          <Button size="sm" icon={<ImagePlus />} loading={orbUploading} disabled={orbStyleSaving} onClick={() => orbFileRef.current?.click()}>
            {orbAvatarUrl ? '更换图片' : '上传图片'}
          </Button>
          {orbAvatarUrl && (
            <Button
              size="sm"
              variant="ghost"
              icon={<Trash2 />}
              disabled={orbUploading || orbStyleSaving}
              onClick={() => void updateOrbImmediately({ orb_avatar_url: '' }, '已恢复默认形象')}
            >
              恢复默认
            </Button>
          )}
        </Row>
        <div className={s.row} style={{ flexDirection: 'column', alignItems: 'stretch', gap: '0.5rem' }}>
          <div className={s.rowText}>
            <span className={s.rowLabel}>形态与装裱样式</span>
            <span className={s.rowHint}>可自由切换提灯、无框立绘、方印或圆珠；上传图片后也可选择无框透明贴纸或方印装裱。</span>
          </div>
          <div className={s.orbSwatches} role="radiogroup" aria-label="教练伙伴形态">
            {ORB_STYLES.map(item => (
              <button
                key={item.value}
                type="button"
                role="radio"
                aria-checked={orbStyle === item.value}
                disabled={orbStyleSaving}
                className={s.orbStyleCard}
                onClick={() => {
                  if (orbStyle === item.value) return
                  void updateOrbImmediately({ orb_style: item.value }, `已切换为「${item.label}」`)
                }}
              >
                <span className={s.orbStyleMini}>
                  <CompanionArtwork style={item.value} displayName={orbDisplayName} size="mini" />
                </span>
                <span className={s.orbStyleText}>
                  <strong>{item.label}</strong>
                  <small>{item.hint}</small>
                </span>
              </button>
            ))}
          </div>
        </div>
      </Rows>
    </Group>
    <Button variant="ghost" aria-expanded={more} onClick={() => setMore(v => !v)}>更多设置</Button>
    {more && <Group title="更多设置"><Rows>
      <div className={s.row}><div className={s.stack} style={{flex:1}}>
        <SwitchField label="启用教练" description="关闭后教练只在你提问时回应，不会主动提醒。" checked={p.enabled} onCheckedChange={v => set({enabled:v})} />
        <SwitchField label="桌面通知" description={desktop ? '应用在后台时也能收到提醒。' : '仅在启问桌面版中可用。'}
          checked={p.desktop_notifications_enabled} disabled={!desktop || !p.enabled}
          onCheckedChange={v => set({desktop_notifications_enabled:v, ...(v ? {allowed_channels:Array.from(new Set([...(p.allowed_channels ?? []),'desktop_notification']))} : {})})} />
      </div></div>
      <Row label="提醒出现的位置"><div className={s.actions}>{CHANNELS.map(c => <Checkbox key={c.value} label={c.label} checked={(p.allowed_channels ?? []).includes(c.value)} disabled={c.value === 'desktop_notification' && !desktop} onCheckedChange={v => toggleChannel(c.value,v)} />)}</div></Row>
      <div className={s.row}><div className={s.grid2} style={{flex:1}}>
        <Field label="每天最多（不超过档位上限）"><Select ariaLabel="每天最多（不超过档位上限）" disabled={!ceiling}
          value={String(ceiling ? Math.min(p.max_nudges_per_day,ceiling) : 0)}
          options={Array.from({length:ceiling || 1},(_,i)=>({value:String(ceiling ? i+1 : 0),label:String(ceiling ? i+1 : 0)}))}
          onValueChange={v => set({max_nudges_per_day:Number(v)})} /></Field>
        <Field label="两次提醒至少间隔" htmlFor="c-gap"><Input id="c-gap" type="number" min={0} max={1440} value={p.min_minutes_between_nudges} onChange={e => set({min_minutes_between_nudges:Math.max(0,Math.min(1440,Number(e.target.value)||0))})} suffix="分钟" /></Field>
        <Field label="免打扰开始" htmlFor="c-qs"><Input id="c-qs" type="time" step={900} value={p.quiet_hours_start ?? ''} onChange={e => set({quiet_hours_start:e.target.value || null})} /></Field>
        <Field label="免打扰结束" htmlFor="c-qe"><Input id="c-qe" type="time" step={900} value={p.quiet_hours_end ?? ''} onChange={e => set({quiet_hours_end:e.target.value || null})} /></Field>
        <Field label="时区"><Select ariaLabel="时区" value={p.time_zone} onValueChange={v => set({time_zone:v,time_zone_auto:false})} options={zones.map(z=>({value:z,label:z === deviceZone() ? z+tr('（本机）') : z}))} />
          <SwitchField label="跟随浏览器时区" checked={p.time_zone_auto} onCheckedChange={v => set({time_zone_auto:v,...(v ? {time_zone:deviceZone()} : {})})} />
        </Field>
      </div></div>
    </Rows></Group>}
    <div className={s.actions} style={{marginTop:20}}><Button variant="primary" loading={saving} onClick={() => void save()}>保存教练设置</Button></div>
  </>
}
