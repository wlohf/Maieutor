"""Read-only, explicitly provisional context for chat and Coach."""
import json
from app.config import settings
from app.models.understanding import UnderstandingPreference
from app.services.experience_service import live_experiences
from app.services.episode_recall_service import search_episode_memory
from app.services.hypothesis_context_service import select_hypothesis_context
from app.services.context_policy import request_for_user
from app.utils.prompt_safety import wrap_untrusted_context
from app.services.context_presentation import learner_context_view


async def understanding_context(db, user_id, query='上次学习的卡点、尝试与结果、近期变化', *, request=None, use_graph=None, allow_external_models=True):
    pref = await db.get(UnderstandingPreference, user_id)
    if not settings.UNDERSTANDING_ENABLED or not pref or not pref.consume_enabled:
        return {}
    preference_revision = pref.revision
    from app.services.memory_retrieval_service import needs_associative_recall
    if not allow_external_models:
        use_graph = False
    elif use_graph is None:
        use_graph = not settings.MEMORY_GRAPH_ON_DEMAND or needs_associative_recall(query)
    if request is None:
        request = await request_for_user(db, user_id, query)
    memory = await search_episode_memory(db, user_id, query, use_graph=use_graph, now=request.now)
    pref = await db.get(UnderstandingPreference, user_id, populate_existing=True)
    if not pref or not pref.consume_enabled or pref.revision != preference_revision:
        return {}
    if request is None:
        request = await request_for_user(db, user_id, query)
    if allow_external_models and settings.MEMORY_SEMANTIC_ENABLED:
        from app.services.memory_retrieval_service import semantic_candidates
        semantic, semantic_status = await semantic_candidates(db, user_id, request,
            kinds=("experience",), limit=12)
        existing = {str(row.get("id")) for row in memory.get("experiences", [])}
        additions = [{**hit.document.content, "retrieved_by": "semantic", "selected_by_relevance": True,
                      "source_version": hit.document.version}
                     for hit in semantic if str(hit.document.content.get("id")) not in existing]
        memory["experiences"] = (memory.get("experiences", []) + additions)[:12]
        memory["semantic"] = semantic_status
    live, incomplete = await live_experiences(db, user_id, now=request.now)
    hypotheses, corrections = [], []
    diagnostics = {}
    if pref.analysis_enabled:
        hypotheses, corrections, diagnostics = await select_hypothesis_context(db, user_id, live, request)
    pref = await db.get(UnderstandingPreference, user_id, populate_existing=True)
    if not pref or not pref.consume_enabled or pref.revision != preference_revision:
        return {}
    if settings.MEMORY_TIERS_ENABLED:
        from app.services.memory_retention_service import project_experience
        cores = {}
        protected = set()
        for h in hypotheses:
            details = h.get('details') or {}
            rule = details.get('experience_rule') or {}
            core = rule.get('core') or {}
            if core.get('id'):
                cores.setdefault(core['id'], []).append(core['quote'])
            # Counterexamples retain full display detail; rule limitations
            # and pending validation stay in the separate hypothesis context.
            protected.update(r['id'] for r in details.get('counter', []))
        memory['experiences'] = [project_experience(row, now=request.now, query=query,
            protected=row.get('id') in protected, core_quotes=cores.get(row.get('id'), ()))
            for row in memory.get('experiences', [])]
    relevance_selected = bool(hypotheses or corrections or any(
        row.get('selected_by_relevance') for row in memory.get('experiences', [])))
    return {'relevance_selected': relevance_selected,
        'hypotheses': hypotheses, 'user_corrections': corrections, 'continuous_memory': memory,
        'selection': diagnostics, 'incomplete_sources': sorted(incomplete),
        'instruction': '仅作阶段性估计；引用来源并区分事实、用户自述和猜测。反例、缺失和已尝试结果须保留。仅供回顾或条件未知的判断不能直接用于当前安排。这部分记录可能不完整。不得自动改变任务、确认事实或更新掌握度。'}


async def understanding_prompt(db, user_id, query='上次学习的卡点、尝试与结果、近期变化'):
    context = await understanding_context(db, user_id, query)
    if not context:
        return ''
    return '\n\n' + wrap_untrusted_context('阶段性理解与连续经历（估计，不是永久特性）',
        json.dumps(learner_context_view(context),
                   ensure_ascii=False), source='understanding_records', max_chars=12000)
