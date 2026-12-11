"""English demo import must stay bilingual, equivalent, idempotent and AI-key-free."""
from __future__ import annotations

import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import settings
from app.database import Base, get_db
from app.demo import SEED_EN, SEED_ZH
from app.main import app
from app.models.anki import AnkiCard
from app.models.chat import ChatConversation, ChatMessage, ChatProject
from app.models.daily_plan import DailyPlan
from app.models.goal import Goal, Task
from app.models.material import Material, Chapter
from app.models.memory import UserMemory
from app.models.motivation import MotivationQuote
from app.models.note import Note
from app.models.pomodoro import Pomodoro
from app.models.question import Question, WrongQuestion


class EnglishDemoSeedTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.engine = create_async_engine(
            f"sqlite+aiosqlite:///{Path(self.temp.name) / 'demo.sqlite'}"
        )
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        sessions = self.sessions

        async def isolated_db():
            async with sessions() as session:
                try:
                    yield session
                    await session.commit()
                except Exception:
                    await session.rollback()
                    raise

        app.dependency_overrides[get_db] = isolated_db
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        )

    async def asyncTearDown(self):
        await self.client.aclose()
        app.dependency_overrides.pop(get_db, None)
        await self.engine.dispose()
        self.temp.cleanup()

    async def _new_account(self, name: str, locale: str):
        registration = await self.client.post("/api/auth/register", json={
            "username": name,
            "email": f"{name}@example.com",
            "password": "strong-password-123",
        })
        self.assertEqual(registration.status_code, 200, registration.text)
        login = await self.client.post("/api/auth/login", data={
            "username": name, "password": "strong-password-123",
        })
        self.assertEqual(login.status_code, 200, login.text)
        headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
        if locale == "en-US":
            updated = await self.client.put("/api/auth/locale", json={"locale": locale}, headers=headers)
            self.assertEqual(updated.status_code, 200, updated.text)
        return registration.json()["id"], headers

    async def _import(self, headers):
        with patch.object(settings, "KNOWLEDGE_V2_ENABLED", False), patch.object(settings, "RAG_ENABLED", False):
            return await self.client.post("/api/system/demo-seed", headers=headers)

    async def test_english_user_gets_complete_english_demo_and_second_import_is_noop(self):
        self.assertEqual(set(SEED_EN), set(SEED_ZH))
        self.assertFalse(re.search(r"[\u3400-\u9fff]", " ".join(SEED_EN.values())))
        uid, headers = await self._new_account("english_demouser", "en-US")
        before = await self.client.get('/api/system/onboarding-status', headers=headers)
        self.assertEqual(before.status_code, 200, before.text)
        self.assertFalse(re.search(r'[\u3400-\u9fff]', before.json()['stage_label']))
        self.assertFalse(re.search(r'[\u3400-\u9fff]', ' '.join(before.json()['suggested_next_steps'])))
        seeded = await self._import(headers)
        self.assertEqual(seeded.status_code, 200, seeded.text)
        first = seeded.json()
        self.assertTrue(first["ok"])
        self.assertFalse(first["already_seeded"])
        self.assertIn("Demo", first["message"])
        self.assertEqual(first["created"]["materials"], 1)
        self.assertEqual(first["created"]["chapters"], 2)
        self.assertEqual(first["created"]["tasks"], 2)
        self.assertEqual(first["created"]["anki_cards"], 1)
        values = []
        async with self.sessions() as db:
            models = [
                (Material, ("title", "content")),
                (ChatConversation, ("title",)),
                (ChatMessage, ("content",)),
                (ChatProject, ("name", "description", "default_instructions")),
                (Goal, ("title", "description", "target_level")),
                (Task, ("title", "description")),
                (DailyPlan, ("content",)),
                (Note, ("title", "content", "tags")),
                (Question, ("content", "answer", "explanation")),
                (WrongQuestion, ("knowledge_point",)),
                (AnkiCard, ("front", "back", "tags")),
                (UserMemory, ("memory_value",)),
                (MotivationQuote, ("content", "author")),
                (Pomodoro, ("note", "task_name")),
            ]
            # All linked demo rows belong to the only material/account in this isolated DB.
            for model, fields in models:
                rows = (await db.scalars(select(model))).all()
                if model is UserMemory:
                    rows = [r for r in rows if r.memory_key != "demo_mnemox_seeded"]
                for row in rows:
                    values.extend(str(getattr(row, field) or "") for field in fields)
            chapters = (await db.scalars(select(Chapter))).all()
            values.extend(ch.title + " " + str(ch.content or "") for ch in chapters)
        problems = [v for v in values if re.search(r"[\u3400-\u9fff]", v)]
        self.assertFalse(problems, problems[:5])
        self.assertGreater(len(values), 20)
        onboarded = await self.client.get('/api/system/onboarding-status', headers=headers)
        self.assertEqual(onboarded.status_code, 200, onboarded.text)
        text_parts = [onboarded.json()['stage_label'], *onboarded.json()['completed_steps'], *onboarded.json()['suggested_next_steps']]
        self.assertFalse(re.search(r'[\u3400-\u9fff]', ' '.join(text_parts)), text_parts)
        again = await self._import(headers)
        self.assertEqual(again.status_code, 200, again.text)
        self.assertTrue(again.json()["already_seeded"])
        self.assertIn("exists", again.json()["message"])
        # Changing UI language does not mutate user-owned imported records.
        changed = await self.client.put("/api/auth/locale", json={"locale":"zh-CN"}, headers=headers)
        self.assertEqual(changed.status_code, 200, changed.text)
        again_zh = await self._import(headers)
        self.assertTrue(again_zh.json()["already_seeded"])

    async def test_english_analytics_and_profile_explanations(self):
        _, headers = await self._new_account('english_analysis', 'en-US')
        self.assertEqual((await self._import(headers)).status_code, 200)
        for url in ('/api/analytics/efficiency?days=30',
                    '/api/analytics/review-forecast?days=7',
                    '/api/analytics/prediction',
                    '/api/analytics/eda-report?days=30'):
            response = await self.client.get(url, headers=headers)
            self.assertEqual(response.status_code, 200, f'{url}: {response.text[:250]}')
            data = response.json()
            if 'efficiency' in url:
                copy = [data['insight'], *[row['slot_label'] for row in data['slots']]]
            elif 'review-forecast' in url:
                copy = [data['insight']]
            elif 'prediction' in url:
                copy = [row['insight'] for row in data]
            else:
                copy = [data['markdown'], data['profile']['best_study_window'],
                        *data['chart_analysis'], *data['recommendations']]
            self.assertFalse(re.search(r'[\u3400-\u9fff]', ' '.join(copy)), f'{url}: {copy}')
        profile_response = await self.client.get('/api/profile', headers=headers)
        self.assertEqual(profile_response.status_code, 200, profile_response.text[:250])
        perf = profile_response.json().get('recent_performance') or {}
        insights = perf.get('insights') or []
        self.assertEqual(perf.get('locale'), 'en-US')
        self.assertTrue(insights)
        self.assertFalse(re.search(r'[\u3400-\u9fff]', ' '.join(insights)), insights)

    async def test_english_csv_and_excel_exports_preserve_numbers_and_user_text(self):
        from io import BytesIO
        from openpyxl import load_workbook
        _, headers = await self._new_account('english_export', 'en-US')
        seeded = await self._import(headers)
        self.assertEqual(seeded.status_code, 200, seeded.text)
        csv_response = await self.client.get('/api/analytics/export?format=csv&period=30d', headers=headers)
        self.assertEqual(csv_response.status_code, 200, csv_response.text[:300])
        lines = csv_response.content.decode('utf-8-sig').splitlines()
        self.assertTrue(lines[0].startswith('Date,Start time,Duration (min),Completed,Stop reason,Task'), lines[:2])
        self.assertTrue(any('Demo focus session' not in row and 'Yes' in row for row in lines[1:]))
        excel_response = await self.client.get('/api/analytics/export?format=excel&period=30d', headers=headers)
        self.assertEqual(excel_response.status_code, 200, excel_response.text[:100] if excel_response.status_code != 200 else '')
        book = load_workbook(BytesIO(excel_response.content), read_only=True)
        self.assertEqual(book.sheetnames, ['Focus sessions', 'Mistake analysis'])
        self.assertEqual(book.worksheets[1]['A1'].value, 'Question')
        self.assertEqual(book.worksheets[1]['G1'].value, 'Mastery status')
        self.assertEqual(book.worksheets[0]['D1'].value, 'Completed')

    async def test_english_user_gets_english_motivation_presets(self):
        _, headers = await self._new_account('english_quotes', 'en-US')
        response = await self.client.get('/api/motivation/quotes', headers=headers)
        self.assertEqual(response.status_code, 200, response.text)
        rows = response.json()
        self.assertGreaterEqual(len(rows), 4)
        for quote in rows:
            self.assertFalse(re.search(r'[\u3400-\u9fff]', quote['content'] + (quote['author'] or '')))
            self.assertEqual(quote['source_type'], 'preset')

    async def test_chinese_and_english_demo_counts_have_same_shape(self):
        zh_uid, zh_headers = await self._new_account("chinese_demo", "zh-CN")
        zh = await self._import(zh_headers)
        self.assertEqual(zh.status_code, 200, zh.text)
        en_uid, en_headers = await self._new_account("english_demo", "en-US")
        en = await self._import(en_headers)
        self.assertEqual(en.status_code, 200, en.text)
        self.assertNotEqual(en_uid, zh_uid)
        self.assertEqual(zh.json()["created"], en.json()["created"])
