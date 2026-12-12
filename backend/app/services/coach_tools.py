"""Owner-scoped read tool execution for coach conversations.

Each invocation has a separate DB session. The model controls neither user_id
nor the privacy scope; private and external content is wrapped by turn_runtime.
"""
from __future__ import annotations
from app.services.user_today import user_today
from app.utils.utc import utc_now_db, utc_today

from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import select, func

from app.services.tool_registry import COACH_READ_TOOLS


def _parse_since(raw: str | None):
    if not raw:
        return None
    try:
        return datetime.fromisoformat(raw)
    except (ValueError, TypeError):
        return None


async def execute_coach_read_tool(user_id: int, name: str, args: dict[str, Any],
                                  *, conversation_id: int | None = None,
                                  search_settings: dict | None = None,
                                  primary_supports_images: bool = True,
                                  primary_provider_name: str | None = None,
                                  primary_model: str | None = None) -> Any:
    if user_id <= 0 or name not in COACH_READ_TOOLS:
        raise ValueError('unsupported_tool')
    if name in ('web_search', 'fetch_url'):
        if not (search_settings or {}).get('coach_web_search_enabled', False):
            raise ValueError('web_search_disabled')
        if name == 'fetch_url':
            from app.services.safe_web_fetch import fetch_public_url_text
            return await fetch_public_url_text(args['url'])
        cfg = search_settings or {}
        effective_cfg = {**cfg, 'enabled': bool(cfg.get('tavily_api_key')),
                         'fallback_enabled': cfg.get('fallback_enabled', True)}
        session_key = f"conv:{conversation_id}" if conversation_id else None
        limit = args.get('limit', 5)
        results = None
        search_failed = False

        async def search_func(query: str, **kwargs):
            nonlocal search_failed
            from app.services.web_search import search_web
            try:
                return await search_web(query, session_key=session_key, **kwargs)
            except Exception:
                search_failed = True
                raise

        try:
            from app.database import async_session_maker
            from app.services.search_cache_service import search_web_with_cache
            async with async_session_maker() as db:
                results = await search_web_with_cache(
                    args['query'], db=db, user_id=user_id, limit=limit,
                    settings=effective_cfg, mode=cfg.get('default_mode') or 'auto',
                    search_func=search_func,
                )
                await db.commit()
        except Exception:
            # The cache is optional; keep fetched results if committing/closing fails.
            if search_failed:
                raise
            if results is None:
                results = await search_func(args['query'], limit=limit, settings=effective_cfg)
        return {'query': args['query'], 'results': [
            {'title': item.title, 'url': item.url, 'snippet': item.snippet,
             'source_provider': item.source_provider} for item in results]}

    from app.database import async_session_maker
    async with async_session_maker() as db:
        if name in ('list_material_images', 'inspect_material_image'):
            from app.services.material_image_service import (
                list_material_images, search_material_images, load_material_image_for_vision)
            if name == 'list_material_images':
                limit = args.get('limit', 15)
                if args.get('material_id') is not None:
                    items = await list_material_images(
                        db, user_id=user_id, material_id=args['material_id'])
                    tokens = (args.get('query') or '').lower().split()
                    items = [item for item in items if not tokens or any(
                        token in ' '.join(str(item.get(key, '')) for key in (
                            'material_title', 'filename', 'alt', 'asset_path', 'context_snippet')).lower()
                        for token in tokens)][:limit]
                else:
                    items = await search_material_images(
                        db, user_id=user_id, query=args.get('query'), limit=limit)
                return {'count': len(items), 'items': items}
            try:
                args = COACH_READ_TOOLS[name].validate(args, user_id=user_id)
                asset_path = args['asset_path']
                crop = tuple(args['crop']) if args.get('crop') is not None else None
                result = await load_material_image_for_vision(
                    db, user_id=user_id, material_id=args['material_id'],
                    asset_path=asset_path, crop=crop)
            except (ValueError, OSError):
                return {'error': 'image_not_found_or_invalid_crop'}
            payload = {key: result.get(key) for key in (
                'material_id', 'material_title', 'asset_path', 'url', 'kind')}
            if result['kind'] == 'svg':
                return {**payload, 'svg_text': result['svg_text'],
                        'note': 'SVG 矢量原图，可根据元素文本与结构精准讲解，引用原图请使用 url。'}
            payload.update({key: result.get(key) for key in (
                'width', 'height', 'rendered_width', 'rendered_height', 'crop')})
            if primary_supports_images:
                payload['_vision_attachments'] = [{
                    'data_url': result['data_url'],
                    'label': f"{result['material_title']} ({asset_path})",
                    'url': result['url'], 'detail': 'high' if crop else 'auto'}]
                return payload
            from app.services.vision_fallback_service import describe_images_with_fallback
            vf = await describe_images_with_fallback(
                db,
                user_id,
                [{
                    'data_url': result['data_url'],
                    'label': f"{result['material_title']} ({asset_path})",
                    'detail': 'high' if crop else 'auto',
                }],
                primary_model=primary_model or '',
                primary_provider_name=primary_provider_name,
                context_label=f"资料原图：{result['material_title']} ({asset_path})",
            )
            if vf.ok:
                payload['vision_mode'] = 'fallback_transcribed'
                payload['vision_fallback_model'] = vf.model
                payload['vision_description'] = vf.text
                payload['note'] = (
                    f"主模型不支持直接看图，已由识图兜底模型 {vf.model} 客观转写原图内容；"
                    "请依据 vision_description 忠实讲解，不要编造未在描述中出现的细节，引用原图请使用 url。"
                )
            else:
                payload['vision_mode'] = 'unavailable'
                payload['vision_unavailable_reason'] = vf.error_reason
                payload['notice'] = vf.notice
            return payload

        if name in ('search_conversations', 'read_conversation'):
            from app.services.coach_conversation_search import (
                search_conversations, read_conversation)
            if name == 'search_conversations':
                return await search_conversations(
                    db, user_id, args['query'], current_id=conversation_id,
                    since=args.get('since'), limit=args.get('limit', 5))
            return await read_conversation(
                db, user_id, args['conversation_id'], current_id=conversation_id,
                around_message_id=args.get('around_message_id'),
                max_messages=args.get('max_messages', 10))

        if name == 'get_tool_result':
            from app.services.coach_chat_store import get_tool_receipt
            from app.services.coach_conversation_search import cross_conversation_enabled
            row = await get_tool_receipt(db, user_id, args['record_id'])
            if row is None:
                return {'error': 'not_found'}
            if not await cross_conversation_enabled(db, user_id) and row.conversation_id != conversation_id:
                return {'error': 'not_found_or_not_permitted'}
            return {'id': row.id, 'tool': row.tool_name, 'status': row.status,
                    'result': row.result_text[:32000],
                    'digest': row.result_digest}

        if name == 'read_material':
            from app.models.material import Material
            row = await db.scalar(select(Material).where(
                Material.id == args['material_id'], Material.user_id == user_id))
            if row is None:
                return {'error': 'not_found'}
            chapter_result = None
            if args.get('chapter_id') is not None:
                from app.models.material import Chapter
                chapter = await db.scalar(select(Chapter).where(
                    Chapter.id == int(args['chapter_id']), Chapter.material_id == int(row.id)))
                if chapter is None:
                    return {'error': 'not_found'}
                from app.services.chapter_prep_service import schedule_chapter_prefetch
                from app.services.material_service import MaterialService
                try:
                    await schedule_chapter_prefetch(db, int(row.id), int(chapter.id), user_id=int(user_id))
                except Exception:
                    await db.rollback()
                chapter_result = await MaterialService(db).ensure_chapter_content(
                    int(row.id), int(chapter.id), user_id=int(user_id))
            text = chapter_result['content'] if chapter_result is not None else row.content or ''
            offset, length = args.get('offset', 0), args.get('length', 4000)
            from app.services.material_image_service import list_material_images, rewrite_material_image_links
            all_images = await list_material_images(
                db, user_id=user_id, material_id=int(row.id), include_dimensions=False)
            if chapter_result is not None and chapter_result.get('page_start') is not None:
                import re
                start_page = int(chapter_result['page_start'])
                end_page = int(chapter_result['page_end'] or start_page)
                filtered_images = [
                    image for image in all_images
                    if (match := re.match(r'pdf_images/p(\d+)_', image.get('asset_path', '')))
                    and start_page <= int(match.group(1)) <= end_page
                ][:20]
            else:
                filtered_images = all_images[:20]
            payload = {'material_id': row.id, 'title': row.title,
                    'offset': offset, 'next_offset': min(len(text), offset + length),
                    'content': rewrite_material_image_links(int(row.id), text[offset:offset + length]),
                    'images': filtered_images,
                    'total_chars': len(text), 'content_status': row.content_status}
            if chapter_result is not None:
                payload.update({key: chapter_result[key] for key in (
                    'chapter_id', 'page_start', 'page_end', 'content_status', 'is_scanned')})
            elif row.content_status == 'partial':
                from app.models.material import Chapter
                chapters = (await db.scalars(select(Chapter).where(
                    Chapter.material_id == row.id, Chapter.parent_id.is_(None)
                ).order_by(Chapter.order_index, Chapter.id))).all()
                payload['is_excerpt'] = True
                payload['chapters'] = [{'chapter_id': ch.id, 'title': ch.title,
                    'page_start': ch.page_start, 'page_end': ch.page_end,
                    'content_status': ch.content_status} for ch in chapters]
                payload['hint'] = '这是长 PDF 的目录/样本，不是全文；请指定 chapter_id 按需读取目标章。'
            if row.content_status == 'image':
                payload['hint'] = f"调用 inspect_material_image(material_id={row.id}) 直接查看原图。"
            return payload

        if name == 'trace_concept_graph':
            from app.services.knowledge_path_service import diagnose_concept_graph
            return await diagnose_concept_graph(
                db,
                user_id=user_id,
                concept_query=str(args['concept']),
                target_concept_query=args.get('target_concept'),
                depth=int(args.get('depth', 2)),
            )

        if name == 'get_learning_timeline':
            from app.services.cognitive_evolution_service import build_cognitive_evolution_timeline
            return await build_cognitive_evolution_timeline(
                db,
                user_id=user_id,
                query=str(args.get('query') or ''),
                limit=int(args.get('limit', 8)),
            )

        if name == 'search_memories':
            from app.services.context_policy import ContextRequest
            from app.services.memory_context_service import select_memory_context, select_memory_candidates
            request = ContextRequest.from_query(
                args.get('query', ''), material_ids=tuple(args.get('material_ids') or ()),
            )
            limit = max(1, min(int(args.get('limit', 5)), 30))
            confirmed = await select_memory_context(db, user_id, request, limit=limit)
            candidates = await select_memory_candidates(db, user_id, request, limit=limit)
            rows = sorted(confirmed + candidates,
                          key=lambda row: (row['score'], row['locked'], row['id']), reverse=True)[:limit]
            return {'results': [{
                'id': row['id'], 'key': row['key'], 'value': row['value'][:1200],
                'category': row['category'], 'unconfirmed': row['review_status'] != 'confirmed',
                'status': row['review_status'], 'confirmed_by': row['confirmed_by'],
            } for row in rows]}

        if name == 'search_wrong_questions':
            from app.models.question import Question, WrongQuestion
            query = select(WrongQuestion, Question).join(
                Question, Question.id == WrongQuestion.question_id).where(
                WrongQuestion.user_id == user_id,
                Question.user_id == user_id,
                WrongQuestion.retracted_at.is_(None),
            )
            if args.get('mastery_status'):
                query = query.where(WrongQuestion.mastery_status == args['mastery_status'])
            since = _parse_since(args.get('since'))
            if since:
                query = query.where(WrongQuestion.last_wrong_at >= since)
            term = args.get('query', '').strip().lower()
            if term:
                searchable = func.lower(func.coalesce(Question.content, '') + ' ' +
                                        func.coalesce(WrongQuestion.knowledge_point, ''))
                query = query.where(searchable.contains(term, autoescape=True))
            limit = max(1, min(int(args.get('limit', 5)), 30))
            records = (await db.execute(query.order_by(WrongQuestion.id.desc()).limit(limit))).all()
            result = []
            for wrong, question in records:
                result.append({
                    'id': wrong.id, 'question': question.content[:1500],
                    'knowledge_point': wrong.knowledge_point,
                    'mastery_status': wrong.mastery_status,
                    'marker_only': True,
                    'next_review_at': wrong.next_review_at.isoformat() if wrong.next_review_at else None,
                })
                if len(result) >= args.get('limit', 5):
                    break
            return {'results': result}

        if name == 'get_review_queue':
            from app.models.question import ReviewSchedule
            threshold = utc_now_db() + timedelta(days=7)
            rows = (await db.scalars(select(ReviewSchedule).where(
                ReviewSchedule.user_id == user_id, ReviewSchedule.is_archived.is_(False),
                ReviewSchedule.status == 'pending', ReviewSchedule.scheduled_date <= threshold)
                .order_by(ReviewSchedule.scheduled_date).limit(args.get('limit', 5)))).all()
            return {'results': [{
                'id': row.id, 'item_type': row.item_type, 'item_id': row.item_id,
                'scheduled_date': row.scheduled_date.isoformat() if row.scheduled_date else '',
                'due': bool(row.scheduled_date and row.scheduled_date <= utc_now_db()),
            } for row in rows]}

        if name == 'get_goals_and_plans':
            from app.models.goal import Goal, Task
            from app.models.daily_plan import DailyPlan
            goals = (await db.scalars(select(Goal).where(
                Goal.user_id == user_id, Goal.status == 'active')
                .order_by(Goal.id.desc()).limit(args.get('limit', 5)))).all()
            tasks = []
            if goals:
                for task, goal in (await db.execute(
                    select(Task, Goal).join(Goal, Goal.id == Task.goal_id).where(
                        Goal.user_id == user_id, Goal.id.in_([g.id for g in goals]),
                        Task.status != 'completed')
                    .order_by(Task.planned_date).limit(12))).all():
                    tasks.append({'id': task.id, 'title': task.title, 'goal_id': goal.id,
                                  'planned_date': str(task.planned_date) if task.planned_date else ''})
            today = await db.scalar(select(DailyPlan).where(
                DailyPlan.user_id == user_id, DailyPlan.date == (await user_today(db, user_id)).isoformat()))
            return {'goals': [{'id': g.id, 'title': g.title, 'deadline': str(g.deadline or ''),
                               'status': g.status} for g in goals],
                    'tasks': tasks, 'daily_plan': (today.content or '')[:1500] if today else ''}

        if name == 'get_study_stats':
            from app.models.pomodoro import Pomodoro
            from app.models.question import QuizRecord, Question
            from app.services.review_stats import review_activity, review_period_bounds
            days = args['days']
            period = await review_period_bounds(db, user_id, days=days)
            since, until = period['start_utc'], period['end_utc']
            pomodoros = (await db.scalars(select(Pomodoro).where(
                Pomodoro.user_id == user_id, Pomodoro.started_at >= since,
                Pomodoro.started_at < until,
                Pomodoro.completed.is_(True)))).all()
            minutes = sum(float(p.actual_duration if p.actual_duration is not None
                                else p.duration or 0) for p in pomodoros)
            reviews = await review_activity(db, user_id, start_utc=since, end_utc=until)
            attempts = (await db.execute(select(QuizRecord.is_correct).join(
                Question, Question.id == QuizRecord.question_id).where(
                Question.user_id == user_id, QuizRecord.created_at >= since, QuizRecord.created_at < until))).scalars().all()
            known = [x for x in attempts if x is not None]
            return {'days': days, 'completed_pomodoros': len(pomodoros),
                    'focus_minutes': round(minutes, 1),
                    'reviews_completed': reviews['done'], 'reviews_items': reviews['items'],
                    'reviews_remembered': reviews['remembered'], 'reviews_by_type': reviews['by_type'],
                    'period': {k: v for k, v in period.items() if k not in ('start_utc', 'end_utc')},
                    'quiz_attempts': len(attempts),
                    'quiz_accuracy': round(sum(known) / len(known), 3) if known else None,
                    'note': '复习次数来自 review.completed 事件；项目数按 review_key 去重。reviews_remembered 是调度质量≥3的次数，包含自评和辅助练习，不能据此判定答对或独立掌握。按用户时区自然日统计，days=7为本自然周。正确率只统计有明确对错的测验；无数据不推断连续天数。'}

        # Remaining tools are the previously reviewed AgentKernel read
        # implementations with enforced owner scope, run in separate sessions.
        from app.agents.agent_kernel import _execute_tool
        return await _execute_tool(db, user_id, name, args)
