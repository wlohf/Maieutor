"""Optional model suggestions verified against official public catalogs on 2026-10-10.

Never use these as saved defaults. Display a recommendation only if the
user's own provider/model listing actually includes the ID.
Sources: platform.claude.com/docs/en/models/overview,
platform.openai.com/docs/models, ai.google.dev/gemini-api/docs/models,
api-docs.deepseek.com/quick_start/pricing,
help.aliyun.com/zh/model-studio/text-generation-model
"""

DEFAULT_VISION_FALLBACK_MODEL = "gpt-6.2-sol"

RECOMMENDED_MODELS: dict[str, tuple[str, ...]] = {
    "deepseek": ("deepseek-v4.1-flash", "deepseek-flash", "deepseek-v4-pro"),
    "openai": ("gpt-6.2", "gpt-6.2-sol", "gpt-5.1", "gpt-5-mini"),
    "claude": ("claude-sonnet-5-5", "claude-opus-5-5", "claude-haiku-4-5"),
    "gemini": ("gemini-3.8-flash", "gemini-3.1-pro-preview"),
    "qwen": ("qwen3.8-flash", "qwen3.8-max"),
}


def recommended_in_catalog(models: list[str]) -> list[str]:
    known = {name.lower() for options in RECOMMENDED_MODELS.values() for name in options}
    return [
        model for model in models
        if model.lower() in known or model.lower().rsplit("/", 1)[-1] in known
    ]
