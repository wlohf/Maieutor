"""S1 model capability resolution and safe context/output budgets.

Vendor observations may be loaded from the capability store; reactive
context compaction belongs to S3. Unknown vendor limits are not guessed.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Any

from app.ai.model_catalog import lookup_model

DEFAULT_CONTEXT_WINDOW = 258_000
DEFAULT_MAX_OUTPUT = 128_000


def model_supports_images(model: str) -> bool:
    """Shared conservative fallback; explicit capability metadata takes priority."""
    name = (model or '').lower().rsplit('/', 1)[-1].strip()
    if not name:
        return False
    if name.startswith((
        'gpt-5', 'gpt-6', 'gpt-7', 'gpt-8', 'gpt-9',
        'o4',
        'gemini-',
        'claude-sonnet-', 'claude-opus-', 'claude-haiku-',
        'claude-fable-', 'claude-mythos-',
    )):
        return True
    if 'qwen' in name and any(tag in name for tag in ('vl', 'vision', 'omni')):
        return True
    return any(tag in name for tag in ('-vl', '_vl', 'vision', 'glm-4.5v', 'glm-5v', 'kimi-vl'))


def images_enabled(profile: ModelProfile) -> bool:
    return profile.supports_images if profile.supports_images is not None else model_supports_images(profile.model)


@dataclass(frozen=True)
class ModelProfile:
    model: str
    base_url_hash: str
    context_window: int = DEFAULT_CONTEXT_WINDOW
    max_output: int = DEFAULT_MAX_OUTPUT
    supports_tools: bool | None = None
    supports_parallel_tools: bool | None = None
    supports_images: bool | None = None
    thinking: bool | None = None
    prompt_cache: str = 'auto'
    sources: dict[str, str] = field(default_factory=dict)
    model_window: int | None = None
    model_output: int | None = None
    observed_window: int | None = None
    observed_output: int | None = None


@dataclass(frozen=True)
class ContextBudget:
    effective_context: int
    compress_at: int
    compact_to: int
    output_limit: int
    safety_margin: int


def resolve_profile(
    base_url: str, model: str, *, user: dict[str, Any] | None = None,
    learned: dict[str, Any] | None = None,
    vendor: dict[str, Any] | None = None,
) -> ModelProfile:
    catalog = lookup_model(model)
    default: dict[str, Any] = {
        'context_window': catalog.context_window if catalog else DEFAULT_CONTEXT_WINDOW,
        'max_output': catalog.max_output if catalog else DEFAULT_MAX_OUTPUT,
        'thinking': catalog.thinking if catalog else None,
        'prompt_cache': catalog.prompt_cache if catalog else 'auto',
        'supports_images': model_supports_images(model),
    }
    sources: dict[str, str] = {key: ('catalog' if catalog else 'default') for key in default}
    vendor_window = (vendor or {}).get('context_window')
    learned_window = (learned or {}).get('context_window')
    vendor_output = (vendor or {}).get('max_output')
    learned_output = (learned or {}).get('max_output')
    # Observed vendor metadata or learned HTTP 400 limits are hard server caps.
    # Catalog entries serve as official defaults that users may explicitly override.
    observed_window = learned_window or vendor_window
    observed_output = learned_output or vendor_output
    hard_window = observed_window or (catalog.context_window if catalog else None)
    hard_output = observed_output or (catalog.max_output if catalog else None)
    for source_name, supplied in (('vendor', vendor), ('learned', learned), ('user', user)):
        for key, value in (supplied or {}).items():
            if key not in ModelProfile.__dataclass_fields__ or key in (
                'model', 'base_url_hash', 'sources',
                'model_window', 'model_output', 'observed_window', 'observed_output',
            ) or value is None:
                continue
            if key in ('context_window', 'max_output') and (not isinstance(value, int) or isinstance(value, bool) or value <= 0):
                raise ValueError(f'Invalid {key}: expected positive integer')
            default[key] = value
            sources[key] = source_name
    identity = hashlib.sha256(base_url.strip().lower().rstrip('/').encode('utf-8')).hexdigest()
    return ModelProfile(model=model, base_url_hash=identity, sources=sources,
                        model_window=hard_window, model_output=hard_output,
                        observed_window=observed_window, observed_output=observed_output, **default)


def compute_budget(profile: ModelProfile, *, configured_context: int | None = None,
                   configured_output: int | None = None, input_tokens: int = 0,
                   tool_tokens: int = 0) -> ContextBudget:
    """Output <= context - prompt - tools - guard (tools charged exactly once).

    input_tokens excludes declarations; safety_margin is only the 2% guard.
    Preparation/runtime guards add tool_tokens explicitly, as do wire codecs here.
    """
    if min(input_tokens, tool_tokens) < 0:
        raise ValueError('Token estimates cannot be negative')
    for name, value in (('configured_context', configured_context), ('configured_output', configured_output)):
        if value is not None and value <= 0:
            raise ValueError(f'{name} must be positive')
    requested_context = configured_context or profile.context_window
    if profile.sources.get('context_window') == 'user':
        requested_context = min(requested_context, profile.context_window)
    context_cap = (
        profile.observed_window
        if profile.sources.get('context_window') == 'user'
        else (profile.observed_window or profile.model_window)
    )
    context = min(requested_context, context_cap or requested_context)
    margin = max(1, (context * 2 + 99) // 100)
    requested_output = configured_output or profile.max_output
    if profile.sources.get('max_output') == 'user':
        requested_output = min(requested_output, profile.max_output)
    output_cap = (
        profile.observed_output
        if profile.sources.get('max_output') == 'user'
        else (profile.observed_output or profile.model_output)
    )
    declared = max(0, min(requested_output, output_cap or requested_output,
                          context - input_tokens - tool_tokens - margin))
    return ContextBudget(effective_context=context, compress_at=context * 80 // 100,
                         compact_to=context * 50 // 100, output_limit=declared,
                         safety_margin=margin)
