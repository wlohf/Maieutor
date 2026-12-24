import { apiFetch } from './apiClient'

export interface PublicSystemConfig {
  app_name: string
  source_code_url: string
  license: string
  ai_setup_guide_url?: string
  ai_setup_guide_name?: string
  ai_setup_guide_base_url?: string
  community_group_text?: string
  mcp_public_url?: string
  registration_mode?: 'open' | 'invite' | 'closed'
  first_user?: boolean
  email_enabled?: boolean
  email_reset_minutes?: number
}

export interface DemoPrefillCredentials {
  username: string
  password: string
}

export async function getPublicSystemConfig(): Promise<PublicSystemConfig> {
  // Public site settings belong to the deployment, not a cookie generation.
  // Restoring or expiring a session must not cancel a simultaneous signup probe.
  const response = await fetch('/api/system/public-config', {
    credentials: 'omit', cache: 'no-store', signal: AbortSignal.timeout(12_000),
  })
  if (!response.ok) throw new Error(`Site settings unavailable (${response.status})`)
  return response.json()
}

export async function fetchDemoPrefill(code: string): Promise<DemoPrefillCredentials> {
  return await apiFetch<DemoPrefillCredentials>('/api/system/demo-prefill', {
    method: 'POST',
    body: JSON.stringify({ code }),
  })
}

export interface SystemVersionInfo {
  app_name: string
  current_version: string
  checked_at: string
}

export interface SystemUpdateInfo {
  has_update: boolean
  current_version: string
  latest_version?: string | null
  release_notes?: string | null
  release_page?: string | null
  download_url?: string | null
  published_at?: string | null
  checked_at: string
}

export interface OnboardingStatus {
  has_content: boolean
  demo_seeded: boolean
  auto_show_seen: boolean
  counts: Record<string, number>
  suggested_next_steps: string[]
  stage?: string
  stage_label?: string
  completed_steps?: string[]
}

export interface DemoSeedResult {
  ok: boolean
  already_seeded: boolean
  message: string
  created: Record<string, number>
}

export async function getSystemVersion(): Promise<SystemVersionInfo> {
  return await apiFetch<SystemVersionInfo>('/api/system/version')
}

export async function checkSystemUpdate(options?: { quiet?: boolean }): Promise<SystemUpdateInfo> {
  return await apiFetch<SystemUpdateInfo>('/api/system/update-check', {
    quiet: options?.quiet,
  })
}

export async function getOnboardingStatus(): Promise<OnboardingStatus> {
  return await apiFetch<OnboardingStatus>('/api/system/onboarding-status')
}

export async function dismissOnboarding(): Promise<{ ok: boolean }> {
  return await apiFetch<{ ok: boolean }>('/api/system/onboarding-dismissed', { method: 'POST' })
}

export async function seedDemoWorkspace(): Promise<DemoSeedResult> {
  return await apiFetch<DemoSeedResult>('/api/system/demo-seed', { method: 'POST' })
}
