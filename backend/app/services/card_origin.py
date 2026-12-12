"""Resolve the existing 'mistake to card' action against an owned question bank."""
from sqlalchemy import select

from app.models.goal import Goal, Task
from app.models.material import Chapter, Material
from app.models.outcome import GoalOutcomePolicy
from app.models.question import Question, WrongQuestion
from app.services.outcome_question_service import outcome_questions, question_concepts


async def resolve_bank_card(db, uid, wrong_id, card):
    rows = (await db.execute(select(WrongQuestion, Question, Goal, Task, GoalOutcomePolicy)
        .select_from(WrongQuestion).join(Question, WrongQuestion.question_id == Question.id)
        .join(Chapter, Question.chapter_id == Chapter.id).join(Material, Chapter.material_id == Material.id)
        .join(GoalOutcomePolicy, GoalOutcomePolicy.source_material_id == Material.id)
        .join(Goal, Goal.id == GoalOutcomePolicy.goal_id).join(Task, Task.goal_id == Goal.id)
        .where(WrongQuestion.id == wrong_id, WrongQuestion.user_id == uid, WrongQuestion.retracted_at.is_(None),
               Question.user_id == uid, Material.user_id == uid, Goal.user_id == uid, Goal.status == "active",
               GoalOutcomePolicy.user_id == uid, Task.chapter_id == Chapter.id).limit(2))).all()
    if len(rows) != 1:
        return None
    wrong, question, goal, task, policy = rows[0]
    if not wrong.concept_id or not question.answer or card.front != question.content.strip():
        return None
    back = question.answer.strip()
    if question.explanation:
        back += "\n\n解析：" + question.explanation.strip()
    if card.back != back or question.answer != question.answer.strip():
        return None
    sources = await outcome_questions(db, uid, task, goal, policy, question_id=question.id, lock_source=True)
    if not sources or not sources[0].has_answer_key or await question_concepts(db, uid, sources[0]) != [wrong.concept_id]:
        return None
    source = sources[0]
    if question.question_type == "choice" and not source.public_options:
        return None
    card.chapter_id, card.concept_id = question.chapter_id, wrong.concept_id
    card.front = "\n".join([question.content, *(source.public_options or [])])
    card.back = question.answer
    if question.explanation:
        card.note = "\n\n".join(filter(None, [card.note, question.explanation]))
    return {"task_id": task.id, "question_id": question.id, "revision": source.revision}
