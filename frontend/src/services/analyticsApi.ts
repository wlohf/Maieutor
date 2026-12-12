import { apiFetch } from './apiClient'

export interface EDAInsight {
  title: string
  detail: string
  severity: 'high' | 'medium' | 'info' | string
}

export interface EDAReport {
  period_days: number
  start_date: string
  end_date: string
  summary: {
    total_minutes: number | null
    avg_daily_minutes: number | null
    pomodoro_count: number
    completion_rate: number | null
    active_days: number
    total_tasks: number
    completed_tasks: number
    pending_tasks: number
    peak_hour?: number | null
    best_study_window?: string
    profile_type?: string
    profile_confidence?: number | null
    stop_reason_counts?: Record<string, number>
    weak_points_top?: Array<{ knowledge_point: string; wrong_count: number; mastery_status: string }>
  }
  daily_points: Array<{ date: string; study_minutes: number | null; pomodoro_count: number; completion_rate: number | null; rolling7_minutes?: number | null }>
  insights: EDAInsight[]
  recommendations: string[]
  profile: {
    profile_type: string
    confidence: number | null
    best_study_window: string
    evidence: string[]
  }
  chart_analysis: string[]
  charts: {
    daily_trend: Array<{ date: string; study_minutes: number | null; pomodoro_count: number; completion_rate: number | null; rolling7_minutes?: number | null }>
    hourly_distribution: Array<{ hour: number; sessions: number; minutes: number | null; completion_rate: number | null; avg_duration: number | null }>
    weekday_distribution: Array<{ weekday: number; label: string; sessions: number; minutes: number | null; completion_rate: number | null }>
    hour_week_heatmap: { hours: number[]; weekdays: string[]; points: Array<[number, number, number | null]> }
    stop_reason_distribution: Array<{ reason: string; key: string; count: number }>
    duration_bucket_distribution: Array<{ bucket: string; count: number }>
    completion_funnel: Array<{ stage: string; value: number }>
  }
  markdown: string
}

export interface NorthStarMetricValue {
  value?: number | null
  numerator?: number
  denominator?: number
  pending_attribution_count?: number
  pending_observation_count?: number
  completed_by_domain_event_count?: number
  completed_by_user_confirmation_count?: number
  unrecovered_count?: number
  [key: string]: unknown
}

export interface NorthStarMetricsReport {
  generated_at: string
  learning_quality?: {
    seven_day_transfer: { samples: number; pass_pct: number | null }
    seven_day_transfer_label?: string
    strict_scenario_transfer?: {
      version: number
      label: string
      samples: number
      passed: number
      pass_pct: number | null
      unknown_novelty_count: number
      non_novel_variant_count: number
      unverified_or_assisted_count: number
    }
  }
  cold_start_diagnostics?: {
    diagnostics_version: number
    user_cohort: 'question_bank' | 'non_question_bank'
    signals: Record<string, Record<string, unknown>>
    coverage: {
      teaching_coverage: { active_learning_units: number; units_with_teaching_feedback: number; rate_pct: number | null }
      verified_coverage: { eligible_opportunities: number; verified_count: number; passed_count: number; coverage_rate_pct: number | null }
    }
  }
  period: {
    days: number
    time_zone: string
    start_at: string
    end_at: string
  }
  metrics: {
    suggestion_execution_rate: NorthStarMetricValue
    interruption_recovery_time: NorthStarMetricValue
    review_on_time_rate: NorthStarMetricValue
    weekly_effective_study_sessions: NorthStarMetricValue
  }
  coverage: {
    ledger_event_count?: number
    window_event_count?: number
    raw_event_required?: boolean
  }
}

export interface CoachExperimentVariant {
  variant: 'control' | 'shadow' | string
  shown_count: number
  mature_exposure_count: number
  pending_attribution_count: number
  accepted_count: number
  started_count: number
  completed_count: number
  completed_by_domain_event_count: number
  abandoned_count: number
  dismissed_count: number
  acceptance_rate?: number | null
  start_rate?: number | null
  execution_rate?: number | null
}

export interface CoachExperimentReport {
  enabled: boolean
  experiment_id: string
  mode: 'aa_observation' | 'disabled' | string
  policy_behavior_changed: boolean
  assignment?: {
    experiment_id: string
    assignment_version: number
    bucket: number
    variant: 'control' | 'shadow' | string
    mode: string
    policy_applied: boolean
  } | null
  period: {
    days: number
    start_at: string
    end_at: string
    attribution_window_days: number
  }
  variants: CoachExperimentVariant[]
  coverage: {
    instrumented_shown_count: number
    uninstrumented_shown_count: number
    ledger_event_count: number
  }
  decision_readiness: {
    ready: boolean
    reason: string
    minimum_mature_exposures_per_variant: number
  }
  disclaimer: string
}

export async function getEdaReport(days = 30): Promise<EDAReport | null> {
  try {
    return await apiFetch<EDAReport>(`/api/analytics/eda-report?days=${days}`)
  } catch {
    return null
  }
}

export async function getNorthStarMetrics(
  days = 28,
  timeZone = 'UTC',
): Promise<NorthStarMetricsReport | null> {
  try {
    return await apiFetch<NorthStarMetricsReport>(
      `/api/analytics/north-star?days=${encodeURIComponent(String(days))}&time_zone=${encodeURIComponent(timeZone)}`,
    )
  } catch {
    return null
  }
}

export async function getCoachExperimentReport(days = 28): Promise<CoachExperimentReport | null> {
  try {
    return await apiFetch<CoachExperimentReport>(
      `/api/analytics/coach-experiment?days=${encodeURIComponent(String(days))}`,
    )
  } catch {
    return null
  }
}
