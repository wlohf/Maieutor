/**
 * Default context window and max output token presets by model family.
 * Mirrors `backend/app/ai/model_catalog.py` so the model picker can show
 * accurate defaults immediately without per-row network fetches.
 */

export interface ModelDefaultPreset {
  contextWindow: number
  maxOutput: number
  source: 'gpt_default' | 'official' | 'fallback'
}

export const FALLBACK_CONTEXT_WINDOW = 258_000
export const FALLBACK_MAX_OUTPUT = 128_000

interface CatalogRule {
  pattern: RegExp
  contextWindow: number
  maxOutput: number
  source: 'gpt_default' | 'official'
}

const CATALOG_RULES: CatalogRule[] = [
  // OpenAI GPT family: unified default 500k context / 128k max output
  { pattern: /(?:^|[/])gpt(?:[-._\d]|$)/i, contextWindow: 500_000, maxOutput: 128_000, source: 'gpt_default' },
  // OpenAI o-series reasoning models
  { pattern: /(?:^|[/])(?:o1|o3|o4-mini)(?:[-.]|$)/i, contextWindow: 200_000, maxOutput: 100_000, source: 'official' },
  // Anthropic Claude (2026 official docs)
  { pattern: /(?:^|[/])claude-(?:fable|mythos|opus|sonnet|haiku)-5(?:[.-]\d+)*(?:$|[-.])/i, contextWindow: 1_000_000, maxOutput: 128_000, source: 'official' },
  { pattern: /(?:^|[/])claude-(?:opus|sonnet)-4[.-](?:6|7|8)(?:[.-]|$)/i, contextWindow: 1_000_000, maxOutput: 128_000, source: 'official' },
  { pattern: /(?:^|[/])claude-(?:opus|sonnet|haiku)-4[.-]5(?:[.-]|$)/i, contextWindow: 200_000, maxOutput: 64_000, source: 'official' },
  { pattern: /(?:^|[/])claude-opus-4[-.]1(?:[-.]|$)/i, contextWindow: 200_000, maxOutput: 32_000, source: 'official' },
  { pattern: /(?:^|[/])claude-(?:sonnet|opus)-4(?:[-.]0)?(?:[-.]|$)/i, contextWindow: 200_000, maxOutput: 64_000, source: 'official' },
  // Google Gemini (official Gemini API docs)
  { pattern: /(?:^|[/])gemini-(?:2[.-]5|[3-9])(?:[.-]|$)/i, contextWindow: 1_048_576, maxOutput: 65_536, source: 'official' },
  // DeepSeek (official DeepSeek API docs: V4/Flash 1M context, 384K max output)
  { pattern: /(?:^|[/])deepseek-(?:v4|flash)(?:[.-]|$)/i, contextWindow: 1_048_576, maxOutput: 393_216, source: 'official' },
  { pattern: /(?:^|[/])deepseek-(?:reasoner|r1)(?:[-.]|$)/i, contextWindow: 131_072, maxOutput: 65_536, source: 'official' },
  { pattern: /(?:^|[/])deepseek-(?:chat|v3)(?:[.-]|$)/i, contextWindow: 131_072, maxOutput: 8_192, source: 'official' },
  // Alibaba Qwen (Model Studio official docs)
  { pattern: /(?:^|[/])qwen-?4(?:[.-]|$)/i, contextWindow: 1_000_000, maxOutput: 131_072, source: 'official' },
  { pattern: /(?:^|[/])qwen3[.-]8(?:[.-]|$)/i, contextWindow: 1_000_000, maxOutput: 131_072, source: 'official' },
  { pattern: /(?:^|[/])qwen3[.-]7-plus(?:[.-]|$)/i, contextWindow: 1_000_000, maxOutput: 131_072, source: 'official' },
  { pattern: /(?:^|[/])qwen3[.-]7(?:[.-]|$)/i, contextWindow: 1_000_000, maxOutput: 65_536, source: 'official' },
  { pattern: /(?:^|[/])qwen3[.-]5-(?:plus|flash)(?:[.-]|$)/i, contextWindow: 1_000_000, maxOutput: 65_536, source: 'official' },
  { pattern: /(?:^|[/])qwen3(?:[.-]|$)/i, contextWindow: 262_144, maxOutput: 65_536, source: 'official' },
  { pattern: /(?:^|[/])qwen-flash(?:[-.]|$)/i, contextWindow: 1_000_000, maxOutput: 65_536, source: 'official' },
  { pattern: /(?:^|[/])qwen-plus(?:[-.]|$)/i, contextWindow: 1_000_000, maxOutput: 32_768, source: 'official' },
  { pattern: /(?:^|[/])qwen-max(?:[-.]|$)/i, contextWindow: 128_000, maxOutput: 8_192, source: 'official' },
  { pattern: /(?:^|[/])qwen-turbo(?:[-.]|$)/i, contextWindow: 131_072, maxOutput: 8_192, source: 'official' },
  // Zhipu GLM (docs.z.ai official docs)
  { pattern: /(?:^|[/])glm-(?:5[.-][2-9]|latest|flash-latest)(?:[.-]|$)/i, contextWindow: 1_048_576, maxOutput: 131_072, source: 'official' },
  { pattern: /(?:^|[/])glm-(?:5(?:[.-][01])?|4[.-][67])(?:[.-]|$)/i, contextWindow: 200_000, maxOutput: 131_072, source: 'official' },
  { pattern: /(?:^|[/])glm-4[.-]5(?:[-.]|$)/i, contextWindow: 131_072, maxOutput: 98_304, source: 'official' },
  // Moonshot Kimi (platform.kimi.ai official docs)
  { pattern: /(?:^|[/])kimi-k3(?:[.-]|$)/i, contextWindow: 1_000_000, maxOutput: 128_000, source: 'official' },
  { pattern: /(?:^|[/])kimi-k2(?:[.-][5-9]|-thinking|-0905)(?:[-.]|$)/i, contextWindow: 262_144, maxOutput: 65_536, source: 'official' },
  { pattern: /(?:^|[/])kimi-k2(?:[-.]|$)/i, contextWindow: 131_072, maxOutput: 32_768, source: 'official' },
  { pattern: /(?:^|[/])moonshot-v1-8k(?:[-.]|$)/i, contextWindow: 8_192, maxOutput: 4_096, source: 'official' },
  { pattern: /(?:^|[/])moonshot-v1-32k(?:[-.]|$)/i, contextWindow: 32_768, maxOutput: 8_192, source: 'official' },
  { pattern: /(?:^|[/])moonshot-v1-128k(?:[-.]|$)/i, contextWindow: 131_072, maxOutput: 16_384, source: 'official' },
  // xAI Grok (docs.x.ai official docs)
  { pattern: /(?:^|[/])grok-(?:4[.-][5-9]|latest)(?:[.-]|$)/i, contextWindow: 500_000, maxOutput: 128_000, source: 'official' },
  { pattern: /(?:^|[/])grok-4[.-][1-4](?:[.-]|$)/i, contextWindow: 1_000_000, maxOutput: 65_536, source: 'official' },
  { pattern: /(?:^|[/])grok-4(?:[-.]|$)/i, contextWindow: 256_000, maxOutput: 65_536, source: 'official' },
  { pattern: /(?:^|[/])grok-3(?:[-.]|$)/i, contextWindow: 131_072, maxOutput: 16_384, source: 'official' },
]

export function lookupModelDefaults(model: string): ModelDefaultPreset {
  const clean = model.trim()
  for (const rule of CATALOG_RULES) {
    if (rule.pattern.test(clean)) {
      return {
        contextWindow: rule.contextWindow,
        maxOutput: rule.maxOutput,
        source: rule.source,
      }
    }
  }
  return {
    contextWindow: FALLBACK_CONTEXT_WINDOW,
    maxOutput: FALLBACK_MAX_OUTPUT,
    source: 'fallback',
  }
}

export function formatTokenLimit(tokens: number): string {
  if (!Number.isFinite(tokens) || tokens <= 0) return '—'
  if (tokens >= 1_048_576 && tokens % 1_048_576 === 0) return `${tokens / 1_048_576}M`
  if (tokens >= 1_000_000 && tokens % 100_000 === 0) {
    const millions = tokens / 1_000_000
    return `${Number.isInteger(millions) ? millions : millions.toFixed(1)}M`
  }
  if (tokens >= 1_000 && tokens % 1_000 === 0) return `${tokens / 1_000}K`
  if (tokens >= 1_024 && tokens % 1_024 === 0) return `${tokens / 1_024}K`
  if (tokens >= 1_000) return `${Math.round(tokens / 1_000)}K`
  return String(tokens)
}

export function formatDefaultSourceLabel(source: ModelDefaultPreset['source']): string {
  if (source === 'gpt_default') return 'GPT 默认配置'
  if (source === 'official') return '官方默认配置'
  return '通用默认配置'
}
