import { mkdirSync, readFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { Fault, Registry, Redactor, Store, ToolRuntime, newRun, type Identity } from "./core.js";
import { Harness } from "./harness.js";
import { registerLocal, registerMcp, registerPython, type McpConfig } from "./tools.js";

function controls() {
  const project = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../..");
  const root = path.resolve(process.env.AGENT_WORKSPACE ?? project);
  const state = path.resolve(process.env.AGENT_STATE_DIR ?? path.join(project, ".agent-state"));
  mkdirSync(state, {recursive: true, mode: 0o700});
  const identity = (): Identity => ({userId: process.env.AGENT_USER ?? "local-student", tenantId: process.env.AGENT_TENANT ?? "tenant-a", roles: (process.env.AGENT_ROLES ?? "operator,approver").split(","), permissions: (process.env.AGENT_PERMISSIONS ?? "files:read,files:write,shell:test,orders:read,mcp:demo:read").split(","), agentId: "codebase-agent", mode: process.env.AGENT_READ_ONLY === "1" ? "read-only" : "interactive"});
  const secrets = [process.env.GATEWAY_ACCESS_TOKEN, process.env.ORDER_SERVICE_TOKEN, ...Object.entries(process.env).filter(([k]) => /TOKEN|KEY|SECRET|PASSWORD/.test(k)).map(([,v]) => v)].filter((v): v is string => Boolean(v));
  const store = new Store(path.join(state, "runtime.db"), new Redactor(secrets));
  return {project, root, identity, store};
}

export async function application() {
  const {project, root, identity, store} = controls();
  const registry = new Registry();
  await registerLocal(registry, root, {executable: process.env.PHASE2_PYTHON ?? "python", args: ["-m", "pytest", "-q"]});
  if (!process.env.ORDER_SERVICE_TOKEN) throw new Fault("ORDER_SERVICE_TOKEN_MISSING");
  await registerPython(registry, process.env.ORDER_SERVICE_URL ?? "http://127.0.0.1:8001", process.env.ORDER_SERVICE_TOKEN);
  const mcpConfigs: McpConfig[] = process.env.MCP_CONFIG ? JSON.parse(readFileSync(process.env.MCP_CONFIG, "utf8")) : [{name: "demo", command: process.execPath, args: ["--import", "tsx", path.join(project, "pi-agent/src/mcp-demo.ts")], env: {PATH: process.env.PATH ?? "", SystemRoot: process.env.SystemRoot ?? ""}, tools: {query_order: {risk: "read", permission: "mcp:demo:read", requiresConfirmation: false, idempotent: true}}}];
  const clients: Awaited<ReturnType<typeof registerMcp>>[] = [];
  try { for (const config of mcpConfigs) clients.push(await registerMcp(registry, config)); }
  catch (error) { await Promise.all(clients.map(c => c.close())); store.db.close(); throw error; }
  const runtime = new ToolRuntime(store, registry, identity);
  const harness = new Harness(runtime, {baseUrl: process.env.GATEWAY_URL ?? "http://127.0.0.1:8000/v1", token: process.env.GATEWAY_ACCESS_TOKEN, costCeilingPerMillion: Number(process.env.MODEL_COST_CEILING_PER_MILLION ?? "10")});
  return {store, registry, runtime, harness, identity, close: async () => {await Promise.all(clients.map(c => c.close())); store.db.close();}};
}

async function main() {
  const [command, ...args] = process.argv.slice(2);
  const localCommand = ["approve", "deny", "inspect", "disable"].includes(command);
  if (localCommand) {
    const {store, identity} = controls();
    try {
      if (command === "approve" || command === "deny") {store.decide(args[0], identity(), command === "approve"); console.log(command === "approve" ? "APPROVED" : "DENIED");}
      else if (command === "disable") {if (!identity().roles.includes("approver")) throw new Fault("FORBIDDEN"); store.disable(args[0]); console.log("TOOL_DISABLED");}
      else {const run = store.load(args[0]); if (identity().tenantId !== run.identity.tenantId || identity().userId !== run.identity.userId) throw new Fault("FORBIDDEN"); console.log(JSON.stringify(store.redactor.clean({run, events: store.events(run.id)}), null, 2));}
    } finally {store.db.close();}
    return;
  }
  const app = await application();
  try {
    let run;
    if (command === "run") {
      if (!args.length) throw new Fault("TASK_REQUIRED");
      run = newRun(app.store, app.registry, app.identity());
      await app.harness.run(run, args.join(" "));
    } else if (command === "resume") {
      run = app.store.load(args[0]); await app.harness.resume(run);
    } else { console.log("Usage: npm start -- run <task> | inspect <run_id> | approve <approval_id> | deny <approval_id> | resume <run_id> | disable <internal_name>"); return; }
    console.log(JSON.stringify(app.store.redactor.clean({run_id: run.id, trace_id: run.traceId, status: run.status, reason: run.reason, budget: {turns: run.turns, calls: run.calls, tokens: run.tokens, cost_upper_bound_usd: run.cost}, pending: run.pending.map(p => ({tool_call_id: p.callId, name: p.name, args: p.args, approval_id: p.approvalId})), last_message: run.messages.at(-1)}), null, 2));
  } finally { await app.close(); }
}
if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) main().catch(error => {console.error(error instanceof Fault ? error.code : "APPLICATION_FAILED"); process.exitCode = 1;});
