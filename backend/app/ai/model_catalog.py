"""Conservative defaults for verified model families; unknown relays remain unknown."""
from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class CatalogEntry:
    pattern: str
    context_window: int
    max_output: int
    prompt_cache: str = 'auto'
    thinking: bool = False


# Default context window and max output tokens by model family.
# - All GPT models default to 500K context / 128K max output per product default.
# - Other families follow current official provider documentation (2026) and serve
#   as defaults that users can override per model; observed vendor/400 limits still apply.
CATALOG = (
    # OpenAI GPT family: unified default 500k context / 128k max output
    CatalogEntry(r'(?i)(?:^|[/])gpt(?:[-._\d]|$)', 500_000, 128_000, 'auto', True),
    # OpenAI o-series reasoning models: https://platform.openai.com/docs/models
    CatalogEntry(r'(?i)(?:^|[/])(?:o1|o3|o4-mini)(?:[-.]|$)', 200_000, 100_000, 'auto', True),
    # Anthropic Claude: https://platform.claude.com/docs/en/models/overview
    CatalogEntry(r'(?i)(?:^|[/])claude-(?:fable|mythos|opus|sonnet|haiku)-5(?:[.-]\d+)*(?:$|[-.])', 1_000_000, 128_000, 'anthropic', True),
    CatalogEntry(r'(?i)(?:^|[/])claude-(?:opus|sonnet)-4[.-](?:6|7|8)(?:[.-]|$)', 1_000_000, 128_000, 'anthropic', True),
    CatalogEntry(r'(?i)(?:^|[/])claude-(?:opus|sonnet|haiku)-4[.-]5(?:[.-]|$)', 200_000, 64_000, 'anthropic', True),
    CatalogEntry(r'(?i)(?:^|[/])claude-opus-4[-.]1(?:[-.]|$)', 200_000, 32_000, 'anthropic', True),
    CatalogEntry(r'(?i)(?:^|[/])claude-(?:sonnet|opus)-4(?:[-.]0)?(?:[-.]|$)', 200_000, 64_000, 'anthropic', True),
    # Google Gemini: https://ai.google.dev/gemini-api/docs/models
    # Gemini 2.5 / 3 / 3.1 / 3.5 / 4+: 1M (1,048,576) input, 64K (65,536) output
    CatalogEntry(r'(?i)(?:^|[/])gemini-(?:2[.-]5|[3-9])(?:[.-]|$)', 1_048_576, 65_536, 'auto', True),
    # DeepSeek: https://api-docs.deepseek.com/quick_start/pricing/
    # DeepSeek V4 / V4.1 / Flash / Pro: 1M (1,048,576) context, 384K (393,216) max output
    CatalogEntry(r'(?i)(?:^|[/])deepseek-(?:v4|flash)(?:[.-]|$)', 1_048_576, 393_216, 'auto', True),
    CatalogEntry(r'(?i)(?:^|[/])deepseek-(?:reasoner|r1)(?:[-.]|$)', 131_072, 65_536, 'auto', True),
    CatalogEntry(r'(?i)(?:^|[/])deepseek-(?:chat|v3)(?:[.-]|$)', 131_072, 8_192, 'auto', True),
    # Alibaba Qwen: https://www.alibabacloud.com/help/en/model-studio/text-generation-model/
    CatalogEntry(r'(?i)(?:^|[/])qwen-?4(?:[.-]|$)', 1_000_000, 131_072, 'auto', True),
    CatalogEntry(r'(?i)(?:^|[/])qwen3[.-]8(?:[.-]|$)', 1_000_000, 131_072, 'auto', True),
    CatalogEntry(r'(?i)(?:^|[/])qwen3[.-]7-plus(?:[.-]|$)', 1_000_000, 131_072, 'auto', True),
    CatalogEntry(r'(?i)(?:^|[/])qwen3[.-]7(?:[.-]|$)', 1_000_000, 65_536, 'auto', True),
    CatalogEntry(r'(?i)(?:^|[/])qwen3[.-]5-(?:plus|flash)(?:[.-]|$)', 1_000_000, 65_536, 'auto', True),
    CatalogEntry(r'(?i)(?:^|[/])qwen3(?:[.-]|$)', 262_144, 65_536, 'auto', True),
    CatalogEntry(r'(?i)(?:^|[/])qwen-flash(?:[-.]|$)', 1_000_000, 65_536, 'auto', True),
    CatalogEntry(r'(?i)(?:^|[/])qwen-plus(?:[-.]|$)', 1_000_000, 32_768, 'auto', True),
    CatalogEntry(r'(?i)(?:^|[/])qwen-max(?:[-.]|$)', 128_000, 8_192),
    CatalogEntry(r'(?i)(?:^|[/])qwen-turbo(?:[-.]|$)', 131_072, 8_192),
    # Zhipu GLM: https://docs.z.ai/guides/overview/concept-param
    CatalogEntry(r'(?i)(?:^|[/])glm-(?:5[.-][2-9]|latest|flash-latest)(?:[.-]|$)', 1_048_576, 131_072, 'auto', True),
    CatalogEntry(r'(?i)(?:^|[/])glm-(?:5(?:[.-][01])?|4[.-][67])(?:[.-]|$)', 200_000, 131_072, 'auto', True),
    CatalogEntry(r'(?i)(?:^|[/])glm-4[.-]5(?:[-.]|$)', 131_072, 98_304, 'auto', True),
    # Moonshot Kimi: https://platform.kimi.ai/docs/api/models-overview
    CatalogEntry(r'(?i)(?:^|[/])kimi-k3(?:[.-]|$)', 1_000_000, 128_000, 'auto', True),
    CatalogEntry(r'(?i)(?:^|[/])kimi-k2(?:[.-][5-9]|-thinking|-0905)(?:[-.]|$)', 262_144, 65_536, 'auto', True),
    CatalogEntry(r'(?i)(?:^|[/])kimi-k2(?:[-.]|$)', 131_072, 32_768, 'auto', True),
    CatalogEntry(r'(?i)(?:^|[/])moonshot-v1-8k(?:[-.]|$)', 8_192, 4_096),
    CatalogEntry(r'(?i)(?:^|[/])moonshot-v1-32k(?:[-.]|$)', 32_768, 8_192),
    CatalogEntry(r'(?i)(?:^|[/])moonshot-v1-128k(?:[-.]|$)', 131_072, 16_384),
    # xAI Grok: https://docs.x.ai/developers/models
    CatalogEntry(r'(?i)(?:^|[/])grok-(?:4[.-][5-9]|latest)(?:[.-]|$)', 500_000, 128_000, 'auto', True),
    CatalogEntry(r'(?i)(?:^|[/])grok-4[.-][1-4](?:[.-]|$)', 1_000_000, 65_536, 'auto', True),
    CatalogEntry(r'(?i)(?:^|[/])grok-4(?:[-.]|$)', 256_000, 65_536, 'auto', True),
    CatalogEntry(r'(?i)(?:^|[/])grok-3(?:[-.]|$)', 131_072, 16_384),
)


def lookup_model(model: str) -> CatalogEntry | None:
    for entry in CATALOG:
        if re.search(entry.pattern, model.strip()):
            return entry
    return None


def parse_vendor_capabilities(items: list[dict]) -> dict[str, dict[str, int]]:
    """Extract model-size observations explicitly supplied by /models.

    The vendor/relay response remains advisory and never overrides a user
    preference except for the hard known upper bound during budgeting.
    """
    parsed: dict[str, dict[str, int]] = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        model_id = str(item.get('id') or item.get('name') or '').strip()
        if not model_id:
            continue
        provider = item.get('top_provider') or {}
        if not isinstance(provider, dict):
            provider = {}
        observed = {}
        for key, candidates in (
            ('context_window', (item.get('context_length'), item.get('context_window'),
                                item.get('input_token_limit'), provider.get('context_length'))),
            ('max_output', (item.get('max_output_tokens'), item.get('output_token_limit'),
                            provider.get('max_completion_tokens'))),
        ):
            for value in candidates:
                if isinstance(value, int) and not isinstance(value, bool) and 512 <= value <= 2_000_000:
                    observed[key] = value
                    break
        if observed:
            parsed[model_id] = observed
    return parsed
