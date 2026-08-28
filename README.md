# 阶段一作业：LLM 统一模型调用服务

本项目实现了一个可离线验收的多协议 LLM Gateway。系统对上提供统一的 OpenAI-compatible Chat Completions 接口，对下通过 Adapter 分别连接 **OpenAI Responses API** 与 **Anthropic Messages API**，并集中处理模型路由、Streaming、Structured Output、Prompt 版本、重试与 Fallback、限流和调用观测。

默认启用 Demo 模式，不需要模型密钥即可启动服务和运行全部自动化测试；切换为真实模式后，可以接入满足相应协议的真实供应商端点。

## 一、作业完成情况

| 作业要求 | 完成情况 | 主要实现 | 验收证据 |
|---|---|---|---|
| 统一抽象层 | 已完成 | `StreamingModel`、`Message`、`ModelRequest`、`ModelResult`、`ProviderEvent` | `tests/test_adapters.py` |
| 两种不同 API 协议 | 已完成 | OpenAI Responses Adapter、Anthropic Messages Adapter | 两个协议转换测试 |
| 按 `model` 动态路由 | 已完成 | 逻辑模型、能力过滤、优先级候选路由 | `tests/test_gateway.py` |
| 普通模型调用 | 已完成 | `POST /v1/chat/completions` | `tests/test_api.py` |
| Streaming | 已完成 | SSE 增量转发、Usage 和完成/失败事件 | 流顺序和 `[DONE]` 测试 |
| Structured Output | 已完成 | 原生约束、本地 JSON Schema 再校验、有限修复 | 结构化修复测试、协议测试 |
| Prompt 版本管理 | 已完成 | 模板存储、严格变量替换、版本和 Hash | `tests/test_prompt_registry.py` |
| Token 与延迟观测 | 已完成 | input/output/cached/reasoning Token、Cost、TTFT、总延迟 | Trace 记录测试 |
| 有限重试与 Fallback | 已完成 | 错误分类、指数退避和 jitter、共享最多 3 次预算 | 故障注入测试 |
| 按模型独立限流 | 已完成 | 滑动窗口限流，超限返回 429 | 限流测试 |
| Streaming Agent Gateway | 已完成 | `RunEvent`、Run Store、Agent Loop、类型化 `ToolCall`、订阅、取消、Checkpoint | Agent、SSE 和取消测试 |
| Web 与 CLI 客户端 | 已完成 | 浏览器页面和命令行入口 | 本地启动验证 |

## 二、设计目标

项目重点不是把请求简单转发给供应商，而是建立一个可治理的模型调用边界：

1. Agent 只使用内部领域对象，不依赖供应商响应结构。
2. 外部 OpenAI-compatible 协议在 API 层终止，不直接成为内部领域模型。
3. Adapter 只翻译协议，不决定重试、Fallback 或任务终态。
4. Gateway 统一编排 Prompt、Schema、Router、限流、韧性和 Trace。
5. Agent Loop 只负责多轮决策、工具执行、取消和任务终态。

## 三、系统架构

```text
Web / CLI / Agent Loop
          │
          │ OpenAI-compatible request
          ▼
┌──────────────── API Layer ────────────────┐
│ 请求校验 · 兼容响应 · HTTP / SSE          │
└───────────────────┬───────────────────────┘
                    │ ChatRequest
                    ▼
┌──────────────── Gateway ──────────────────┐
│ Prompt Renderer                           │
│ Schema / Structured Output                │
│ Router · Rate Limit                       │
│ Retry / Fallback Shared Budget            │
│ Trace · Token · Cost · Latency            │
└───────────────────┬───────────────────────┘
                    │ ModelRequest
           ┌────────┴────────┐
           ▼                 ▼
 OpenAI Responses      Anthropic Messages
      Adapter                Adapter
           │                 │
           └────────┬────────┘
                    ▼
     ModelResult / ProviderEvent / Error
                    │
                    ▼
       SQLite Trace / Run / Checkpoint
```

### Prompt、Schema、Router 算不算 Gateway 的职责？

**算，但要区分“Gateway 的整体职责”和“某一个类的代码”。**

- **Prompt**：模板的存储、版本和渲染由 `PromptRegistry` 独立实现；`GatewayService` 负责在模型调用前选择、渲染并注入 Prompt，同时把版本和 Hash 写入 Trace。
- **Schema**：业务协议可以定义在领域层，例如 `app/contracts.py`；Gateway 负责把输出约束交给 Adapter，并在结果返回后再次执行 JSON Schema 校验和有限修复。权限、幂等和工具副作用仍属于 Agent/Tool Runtime。
- **Router**：路由算法封装在 `Router` 中；Gateway 根据逻辑模型名和 `stream`、`structured_output` 等能力要求调用 Router，并在候选路由之间执行重试和 Fallback。

因此更准确的表达是：

```text
Prompt Registry、Schema Validator、Router
             是 Gateway 子模块

GatewayService
             是这些能力的编排者
```

它们不必全部写进 `gateway.py` 的同一个类，但对上层 Agent 来说，都属于 Gateway 提供的统一模型调用能力。

## 四、核心职责边界

| 组件 | 负责 | 不负责 |
|---|---|---|
| API Layer | 终止外部兼容协议、参数校验、HTTP/SSE 响应 | 供应商协议翻译、Agent 多轮控制 |
| Gateway | Prompt、路由、结构化校验、重试、Fallback、限流、Trace | 真实工具执行、决定 Run 是否完成 |
| Router | 根据逻辑模型和能力选择候选路由 | 发起 HTTP 请求、解析供应商响应 |
| Adapter | 请求/响应/事件翻译、供应商错误归一化 | 业务路由、跨供应商重试、工具执行 |
| Agent Loop | 模型→工具→结果→模型的循环、取消、Checkpoint、终态 | 供应商密钥、URL、协议字段 |
| Tool Runtime | 工具白名单、参数与权限检查、真实执行 | 模型路由和模型协议转换 |
| Store | Trace、Run、Event 和 Checkpoint 持久化 | 判断模型输出是否正确 |

## 五、内部领域模型与 Adapter

外部 API 使用 OpenAI-compatible 请求形状，但内部不直接依赖 `choices[0]`、`delta` 或某个 SDK 对象。

```text
ChatRequest（API 边界）
        ↓
Message（统一 Context 消息）
        ↓
ModelRequest（统一模型调用意图）
        ↓
Adapter（供应商协议翻译）
        ↓
Provider Raw Response
        ↓
ModelResult / ProviderEvent（统一结果）
```

两个 Adapter 的主要差异：

| 内部含义 | OpenAI Responses | Anthropic Messages |
|---|---|---|
| 消息集合 | `input` | `messages` |
| System Prompt | 输入消息 | 独立 `system` 字段 |
| 输出预算 | `max_output_tokens` | `max_tokens` |
| Schema | `text.format` | `output_config.format` |
| 文本增量 | `response.output_text.delta` | `content_block_delta` |
| 完成事件 | `response.completed` | `message_stop` |

原始 SDK/HTTP 对象不会离开 Adapter，Gateway 只消费统一的 `ModelResult` 和 `ProviderEvent`。

## 六、快速启动

### 1. 环境要求

- Python 3.11 或更高版本
- Windows PowerShell、Linux 或 macOS 终端

### 2. 创建虚拟环境并安装依赖

Windows PowerShell：

```powershell
cd C:\Project\学习\llm-gateway
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
```

Linux/macOS：

```bash
cd llm-gateway
python3 -m venv .venv
.venv/bin/python -m pip install -e '.[dev]'
```

### 3. 启动 Demo 模式

Demo 模式默认开启，不需要任何模型密钥：

```powershell
$env:GATEWAY_DEMO_MODE="1"
.\.venv\Scripts\python.exe -m uvicorn app.main:app --reload
```

浏览器访问：

- Web 客户端：<http://127.0.0.1:8000>
- OpenAPI 文档：<http://127.0.0.1:8000/docs>

Demo 模式使用确定性的离线 Adapter：

| 逻辑模型 | 内部演示协议 |
|---|---|
| `deepseek-v4-pro` | OpenAI Responses |
| `deepseek-v4-flash` | Anthropic Messages |
| `smart` | 主路由优先，满足条件时可 Fallback |

> Demo 模式用于验证协议转换、路由和失败语义，不代表两家真实供应商已经成功连通。

## 七、curl 验收示例

以下示例适用于 Git Bash/Linux/macOS；Windows PowerShell 可将 `curl` 替换成 `curl.exe`。

### 1. OpenAI Responses 路由

```bash
curl -s http://127.0.0.1:8000/v1/chat/completions \
  -H "Content-Type: application/json" \
  -d '{"model":"deepseek-v4-pro","messages":[{"role":"user","content":"用一句话解释 Adapter"}]}'
```

Demo 响应正文会包含：

```text
[openai-responses] 用一句话解释 Adapter
```

### 2. Anthropic Messages 路由

```bash
curl -s http://127.0.0.1:8000/v1/chat/completions \
  -H "Content-Type: application/json" \
  -d '{"model":"deepseek-v4-flash","messages":[{"role":"user","content":"用一句话解释 Router"}]}'
```

Demo 响应正文会包含：

```text
[anthropic-messages] 用一句话解释 Router
```

### 3. Streaming / SSE

```bash
curl -N http://127.0.0.1:8000/v1/chat/completions \
  -H "Content-Type: application/json" \
  -d '{"model":"smart","stream":true,"messages":[{"role":"user","content":"分三点解释 SSE"}]}'
```

验收点：

- 返回多个 `data:` 增量帧；
- 包含 Usage 帧；
- 最后返回 `data: [DONE]`；
- 首个非空 Delta 发出后发生错误时，不透明切换模型。

### 4. Structured Output

```bash
curl -s http://127.0.0.1:8000/v1/chat/completions \
  -H "Content-Type: application/json" \
  -d '{"model":"deepseek-v4-pro","messages":[{"role":"user","content":"判断优先级"}],"response_format":{"type":"json_schema","json_schema":{"name":"priority","strict":true,"schema":{"type":"object","properties":{"priority":{"type":"string","enum":["low","high"]}},"required":["priority"],"additionalProperties":false}}}}'
```

Demo 模式应返回符合 Schema 的 JSON：

```json
{"priority":"low"}
```

### 5. Prompt 版本引用

```bash
curl -s http://127.0.0.1:8000/v1/chat/completions \
  -H "Content-Type: application/json" \
  -d '{"model":"smart","messages":[{"role":"user","content":"开始审查"}],"prompt":{"name":"engineering-review","version":"1.0.0","variables":{"task":"修复除零错误","code":"return total / count","project_rules":"所有修复必须有回归测试"}}}'
```

响应包含 `trace_id`。查询 Trace：

```bash
curl -s http://127.0.0.1:8000/v1/traces/TRACE_ID
```

验收点：Trace 中包含 Prompt 名称、版本和内容 Hash，而不记录密钥。

### 6. Agent Run、事件订阅与取消

创建 Run：

```bash
curl -s http://127.0.0.1:8000/v1/runs \
  -H "Content-Type: application/json" \
  -d '{"task":"查找 A 并回答","model":"smart"}'
```

订阅 RunEvent：

```bash
curl -N "http://127.0.0.1:8000/v1/runs/RUN_ID/events?after_seq=-1"
```

取消 Run：

```bash
curl -X DELETE http://127.0.0.1:8000/v1/runs/RUN_ID
```

### 7. CLI

```powershell
.\.venv\Scripts\python.exe -m app.cli "解释为什么首 Token 后不能 fallback" --model smart --stream
```

## 八、自动化验证

运行完整验证脚本：

```powershell
.\.venv\Scripts\python.exe verify.py
```

或者直接运行 Pytest：

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

当前测试集包含 16 个测试，成功时应显示：

```text
16 passed
```

测试完全使用 Fake Adapter 与 `httpx.MockTransport`，不会访问真实供应商，也不会消耗模型额度。

### 自动证据矩阵

| 验收点 | 测试 |
|---|---|
| OpenAI Responses 请求/响应翻译 | `test_openai_responses_adapter_translates_and_normalizes` |
| Anthropic System Message 转换 | `test_anthropic_messages_adapter_moves_system_to_top_level` |
| 逻辑模型动态路由与 Usage Trace | `test_normal_call_routes_by_logical_model_and_records_usage` |
| Structured Output 本地校验与修复 | `test_structured_output_is_locally_validated_and_repaired` |
| 共享重试预算与 Fallback | `test_transient_error_retries_then_falls_back_with_one_budget` |
| 首个 Delta 后禁止 Fallback | `test_stream_failure_after_first_delta_never_falls_back` |
| 按模型限流返回 429 | `test_per_model_rate_limit_returns_429` |
| Prompt 严格变量替换 | `test_prompt_reference_renders_declared_variables_strictly` |
| Prompt 缺少变量时提前失败 | `test_prompt_reference_rejects_missing_variables` |
| OpenAI-compatible API 响应 | `test_openai_compatible_chat_endpoint` |
| SSE 增量帧与 `[DONE]` | `test_openai_compatible_stream_is_incremental_and_has_done` |
| Run 取消与 Checkpoint | `test_run_cancel_endpoint_marks_checkpoint_store` |
| Agent 工具调用与最终状态 | `test_agent_loop_executes_tool_then_checkpoints_final_answer` |
| 非法 Tool Call 不触发工具 | `test_invalid_tool_call_fails_without_executing_tool` |
| 业务协议和 SSE 编解码 | `tests/test_contracts.py`、`tests/test_sse.py` |

## 九、真实供应商配置

`.env.example` 提供了配置清单。当前代码从进程环境变量读取配置，因此需要由终端、IDE、容器或部署平台加载这些变量。

Windows PowerShell 示例：

```powershell
$env:GATEWAY_DEMO_MODE="0"
$env:RESPONSES_BASE_URL="https://your-responses-provider.example"
$env:RESPONSES_API_KEY="replace-me"
$env:DEEPSEEK_V4_PRO_MODEL="real-responses-model-id"

$env:ANTHROPIC_BASE_URL="https://your-messages-provider.example"
$env:ANTHROPIC_API_KEY="replace-me"
$env:DEEPSEEK_V4_FLASH_MODEL="real-messages-model-id"

.\.venv\Scripts\python.exe -m uvicorn app.main:app --reload
```

注意：

- 供应商端点必须真实支持所配置的协议；
- 课程逻辑模型名不等于供应商真实模型 ID；
- 密钥只进入 Gateway 进程环境，不放进请求、日志或源码；
- 真实验收应保存两种协议的脱敏 Trace，不能用 Demo 结果代替真实连通证据。

## 十、关键工程边界

### 1. 共享重试预算

`MAX_ATTEMPTS` 是一次 Gateway 调用的总尝试次数，默认最多 3 次。Adapter/SDK 不额外自动重试，避免 SDK、Gateway、Agent Loop 三层重试相乘。

### 2. Streaming 提交边界

首个非空内容 Delta 之前失败，可以在预算内重试或 Fallback；一旦内容已经发送给客户端，只能明确失败并结束，不能拼接另一个模型的答案。

### 3. Schema 不等于工具安全

JSON Schema 只保证输出形状。工具白名单、字段业务组合、调用权限、幂等和副作用控制仍必须由领域层与 Tool Runtime 执行。

### 4. 模型文本不决定任务终态

模型声称“已经完成”不能直接把 Run 标记为成功。Run 状态必须来自 Runtime 可验证的事件，例如工具成功、测试结果、Checkpoint 和明确的结束分支。

## 十一、项目结构

```text
llm-gateway/
├── app/
│   ├── adapters/
│   │   ├── base.py                 # StreamingModel 接口、SSE 解析、错误归一化
│   │   ├── openai_responses.py     # OpenAI Responses Adapter
│   │   └── anthropic_messages.py   # Anthropic Messages Adapter
│   ├── agent.py                    # Agent Loop、工具执行、取消、Checkpoint
│   ├── api.py                      # HTTP、SSE、Run 和取消接口
│   ├── contracts.py                # Tool Call 与 Structured Output 业务协议
│   ├── gateway.py                  # Gateway 核心编排
│   ├── models.py                   # 内部领域模型
│   ├── prompts.py                  # Prompt Registry
│   ├── rate_limit.py               # 按逻辑模型限流
│   ├── router.py                   # 能力路由与优先级
│   ├── sse.py                      # RunEvent SSE 编解码
│   ├── store.py                    # SQLite Trace/Run/Event/Checkpoint
│   └── main.py                     # 依赖装配与应用入口
├── prompts/                        # 版本化 Prompt 文件
├── static/                         # Web 客户端
├── tests/                          # 自动化与故障注入测试
├── verify.py                       # 一键验证脚本
├── .env.example                    # 真实供应商配置示例
└── pyproject.toml                  # 项目依赖与测试配置
```

## 十二、已知限制与后续改进

- Demo Adapter 用于离线验收，不代表真实供应商已连通。
- 限流器是单进程内存实现，多副本部署需要迁移到 Redis 等共享存储。
- SQLite 适合课程作业和单机验证，高并发环境应替换为 PostgreSQL 或专用观测存储。
- Agent 已使用类型化 `ToolCall` 校验通用调用信封；生产实现仍应为每个工具增加独立参数 Schema、权限和幂等控制。
- 取消已传播到本地异步 Task；真实 Provider 长连接还应验证下游 HTTP 连接是否及时关闭。

## 十三、提交说明

建议提交时包含：

1. 当前完整源码；
2. 本 README；
3. `python verify.py` 的通过结果；
4. Demo 模式的 curl 截图或输出；
5. 若完成真实接入，再附两种协议脱敏后的 Trace，明确区分 Demo 证据和真实调用证据。
