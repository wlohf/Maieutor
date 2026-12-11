"""Tool capability resolution, coach tool dispatch, and durable receipt hooks."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Optional


@dataclass(frozen=True)
class TurnToolCapabilities:
    """Resolved per-turn tool capabilities and prompt adjustments."""

    search_allowed: bool
    enabled_tools: dict[str, Any]
    supports_tools: bool
    declarations: list[dict[str, Any]]
    system_prompt: str


def resolve_turn_tool_capabilities(
    *,
    provider: Any,
    selected_skill: Optional[dict],
    search_settings: Optional[dict],
    request_web_search_enabled: Optional[bool],
    resume_source_turn_id: Optional[str],
    resume_context_prompt: Optional[str],
    system_prompt: str,
) -> TurnToolCapabilities:
    """Resolve effective search policy, enabled tools, and provider declarations.

    Tri-state ``request_web_search_enabled`` semantics:
    - ``None``: inherit the user's ``coach_web_search_enabled`` setting (default ``True``).
    - ``False``: explicitly disable web search / URL fetching for this turn.
    - ``True``: allow web search iff the user's ``coach_web_search_enabled`` is ``True``.
    """
    from app.ai.tool_compat import tool_available
    from app.services.coach_chat_store import coach_tool_declarations
    from app.services.tool_registry import coach_tools_for_skill

    global_search_allowed = bool((search_settings or {}).get("coach_web_search_enabled", True))
    search_allowed = global_search_allowed and (request_web_search_enabled is not False)

    # Default main-coach chat (selected_skill is None) and the built-in /roadmap
    # workflow can prepare a pending route draft; never activate a version.
    # User-defined Skills never gain extra write/draft tools.
    enabled_tools = dict(coach_tools_for_skill(selected_skill))
    updated_prompt = system_prompt

    if resume_source_turn_id:
        # Safe resume is a NEW model turn from saved receipts. Forbid ALL
        # side-effect tools, including direct memory, practice, roadmap drafts
        # and write drafts; they are never re-executed automatically.
        enabled_tools = {
            name: spec
            for name, spec in enabled_tools.items()
            if spec.kind == "read"
        }
        updated_prompt += (
            "\n恢复模式：只允许读取工具；已完成的步骤不得重复写入，待确认草案交还用户手动处理。"
        )
        if resume_context_prompt:
            updated_prompt += "\n" + resume_context_prompt[:6200]

    if not search_allowed:
        enabled_tools.pop("web_search", None)
        enabled_tools.pop("fetch_url", None)

    if "inspect_material_image" in enabled_tools:
        from app.services.material_image_prompt import MATERIAL_IMAGE_REFERENCE_RULE

        updated_prompt += (
            "\n资料原图有助理解时，先用 inspect_material_image 看清细节，必要时用 crop=[x,y,w,h] 放大；"
            "可用 list_material_images 找原图，绝不编造看不清的细节或图片链接。"
            "整图清晰时直接输出 ![清晰图注](/api/materials/...) 并详细解释。"
            "信息密集时可用 ```figure-explain JSON 代码块拆解，仅含 src、可选 title/caption/material_id、"
            'default_view（"overview" 或 "split"）和 regions：[{"label":"模块","bbox":[x,y,w,h],'
            '"explanation":"解释"}]；bbox 为 0~1 归一化坐标，src 必须是本轮真实存在的 /api/... 链接。'
        )
        updated_prompt += MATERIAL_IMAGE_REFERENCE_RULE

    supports_tools = (
        getattr(provider, "codec", None) is not None
        and provider.supports_tool_calling()
        and tool_available(
            provider.api_protocol,
            getattr(provider, "base_url", ""),
            provider.model,
        )
    )
    declarations = coach_tool_declarations(provider, enabled_tools) if supports_tools else []
    return TurnToolCapabilities(
        search_allowed=search_allowed,
        enabled_tools=enabled_tools,
        supports_tools=supports_tools,
        declarations=declarations,
        system_prompt=updated_prompt,
    )


def build_coach_tool_dispatcher(
    *,
    user_id: int,
    conversation_id: Optional[int],
    turn_id: Any,
    selected_skill: Optional[dict],
    search_settings: Optional[dict],
    search_allowed: bool,
    primary_supports_images: bool = True,
    primary_provider_name: Optional[str] = None,
    primary_model: Optional[str] = None,
) -> Callable[..., Awaitable[Any]]:
    """Create the owner-scoped tool dispatcher passed into ``run_turn``."""
    from app.services.coach_drafts import create_action_draft
    from app.services.coach_tools import execute_coach_read_tool
    from app.services.tool_registry import COACH_DRAFT_TOOLS, COACH_ROADMAP_TOOLS

    turn_id_str = str(turn_id)
    effective_search_settings = {
        **(search_settings or {}),
        "coach_web_search_enabled": search_allowed,
    }

    async def dispatch_coach_tool(name: str, args: dict, *, call_id: Optional[str] = None):
        if name == "record_practice_result":
            from app.services.coach_answer_feedback import execute_coach_practice_tool

            return await execute_coach_practice_tool(
                user_id, conversation_id, turn_id_str, args
            )
        if name == "remember":
            from app.services.coach_remember import remember_direct_statement

            return await remember_direct_statement(
                user_id, conversation_id, turn_id_str, args
            )
        if name == "present_question_set":
            from app.services.chat_question_sets import create_coach_question_set

            return await create_coach_question_set(
                user_id, conversation_id, turn_id_str, args
            )
        if name == "present_mindmap":
            from app.services.chat_mindmaps import create_coach_mindmap

            return await create_coach_mindmap(
                user_id, conversation_id, turn_id_str, args
            )
        if name in ("search_persona_quotes", "save_persona_quote"):
            from app.services.coach_persona_quote_service import execute_persona_quote_tool

            return await execute_persona_quote_tool(user_id, name, args)
        if name in ("get_distillation_policy", "update_distillation_policy"):
            from app.services.distillation_policy_service import execute_distillation_policy_tool

            return await execute_distillation_policy_tool(user_id, name, args)
        if name in ("get_anchor_case", "update_anchor_case"):
            from app.services.anchor_case_service import execute_anchor_case_tool

            return await execute_anchor_case_tool(
                user_id, name, args, conversation_id=conversation_id
            )
        if name in COACH_ROADMAP_TOOLS:
            is_builtin_roadmap_skill = (
                selected_skill is not None
                and selected_skill.get("id") == "roadmap"
                and selected_skill.get("source") != "custom"
            )
            if selected_skill is not None and not is_builtin_roadmap_skill:
                raise ValueError("roadmap_skill_required")
            from app.services.roadmap_skill_tools import execute_roadmap_skill_tool

            return await execute_roadmap_skill_tool(user_id, name, args)
        if name in COACH_DRAFT_TOOLS:
            if not call_id:
                raise ValueError("tool_call_id_missing")
            return await create_action_draft(
                user_id,
                conversation_id,
                turn_id_str,
                call_id,
                name,
                args,
            )
        return await execute_coach_read_tool(
            user_id,
            name,
            args,
            conversation_id=conversation_id,
            search_settings=effective_search_settings,
            primary_supports_images=primary_supports_images,
            primary_provider_name=primary_provider_name,
            primary_model=primary_model,
        )

    return dispatch_coach_tool


def build_durable_tool_receipt(
    *,
    user_id: int,
    conversation_id: Optional[int],
    turn_id: Any,
    collected_reply: Optional[list[str]] = None,
    turn_timeline: Optional[Any] = None,
    request_hash: Optional[str] = None,
    body: Any = None,
    save_progress_fn: Optional[Callable[..., Awaitable[Any]]] = None,
) -> Callable[[dict], Awaitable[None]]:
    """Create the durable receipt callback invoked after each tool execution."""
    turn_id_str = str(turn_id)

    async def durable_tool_receipt(record: dict) -> None:
        from app.services.coach_chat_store import persist_tool_receipts

        await persist_tool_receipts(user_id, conversation_id, turn_id_str, [record])

    return durable_tool_receipt
