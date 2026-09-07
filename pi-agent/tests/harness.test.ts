import { test } from "node:test";
import assert from "node:assert/strict";
import { createServer, type IncomingMessage } from "node:http";
import { mkdtemp } from "node:fs/promises";
import { tmpdir } from "node:os";
import path from "node:path";
import { Registry, Store, ToolRuntime, newRun, type Definition, type Identity } from "../src/core.js";
import { Harness } from "../src/harness.js";
import { registerMcp } from "../src/tools.js";

const identity: Identity = {userId: "user", tenantId: "tenant-a", roles: ["approver"], permissions: ["tool"], agentId: "agent", mode: "interactive"};
const call = (id: string, name = "demo__tool", args: unknown = {value: 1}) => ({id, type: "function", function: {name, arguments: JSON.stringify(args)}});
const response = (calls: unknown[] = []) => ({choices: [{message: {content: calls.length ? "" : "Finished", ...(calls.length ? {tool_calls: calls} : {})}, finish_reason: calls.length ? "tool_calls" : "stop"}], usage: {input_tokens: 20, output_tokens: 10}, trace_id: "gateway-trace"});
async function gateway(responder: (body: any, index: number) => unknown) {
  const requests: any[] = [];
  const server = createServer(async (req: IncomingMessage, res) => {
    const chunks = []; for await (const chunk of req) chunks.push(chunk);
    const body = JSON.parse(Buffer.concat(chunks).toString()); requests.push(body);
    res.setHeader("Content-Type", "application/json"); res.end(JSON.stringify(responder(body, requests.length)));
  });
  await new Promise<void>(r => server.listen(0, "127.0.0.1", r));
  return {requests, url: `http://127.0.0.1:${(server.address() as {port: number}).port}/v1`, close: async () => {server.closeAllConnections(); await new Promise<void>(r => server.close(() => r()));}};
}
function definition(handler: Definition["handler"], write = false): Definition {
  return {version: "1", description: "demo", schema: {type: "object", properties: {value: {type: "integer"}}, required: ["value"], additionalProperties: false}, metadata: {internalName: "demo.tool", risk: write ? "write" : "read", requiresConfirmation: write, permissions: ["tool"], timeoutMs: 200, maxRetries: 0, idempotent: !write, source: "local"}, handler};
}

test("real Pi calls native Gateway tools and feeds matching IDs back", async () => {
  const g = await gateway((_, i) => response(i === 1 ? [call("original-42")] : []));
  const registry = new Registry(); let effects = 0; registry.register(definition(async () => ++effects));
  const store = new Store(":memory:");
  try {
    const run = newRun(store, registry, identity), runtime = new ToolRuntime(store, registry, () => identity);
    await new Harness(runtime, {baseUrl: g.url}).run(run, "Do task");
    assert.equal(run.status, "completed"); assert.equal(effects, 1); assert.equal(g.requests.length, 2);
    assert.deepEqual(g.requests[0].tools[0].function.parameters, run.snapshot.tools[0].schema);
    assert.equal(g.requests[1].messages.at(-1).tool_call_id, "original-42");
    assert.equal(g.requests[0].attempt_limit, 1); assert.equal(run.turns, 2);
    const events = JSON.stringify(store.events(run.id)); assert.ok(events.includes("gateway-trace")); assert.ok(events.includes("original-42"));
  } finally {store.db.close(); await g.close();}
});
test("Pi approval pauses with no further model request and survives a new Store/Harness", async () => {
  const g = await gateway((_, i) => response(i === 1 ? [call("write-original")] : []));
  const registry = new Registry(); let effects = 0; registry.register(definition(async () => ++effects, true));
  const dir = await mkdtemp(path.join(tmpdir(), "phase-approval-")), db = path.join(dir, "state.db");
  let store = new Store(db);
  try {
    const run = newRun(store, registry, identity);
    await new Harness(new ToolRuntime(store, registry, () => identity), {baseUrl: g.url}).run(run, "Write");
    assert.equal(run.status, "paused"); assert.equal(g.requests.length, 1); assert.equal(effects, 0); assert.equal(run.turns, 1);
    store.db.close(); store = new Store(db);
    const restored = store.load(run.id), harness = new Harness(new ToolRuntime(store, registry, () => identity), {baseUrl: g.url});
    await assert.rejects(() => harness.resume(restored), /APPROVAL_PENDING/);
    store.decide(restored.pending[0].approvalId, identity, true);
    await harness.resume(restored);
    assert.equal(restored.status, "completed"); assert.equal(effects, 1); assert.equal(g.requests.length, 2);
    assert.equal(JSON.parse(g.requests[1].messages.at(-1).content).status, "OK");
  } finally {store.db.close(); await g.close();}
});
test("Pi immediate validation failures use Runtime and do not leak raw rejected values", async () => {
  const g = await gateway((_, i) => response(i === 1 ? [call("bad", "demo__tool", {value: "Bearer sensitive"}), call("unknown", "missing", {})] : []));
  const registry = new Registry(); let effects = 0; registry.register(definition(async () => ++effects));
  const store = new Store(":memory:");
  try {
    const run = newRun(store, registry, identity);
    await new Harness(new ToolRuntime(store, registry, () => identity), {baseUrl: g.url}).run(run, "Validate");
    assert.equal(effects, 0);
    const results = g.requests[1].messages.filter((m: any) => m.role === "tool");
    assert.deepEqual(results.map((m: any) => JSON.parse(m.content).status), ["INVALID_ARGUMENTS", "UNKNOWN_TOOL"]);
    assert.ok(!JSON.stringify(results).includes("sensitive"));
    assert.ok(JSON.stringify(store.events(run.id)).includes("bad"));
  } finally {store.db.close(); await g.close();}
});
test("LoopGuard blocks before spending model budget and caps actual turns", async () => {
  const g = await gateway((_, i) => response([call(`call-${i}`)]));
  const registry = new Registry(); let effects = 0; registry.register(definition(async () => ++effects)); const store = new Store(":memory:");
  try {
    const runtime = new ToolRuntime(store, registry, () => identity), harness = new Harness(runtime, {baseUrl: g.url});
    const tight = newRun(store, registry, identity, {max_total_tokens: 10}); await harness.run(tight, "Task");
    assert.equal(g.requests.length, 0); assert.equal(tight.reason, "BUDGET_LIMIT");
    const run = newRun(store, registry, identity, {max_turns: 2}); await harness.run(run, "Task");
    assert.equal(g.requests.length, 2); assert.equal(effects, 2); assert.equal(run.status, "stopped"); assert.equal(run.reason, "TURN_LIMIT");
  } finally {store.db.close(); await g.close();}
});
test("MCP SDK discovers real stdio tools and all calls still require Runtime policy", async () => {
  const registry = new Registry();
  const client = await registerMcp(registry, {name: "demo", command: process.execPath, args: ["--import", "tsx", path.resolve("src/mcp-demo.ts")], env: {PATH: process.env.PATH ?? "", SystemRoot: process.env.SystemRoot ?? ""}, tools: {query_order: {risk: "read", permission: "tool", requiresConfirmation: false, idempotent: true}}});
  const store = new Store(":memory:"); let actor = identity;
  try {
    const runtime = new ToolRuntime(store, registry, () => actor), run = newRun(store, registry, actor);
    actor = {...identity, permissions: []};
    assert.equal((await runtime.invoke(run, "denied", "mcp__demo__query_order", {order_id: "ORD-A-0001"})).status, "FORBIDDEN");
    actor = identity;
    assert.equal((await runtime.invoke(run, "ok", "mcp__demo__query_order", {order_id: "ORD-A-0001"})).status, "OK");
    assert.equal((await runtime.invoke(run, "bad", "mcp__demo__query_order", {order_id: "wrong"})).status, "INVALID_ARGUMENTS");
  } finally {store.db.close(); await client.close();}
});
