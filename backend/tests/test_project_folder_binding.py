"""Tests for dynamic and one-time folder-to-project material binding."""
from __future__ import annotations

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.database import Base
from app.models.chat import ChatProject, ChatProjectFolder, ChatProjectMaterial
from app.models.material import Material
from app.models.user import User
from app.services.material_service import MaterialService
from app.services.project_folder_service import (
    assign_folder_once_to_project,
    list_user_folders,
    rename_bound_folder_paths,
    sync_project_folders,
)


@pytest.mark.asyncio
async def test_dynamic_and_one_time_folder_binding_and_auto_sync(tmp_path):
    engine = create_async_engine("sqlite+aiosqlite:///" + str(tmp_path / "proj_folders.sqlite"))
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        async with sessions() as db:
            user = User(username="folder_user", email="folder@example.invalid", hashed_password="h", is_active=True)
            other = User(username="other_user", email="other@example.invalid", hashed_password="h", is_active=True)
            db.add_all([user, other])
            await db.flush()

            proj_a = ChatProject(user_id=user.id, name="Agent 研究")
            proj_b = ChatProject(user_id=user.id, name="大模型工程")
            proj_once = ChatProject(user_id=user.id, name="一次性归档")
            db.add_all([proj_a, proj_b, proj_once])
            await db.flush()

            m1 = Material(user_id=user.id, title="深入理解agent/00-前言", file_type="md", content="a")
            m2 = Material(user_id=user.id, title="深入理解agent/01-入门", file_type="md", content="b")
            m3 = Material(user_id=user.id, title="深入理解agent/子目录/02-上下文工程", file_type="md", content="c")
            m4 = Material(user_id=user.id, title="Prompt工程/基础技巧", file_type="md", content="d")
            m_root = Material(user_id=user.id, title="使用说明", file_type="txt", content="e")
            m_other = Material(user_id=other.id, title="深入理解agent/他人文件", file_type="md", content="x")
            db.add_all([m1, m2, m3, m4, m_root, m_other])
            await db.commit()

            # 1. Dynamic bind TWO folders to proj_a -> immediately links all 4 matching user files (including nested subfolder), never touches other user's file!
            res = await sync_project_folders(
                db,
                user_id=user.id,
                project_id=proj_a.id,
                folder_paths=["深入理解agent", "Prompt工程"],
            )
            await db.commit()
            assert res["added_materials"] == 4
            assert sorted(res["folder_paths"]) == ["Prompt工程", "深入理解agent"]

            linked_a = {
                row[0]
                for row in (
                    await db.execute(
                        select(ChatProjectMaterial.material_id).where(ChatProjectMaterial.project_id == proj_a.id)
                    )
                ).all()
            }
            assert linked_a == {m1.id, m2.id, m3.id, m4.id}
            assert m_other.id not in linked_a

            # 2. Dynamic bind SAME folder to proj_b as well (multi-project dynamic sync)
            res_b = await sync_project_folders(
                db,
                user_id=user.id,
                project_id=proj_b.id,
                add_folders=["深入理解agent"],
            )
            await db.commit()
            assert res_b["added_materials"] == 3

            # 3. One-time assign folder to proj_once -> links current 3 files, creates NO ChatProjectFolder rule
            once_res = await assign_folder_once_to_project(
                db,
                user_id=user.id,
                project_id=proj_once.id,
                folder_path="深入理解agent",
            )
            await db.commit()
            assert once_res["added_materials"] == 3
            once_rules = list(
                (await db.scalars(select(ChatProjectFolder).where(ChatProjectFolder.project_id == proj_once.id))).all()
            )
            assert once_rules == []

            # 4. Future NEW material added into bound folder automatically joins proj_a & proj_b, NOT proj_once!
            svc = MaterialService(db)
            m_new = await svc.create_material(
                title="深入理解agent/03-工具调用",
                file_type="md",
                content="Tool calling details",
                sync_to_rag=False,
                user_id=user.id,
            )
            pids_new = set(await svc.projections.project_ids(m_new.id, user.id))
            assert pids_new == {proj_a.id, proj_b.id}
            assert proj_once.id not in pids_new

            # 5. Moving an existing root material into bound folder via update_material auto-links it!
            await svc.update_material(
                m_root.id,
                user_id=user.id,
                title="深入理解agent/使用说明",
            )
            pids_moved = set(await svc.projections.project_ids(m_root.id, user.id))
            assert pids_moved == {proj_a.id, proj_b.id}

            # 6. Folder listing shows counts + dynamically bound project_ids
            folders = await list_user_folders(db, user.id)
            by_path = {f["folder_path"]: f for f in folders}
            assert by_path["深入理解agent"]["material_count"] == 5
            assert set(by_path["深入理解agent"]["project_ids"]) == {proj_a.id, proj_b.id}
            assert by_path["Prompt工程"]["project_ids"] == [proj_a.id]

            # 7. Renaming folder updates dynamic bindings so future files in renamed folder keep auto-syncing!
            renamed = await rename_bound_folder_paths(
                db, user_id=user.id, old_folder="深入理解agent", new_folder="AI-Agent精读"
            )
            await db.commit()
            assert renamed == 2

            m_after_rename = await svc.create_material(
                title="AI-Agent精读/04-记忆架构",
                file_type="md",
                content="Memory architecture",
                sync_to_rag=False,
                user_id=user.id,
            )
            pids_after = set(await svc.projections.project_ids(m_after_rename.id, user.id))
            assert pids_after == {proj_a.id, proj_b.id}

            # 8. Unbinding folder with detach_removed_materials=True detaches matching files cleanly
            detach_res = await sync_project_folders(
                db,
                user_id=user.id,
                project_id=proj_a.id,
                remove_folders=["Prompt工程"],
                detach_removed_materials=True,
            )
            await db.commit()
            assert detach_res["removed_materials"] == 1
            linked_a_after = {
                row[0]
                for row in (
                    await db.execute(
                        select(ChatProjectMaterial.material_id).where(ChatProjectMaterial.project_id == proj_a.id)
                    )
                ).all()
            }
            assert m4.id not in linked_a_after
            assert m_after_rename.id in linked_a_after
    finally:
        await engine.dispose()
