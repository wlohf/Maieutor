"""Stage D: AI can read an owned route and patch only an editable preview draft.

Only the existing /roadmap canvas confirm endpoint can activate a version.
"""
from __future__ import annotations

from sqlalchemy import select
from fastapi import HTTPException

from app.database import async_session_maker
from app.models.learning_roadmap import LearningRoadmapVersion
from app.services.roadmap_diagnostic_service import owned_goal
from app.services.roadmap_version_service import create_draft, current_view
from app.services.roadmap_canvas_service import edit_route, pending_canvas, save_canvas


def _summarize(route: dict, focus: str | None = None) -> list[dict]:
    result = []
    for stage in route.get("stages", []):
        nodes = []
        for node in stage.get("nodes", []):
            item = {
                "key": node.get("key"), "title": node.get("title"),
                "status": node.get("status"), "required": node.get("required", True),
                "confirmed_prerequisites": node.get("confirmed_prerequisites", []),
            }
            if node.get("key") == focus:
                item.update({
                    "why": node.get("why", ""),
                    "assessment_criteria": node.get("assessment_criteria", ""),
                    "evidence_counts": node.get("evidence_counts", {}),
                })
            nodes.append(item)
        result.append({"stage_key": stage["key"], "title": stage["title"],
                       "objective": stage.get("objective", ""), "nodes": nodes})
    return result


async def read_learning_roadmap(user_id: int, args: dict) -> dict:
    raw_goal_id = args.get("goal_id")
    async with async_session_maker() as db:
        from app.models.goal import Goal

        goals = list(
            (
                await db.scalars(
                    select(Goal)
                    .where(Goal.user_id == user_id)
                    .order_by(Goal.status != "active", Goal.updated_at.desc(), Goal.id.desc())
                    .limit(20)
                )
            ).all()
        )
        goal_options = [
            {
                "id": int(g.id),
                "title": g.title,
                "status": g.status,
                "folder_path": getattr(g, "folder_path", None),
                "material_id": g.material_id,
            }
            for g in goals
        ]
        if raw_goal_id is None:
            preferred = next((g for g in goals if g.status == "active"), None) or (goals[0] if goals else None)
            if preferred is None:
                return {
                    "status": "no_goal",
                    "goal_options": [],
                    "message": "当前还没有学习目标，请先在目标页创建一个学习目标（或绑定文件夹），再写入学习路线。",
                }
            goal_id = int(preferred.id)
        else:
            goal_id = int(raw_goal_id)
            await owned_goal(db, user_id, goal_id)
        active = await db.scalar(select(LearningRoadmapVersion).where(
            LearningRoadmapVersion.user_id == user_id,
            LearningRoadmapVersion.goal_id == goal_id,
            LearningRoadmapVersion.status == "active",
        ))
        current = await current_view(db, user_id, goal_id=goal_id)
        if current is None:
            raise HTTPException(404, "没有可读取的学习目标")
        pending = await pending_canvas(db, user_id, goal_id)
        focus = args.get("focus_node_key")
        return {
            "goal_id": goal_id,
            "goal_title": (current.get("goal") or {}).get("title"),
            "goal_options": goal_options,
            "active_version_id": active.id if active else 0,
            "confirmed": bool(active),
            "active_stages": _summarize(current, focus),
            "pending_draft": {
                "id": pending["id"], "revision": pending["revision"],
                "preview_path": f"/roadmap?goal_id={goal_id}&draft={pending['id']}",
                "stages": _summarize(pending["route"], focus),
            } if pending else None,
            "policy": "All changes must go to a preview draft; only the human can confirm the active version.",
        }


def _protect_p0(route: dict, operations: list[dict]) -> None:
    """AI may edit/reorder essential content, but cannot remove V2 P0 curriculum."""
    by_node = {node["key"]: node
               for stage in route.get("stages", []) for node in stage.get("nodes", [])}
    by_stage = {stage["key"]: stage for stage in route.get("stages", [])}
    if route.get("curriculum_id") != "ai_app_agent_rag_v2_20261115":
        return
    for op in operations:
        action = op["action"]
        if action == "node_remove":
            node = by_node.get(op.get("node_key"))
            if node and node.get("required") and node.get("curriculum_code"):
                raise HTTPException(422, "P0 核心节点不能由 AI 直接删除；请在路线画布明确修改并重新确认毕业要求")
        if action == "node_edit" and op.get("required") is False:
            node = by_node.get(op.get("node_key"))
            if node and node.get("required") and node.get("curriculum_code"):
                raise HTTPException(422, "AI 不能自行把 V2 P0 必修节点改成选修")
        if action == "stage_remove":
            stage = by_stage.get(op.get("stage_key"))
            if stage and any(n.get("required") and n.get("curriculum_code")
                             for n in stage.get("nodes", [])):
                raise HTTPException(422, "AI 不能直接移除 P0 核心阶段")


async def prepare_roadmap_changes(user_id: int, args: dict) -> dict:
    goal_id = int(args["goal_id"])
    expected_active_id = int(args["expected_active_version_id"])
    expected_revision = args.get("expected_draft_revision")
    operations = [{key: value for key, value in op.items() if value is not None}
                  for op in args["operations"]]
    if not 1 <= len(operations) <= 8:
        raise HTTPException(422, "一次最多局部编辑 8 个节点/阶段")
    async with async_session_maker() as db:
        await owned_goal(db, user_id, goal_id)
        active = await db.scalar(select(LearningRoadmapVersion).where(
            LearningRoadmapVersion.user_id == user_id,
            LearningRoadmapVersion.goal_id == goal_id,
            LearningRoadmapVersion.status == "active",
        ))
        active_id = int(active.id) if active else 0
        if active_id != expected_active_id:
            raise HTTPException(409, "正式路线已有新版本，请先重新读取路线")
        pending = await pending_canvas(db, user_id, goal_id)
        if pending:
            if expected_revision != pending["revision"]:
                raise HTTPException(409, "草案已存在或版本已变化，先读取 pending_draft.revision 再修改")
            draft_id, revision = int(pending["id"]), int(pending["revision"])
            route = pending["route"]
        else:
            if expected_revision is not None:
                raise HTTPException(409, "草案不存在，请重新读取最新路线")
            draft = await create_draft(db, user_id, goal_id=goal_id,
                                       diagnostic_run_id=None, direction_key="auto",
                                       use_ai_summary=False)
            # create_draft clones the active route; do not lose V2 cards.
            if draft["base_version_id"] != (active_id or None):
                raise HTTPException(409, "创建草案时正式版本变化，请重试")
            draft_id, revision = int(draft["id"]), int(draft["revision"])
            route = draft["route"]
        _protect_p0(route, operations)

        def apply(candidate: dict) -> None:
            for op in operations:
                edit_route(candidate, op)

        result = await save_canvas(db, user_id, draft_id, revision, apply,
                                   reason="roadmap_skill_tool_draft")
        if result["status"] != "draft":
            raise RuntimeError("route edit attempted to activate a version")
        await db.commit()
        return {
            "type": "roadmap_draft_ready", "goal_id": goal_id,
            "draft_id": result["id"], "revision": result["revision"],
            "active_version_id": active_id,
            "preview_path": f"/roadmap?goal_id={goal_id}&draft={result['id']}",
            "affected": [
                {"action": op["action"], "node_key": op.get("node_key"),
                 "stage_key": op.get("stage_key"), "title": op.get("title")}
                for op in operations
            ],
            "stages": _summarize(result["route"]),
            "formal_route_unchanged": True,
            "requires_human_confirmation": True,
            "message": "已写入可编辑草案，未修改正式学习路线。请在预览画布核查后确认。",
        }


async def execute_roadmap_skill_tool(user_id: int, name: str, args: dict) -> dict:
    if name == "get_learning_roadmap":
        return await read_learning_roadmap(user_id, args)
    if name == "prepare_roadmap_changes":
        return await prepare_roadmap_changes(user_id, args)
    raise ValueError("unsupported_roadmap_tool")
