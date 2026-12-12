#!/usr/bin/env bash
# Beta verification: disposable databases, synthetic provider contracts,
# multi-domain adaptive learning; no paid provider calls or production writes.
set -euo pipefail
repo=$(cd "$(dirname "$0")/.." && pwd)
cd "$repo"
mode=core
if [ "$#" -ge 1 ]; then mode="$1"; fi
if [ "$mode" != core ] && [ "$mode" != full ]; then
  echo "Usage: bash scripts/qa_beta_core.sh core|full" >&2
  exit 64
fi
backend_python="$repo/backend/venv/bin/python"
test -x "$backend_python"
printf '[BETA QA] Compile release source and fixture\n'
"$backend_python" -m py_compile \
  scripts/seed_qa_learning_account.py scripts/seed_showcase_account.py \
  scripts/qa_siliconflow_retrieval_benchmark.py \
  backend/app/services/memory_index_worker.py backend/app/services/memory_retrieval_service.py \
  backend/app/services/rag_rerank_service.py backend/app/services/rag_provider_consent.py \
  backend/app/services/adaptive_teaching_service.py \
  backend/app/services/learning_session_context.py backend/app/routers/coach.py
printf '[BETA QA] Memory, Coach, retrieval, SiliconFlow mock and consent regressions\n'
(
  cd backend
  venv/bin/python -m pytest -q -p no:cacheprovider \
    tests/test_memory_v2.py tests/test_memory_chroma_v2.py \
    tests/test_memory_acceptance.py tests/test_memory_recall_service.py \
    tests/test_memory_consolidation.py tests/test_coach_proactive_judgement.py \
    tests/test_external_embedding_consent.py tests/test_siliconflow_rerank_contract.py \
    tests/test_retrieval_router.py tests/test_material_retrieval_backend.py \
    --tb=short
)
learning_gates=(first_party_outcome_loop shared_learning_session_context adaptive_teaching_multi_banks
  growth12_user_path_review growth12_classroom_entry handoff_action_wiring g2_c10_snapshot_queries)
for dialect in sqlite postgresql; do
  printf '[BETA QA] Disposable %s migrations, learning loop and growth 1.2 gates\n' "$dialect"
  bash scripts/qa_v21_database.sh "$dialect" "${learning_gates[@]}"
done
printf '[BETA QA] Synthetic provider benchmark dry-run: no real API calls\n'
"$backend_python" scripts/qa_siliconflow_retrieval_benchmark.py
if [ "$mode" = full ]; then
  printf '[BETA QA] Frontend lint, i18n, build, all unit tests\n'
  (
    cd frontend
    npm run lint
    npm run i18n:audit
    npm run build
    npm run test -- --maxWorkers=2
  )
fi
printf '[BETA QA] Public source hygiene guardrails\n'
git check-ignore -q .env
git check-ignore -q backups/example.dump
test -s LICENSE
test -s .github/workflows/secret-scan.yml
printf '[BETA QA] PASS: isolated regressions; no production data written.\n'
