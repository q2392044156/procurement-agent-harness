# 采购助手运行架构

## 运行流程

```text
浏览器 → Spring Boot → server/routes/chat.py → runtime/runner.py
                            │                    ├─ runtime/sessions.py → agent/factory.py
                            │                    │                          ├─ agent/builders/
                            │                    │                          └─ harness/control.py
                            │                    ├─ runtime/events.py → SSE 进度
                            │                    ├─ runtime/interrupts.py → harness/policies/approval.py
                            │                    └─ runtime/output.py → kb/grounding.py
                            └─ infrastructure/conversations.py → MongoDB

业务工具 → MCP → Spring Boot → 业务 Service、Flowable 和 MySQL
知识库工具 → 平台可见文档 → Qdrant → 精排
```

| 模块 | 职责 |
|---|---|
| `server/` | 校验传入身份、转换 HTTP 请求和 SSE 事件、管理服务生命周期 |
| `runtime/` | 持有用户锁和沙箱租约，运行图、读取检查点、处理进度与最终答案 |
| `harness/` | 定义工具权限、人工确认、模型与工具调用限制、评审与返工规则 |
| `agent/` | 组装模型、工具、专业子 Agent、渐进式技能、用户记忆和沙箱能力 |
| `infrastructure/` | MongoDB Store、会话索引、展示消息、审计记录和产物 |
| `core/` | 环境、路径、模型客户端、请求契约和日志 |
| `mcp_server/` | 将当前用户的工具调用转为平台内部 HTTP 请求 |
| `kb/` | 文档解析、切分、向量化、混合召回、精排和引用校验 |
| `sandbox/`、`observability/` | 管理容器及重建，记录执行轨迹、耗时和用量 |

平台仍负责业务权限、审批、事务和幂等。Agent 的人工确认只授权一次工具请求。评审需要修改时，写操作和可能包含写操作的委派任务不会自动重放。业务状态歧义需回查平台。只有平台提供幂等保护的接口才能依赖相应时间窗内的重试去重。

## 开发约束

- 新 MCP 工具需在 `src/harness/policies/tools.py` 声明为读或写。运行时忽略未分类的远端工具。测试反查注册函数及 HTTP 方法，检查写工具与确认清单是否一致。
- `src/harness/control.py` 统一组装控制中间件。框架按逆序执行 `after_agent`，执行信号检查先于评分，阶段更新最后进行。每个子图有独立调用上限。
- 简单任务由主图直接执行。分析子图只读业务数据，订单子图仅允许订单类写工具。显式配置框架通用子图，不继承采购工具。
- 执行控制层不导入 Agent、运行时或传输层。FastAPI 只在 server 中使用。详见 `tests/test_architecture.py`。

## 迁移与请求契约

1. 同步部署平台前后端、Agent 和 MCP，配置相同的 `AGENT_INTERNAL_TOKEN`。升级前检查 MongoDB 的 `conversations.thread_id` 是否存在重复值。首次认领会话时会创建唯一索引，旧数据冲突需先人工核对。
2. 平台从登录态注入 `X-User-Id` 和 `user_id`。对话、恢复请求要求两者一致。MCP 和下载接口均需有效内部令牌与用户身份。
3. SSE 的 `interrupt` 带当前 `interrupt_id`。写操作按 `actions` 的顺序一一对应传回决定。客户端向平台提交下列请求体，平台补充当前用户身份。

```json
{"resume":{"interrupt_id":"<当前中断标识>","decisions":[{"type":"approve"},{"type":"reject"}]}}
```

补充信息时传 `interrupt_id` 和 `supplement`。连接中断或标识过期后，重新读取平台 `GET /api/v1/ai/history/{threadId}` 的 `interrupt`。不要自动重试写请求。多个独立分支按中断依次恢复。

进度、工具与评审事件实时推送。最终根图正文通过 `token` 一次发出。未通过评审时提示核对执行记录。知识库空召回时只输出拒答，引用范围检查不能证明每条结论的语义正确。

## 运行边界

- 当前按单进程部署。同一用户共享沙箱，构图、展示历史读写和运行以用户锁串行保护。多实例部署前需增加跨进程互斥或一致路由。
- `AGENT_MAX_SESSIONS` 默认 64，`AGENT_SESSION_IDLE_SECONDS` 默认 1800。运行中的会话不会被淘汰。下一次使用时，正常实例满 300 秒刷新，工具缺失或沙箱不可用时满 30 秒重建。
- 沙箱不可用时保留问答与可用的在线业务工具，禁用本机命令执行和文件回退。启动时仅上传基础技能和操作手册。
- 产物使用随机标识，按用户目录保存，下载时核对会话归属。`ARTIFACT_TTL_SECONDS` 默认 86400，最小 60。旧版无归属文件需重新生成。会话删除会保留不可复用的线程标识，并阻止下载。历史检查点和长期记忆未随展示消息物理清除。

## 验证

```powershell
python -m pytest -q -m "not live" --strict-markers
python -m scripts.dev.check_imports
python -m evals.business.control_ablation
```

如本机正在运行 Docker 且已有 `mongo:8` 镜像，可在 PowerShell 会话中执行以下容器测试。它使用独立临时库和模拟写工具，不访问正式采购记录。

```powershell
$env:RUN_MONGO_TEST = '1'
python -m pytest -q tests/integration/test_checkpoint_mongo.py
```

## 运行产物

- `data/download/`：图表、报告等下载文件（已忽略，不提交）；
- `data/kb_state.json` / `data/bm25_stats.json`：RAG 增量状态（已忽略）；
- `logs/`：工具追踪、模型用量（已忽略）。

## 脚本目录

| 目录 | 用途 |
|---|---|
| `scripts/verify/s0..s7.py` | S0–S7 阶段门禁（`python -m scripts.verify.s0`） |
| `evals/{live,rag,security}/run.py` | 真机工具、RAG、安全评测（`python -m evals.rag.run`） |
| `scripts/smoke/` | SSE 链路、平台代理冒烟（`python -m scripts.smoke.sse_smoke`） |
| `scripts/seed/` | 语料生成与知识库入库（`python -m scripts.seed.kb_ingest`） |
| `scripts/dev/reset_demo.ps1` 等 | 运维/构建 |
| `evals/` | 评测语料与结果快照 |
| `qa/` | 一次性验收脚本与报告（仓库外或按需保留） |
