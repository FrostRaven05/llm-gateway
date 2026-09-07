import { test } from "node:test";
import assert from "node:assert/strict";
import { mkdtemp, writeFile, readFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import path from "node:path";
import { Registry, Store, Redactor, ToolRuntime, newRun, TransientFault, type Definition, type Identity } from "../src/core.js";
import { registerLocal } from "../src/tools.js";

export const identity: Identity = {userId: "u", tenantId: "tenant-a", roles: ["approver"], permissions: ["read", "write", "files:read", "files:write", "shell:test"], agentId: "agent", mode: "interactive"};
export function definition(overrides: Partial<Definition> = {}): Definition {
  return {version: "1", description: "test", schema: {type: "object", properties: {value: {type: "integer"}}, required: ["value"], additionalProperties: false}, metadata: {internalName: "demo.read", risk: "read", permissions: ["read"], requiresConfirmation: false, timeoutMs: 100, maxRetries: 0, idempotent: true, source: "local"}, handler: async ({args}) => args, ...overrides};
}
function setup(def = definition()) {
  const registry = new Registry(); registry.register(def);
  const store = new Store(":memory:", new Redactor(["private-value"]), () => {});
  let actor = structuredClone(identity);
  const runtime = new ToolRuntime(store, registry, () => actor);
  const run = newRun(store, registry, actor);
  return {registry, store, runtime, run, setActor: (value: Identity) => {actor = value;}};
}

test("strict schema rejects type coercion, extra identity, and wrong shape without effects", async () => {
  let effects = 0;
  const {runtime, run, store} = setup(definition({handler: async () => ++effects}));
  for (const [i, args] of [{value: "1"}, {value: 1, tenantId: "tenant-b"}, {}].entries()) {
    const r = await runtime.invoke(run, `id${i}`, "demo__read", args);
    assert.equal(r.status, "INVALID_ARGUMENTS"); assert.equal(r.tool_call_id, `id${i}`);
  }
  assert.equal(effects, 0); assert.equal(store.events(run.id).length, 7); store.db.close();
});
test("policy denies before handler and refreshes trusted identity", async () => {
  let effects = 0; const s = setup(definition({handler: async () => ++effects}));
  s.setActor({...identity, permissions: []});
  assert.equal((await s.runtime.invoke(s.run, "a", "demo__read", {value: 1})).status, "FORBIDDEN");
  s.setActor({...identity, tenantId: "other"});
  assert.equal((await s.runtime.invoke(s.run, "b", "demo__read", {value: 1})).status, "IDENTITY_MISMATCH");
  assert.equal(effects, 0); s.store.db.close();
});
test("snapshot pins old implementation and schema; projection is collision-safe", async () => {
  const s = setup(definition({handler: async () => "v1"}));
  s.registry.register(definition({version: "2", handler: async () => "v2"}));
  assert.equal((await s.runtime.invoke(s.run, "a", "demo__read", {value: 1})).output, "v1");
  const next = newRun(s.store, s.registry, identity);
  assert.equal((await s.runtime.invoke(next, "a", "demo__read", {value: 1})).output, "v2");
  assert.throws(() => s.registry.register(definition({metadata: {...definition().metadata, internalName: "demo__read"}})), /INVALID_TOOL_NAME/);
  s.store.db.close();
});

const writing = (handler: Definition["handler"]) => definition({metadata: {...definition().metadata, risk: "write", requiresConfirmation: true, idempotent: false}, handler});
test("approval is persisted, tenant-bound, atomic, and a replay never repeats effects", async () => {
  let effects = 0; const s = setup(writing(async () => ++effects));
  const pending = await s.runtime.invoke(s.run, "write1", "demo__read", {value: 1});
  assert.equal(pending.status, "APPROVAL_REQUIRED"); assert.equal(s.run.status, "paused"); assert.equal(effects, 0);
  assert.throws(() => s.store.decide(pending.approval_id!, {...identity, tenantId: "other"}, true), /FORBIDDEN/);
  s.store.decide(pending.approval_id!, identity, true);
  assert.throws(() => s.store.decide(pending.approval_id!, identity, true), /ALREADY_DECIDED/);
  s.run.status = "running"; s.run.resumedAt = Date.now();
  const results = await Promise.all([s.runtime.invoke(s.run, "write1", "demo__read", {value: 1}, pending.approval_id), s.runtime.invoke(s.run, "write1", "demo__read", {value: 1}, pending.approval_id)]);
  assert.equal(effects, 1); assert.ok(results.some(r => r.status === "OK"));
  assert.equal((await s.runtime.invoke(s.run, "write1", "demo__read", {value: 1}, pending.approval_id)).status, "OK");
  assert.equal(effects, 1); assert.equal(s.store.approvalStatus(pending.approval_id!), "consumed"); s.store.db.close();
});
test("approval resume rechecks params, live disable, and permissions", async () => {
  let effects = 0; const s = setup(writing(async () => ++effects));
  const p = await s.runtime.invoke(s.run, "a", "demo__read", {value: 1}); s.store.decide(p.approval_id!, identity, true);
  s.run.status = "running";
  assert.equal((await s.runtime.invoke(s.run, "a", "demo__read", {value: 2}, p.approval_id)).status, "APPROVAL_MISMATCH");
  s.setActor({...identity, permissions: []});
  assert.equal((await s.runtime.invoke(s.run, "a", "demo__read", {value: 1}, p.approval_id)).status, "FORBIDDEN");
  s.setActor(identity); s.store.disable("demo.read");
  assert.equal((await s.runtime.invoke(s.run, "a", "demo__read", {value: 1}, p.approval_id)).status, "TOOL_DISABLED");
  assert.equal(effects, 0); s.store.db.close();
});
test("expired or denied approvals cannot execute", async () => {
  for (const denied of [true, false]) {
    let effects = 0; const s = setup(writing(async () => ++effects));
    const p = await s.runtime.invoke(s.run, "a", "demo__read", {value: 1}); s.store.decide(p.approval_id!, identity, !denied);
    if (!denied) s.store.db.prepare("UPDATE approvals SET expires=0").run();
    s.run.status = "running";
    assert.notEqual((await s.runtime.invoke(s.run, "a", "demo__read", {value: 1}, p.approval_id)).status, "OK");
    assert.equal(effects, 0); s.store.db.close();
  }
});
test("non-cooperative async write times out with unknown outcome, never automatically retries", async () => {
  let effects = 0;
  const s = setup(definition({metadata: {...definition().metadata, risk: "write", timeoutMs: 25, maxRetries: 3, idempotent: false}, handler: async () => { effects++; return new Promise(() => {}); }}));
  const start = Date.now();
  const r = await s.runtime.invoke(s.run, "a", "demo__read", {value: 1});
  assert.equal(r.status, "TIMEOUT_UNKNOWN"); assert.ok(Date.now() - start < 500); assert.equal(effects, 1);
  assert.equal((await s.runtime.invoke(s.run, "a", "demo__read", {value: 1})).status, "TIMEOUT_UNKNOWN"); assert.equal(effects, 1); s.store.db.close();
});
test("idempotent transient retries have one owner and consume tool budget", async () => {
  let effects = 0;
  const s = setup(definition({metadata: {...definition().metadata, maxRetries: 1}, handler: async () => { if (++effects === 1) throw new TransientFault("BUSY"); return 42; }}));
  assert.equal((await s.runtime.invoke(s.run, "a", "demo__read", {value: 1})).status, "OK");
  assert.equal(effects, 2); assert.equal(s.run.calls, 2); s.store.db.close();
});
test("repeated calls compare canonical args and stop before effects", async () => {
  let effects = 0; const s = setup(definition({handler: async () => ++effects}));
  await s.runtime.invoke(s.run, "a", "demo__read", {value: 1}); await s.runtime.invoke(s.run, "b", "demo__read", {value: 1});
  assert.equal((await s.runtime.invoke(s.run, "c", "demo__read", {value: 1})).status, "REPEATED_CALL_LIMIT"); assert.equal(effects, 2); s.store.db.close();
});
test("audit failure cannot convert success or trigger another business attempt", async () => {
  let effects = 0; const s = setup(definition({handler: async () => ++effects}));
  s.store.db.exec("DROP TABLE audits");
  assert.equal((await s.runtime.invoke(s.run, "a", "demo__read", {value: 1})).status, "OK");
  assert.equal(effects, 1); assert.ok(s.store.alerts.includes("AUDIT_WRITE_FAILED")); s.store.db.close();
});
test("results and logs redact secrets and exceptions; immediate failures retain IDs", async () => {
  const s = setup(definition({handler: async () => ({password: "hello", text: "private-value Bearer abc sk-abcdef user@example.com"})}));
  const answer = await s.runtime.invoke(s.run, "a", "demo__read", {value: 1});
  for (const secret of ["hello", "private-value", "Bearer abc", "sk-abcdef", "user@example.com"]) assert.ok(!JSON.stringify(answer).includes(secret));
  assert.equal((await s.runtime.invoke(s.run, "unknown-id", "missing", {})).tool_call_id, "unknown-id");
  assert.ok(!JSON.stringify(s.store.events(s.run.id)).includes("private-value")); s.store.db.close();
  const failed = setup(definition({handler: async () => {throw new Error("Bearer private-value");}}));
  assert.equal((await failed.runtime.invoke(failed.run, "f", "demo__read", {value: 1})).status, "TOOL_FAILED"); failed.store.db.close();
});
test("local file tools enforce workspace and approval boundaries with real files", async () => {
  const root = await mkdtemp(path.join(tmpdir(), "phase-files-")); await writeFile(path.join(root, "a.txt"), "old");
  const registry = new Registry(); await registerLocal(registry, root, {executable: process.execPath, args: ["-e", "console.log('ok')"]});
  const store = new Store(":memory:"); const runtime = new ToolRuntime(store, registry, () => identity); const run = newRun(store, registry, identity);
  assert.equal((await runtime.invoke(run, "bad", "filesystem__read", {path: "../secret"})).status, "PATH_DENIED");
  assert.equal((await runtime.invoke(run, "env", "filesystem__read", {path: ".env"})).status, "PATH_DENIED");
  const p = await runtime.invoke(run, "write", "filesystem__write", {path: "a.txt", content: "new"});
  assert.equal(await readFile(path.join(root, "a.txt"), "utf8"), "old"); store.decide(p.approval_id!, identity, true); run.status = "running";
  assert.equal((await runtime.invoke(run, "write", "filesystem__write", {path: "a.txt", content: "new"}, p.approval_id)).status, "OK");
  assert.equal(await readFile(path.join(root, "a.txt"), "utf8"), "new"); store.db.close();
});

test("edit and test subprocess only execute after approval", async () => {
  const root = await mkdtemp(path.join(tmpdir(), "phase-edit-")); await writeFile(path.join(root, "a.txt"), "one two");
  const registry = new Registry(); await registerLocal(registry, root, {executable: process.execPath, args: ["-e", "console.log('test-passed')"]});
  const store = new Store(":memory:"), runtime = new ToolRuntime(store, registry, () => identity), run = newRun(store, registry, identity);
  for (const [id, name, args] of [["edit", "filesystem__edit", {path: "a.txt", old_text: "two", new_text: "three"}], ["shell", "bash", {command: "test"}]] as const) {
    const p = await runtime.invoke(run, id, name, args); assert.equal(p.status, "APPROVAL_REQUIRED"); store.decide(p.approval_id!, identity, true); run.status = "running";
    const r = await runtime.invoke(run, id, name, args, p.approval_id); assert.equal(r.status, "OK");
    if (id === "shell") assert.equal((r.output as {exit_code: number}).exit_code, 0);
  }
  assert.equal(await readFile(path.join(root, "a.txt"), "utf8"), "one three");
  assert.equal((await runtime.invoke(run, "arbitrary", "bash", {command: "echo bypass"})).status, "INVALID_ARGUMENTS"); store.db.close();
});
test("cost, elapsed time, and tool count all stop before a side effect", async () => {
  for (const limit of ["cost", "time", "calls"]) {
    let effects = 0; const s = setup(definition({handler: async () => ++effects}));
    if (limit === "cost") s.run.cost = s.run.limits.max_cost_usd;
    if (limit === "time") s.run.resumedAt -= s.run.limits.max_duration_ms;
    if (limit === "calls") s.run.calls = s.run.limits.max_tool_calls;
    assert.ok((await s.runtime.invoke(s.run, "a", "demo__read", {value: 1})).status.endsWith("_LIMIT"));
    assert.equal(effects, 0); s.store.db.close();
  }
});
test("a changed handler at the same version fails closed after restart", async () => {
  const s = setup(); const changed = new Registry(); changed.register(definition({handler: async () => "changed implementation"}));
  const runtime = new ToolRuntime(s.store, changed, () => identity);
  assert.equal((await runtime.invoke(s.run, "a", "demo__read", {value: 1})).status, "SNAPSHOT_VERSION_CHANGED"); s.store.db.close();
});
test("one run lease excludes concurrent harnesses and stale state", () => {
  const s = setup(), owner = s.store.acquire(s.run);
  assert.throws(() => s.store.acquire(s.run), /RUN_BUSY/); s.store.release(s.run, owner);
  s.run.turns++;
  assert.throws(() => s.store.acquire(s.run), /STALE_RUN/); s.store.db.close();
});
