# Maieutor 设计与修复方案文档：资料库自然/文件夹级持久化排序 + 后台蒸馏与本地 Ollama 全量修复

> **适用版本**：Maieutor v2.5.1（基线 commit `4c54bcea`）  
> **日期**：2026-12-26（已同步补齐僵尸 `running` 租约回收、用户优先输出上限与 Obsidian 3 组 6 项排序）

---

## 一、需求与问题总览

### 主线 A：资料库自然排序 + 文件夹级独立排序（方案 B：数据库持久化同步）
- **问题根因**：`MaterialsPage.tsx` 硬编码 `sortMaterials(..., 'recent')`（按创建时间倒序），`buildMaterialTree()` 未对叶文件排序，导致批量导入 `00_` / `01_` / `1.` / `2.` 资料时顺序错乱（而 `folder_mindmap_service.py` 已实现 `natural_sort_key` 所以思维导图顺序正常）。
- **设计目标**：
  - 默认自然名称正序（`name_asc`）：优先数字（`001/002/003`、`1./2./3./10.`、中文数字 `第2章/第10章`）→ 英文字母（`A→Z`）→ 中文拼音；
  - 参考 Obsidian 提供 **3 组 6 种** 排序模式：
    - 文件名：`name_asc`（文件名：数字 / A→Z，默认）、`name_desc`（文件名：Z→A）
    - 编辑时间：`updated_desc`（编辑时间：从新到旧）、`updated_asc`（编辑时间：从旧到新）
    - 创建时间：`created_desc`（创建时间：从新到旧）、`created_asc`（创建时间：从旧到新）
  - 支持「顶部 `↑↓` 全局默认排序按钮 + 单文件夹 `...` 独立覆盖（未设置时向上继承父文件夹 -> 全局默认）」；
  - 采用 **方案 B 数据库持久化**（`material_sort_preferences` 表 + Alembic 迁移 `20261226_111`，同时支持 SQLite 与 PostgreSQL）+ 前端 `localStorage` 缓存与 TanStack Query 同步，文件夹重命名/移动/删除时同步迁移或清理。

### 主线 B：SQLite + 本地 Ollama（Qwen3.5）后台蒸馏与静默 AI 全量修复
1. **Bug 1（P0）**：`coach_idle_digest_worker.py` L616 解耦蒸馏调度与 `not self.retry_only`，使 SQLite 桌面版正常消费已入队的零锁蒸馏任务。
2. **Bug 2（P1）**：`MaterialService._delete_material_dependents()` 清理对应 `material_id` 的 pending `AgentJob`；`run_due_chapter_distillations` / `run_due_exam_distillations` 遇到 `not_found` 不占用有效 `limit` 配额。
3. **Bug 3（P0 新增）**：`agent_job_recovery_service.py` 新增 `recover_stale_distillation_jobs()` 并接入 `AgentJobRecoveryWorker`（启动 + 每 30s 回收）及三类蒸馏 runner 调度入口；抢占蒸馏任务时写入 `lease_expires_at`（`max(local_timeout, default_timeout, 120) + 120` 秒）与 `attempt_count += 1`，完成/失败/延后时清除租约；同时兼容回收升级前无 `lease_expires_at` 的历史僵尸 `running` 任务。
4. **Bug 4（P0）**：三类蒸馏 runner（`material` / `exam` / `learner_dna`）区分永久跳过与临时延后（`backoff` / `budget_exhausted` / `no_provider`），临时延后保持 `pending` 并推迟 `scheduled_for`，避免任务永久丢失及破坏连续失败退避窗口；文档/全书/试卷/DNA 失败结果统一附带 `provider_fingerprint`。
5. **Bug 5（P0/P1）**：
   - 修复 `silent_ai_policy.py` 误写 `getattr(profile, "reasoning", False)` 的拼写 Bug（改为检查 `thinking` 与 `reasoning`）；
   - 在 `request_params.py` 与 `silent_ai_policy.py` 识别 `qwen3`/`qwen3.5`/`qwen4`/`qwq`/`deepseek-r1`/`glm-4.5`/`glm-5`/`kimi-k2`/`kimi-k3` 思考模型，并支持 `reasoning_effort="none"`；
   - **用户优先输出上限策略**：用户在「AI 模型配置」中显式配置了 `max_output_tokens` 或使用本地模型时，`silent_output_budget()` 直接尊重用户/本地模型上限，不再人为压低截断；默认思考蒸馏上限放宽至 `16384`（非思考模型兜底 `4096`）。
6. **Bug 6（P1）**：放宽默认超时与每日预算防失控上限，并自动识别本地回环/Ollama 端点：
   - 云端/默认：`AGENT_KERNEL_DAILY_MODEL_CALLS_PER_USER = 200`、`AGENT_KERNEL_DAILY_ESTIMATED_TOKENS_PER_USER = 1_500_000`、`SILENT_HANDOFF_TIMEOUT_SECONDS = 30.0`、`SILENT_DISTILLATION_TIMEOUT_SECONDS = 120.0`、`SILENT_DISTILLATION_REASONING_MAX_TOKENS = 16384`
   - 本地回环 / Ollama：`AGENT_KERNEL_LOCAL_DAILY_MODEL_CALLS_PER_USER = 2000`、`AGENT_KERNEL_LOCAL_DAILY_ESTIMATED_TOKENS_PER_USER = 20_000_000`、`SILENT_LOCAL_HANDOFF_TIMEOUT_SECONDS = 90.0`、`SILENT_LOCAL_DISTILLATION_TIMEOUT_SECONDS = 420.0`
   - `learning_handoff_service.py` 改用 `call_silent_structured_text`（默认 `reasoning_max_tokens=8192` + 本地超时）。
7. **Item 7（P2）**：`app/main.py` 初始化 `app` logger 输出到 stderr 并在蒸馏失败时打脱敏 `logger.warning`；`quote_grounded_in_source()` 增加 Unicode NFKC 全半角与标点符号归一化匹配。

---

## 二、数据库与 API 契约（主线 A）

### 2.1 `material_sort_preferences` 表（Alembic `20261226_111`，revises `20261220_110`）
- `id`: Integer PK autoincrement
- `user_id`: Integer FK(`users.id`, `ondelete="CASCADE"`), NOT NULL, index
- `folder_path`: String(300), NOT NULL, default `""`（`""` 为全局默认，非空为规范化 `" / "` 路径）
- `sort_mode`: String(32), NOT NULL, default `"name_asc"`（允许 `name_asc` / `name_desc` / `updated_desc` / `updated_asc` / `created_desc` / `created_asc`）
- `created_at` / `updated_at`: DateTime
- UniqueConstraint(`user_id`, `folder_path`, name=`uq_material_sort_prefs_user_folder`)

### 2.2 REST API（挂载于 `/api/materials`）
- `GET /api/materials/sort-preferences` -> `{ "default_sort": "name_asc", "folder_sorts": { "<folder_path>": "<sort_mode>" } }`
- `PUT /api/materials/sort-preferences` -> Body `{ "folder_path": "" | "<path>" | null, "sort_mode": "name_asc" | "name_desc" | "updated_desc" | "updated_asc" | "created_desc" | "created_asc" | "inherit" | null }` -> 返回更新后的完整偏好对象
- `POST /api/materials/sort-preferences/remap` -> Body `{ "old_path": "<path>", "new_path": "<path>" | "" | null }` -> 迁移或清理该文件夹及所有子文件夹的排序偏好，返回更新后的完整偏好对象
