"""Vision fallback transcription service for text-only primary models.

Policy:
1. Primary model always handles images directly when ``images_enabled(profile)`` is True.
2. When the primary model is text-only (e.g. ``deepseek-v4.1-flash``), image inputs
   route through this fallback:
   - First: user's explicit ``vision_fallback`` scenario route in AI Settings.
   - Second: default vision fallback model (``settings.DEFAULT_VISION_FALLBACK_MODEL``,
     default ``gpt-6.2-sol``) on an enabled compatible user connection.
3. If fallback configuration is missing or the upstream call fails, never crash the
   conversation and NEVER let the primary text model hallucinate/fabricate image
   contents — return an explicit non-fabrication notice instead.
"""
from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass
from typing import Any, Optional
from urllib.parse import urlparse

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.base import AIProvider, close_provider_safely
from app.ai.model_profile import images_enabled, model_supports_images
from app.ai.protocols import CHAT_COMPLETIONS, RESPONSES, normalize_api_protocol
from app.ai.recommended_models import DEFAULT_VISION_FALLBACK_MODEL
from app.config import settings
from app.utils.error_safety import safe_exception_summary
from app.utils.provider_credentials import user_provider_key

logger = logging.getLogger(__name__)

VISION_FALLBACK_TIMEOUT_SECONDS = 45.0

_PURE_TEXT_OFFICIAL_HOSTS = frozenset({"api.deepseek.com"})

_VISION_TRANSCRIBE_SYSTEM_PROMPT = (
    "你是严谨的视觉信息转写助手。请忠实、完整、客观地转写并描述图片内容，"
    "供纯文本主模型继续教学或答疑。\n"
    "规则：\n"
    "1. 逐字准确转写所有文字、题干、代码、表格、坐标轴标签与数学公式（行内 $...$，独立 $$...$$）；\n"
    "2. 若为图表、架构图或示意图，清晰说明各模块名称、箭头流向、关键数值与结构关系；\n"
    "3. 看不清、被裁切或缺失的部分必须明确标注「[模糊/无法辨认]」，严禁猜测、补全或编造未在图中出现的信息；\n"
    "4. 只输出客观视觉转写与结构说明，不要替主教练直接作答或评价。"
)


class VisionFallbackUnavailableError(RuntimeError):
    """Raised when no usable vision fallback model/connection can be resolved."""


@dataclass(frozen=True)
class VisionFallbackResult:
    ok: bool
    text: str = ""
    model: Optional[str] = None
    provider_name: Optional[str] = None
    used_custom_route: bool = False
    error_reason: Optional[str] = None
    notice: str = ""


def default_vision_fallback_model() -> str:
    configured = str(getattr(settings, "DEFAULT_VISION_FALLBACK_MODEL", "") or "").strip()
    return configured or DEFAULT_VISION_FALLBACK_MODEL


def build_honest_vision_unavailable_notice(
    *,
    primary_model: str,
    image_count: int = 1,
    reason: str = "",
) -> str:
    """Return a strict non-fabrication instruction for text-only models when vision fails."""
    clean_reason = (reason or "未配置可用的识图兜底模型或兜底调用失败").strip()
    model_label = (primary_model or "当前主模型").strip()
    count_label = max(1, int(image_count or 1))
    return (
        f"[系统识图说明：本轮包含 {count_label} 张图片，但当前主模型（{model_label}）不支持直接识图，"
        f"且识图兜底未能成功读取图片（原因：{clean_reason}）。"
        "你完全看不到图片内容，严禁假装看到图片、严禁猜测或编造图中任何文字、公式、代码或图表细节；"
        "请如实向用户说明当前无法读取该图片，提示用户可在「设置 → AI 模型 → 识图兜底」配置支持识图的模型"
        "或直接贴出文字内容，然后仅针对用户给出的文字信息正常回复。]"
    )


def _parse_available_models(raw: Any) -> list[str]:
    if not raw:
        return []
    if isinstance(raw, list):
        return [str(item).strip() for item in raw if str(item).strip()]
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                return [str(item).strip() for item in parsed if str(item).strip()]
        except ValueError:
            pass
    return []


def _host_of(base_url: str | None) -> str:
    try:
        return (urlparse(str(base_url or "").strip()).hostname or "").lower()
    except Exception:
        return ""


async def resolve_vision_fallback_provider(
    db: AsyncSession,
    user_id: int,
    *,
    primary_provider_name: Optional[str] = None,
) -> tuple[AIProvider, bool]:
    """Resolve the effective vision fallback provider.

    Returns ``(provider, used_custom_route)``.
    Priority:
      1. User's explicit ``vision_fallback`` routing setting.
      2. Default fallback model (``gpt-6.2-sol``) on a compatible enabled connection.
    """
    from app.ai.factory import AIProviderFactory
    from app.models.ai_routing import AIRoutingSetting
    from app.models.ai_settings import AIProviderSetting

    route_row = await db.scalar(
        select(AIRoutingSetting).where(
            AIRoutingSetting.user_id == user_id,
            AIRoutingSetting.scenario == "vision_fallback",
        )
    )

    if route_row and (route_row.provider_name or route_row.model):
        try:
            provider = await AIProviderFactory.create_provider(
                provider_name=route_row.provider_name or primary_provider_name,
                model=route_row.model,
                db=db,
                user_id=user_id,
            )
        except Exception as exc:
            raise VisionFallbackUnavailableError(
                f"自定义识图兜底模型不可用：{safe_exception_summary(exc)}"
            ) from exc

        profile = getattr(provider, "model_profile", None)
        can_see = images_enabled(profile) if profile is not None else model_supports_images(provider.model)
        if not can_see:
            bad_model = provider.model
            await close_provider_safely(provider)
            raise VisionFallbackUnavailableError(
                f"自定义识图兜底模型「{bad_model}」不支持图像输入，请在设置中更换为多模态视觉模型"
            )
        return provider, True

    # Priority 2: Default vision fallback model (e.g. gpt-6.2-sol)
    default_model = default_vision_fallback_model()
    rows = list(
        (
            await db.execute(
                select(AIProviderSetting).where(
                    AIProviderSetting.user_id == user_id,
                    AIProviderSetting.enabled == True,  # noqa: E712
                )
            )
        ).scalars().all()
    )
    usable = [row for row in rows if user_provider_key(row)]
    if not usable:
        raise VisionFallbackUnavailableError(
            f"暂无已启用且含有效 Key 的连接可用于默认识图兜底（{default_model}）"
        )

    primary_norm = (primary_provider_name or "").strip().lower()
    target_lower = default_model.lower()

    candidate = None
    # 2a. Explicit OpenAI provider connection first
    for row in usable:
        if (row.provider_name or "").strip().lower() == "openai":
            candidate = row
            break

    # 2b. Any enabled provider listing default_model in its available_models (prefer primary)
    if candidate is None:
        ordered = sorted(
            usable,
            key=lambda r: (0 if (r.provider_name or "").strip().lower() == primary_norm else 1),
        )
        for row in ordered:
            avail = {m.lower().rsplit("/", 1)[-1] for m in _parse_available_models(row.available_models)}
            if target_lower in avail:
                candidate = row
                break

    # 2c. OpenAI-compatible multi-model relay/gateway (exclude official pure-text endpoints)
    if candidate is None:
        ordered = sorted(
            usable,
            key=lambda r: (0 if (r.provider_name or "").strip().lower() == primary_norm else 1),
        )
        for row in ordered:
            protocol = normalize_api_protocol(
                getattr(row, "api_protocol", None),
                provider_name=row.provider_name,
                base_url=row.base_url or "",
                model=default_model,
            )
            host = _host_of(row.base_url)
            if protocol in (CHAT_COMPLETIONS, RESPONSES) and host not in _PURE_TEXT_OFFICIAL_HOSTS:
                candidate = row
                break

    if candidate is None:
        raise VisionFallbackUnavailableError(
            f"未找到可调用默认识图兜底模型（{default_model}）的连接，请在「设置 → AI 模型 → 识图兜底」手动指定视觉模型"
        )

    try:
        provider = await AIProviderFactory.create_provider(
            provider_name=candidate.provider_name,
            model=default_model,
            db=db,
            user_id=user_id,
        )
    except Exception as exc:
        raise VisionFallbackUnavailableError(
            f"初始化默认识图兜底模型（{default_model}）失败：{safe_exception_summary(exc)}"
        ) from exc

    return provider, False


async def describe_images_with_fallback(
    db: AsyncSession,
    user_id: int,
    images: list[dict[str, Any]],
    *,
    user_prompt: str = "",
    primary_model: str = "",
    primary_provider_name: Optional[str] = None,
    context_label: str = "",
    timeout: float = VISION_FALLBACK_TIMEOUT_SECONDS,
) -> VisionFallbackResult:
    """Transcribe one or more images via the vision fallback model.

    Never raises: on configuration or upstream failure, returns ``ok=False``
    with a strict non-fabrication notice so the primary model responds honestly.
    """
    valid_images = [
        img for img in (images or [])
        if isinstance(img, dict) and isinstance(img.get("data_url"), str) and img["data_url"].strip()
    ]
    if not valid_images:
        return VisionFallbackResult(
            ok=False,
            error_reason="图片数据为空或格式无效",
            notice=build_honest_vision_unavailable_notice(
                primary_model=primary_model,
                image_count=1,
                reason="图片数据为空或格式无效",
            ),
        )

    provider: Optional[AIProvider] = None
    used_custom = False
    try:
        provider, used_custom = await resolve_vision_fallback_provider(
            db,
            user_id,
            primary_provider_name=primary_provider_name,
        )
        labels = [str(img.get("label") or "").strip() for img in valid_images]
        label_lines = [f"- 图 {idx}: {lbl}" for idx, lbl in enumerate(labels, 1) if lbl]
        prompt_lines = [
            f"请忠实、完整地识别并转写以下 {len(valid_images)} 张图片中的文字、公式、代码、图表结构与关键数据。"
        ]
        if context_label:
            prompt_lines.append(f"图片来源：{context_label}")
        if label_lines:
            prompt_lines.append("图片标注：\n" + "\n".join(label_lines))
        if user_prompt.strip():
            prompt_lines.append(
                f"用户结合图片提出的问题是：{user_prompt.strip()[:400]}\n"
                "请重点确保与问题相关的图中文字、数值、标签和结构关系转写准确，但不要替主教练直接回答问题。"
            )
        content_parts: list[dict[str, Any]] = [{"type": "text", "text": "\n".join(prompt_lines)}]
        for img in valid_images[:4]:
            detail = "high" if img.get("detail") == "high" else "auto"
            content_parts.append(
                {
                    "type": "image_url",
                    "image_url": {"url": img["data_url"], "detail": detail},
                }
            )
        raw = await asyncio.wait_for(
            provider.chat(
                [{"role": "user", "content": content_parts}],
                system_prompt=_VISION_TRANSCRIBE_SYSTEM_PROMPT,
                temperature=0.1,
            ),
            timeout=timeout,
        )
        cleaned = str(raw or "").strip()
        if not cleaned or "[图片已省略" in cleaned or "[图片未传入" in cleaned:
            raise VisionFallbackUnavailableError(
                f"识图兜底模型（{provider.model}）未能返回有效识别结果"
            )
        return VisionFallbackResult(
            ok=True,
            text=cleaned,
            model=provider.model,
            provider_name=getattr(provider, "provider_name", None),
            used_custom_route=used_custom,
        )
    except VisionFallbackUnavailableError as exc:
        reason = str(exc)
        logger.info("识图兜底不可用 user=%s: %s", user_id, safe_exception_summary(exc))
        return VisionFallbackResult(
            ok=False,
            model=getattr(provider, "model", None),
            provider_name=getattr(provider, "provider_name", None),
            used_custom_route=used_custom,
            error_reason=reason,
            notice=build_honest_vision_unavailable_notice(
                primary_model=primary_model,
                image_count=len(valid_images),
                reason=reason,
            ),
        )
    except asyncio.TimeoutError:
        reason = f"识图兜底模型（{getattr(provider, 'model', default_vision_fallback_model())}）响应超时"
        logger.warning("识图兜底超时 user=%s: %s", user_id, reason)
        return VisionFallbackResult(
            ok=False,
            model=getattr(provider, "model", None),
            provider_name=getattr(provider, "provider_name", None),
            used_custom_route=used_custom,
            error_reason=reason,
            notice=build_honest_vision_unavailable_notice(
                primary_model=primary_model,
                image_count=len(valid_images),
                reason=reason,
            ),
        )
    except Exception as exc:
        model_label = getattr(provider, "model", None) or default_vision_fallback_model()
        reason = f"识图兜底模型（{model_label}）调用失败：{safe_exception_summary(exc)}"
        logger.warning("识图兜底失败 user=%s: %s", user_id, reason)
        return VisionFallbackResult(
            ok=False,
            model=getattr(provider, "model", None),
            provider_name=getattr(provider, "provider_name", None),
            used_custom_route=used_custom,
            error_reason=reason,
            notice=build_honest_vision_unavailable_notice(
                primary_model=primary_model,
                image_count=len(valid_images),
                reason=reason,
            ),
        )
    finally:
        if provider is not None:
            await close_provider_safely(provider)
