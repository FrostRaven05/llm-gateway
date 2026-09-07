import { spawn } from "node:child_process";
import { mkdtemp, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import path from "node:path";
import { createServer } from "node:net";
import { fileURLToPath } from "node:url";
import { randomUUID } from "node:crypto";
import { application } from "./cli.js";
import { newRun } from "./core.js";

async function port(): Promise<number> { const s = createServer(); await new Promise<void>(r => s.listen(0, "127.0.0.1", r)); const p = (s.address() as {port: number}).port; await new Promise<void>(r => s.close(() => r())); return p; }
const project = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../..");
const state = await mkdtemp(path.join(tmpdir(), "phase-two-demo-"));
const [gatewayPort, orderPort] = await Promise.all([port(), port()]);
process.env.GATEWAY_URL = `http://127.0.0.1:${gatewayPort}/v1`;
process.env.ORDER_SERVICE_URL = `http://127.0.0.1:${orderPort}`;
process.env.ORDER_SERVICE_TOKEN = randomUUID();
process.env.GATEWAY_ACCESS_TOKEN = randomUUID();
process.env.AGENT_STATE_DIR = state;
process.env.AGENT_WORKSPACE = project;
// An offline demonstration must never inherit a user's real MCP connection or
// operator policy overrides from a previous interactive session.
delete process.env.MCP_CONFIG;
process.env.AGENT_USER = "demo-student";
process.env.AGENT_TENANT = "tenant-a";
process.env.AGENT_ROLES = "operator,approver";
process.env.AGENT_PERMISSIONS = "files:read,files:write,shell:test,orders:read,mcp:demo:read";
process.env.AGENT_READ_ONLY = "1";
process.env.MODEL_COST_CEILING_PER_MILLION = "10";
const env = {...process.env, GATEWAY_DEMO_MODE: "1", GATEWAY_DB_PATH: path.join(state, "gateway.db")};
const children = [
  spawn(process.env.PHASE2_PYTHON ?? "python", ["-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", String(gatewayPort), "--no-access-log"], {cwd: project, env, windowsHide: true, stdio: "ignore"}),
  spawn(process.env.PHASE2_PYTHON ?? "python", ["-m", "uvicorn", "services.orders:create_order_app", "--factory", "--host", "127.0.0.1", "--port", String(orderPort), "--no-access-log"], {cwd: project, env, windowsHide: true, stdio: "ignore"}),
];
let childFailed = false;
children.forEach(c => c.on("error", () => {childFailed = true;}));
let app: Awaited<ReturnType<typeof application>> | undefined;
try {
  let ready = false;
  for (let i = 0; i < 100; i++) {
    if (childFailed || children.some(c => c.exitCode !== null)) throw new Error("Demo service failed to start; check PHASE2_PYTHON and Python dependencies.");
    try { const responses = await Promise.all([fetch(`http://127.0.0.1:${gatewayPort}/docs`), fetch(`http://127.0.0.1:${orderPort}/docs`)]); if (responses.every(r => r.ok)) {ready = true; break;} } catch {}
    await new Promise(r => setTimeout(r, 100));
  }
  if (!ready) throw new Error("Demo service startup timeout");
  app = await application();
  const run = newRun(app.store, app.registry, app.identity());
  await app.harness.run(run, "Read README.md, query the Python order service and the MCP demo order, then report the results.");
  const events = app.store.events(run.id) as {kind: string; data: string}[];
  const completed = events.filter(e => e.kind === "tool.completed").map(e => JSON.parse(e.data));
  if (run.status !== "completed" || completed.length !== 3 || completed.some(r => r.status !== "OK")) throw new Error(`Demo failed: ${run.status}, ${JSON.stringify(completed)}`);
  const evidence = {mode: "offline model + real Pi + HTTP Python service + MCP stdio", run_id: run.id, trace_id: run.traceId, status: run.status, tools: completed.map(r => ({name: r.name, status: r.status, tool_call_id: r.tool_call_id})), turns: run.turns, calls: run.calls};
  await writeFile(path.join(state, "evidence.json"), JSON.stringify(evidence, null, 2));
  console.log(JSON.stringify({...evidence, evidence_directory: state}, null, 2));
} finally {
  if (app) await app.close();
  await Promise.all(children.map(c => new Promise<void>(resolve => {
    if (c.exitCode !== null || c.signalCode !== null || !c.pid) {resolve(); return;}
    c.once("exit", () => resolve()); c.kill();
  })));
}
