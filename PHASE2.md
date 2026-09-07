# 阶段二：Agent 工具调用基础设施

在第一章 Python Gateway 上增加 TypeScript Pi Harness、统一 ToolRuntime、Pydantic 订单服务和 MCP 接入。Pi 通过 npm 依赖引用，没有复制或修改框架源码。

## 交付内容

| 作业要求 | 实现 |
|---|---|
| 复用 Gateway | 新增 `agent-default`，通过原生 Chat Completions 传递 tools、tool_calls 和 tool_call_id |
| Pi 集成 | `pi-agent/src/harness.ts` 使用真实 `runAgentLoop` / `runAgentLoopContinue` |
| Registry 与模型投影 | 内部领域名称与模型名双向匹配，拒绝名称冲突 |
| Run Snapshot | 固定 Schema、版本、风险、权限和实现指纹；恢复时不切换版本 |
| Schema 单一来源 | `services/orders.py` 的 Pydantic 模型导出 JSON Schema，Runtime 与服务分别校验 |
| 统一执行入口 | 本地、Python、MCP 的可执行 handler 仅由 `ToolRuntime.invoke()` 调用 |
| Policy | 可信身份、租户、权限、角色、模式；副作用前检查 |
| Approval | SQLite 保存参数绑定与审批状态，暂停、批准/拒绝、恢复、原子消费 |
| Deadline / Retry | 主动竞争 deadline；写超时为 TIMEOUT_UNKNOWN；受限幂等瞬时重试 |
| Audit / Trace | 分表存储，共享 Run/Trace ID，关联 Gateway Trace 和原始调用 ID |
| 脱敏 | 模型可见工具结果、事件与审计入库前处理；原始异常不外传 |
| LoopGuard | 轮数、调用数、重复参数摘要、Token、费用上界、总活动时长 |
| Codebase 工具 | filesystem.read / write / edit 和 bash（执行配置好的测试命令） |

## 架构与职责

```mermaid
flowchart TD
  User[用户任务] --> Pi[Pi Agent Loop / Harness]
  Pi --> Gateway[第一章 Gateway / agent-default]
  Gateway --> Model[DeepSeek 或明确标记的离线演示模型]
  Model --> Call[原生 Tool Call + 调用 ID]
  Call --> Snapshot[本次 Run Snapshot]
  Snapshot --> Runtime[ToolRuntime.invoke]
  Runtime --> Policy[Schema / 身份 / Policy / Approval]
  Policy --> Deadline[Deadline / 受控重试]
  Deadline --> Local[本地文件和测试工具]
  Deadline --> Python[Python 订单 HTTP 服务]
  Deadline --> MCP[MCP Client / Server]
  Local --> Result[统一 Tool Result / 脱敏]
  Python --> Result
  MCP --> Result
  Result --> Pi
  Runtime --> Observability[Audit / Trace]
  Pi --> Guard[LoopGuard / 暂停 / 终止]
```

- Function Calling：模型提出工具名称、参数及调用 ID；不执行实际业务。
- MCP：工具发现与调用协议；不代表工具被授权。
- Registry / Snapshot：决定当前 Run 具体看到并绑定哪一版能力。
- Runtime：确定性地决定一次调用能否执行，管理校验、审批、超时、幂等和结果。
- Handler：执行具体文件操作、HTTP 请求或 MCP 调用。
- Pi / Harness：组织模型与工具循环，决定整个任务还能否继续。

## 环境和安装

需要 Python 3.11+、Node.js 22.15+。本次验证使用 Python 3.12 和 Node.js 22.15。

```powershell
cd D:\课程\llm-gateway
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
cd pi-agent
npm ci
```

`package-lock.json` 锁定 Pi 0.73.1 及测试依赖。所用旧命名空间 `@mariozechner/*` 对应这一已验证版本；上游新版本改用 `@earendil-works/*`，迁移应重新验证事件、参数校验和暂停语义，不能直接跟随 latest。

## 一键验收，不使用供应商密钥

在项目根目录执行：

```powershell
.\verify_phase2.ps1
```

脚本运行 Python 回归测试、TypeScript 类型检查、Runtime/Pi/MCP 测试，再启动临时本地 Gateway 和订单服务完成综合演示。服务在结束后退出，演示证据保留在输出的临时目录。

也可以只运行综合演示：

```powershell
$env:PHASE2_PYTHON = (Resolve-Path .\.venv\Scripts\python.exe).Path
cd pi-agent
npm run demo
```

预期：2 轮模型请求、3 次工具调用；filesystem.read、order.get_status、mcp.demo.query_order 都返回 OK。这里使用确定性离线模型，但 Pi、HTTP 服务、SQLite 和 MCP stdio 通信是真实运行的。离线模型固定演示三类只读调用，不具备通用自然语言规划能力。

## 手动运行和人工审批

启动订单服务，在终端设置仅服务间使用的随机令牌：

```powershell
$env:ORDER_SERVICE_TOKEN = "替换为本地生成的随机令牌"
.\.venv\Scripts\python.exe -m uvicorn services.orders:create_order_app --factory --host 127.0.0.1 --port 8001
```

另一个终端启动 Gateway：

```powershell
$env:GATEWAY_DEMO_MODE = "1"
$env:GATEWAY_ACCESS_TOKEN = "替换为网关访问令牌"
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Agent 终端设置对应的服务令牌和网关访问令牌（不设置供应商 Key）：

```powershell
$env:ORDER_SERVICE_TOKEN = "与订单服务一致"
$env:GATEWAY_ACCESS_TOKEN = "与网关一致"
$env:PHASE2_PYTHON = (Resolve-Path .\.venv\Scripts\python.exe).Path
cd pi-agent
npm start -- run "读取 README.md，查询订单 ORD-A-0001，并查询 MCP 演示订单"
npm start -- inspect run_实际编号
```

接入真实模型后，可以提交“将指定文件内容改为……并运行测试”等任务。写文件、编辑和 bash 都需要审批。返回 `paused` 和 `approval_id` 后，先查看实际参数，再执行：

```powershell
npm start -- inspect run_实际编号
npm start -- approve apr_实际编号
npm start -- resume run_实际编号
```

拒绝使用 `deny`。`approve/deny/inspect/disable` 仅访问本地状态库，不要求订单服务或 MCP 在线。

审批不能通过用户 Prompt、工具参数或模型回复授予。调用绑定 Run、Snapshot、身份和规范化参数摘要；恢复时重新检查实时权限、工具禁用状态、有效期与参数绑定，然后在 SQLite 事务中消费。并发恢复由 Run 租约排斥。进程异常退出后，未过期的租约会暂时阻止再次运行，以避免两个执行者同时推进同一 Run。

## 真实 DeepSeek 接入

仅在 Gateway 终端设置：

```powershell
$env:GATEWAY_DEMO_MODE = "0"
$env:AGENT_PROVIDER_BASE_URL = "https://api.deepseek.com"
$env:AGENT_PROVIDER_MODEL = "deepseek-chat"
$env:AGENT_PROVIDER_KEY = "你的供应商密钥"
$env:GATEWAY_ACCESS_TOKEN = "网关访问令牌"
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

按供应商实际可用模型及端点调整配置。其他第一章协议的密钥可以不设置；真实模式仅注册已经配置的供应商路由。

Agent 仍调用 `agent-default`。工具调用采用非流式 HTTP 请求，通过 Pi stream 事件契约返回结果；第一章普通文本 SSE 保留。带 tools 的流式请求明确返回 400，避免默默丢掉工具增量。

本次没有提供或使用真实供应商密钥，因此真实 DeepSeek 连通性和费用未验收，不能用离线结果替代真实调用证据。

## 配置与治理规则

| 配置 | 默认 / 用途 |
|---|---|
| AGENT_WORKSPACE | 项目根目录；文件工具仅访问此目录 |
| AGENT_STATE_DIR | 根目录下 `.agent-state`，保存 runtime.db |
| AGENT_USER / AGENT_TENANT | local-student / tenant-a；可信本地操作员配置 |
| AGENT_ROLES | operator,approver；审批要求 approver |
| AGENT_PERMISSIONS | files:read,files:write,shell:test,orders:read,mcp:demo:read |
| AGENT_READ_ONLY | 1 时禁止写和高风险工具 |
| GATEWAY_URL | http://127.0.0.1:8000/v1 |
| ORDER_SERVICE_URL | http://127.0.0.1:8001 |
| MODEL_COST_CEILING_PER_MILLION | 默认 10；每百万 Token 的保守单价上界，不是实时供应商报价 |
| MCP_CONFIG | 可选，指向可信 MCP 配置 JSON 文件 |

固定执行优先级：Run 状态/预算 → 快照工具与版本 → 可信身份 → 工具启停 → 只读模式 → 权限 → 严格 Schema → 审批 → 调用预算与原子调用登记 → Handler。全部位于副作用之前。

LoopGuard 默认限制：8 轮、12 次工具执行尝试、相同内部名与规范化参数最多 2 次、30000 Token、0.25 美元费用上界、120000 毫秒活动时间。审批等待时间不计入活动时间，也不发起模型请求。

模型请求前用 UTF-8 大小、输出上限和额外协议余量预留预算，返回用量后结算；无用量或网络失败时保留预留额。费用控制按配置的保守单价计算上界；必须将该值设为不低于实际计费单价。它不声称是供应商最终账单。第一章 Gateway 的真实价格记录仍使用 AGENT_INPUT_PRICE / AGENT_OUTPUT_PRICE 配置。

Gateway 负责模型重试；此 Harness 请求 `attempt_limit=1`，不自动重试模型。ToolRuntime 只对明确的瞬时异常且声明幂等的工具重试；MCP SDK 和 Handler 不增加另一层重试。重试同样消耗 Run 工具预算。

## MCP 配置

默认启动项目内的合成订单 MCP Server。远端工具默认高风险、需要审批、无幂等重试，即使 Server 来源可信也一样。

自定义 JSON 示例：

```json
[
  {
    "name": "coffee",
    "url": "https://your-server.example/mcp",
    "tokenEnv": "COFFEE_MCP_TOKEN"
  }
]
```

由环境变量提供 Token，再设置 MCP_CONFIG 指向配置文件；为操作员配置 `mcp:coffee:execute` 权限。特定工具的风险和权限只能在可信配置的 `tools` 字段中明确覆盖。发现过程限制分页数和工具数，避免无限发现。

## 故障、审计与恢复

- 只读超时返回 TIMEOUT；写操作超时或执行期间取消返回 TIMEOUT_UNKNOWN，并停止自动继续。不能把未知当成失败再写一次。
- 调用开始前登记 `(run_id, tool_call_id)`。同一调用返回已保存结果；相同 ID 换参数拒绝。进程在执行后、保存结果前崩溃时，登记保持 executing，后续按未知处理，不自动重复副作用。
- TIMEOUT_UNKNOWN 后先用新的只读任务检查文件/业务状态，或人工对账。本作业没有自动补偿写操作或虚构“已回滚”。
- Trace 保留即时拒绝、开始、结束、重试及模型调用的关联 ID；Audit 记录身份、业务结果和审批动作。
- Audit/Trace 写入异常独立告警；已成功的业务结果不会因此改成失败。调用结果登记异常也告警，并保留 executing 防止重放。
- 日志只保存参数摘要；工具结果限长并脱敏。用于准确恢复的 Run/审批操作状态保留原始参数，属于受信本地状态库，不能当日志公开或提交。`.agent-state` 已忽略，文件工具禁止读取它。

## 验收测试与边界

`tests/test_phase_two.py` 验证原生 Tool Call 的 ID 往返，以及 Python 服务认证、Schema 单一来源、严格校验、租户隔离。

`pi-agent/tests/runtime.test.ts` 验证副作用前拒绝、快照、审批原子性、改参数/撤权/禁用/过期/拒绝、非合作型超时、重试预算、脱敏、审计故障、真实文件操作和获批测试子进程。

`pi-agent/tests/harness.test.ts` 使用真实 Pi 与本地 HTTP 模型夹具验证多轮流程、模型预算、暂停后零额外模型调用、重开 SQLite 后恢复、即时校验失败和真实 MCP stdio 调用。

范围说明：

1. 这是可信操作员启动的本地课程 Harness，身份来自进程配置。不是对公网开放、带登录系统的多用户平台；将它改为 HTTP 服务时必须从服务端认证会话构建身份。
2. bash 工具仅运行服务端配置的测试命令，不接受任意 Shell 字符串。测试在工作区执行，具有本地操作员的 OS 权限，需要人工审批；工作区不是容器安全沙箱。
3. 同步死循环无法被同一 JS 线程的计时器抢占。内置工具使用异步 IO / 子进程；新 CPU 密集工具必须放 Worker 或子进程。写超时仍可能有晚到副作用。
4. 文件路径拒绝越界、符号链接和敏感目录；不宣称抵御另一个恶意本地进程同时替换文件的 OS 级竞态。此类隔离需要容器或专用工作账号。
5. 工具升级需增加版本；Snapshot 同时校验实现指纹，但外部 MCP Server 在同一地址静默改实现仍取决于服务端版本承诺。恢复时应保留原版服务或拒绝恢复。
6. 第一章 `app/agent.py` 只保留为历史回归夹具，不挂载到默认应用。第二章只有 Pi Harness 执行工具。

## 口头审查要点

看到 AI 生成代码时，重点检查：权限是否晚于副作用；重试是否在多个层叠加；写超时是否被误判为失败；日志是否记录原始异常或密钥；测试是否真的断言副作用为零；Tool Result 是否保留原调用 ID。

Pi 参考：[官方仓库](https://github.com/badlogic/pi-mono)。实际集成以锁定版本安装包中的类型定义和执行代码为准。
