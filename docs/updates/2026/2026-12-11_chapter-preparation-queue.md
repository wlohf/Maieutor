# 长 PDF 按章准备、优先预取与增量检索

项目：`/home/cloudcli/projects/mnemox`，分支：`maieutor-main`。

## 已实现的行为

- 学习或绑定第 N 章时，持久化 P0=0；按动态路线后继顺序预取最多三章，优先级为 10/11/12。无可定位路线时按同级章节的 order_index 回退；跳过路线标注 skippable 的章节及已就绪章节。
- 跳章在单个数据库事务中降级旧目标/旧预取、提升新目标和后继章节。其余未就绪顶层章为 P2=50。
- Worker 有一个当前章通道和一个后台通道，后台同时只处理一章。当前章预留提取容量；旧预取每四页检查优先级，并在图片提取及提交前再次检查。抢占发生在检查点，不强杀正在解析的一批页面。
- 沿用 PostgreSQL 队列范式：SKIP LOCKED、认领比较更新、租约续期、独立认领 token、过期恢复、指数退避和最多三次失败重试；SQLite 保留兼容实现。
- 同一章节的准备由进程内锁及 PostgreSQL advisory lock 合并执行。正文、子小节、图片引用、分片和准备摘要可重复调用；取消时等待有时限的解析子进程退出后才释放并发槽位。
- 每章就绪即写入带 chapter_id/page_start/page_end 的 SQL 检索分片，保留其他章节分片的 ID 和正文。普通完整资料的全文分片不会因为只准备一章而消失。索引重建从已准备章节恢复，不用长 PDF 的上传样本覆盖它们。
- 全部顶层章就绪后，拼装完整正文并将 Material.content_status 升为 extracted。
- 创建/重新绑定章节对话、章节聚焦和跳章测验接入准备链。read_material 支持可选 chapter_id；partial 样本不会按小资料全文处理，工具会返回章节清单及样本提示。

## 费用和范围

P1/P2 仅为确认存在原生文字层的 PDF 开启。新上传时持久化 pdf_text_layer；旧资料首次请求时进行有时限的本地探测，探测失败则不自动预取。

本准备队列只做本地文字/图片提取、确定性拆节和 SQL 分片，不调用 OCR、视觉、embedding 或其他 LLM。扫描版保留已有的显式 OCR 入口；进入准备链但没有文字层时，返回 scanned 提示，不把后台任务升级成视觉识别。

页码沿用现有章节的物理页码范围（1-based）；本次不新增印刷页码偏移自动校准。

## 数据结构和配置

迁移：`20261211_99_chapter_prep_queue.py`，父版本 `20261211_98`。包含 chapter_prep_jobs、资料原生文字层标记、章节准备摘要，以及检索分片的章节/页码列和索引。已验证 SQLite/PostgreSQL 升降级。

队列使用单一 prepare 阶段，覆盖正文、图片和分片准备；唯一键为 (material_id, chapter_id, stage)。

| 配置/参数 | 默认值 |
| --- | --- |
| CHAPTER_PREP_WORKER_ENABLED | true |
| CHAPTER_PREP_POLL_SECONDS | 2 秒 |
| CHAPTER_PREP_IDLE_SECONDS | 5 秒 |
| 提取并发槽位 | 2（复用现有 semaphore） |
| 文本检查点 | 每 4 页 |
| 租约 | 60 秒，每 20 秒续期 |
| 最大失败次数 | 3 |
| 单批文字/图片提取时限 | 各 15 秒 |

Worker 在 lifespan 启停，纳入服务健康检查；测试环境默认不自动启动。跨进程使用数据库轮询，本进程通过事件即时唤醒。

## 验收

最终相关回归：**125 passed，2 deselected，23 subtests passed**。最后一次增量 SQL 写入优化后，章节专项 **29 passed**。

覆盖真实 40 页 PDF、300 页 PDF 跳到第 291–300 页、并发 singleflight、P0 保留通道、P1/P2 优先顺序和抢占、扫描费用护栏、Worker 启停、租约续期/过期与旧持有者隔离、跨用户隔离、SQL 检索即时命中、图片页码范围、全书完成、全文检索兼容、索引重建、对话绑定、测验和迁移。

相关回归文件：
- tests/test_chapter_prep.py
- tests/test_phase2_materials_workspace.py
- tests/test_retrieval_projection_lifecycle.py
- tests/test_chapter_quiz.py
- tests/test_material_image_service_and_upload.py
- tests/test_coach_material_images.py
- tests/test_scanned_pdf_ocr.py
- tests/test_d5_chapter_consumers.py
- tests/test_material_retrieval_backend.py
- tests/test_worker_lifecycle_phase2.py
- tests/test_schema_migration.py

两项排除测试均已在未改动的 HEAD 导出副本上单独复现失败，属于旧 Chroma/向量行为与当前 PostgreSQL 原生实现不一致：
- MaterialRetrievalBackendTests.test_dimension_mismatch_pauses_search_without_wiping_the_collection
- MaterialIndexRebuilderTests.test_full_user_rebuild_only_deletes_current_user_chunks

另修正已有图片上传测试的夹具：PIL 生成的是纯图片 PDF，而该用例意在验证文字提取后插图先于检索投影写入；现明确模拟文字层探测，扫描行为由独立测试覆盖。

章节专项默认使用 SQLite；设置 CHAPTER_PREP_TEST_PG_URL 后启用 PostgreSQL 分支。PostgreSQL 测试为每个夹具创建并清理独立 schema，请指向专用测试数据库。

## 发布状态

实现和验收已完成，编码任务本轮未主动发布。收尾只读检查发现，另一个并行发布已于北京时间 2026-12-11 08:23:55 重建后端，生产库已应用到 20261211_99，并存在 chapter_prep_jobs 表。

运行镜像中的 chapter_prep_service、chapter_prep_worker、material_service、retrieval_projection_service 和 main.py 均不匹配最终验收代码，说明线上仍为本次开发期间的较早中间版本。最终实现提交为 e84ef8d；仍需基于该提交重建/发布后端，才能保证最终修正全部生效。
