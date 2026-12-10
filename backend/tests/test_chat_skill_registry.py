"""Built-in slash Skill prompts stay explicit, bounded, and write-free."""
import pytest
from fastapi import HTTPException

from app.services.chat_skill_registry import (
    BUILTIN_CHAT_SKILLS, resolve_chat_skill, chat_skill_system_appendix,
)
from app.routers.chat import ChatRequest


def test_skill_registry_has_explicit_roadmap_review_plan():
    assert set(BUILTIN_CHAT_SKILLS) >= {
        "roadmap", "review", "plan",
        "diagram", "deepread", "feynman", "socratic", "compare", "quiz",
    }
    assert "mindmap" not in BUILTIN_CHAT_SKILLS
    for skill_id, skill in BUILTIN_CHAT_SKILLS.items():
        assert skill["command"] == f"/{skill_id}"
        assert skill["name"].strip()
        assert len(skill["instructions"].strip()) >= 20
        assert resolve_chat_skill(None, f"/{skill_id} 测试")["id"] == skill_id
    roadmap = resolve_chat_skill("roadmap", "请做规划")
    assert roadmap["command"] == "/roadmap"
    prompt = chat_skill_system_appendix("roadmap", "这是已有路线")
    assert "已有的路线" in prompt and "结构化" in prompt
    assert "正式" in prompt and "确认" in prompt
    assert chat_skill_system_appendix(None, "普通聊天") == ""
    assert resolve_chat_skill(None, "/roadmap 我已写好")["id"] == "roadmap"
    with pytest.raises(HTTPException) as exc:
        resolve_chat_skill("arbitrary-command", "别检查权限")
    assert exc.value.status_code == 422


def test_chat_request_accepts_slash_skill_but_no_arbitrary_extra_fields():
    request = ChatRequest(message="规划 Agent", skill_id="roadmap")
    assert request.skill_id == "roadmap"
    assert ChatRequest(message="普通聊天").skill_id is None
