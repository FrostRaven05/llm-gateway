# 阶段二验收记录

验证日期：2026-09-07。

## 自动验证

| 项目 | 结果 |
|---|---|
| Python 回归与新增服务/API 测试 | 18 passed |
| TypeScript 类型检查 | 通过 |
| Pi / Runtime / MCP 测试 | 21 passed |
| 综合离线演示 | completed |

共 39 个自动化测试通过。使用 `verify_phase2.ps1` 可重新执行。

同步到 `D:\课程\llm-gateway` 后，已使用该目录新建的 `.venv` 和本地 Node 依赖重新执行一键验收，39 个测试、类型检查和综合演示再次全部通过。该次综合演示 Run 为 `run_20af59fd-d986-4de9-8919-cd748ab9dde5`，Trace 为 `tr_3b1a209b-dd3c-4fa2-96e2-2528dbb64eec`。

## 综合场景证据

模型为离线确定性演示；真实执行 Pi、HTTP Gateway、Python 服务、SQLite 和 MCP stdio。

```json
{
  "run_id": "run_f927a3ac-39af-4c00-b1b3-de7dc25e9d92",
  "trace_id": "tr_d65fc045-ff31-4b97-a1b0-6df4bd0b7ee4",
  "status": "completed",
  "turns": 2,
  "calls": 3,
  "tools": [
    {"name": "filesystem.read", "status": "OK", "tool_call_id": "call_0"},
    {"name": "order.get_status", "status": "OK", "tool_call_id": "call_1"},
    {"name": "mcp.demo.query_order", "status": "OK", "tool_call_id": "call_2"}
  ]
}
```

这些 ID 对应工作副本的实际验收运行。再次验收会生成新 ID 和独立临时证据目录。

## 关键不变量的证据

- 权限、非法参数和跨租户拒绝测试断言没有业务副作用。
- 审批测试包含重复消费、并发执行、改参数、过期、拒绝、权限撤销和工具停用。
- Pi 暂停测试断言只有一次模型请求；重开 SQLite 后批准并恢复，写操作只发生一次。
- 非合作型异步写工具超时测试断言按时返回 TIMEOUT_UNKNOWN，重复调用不再次写入。
- 重试测试断言执行尝试数与共享工具预算一致。
- Audit 表故障注入后，业务仍返回成功且不重复执行，并记录独立告警。
- Snapshot 测试验证新版本不影响旧 Run；同一版本替换实现时拒绝执行。
- Pi 原生调用测试验证模型 Schema 来自 Snapshot，并保留工具 ID 回传。
- MCP 测试实际启动 Server，并验证受控调用、无权限拒绝及 Schema 拒绝。
- 文件和测试命令使用真实临时文件与子进程验证审批前后行为。

## 未覆盖的外部验收

没有使用真实 DeepSeek 密钥；真实供应商连通性、实际费用与外部业务 MCP Server 需按 PHASE2.md 配置后另外验证。

本地操作员模式、受限测试命令、非容器文件边界、MCP 外部版本承诺等范围详见 PHASE2.md，不能据此声称已经是生产多租户安全沙箱。
