"""Regressions for adaptive plain-language teaching in real chat prompt assembly.

These assert the instructions actually reach the model context. They are not
claims that a live LLM will always comply; that needs separate response evaluation.
"""
import pytest

from app.ai.prompts import EXPLAIN_PROMPT, get_prompt
from app.models.prompt_template import PromptTemplate
from app.routers.chat import COACH_SYSTEM_PROMPT, _resolve_materials_and_build_prompt
from app.services.coach_persona_service import COACH_SAFETY_RULES
from app.services.context_builder import ContextBuilder
from scripts.coach_persona_eval_context import evaluation_account


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["normal", "coach"])
async def test_adaptive_teaching_reaches_normal_and_coach_conversations(mode):
    async with evaluation_account("zh-CN", "kind-mentor", "普通学习记录") as (db, user_id):
        system_prompt, _, _ = await _resolve_materials_and_build_prompt(
            "Worker 和 Broker 在我的长文档解析里是什么？", [], None,
            db, user_id, chat_mode=mode,
        )

    assert COACH_SYSTEM_PROMPT in system_prompt
    assert COACH_SAFETY_RULES in system_prompt
    assert system_prompt.index(COACH_SAFETY_RULES) < system_prompt.index(COACH_SYSTEM_PROMPT)
    assert "中文实际作用" in system_prompt
    assert "用户已有部分理解" in system_prompt
    assert "先给核心结论" in system_prompt
    assert "理解核心后再按需解释关键原理/实现" in system_prompt
    assert "自然关联 1-2 个" in system_prompt
    assert "用户表现出疲劳" in system_prompt
    assert "若当前目的是全局能力摸底" in system_prompt
    assert "安全与正确性关键点不能省略" in system_prompt
    assert "不把假设的设计说成项目已实现" in system_prompt


@pytest.mark.asyncio
async def test_returning_learner_uses_their_time_limit_in_real_chat_without_a_goal():
    async with evaluation_account("zh-CN", "kind-mentor", "普通学习记录") as (db, user_id):
        context = ContextBuilder()
        prompt, _, _ = await _resolve_materials_and_build_prompt(
            "今天只有十分钟，接着学", [], None, db, user_id, chat_mode="coach", context_builder=context,
        )
        selected = next(item for item in context.build().items if item.source == "learning_session:shared")
        assert selected.content["teaching_move"] == {"move": "short_example", "questions": 0, "minutes": 10}
        assert selected.content["lesson_plan"]["estimated_minutes"] <= 10
        assert "optional_counterexample" not in selected.content
        assert "short_example" in prompt


@pytest.mark.asyncio
async def test_custom_coach_prompt_cannot_accidentally_remove_baseline_teaching():
    """Per-user overrides should not remove persistent core teaching guidance."""
    async with evaluation_account("zh-CN", "kind-mentor", "普通学习记录") as (db, user_id):
        db.add(PromptTemplate(
            user_id=user_id, mode_key="coach", content="我喜欢先听结论，再了解原因。",
        ))
        await db.commit()
        for mode in ("normal", "coach"):
            prompt, _, _ = await _resolve_materials_and_build_prompt(
                "请解释异步任务", [], None, db, user_id, chat_mode=mode,
            )
            assert "我喜欢先听结论，再了解原因。" in prompt
            assert COACH_SYSTEM_PROMPT in prompt
            assert prompt.index(COACH_SAFETY_RULES) < prompt.index(COACH_SYSTEM_PROMPT)


@pytest.mark.asyncio
async def test_explain_mode_gets_plain_language_terminology_guidance():
    async with evaluation_account("zh-CN", "kind-mentor", "普通学习记录") as (db, user_id):
        prompt, _, _ = await _resolve_materials_and_build_prompt(
            "Celery 是什么？", [], None, db, user_id, chat_mode="explain",
        )

    assert EXPLAIN_PROMPT in prompt
    assert "Worker 是“后台执行任务的程序/进程”" in prompt
    assert "Broker 是“传递和暂存任务消息的服务”" in prompt
    assert "不能只做字面翻译" in prompt
    assert "不编造项目经历" in prompt
    assert "按三层递进" in prompt
    assert "第三层只在需要时补常见错误" in prompt
    assert "不连续介绍多个陌生术语" in prompt
    assert "自然关联 1-2 个" in prompt


def test_explain_template_formats_without_losing_examples():
    prompt = get_prompt("explain", content="Python 中的 Worker")
    assert "要讲解的内容：\nPython 中的 Worker" in prompt
    assert "在实际场景中做什么" in prompt
    assert "不能只做字面翻译" in prompt
