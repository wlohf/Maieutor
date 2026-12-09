import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { beforeEach, afterEach, it, expect, vi } from 'vitest'
import { CoachSection } from './CoachSection'
import { useLocaleStore } from '../../../i18n'
import type { CoachPreferences } from '../../../services/coachApi'
const api = vi.hoisted(() => ({getCoachPreferences:vi.fn(),updateCoachPreferences:vi.fn(),getAllProviders:vi.fn()}))
vi.mock('../../../services/coachApi',()=>api)
vi.mock('../../../services/aiSettingsApi',()=>({getAllProviders:api.getAllProviders}))
vi.mock('../../coach/CoachPersona',()=>({CoachPersonaSelector:()=> <span>persona selector</span>}))
let root:Root,host:HTMLDivElement,client:QueryClient,prefs:CoachPreferences
beforeEach(()=>{
  vi.clearAllMocks()
  vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} })
  useLocaleStore.getState().setLocale('zh-CN')
  prefs={enabled:true,proactive_enabled:true,proactivity_level:'medium',ai_judgement_enabled:true,
    review_reminder_enabled:true,review_reminder_time:'20:00',desktop_notifications_enabled:false,
    time_zone:'UTC',time_zone_auto:false,max_nudges_per_day:3,min_minutes_between_nudges:60,
    allowed_channels:['agent_panel'],disabled_skill_ids:[],today_nudges_sent:1,today_nudge_cap:3,
    study_window_default:true,study_window_time:'19:00',next_window_at:'2026-11-11T19:05:00Z'}
  api.getCoachPreferences.mockImplementation(async()=>prefs)
  api.updateCoachPreferences.mockImplementation(async patch=>{
    prefs={...prefs,...patch,today_nudge_cap:patch.proactivity_level === 'active' ? 5 : patch.proactivity_level === 'quiet' ? 0 : 3}
    return prefs
  })
  api.getAllProviders.mockResolvedValue([{enabled:true,model:'test',api_key_masked:'configured'}])
  client=new QueryClient({defaultOptions:{queries:{retry:false}}})
  host=document.createElement('div');document.body.append(host);root=createRoot(host)
})
afterEach(()=>{act(()=>root.unmount());host.remove();client.clear()})
async function render(){
  await act(async()=>root.render(<QueryClientProvider client={client}><CoachSection/></QueryClientProvider>))
  await act(async()=>{await new Promise(r=>setTimeout(r,15))})
}
async function click(text:string){
  await act(async()=>Array.from(document.querySelectorAll('button')).find(b=>b.textContent?.trim()===text)!.click())
}
it('stages a level change until Save and refreshes the actual daily cap',async()=>{
  await render()
  expect(document.body.textContent).toContain('今天已提醒 1 / 3 次')
  await click('积极')
  expect(api.updateCoachPreferences).not.toHaveBeenCalled()
  expect(document.body.textContent).toContain('每天最多调用模型 7 次')
  await click('保存教练设置')
  await act(async()=>{await new Promise(r=>setTimeout(r,15))})
  expect(api.updateCoachPreferences).toHaveBeenCalledWith(expect.objectContaining({proactivity_level:'active',max_nudges_per_day:5}))
  expect(document.body.textContent).toContain('今天已提醒 1 / 5 次')
})
it('quiet removes proactive status and retains the independent review reminder',async()=>{
  await render();await click('安静')
  expect(document.body.textContent).not.toContain('今天已提醒')
  expect(document.body.textContent).toContain('每天晚上提醒我复习')
  await click('保存教练设置')
  expect(api.updateCoachPreferences).toHaveBeenCalledWith(expect.objectContaining({proactivity_level:'quiet',proactive_enabled:false}))
})
it('disables AI judgement without a connected model and links to settings',async()=>{
  api.getAllProviders.mockResolvedValue([]);await render()
  const button=Array.from(document.querySelectorAll<HTMLButtonElement>('button[role="switch"]')).find(b=>b.getAttribute('aria-checked')==='true' && b.disabled)
  expect(button).toBeDefined()
  expect(document.body.textContent).toContain('还没有连接模型')
  expect(document.body.textContent).toContain('去连接 AI 模型')
})
it('coach off disables the full proactivity group and more settings start folded',async()=>{
  prefs.enabled=false;await render()
  expect(document.querySelector('fieldset')?.disabled).toBe(true)
  expect(document.querySelector('#c-gap')).toBeNull()
  await click('更多设置')
  expect(document.querySelector('#c-gap')).not.toBeNull()
  expect(document.body.textContent).not.toContain('每日状态提醒')
})
it('keeps an unsaved selection visible when saving fails',async()=>{
  await render();await click('积极')
  api.updateCoachPreferences.mockResolvedValue(null)
  await click('保存教练设置')
  expect(document.querySelector('[role="radio"][aria-checked="true"]')?.textContent).toBe('积极')
  expect(prefs.proactivity_level).toBe('medium')
})

it('saves companion orb name immediately via inline button, Enter, or blur',async()=>{
  await render()
  const input=document.querySelector<HTMLInputElement>('#coach-orb-name')!
  const saveNameBtn=()=>Array.from(document.querySelectorAll<HTMLButtonElement>('button')).find(b=>b.textContent?.trim()==='保存名称')!
  expect(saveNameBtn().disabled).toBe(true)

  const setInputValue=(value:string)=>{
    const setter=Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value')!.set!
    setter.call(input,value)
    input.dispatchEvent(new Event('input',{bubbles:true}))
  }

  await act(async()=>{setInputValue('墨先生')})
  expect(saveNameBtn().disabled).toBe(false)

  await act(async()=>{saveNameBtn().click()})
  await act(async()=>{await new Promise(r=>setTimeout(r,15))})
  expect(api.updateCoachPreferences).toHaveBeenCalledWith({orb_name:'墨先生'})
  expect(saveNameBtn().disabled).toBe(true)

  api.updateCoachPreferences.mockClear()
  await act(async()=>{setInputValue('书斋灯')})
  await act(async()=>{input.dispatchEvent(new KeyboardEvent('keydown',{key:'Enter',bubbles:true}))})
  await act(async()=>{await new Promise(r=>setTimeout(r,15))})
  expect(api.updateCoachPreferences).toHaveBeenCalledTimes(1)
  expect(api.updateCoachPreferences).toHaveBeenCalledWith({orb_name:'书斋灯'})

  api.updateCoachPreferences.mockClear()
  await act(async()=>{
    input.focus()
    setInputValue('青玉')
  })
  await act(async()=>{input.blur()})
  await act(async()=>{await new Promise(r=>setTimeout(r,15))})
  expect(api.updateCoachPreferences).toHaveBeenCalledTimes(1)
  expect(api.updateCoachPreferences).toHaveBeenCalledWith({orb_name:'青玉'})
})

it('decouples background silent reflection, compaction mode, and cross-domain transfer from proactive frequency', async () => {
  prefs.enabled = false
  prefs.proactivity_level = 'quiet'
  prefs.proactive_enabled = false
  prefs.silent_reflection_enabled = true
  prefs.memory_compaction_mode = 'semi_auto'
  prefs.cross_domain_transfer_enabled = true
  prefs.last_awakened_at = '2026-11-12T10:30:00Z'
  await render()

  expect(document.body.textContent).toContain('后台静默思考与记忆整理')
  expect(document.body.textContent).toContain('最近后台整理：')

  // Even when proactive nudges are off, compaction mode and silent switches remain interactive.
  const manualRadio = Array.from(document.querySelectorAll<HTMLButtonElement>('[role="radio"]'))
    .find(b => b.textContent?.trim() === '仅生成提案')!
  expect(manualRadio.disabled).toBe(false)
  await act(async () => { manualRadio.click() })

  const switches = Array.from(document.querySelectorAll<HTMLButtonElement>('button[role="switch"]'))
  const silentSwitch = switches.find(sw => sw.closest('label, div')?.textContent?.includes('后台静默复盘与盲区洞察'))
    ?? document.querySelectorAll<HTMLButtonElement>('button[role="switch"]')[0]
  const transferSwitch = switches.find(sw => sw.closest('label, div')?.textContent?.includes('跨学科结构类比迁移'))
  expect(silentSwitch?.disabled).toBe(false)
  expect(transferSwitch?.disabled).toBe(false)

  await act(async () => { silentSwitch?.click() })
  await act(async () => { transferSwitch?.click() })
  await click('保存教练设置')
  await act(async () => { await new Promise(r => setTimeout(r, 15)) })

  expect(api.updateCoachPreferences).toHaveBeenCalledWith(expect.objectContaining({
    memory_compaction_mode: 'manual',
    silent_reflection_enabled: false,
    cross_domain_transfer_enabled: false,
  }))
})
