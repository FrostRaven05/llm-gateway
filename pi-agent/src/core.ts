import { createHash, randomUUID } from "node:crypto";
import { DatabaseSync } from "node:sqlite";
import { Ajv2020 } from "ajv/dist/2020.js";

export type Args = Record<string, unknown>;
export type Identity = Readonly<{ userId: string; tenantId: string; roles: string[]; permissions: string[]; agentId: string; mode: "read-only" | "interactive" }>;
export type Metadata = Readonly<{ internalName: string; risk: "read" | "write" | "high"; permissions: string[]; requiresConfirmation: boolean; timeoutMs: number; maxRetries: number; idempotent: boolean; source: "local" | "python" | "mcp" }>;
export type Definition = { metadata: Metadata; version: string; description: string; schema: Args; handler: (input: { args: Args; context: Identity; signal: AbortSignal; toolCallId: string; idempotencyKey: string }) => Promise<unknown> };
export type Descriptor = Omit<Definition, "handler"> & { modelName: string; fingerprint: string };
export type Snapshot = { id: string; tools: Descriptor[] };
export type Limits = { max_turns: number; max_tool_calls: number; max_repeated_call: number; max_total_tokens: number; max_cost_usd: number; max_duration_ms: number };
export const DEFAULT_LIMITS: Limits = { max_turns: 8, max_tool_calls: 12, max_repeated_call: 2, max_total_tokens: 30000, max_cost_usd: .25, max_duration_ms: 120000 };
export type Run = { id: string; traceId: string; identity: Identity; snapshot: Snapshot; status: "running" | "paused" | "completed" | "stopped" | "failed"; limits: Limits; turns: number; calls: number; repeats: Record<string, number>; tokens: number; cost: number; activeMs: number; resumedAt: number; messages: unknown[]; pending: { callId: string; name: string; args: Args; approvalId: string }[]; reason?: string };
export type Result = { tool_call_id: string; name: string; status: string; output?: unknown; approval_id?: string };
export class Fault extends Error { constructor(public code: string) { super(code); } }
export class TransientFault extends Fault {}
export function canonical(v: unknown): string {
  if (Array.isArray(v)) return `[${v.map(canonical).join(",")}]`;
  if (v && typeof v === "object") return `{${Object.keys(v).sort().map(k => `${JSON.stringify(k)}:${canonical((v as Args)[k])}`).join(",")}}`;
  return JSON.stringify(v) ?? "null";
}
export const digest = (v: unknown) => createHash("sha256").update(canonical(v)).digest("hex");
export function freeze<T>(v: T): T { if (v && typeof v === "object") { Object.freeze(v); for (const child of Object.values(v)) freeze(child); } return v; }
export class Redactor {
  constructor(private secrets: string[] = []) {}
  clean(v: unknown): unknown {
    if (typeof v === "string") {
      let s = v;
      for (const secret of this.secrets.filter(Boolean)) s = s.split(secret).join("[REDACTED]");
      return s.replace(/Bearer\s+[^\s"']+/gi, "Bearer [REDACTED]")
        .replace(/\bsk-[A-Za-z0-9_-]+/g, "[REDACTED]")
        .replace(/\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b/gi, "[EMAIL]");
    }
    if (Array.isArray(v)) return v.map(x => this.clean(x));
    if (v && typeof v === "object") return Object.fromEntries(Object.entries(v).map(([k, x]) => [k, /^(token|access_?token|refresh_?token|password|secret|authorization|api_?key|customer(?:_.*)?|email|phone)$/i.test(k) ? "[REDACTED]" : this.clean(x)]));
    return v;
  }
  result(v: unknown): unknown {
    const cleaned = this.clean(v);
    const text = JSON.stringify(cleaned) ?? "null";
    return text.length <= 8000 ? cleaned : { truncated: true, preview: text.slice(0, 7800) };
  }
}

/** SQLite transactions make approval consumption and call claims atomic across callers. */
export class Store {
  db: DatabaseSync;
  alerts: string[] = [];
  constructor(path: string, public redactor = new Redactor(), private alarm = (code: string) => console.error(code)) {
    this.db = new DatabaseSync(path);
    this.db.exec(`PRAGMA busy_timeout=5000;
      CREATE TABLE IF NOT EXISTS runs(id TEXT PRIMARY KEY, data TEXT NOT NULL);
      CREATE TABLE IF NOT EXISTS approvals(id TEXT PRIMARY KEY, run_id TEXT, call_id TEXT, binding TEXT, status TEXT, decided_by TEXT, expires INTEGER);
      CREATE TABLE IF NOT EXISTS calls(run_id TEXT, call_id TEXT, binding TEXT, state TEXT, result TEXT, PRIMARY KEY(run_id,call_id));
      CREATE TABLE IF NOT EXISTS events(seq INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT, trace_id TEXT, kind TEXT, data TEXT);
      CREATE TABLE IF NOT EXISTS audits(seq INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT, trace_id TEXT, data TEXT);
      CREATE TABLE IF NOT EXISTS disabled(name TEXT PRIMARY KEY);`);
    this.db.exec("CREATE TABLE IF NOT EXISTS leases(run_id TEXT PRIMARY KEY, owner TEXT, expires INTEGER)");
  }
  save(run: Run) { this.db.prepare("INSERT OR REPLACE INTO runs VALUES(?,?)").run(run.id, JSON.stringify(run)); }
  load(id: string): Run { const row = this.db.prepare("SELECT data FROM runs WHERE id=?").get(id) as { data: string } | undefined; if (!row) throw new Fault("RUN_NOT_FOUND"); return JSON.parse(row.data); }
  disable(name: string) { this.db.prepare("INSERT OR IGNORE INTO disabled VALUES(?)").run(name); }
  enabled(name: string) { return !this.db.prepare("SELECT name FROM disabled WHERE name=?").get(name); }
  event(run: Run, kind: string, data: unknown) {
    try { this.db.prepare("INSERT INTO events(run_id,trace_id,kind,data) VALUES(?,?,?,?)").run(run.id, run.traceId, kind, JSON.stringify(this.redactor.clean(data))); }
    catch { this.alert("TRACE_WRITE_FAILED"); }
  }
  audit(run: Run, data: unknown) {
    try { this.db.prepare("INSERT INTO audits(run_id,trace_id,data) VALUES(?,?,?)").run(run.id, run.traceId, JSON.stringify(this.redactor.clean({ identity: run.identity, action: data }))); }
    catch { this.alert("AUDIT_WRITE_FAILED"); }
  }
  alert(code: string) { this.alerts.push(code); try { this.alarm(code); } catch { /* alarms cannot replay a business action */ } }
  events(runId: string) { return this.db.prepare("SELECT * FROM events WHERE run_id=? ORDER BY seq").all(runId); }
  acquire(run: Run): string {
    const owner = randomUUID();
    this.db.exec("BEGIN IMMEDIATE");
    try {
      const lease = this.db.prepare("SELECT expires FROM leases WHERE run_id=?").get(run.id) as {expires: number} | undefined;
      if (lease && lease.expires > Date.now()) throw new Fault("RUN_BUSY");
      if (digest(this.load(run.id)) !== digest(run)) throw new Fault("STALE_RUN_RELOAD_REQUIRED");
      this.db.prepare("INSERT OR REPLACE INTO leases VALUES(?,?,?)").run(run.id, owner, Date.now() + run.limits.max_duration_ms + 10000);
      this.db.exec("COMMIT"); return owner;
    } catch (error) { this.db.exec("ROLLBACK"); throw error; }
  }
  release(run: Run, owner: string) { this.db.prepare("DELETE FROM leases WHERE run_id=? AND owner=?").run(run.id, owner); }
  requestApproval(run: Run, callId: string, binding: string): string {
    const old = this.db.prepare("SELECT id,binding,status FROM approvals WHERE run_id=? AND call_id=? ORDER BY rowid DESC LIMIT 1").get(run.id, callId) as { id: string; binding: string; status: string } | undefined;
    if (old) {
      if (old.binding !== binding) throw new Fault("APPROVAL_MISMATCH");
      if (old.status === "denied") throw new Fault("APPROVAL_DENIED");
      return old.id;
    }
    const id = `apr_${randomUUID()}`;
    this.db.prepare("INSERT INTO approvals VALUES(?,?,?,?,?,?,?)").run(id, run.id, callId, binding, "pending", null, Date.now() + 86400000);
    return id;
  }
  decide(id: string, actor: Identity, approve: boolean) {
    const row = this.db.prepare("SELECT run_id FROM approvals WHERE id=?").get(id) as { run_id: string } | undefined;
    if (!row) throw new Fault("APPROVAL_NOT_FOUND");
    const run = this.load(row.run_id);
    if (actor.tenantId !== run.identity.tenantId || !actor.roles.includes("approver")) throw new Fault("FORBIDDEN");
    const changed = this.db.prepare("UPDATE approvals SET status=?,decided_by=? WHERE id=? AND status='pending' AND expires>?").run(approve ? "approved" : "denied", actor.userId, id, Date.now());
    if (changed.changes !== 1) throw new Fault("APPROVAL_ALREADY_DECIDED_OR_EXPIRED");
    this.audit(run, { approval_id: id, decision: approve ? "approved" : "denied", actor: actor.userId });
  }
  approvalStatus(id: string) { return (this.db.prepare("SELECT status FROM approvals WHERE id=?").get(id) as {status: string} | undefined)?.status; }
  /** Called only after current policy and exact binding have been checked. */
  claim(run: Run, callId: string, binding: string, approvalId?: string): Result | undefined {
    this.db.exec("BEGIN IMMEDIATE");
    try {
      const row = this.db.prepare("SELECT binding,state,result FROM calls WHERE run_id=? AND call_id=?").get(run.id, callId) as { binding: string; state: string; result?: string } | undefined;
      if (row) {
        if (row.binding !== binding) throw new Fault("CALL_ID_CONFLICT");
        this.db.exec("COMMIT");
        return row.result ? JSON.parse(row.result) : { tool_call_id: callId, name: "", status: "TIMEOUT_UNKNOWN" };
      }
      if (approvalId) {
        const changed = this.db.prepare("UPDATE approvals SET status='consumed' WHERE id=? AND run_id=? AND call_id=? AND binding=? AND status='approved' AND expires>?").run(approvalId, run.id, callId, binding, Date.now());
        if (changed.changes !== 1) throw new Fault("APPROVAL_NOT_USABLE");
      }
      this.db.prepare("INSERT INTO calls VALUES(?,?,?,'executing',NULL)").run(run.id, callId, binding);
      this.db.exec("COMMIT");
      return undefined;
    } catch (error) { try { this.db.exec("ROLLBACK"); } catch {} throw error; }
  }
  cached(run: Run, callId: string, binding: string): Result | undefined {
    const row = this.db.prepare("SELECT binding,result FROM calls WHERE run_id=? AND call_id=?").get(run.id, callId) as { binding: string; result: string | null } | undefined;
    if (!row) return undefined;
    if (row.binding !== binding) throw new Fault("CALL_ID_CONFLICT");
    return row.result ? JSON.parse(row.result) : { tool_call_id: callId, name: "", status: "TIMEOUT_UNKNOWN" };
  }
  finish(run: Run, result: Result) { this.db.prepare("UPDATE calls SET state='done',result=? WHERE run_id=? AND call_id=?").run(JSON.stringify(result), run.id, result.tool_call_id); }
}

export class Registry {
  private definitions = new Map<string, Definition>();
  register(def: Definition) {
    const name = def.metadata.internalName;
    if (!/^[A-Za-z][A-Za-z0-9_.-]*$/.test(name) || name.includes("__")) throw new Fault("INVALID_TOOL_NAME");
    if (this.definitions.has(`${name}@${def.version}`)) throw new Fault("DUPLICATE_TOOL_VERSION");
    if (def.metadata.timeoutMs <= 0 || def.metadata.maxRetries < 0) throw new Fault("INVALID_METADATA");
    new Ajv2020({ strict: false }).compile(def.schema);
    this.definitions.set(`${name}@${def.version}`, freeze({ ...def, metadata: structuredClone(def.metadata), schema: structuredClone(def.schema) }));
  }
  snapshot(): Snapshot {
    const latest = new Map<string, Definition>();
    for (const def of this.definitions.values()) latest.set(def.metadata.internalName, def);
    const names = new Set<string>();
    const tools = [...latest.values()].map(({ handler, ...def }) => {
      const modelName = def.metadata.internalName.replaceAll(".", "__");
      if (names.has(modelName) || modelName.length > 64) throw new Fault("NAME_COLLISION");
      names.add(modelName);
      return { ...structuredClone(def), modelName, fingerprint: digest({...def, implementation: handler.toString()}) };
    });
    return freeze({ id: digest(tools), tools });
  }
  resolve(descriptor: Descriptor): Definition {
    const def = this.definitions.get(`${descriptor.metadata.internalName}@${descriptor.version}`);
    if (!def) throw new Fault("SNAPSHOT_VERSION_UNAVAILABLE");
    const { handler, ...data } = def;
    if (digest({...data, implementation: handler.toString()}) !== descriptor.fingerprint) throw new Fault("SNAPSHOT_VERSION_CHANGED");
    return def;
  }
}

export class LoopGuard {
  constructor(private store: Store) {}
  check(run: Run) {
    if (run.status !== "running") throw new Fault(run.status === "paused" ? "RUN_PAUSED" : "RUN_STOPPED");
    const elapsed = run.activeMs + Date.now() - run.resumedAt;
    if (elapsed >= run.limits.max_duration_ms) throw new Fault("DURATION_LIMIT");
    if (run.tokens >= run.limits.max_total_tokens || run.cost >= run.limits.max_cost_usd) throw new Fault("BUDGET_LIMIT");
  }
  reserveModel(run: Run, tokens: number, cost: number) {
    this.check(run);
    if (run.turns >= run.limits.max_turns) throw new Fault("TURN_LIMIT");
    if (run.tokens + tokens > run.limits.max_total_tokens || run.cost + cost > run.limits.max_cost_usd) throw new Fault("BUDGET_LIMIT");
    run.turns++; run.tokens += tokens; run.cost += cost; this.store.save(run);
  }
  settleModel(run: Run, reservedTokens: number, reservedCost: number, tokens: number, cost: number) {
    run.tokens += tokens - reservedTokens; run.cost += cost - reservedCost; this.store.save(run);
  }
  tool(run: Run, key: string, retry = false) {
    this.check(run);
    if (run.calls >= run.limits.max_tool_calls) throw new Fault("TOOL_CALL_LIMIT");
    if (!retry && (run.repeats[key] ?? 0) >= run.limits.max_repeated_call) throw new Fault("REPEATED_CALL_LIMIT");
    run.calls++; if (!retry) run.repeats[key] = (run.repeats[key] ?? 0) + 1;
    this.store.save(run);
  }
}
export function newRun(store: Store, registry: Registry, identity: Identity, limits: Partial<Limits> = {}): Run {
  const run: Run = { id: `run_${randomUUID()}`, traceId: `tr_${randomUUID()}`, identity: structuredClone(identity), snapshot: registry.snapshot(), status: "running", limits: {...DEFAULT_LIMITS, ...limits}, turns: 0, calls: 0, repeats: {}, tokens: 0, cost: 0, activeMs: 0, resumedAt: Date.now(), messages: [], pending: [] };
  store.save(run); store.event(run, "run.started", { snapshot_id: run.snapshot.id }); return run;
}
export function pause(store: Store, run: Run) { if (run.status === "running") { run.activeMs += Date.now() - run.resumedAt; run.status = "paused"; store.save(run); store.event(run, "run.paused", {}); } }

/** Promise.race bounds waiting even when an async handler ignores AbortSignal.
 * CPU-bound work must run in a subprocess/worker, never on this event loop. */
export async function deadline<T>(fn: (signal: AbortSignal) => Promise<T>, ms: number, parent?: AbortSignal): Promise<T> {
  const controller = new AbortController();
  let timer: NodeJS.Timeout | undefined;
  let cancel: (() => void) | undefined;
  try {
    return await Promise.race([
      new Promise<never>((_, reject) => {
        cancel = () => { controller.abort(); reject(new Fault("CANCELLED")); };
        if (parent?.aborted) { cancel(); return; }
        parent?.addEventListener("abort", cancel, {once: true});
        timer = setTimeout(() => { controller.abort(); reject(new Fault("TIMEOUT")); }, Math.max(1, ms));
      }),
      Promise.resolve().then(() => { if (controller.signal.aborted) throw new Fault("CANCELLED"); return fn(controller.signal); }),
    ]);
  } finally { clearTimeout(timer); if (cancel) parent?.removeEventListener("abort", cancel); }
}

export class ToolRuntime {
  guard: LoopGuard;
  constructor(public store: Store, public registry: Registry, private identity: () => Identity) { this.guard = new LoopGuard(store); }
  private policy(run: Run, descriptor: Descriptor): Identity {
    const current = this.identity();
    if (current.userId !== run.identity.userId || current.tenantId !== run.identity.tenantId || current.agentId !== run.identity.agentId) throw new Fault("IDENTITY_MISMATCH");
    if (!this.store.enabled(descriptor.metadata.internalName)) throw new Fault("TOOL_DISABLED");
    if (current.mode === "read-only" && descriptor.metadata.risk !== "read") throw new Fault("READ_ONLY");
    if (!descriptor.metadata.permissions.every(p => current.permissions.includes(p))) throw new Fault("FORBIDDEN");
    return freeze(structuredClone(current));
  }
  async invoke(run: Run, callId: string, modelName: string, args: Args, approvalId?: string, signal?: AbortSignal): Promise<Result> {
    let name = modelName, claimed = false;
    const result = (status: string, output?: unknown): Result => ({tool_call_id: callId, name, status, ...(output === undefined ? {} : {output: this.store.redactor.result(output)})});
    this.store.event(run, "tool.started", {tool_call_id: callId, name, arguments_digest: digest(args)});
    let answer: Result;
    try {
      this.guard.check(run);
      const descriptor = run.snapshot.tools.find(t => t.modelName === modelName);
      if (!descriptor) throw new Fault("UNKNOWN_TOOL");
      name = descriptor.metadata.internalName;
      const def = this.registry.resolve(descriptor);
      const context = this.policy(run, descriptor);
      const validate = new Ajv2020({strict: false, coerceTypes: false, removeAdditional: false}).compile(descriptor.schema);
      if (!validate(args)) throw new Fault("INVALID_ARGUMENTS");
      const binding = digest({run: run.id, snapshot: run.snapshot.id, identity: run.identity, name, args});
      const cached = this.store.cached(run, callId, binding);
      if (cached) { answer = {...cached, name}; }
      else {
        if (descriptor.metadata.requiresConfirmation || descriptor.metadata.risk === "high") {
          const id = this.store.requestApproval(run, callId, binding);
          if (!approvalId) {
            answer = {...result("APPROVAL_REQUIRED"), approval_id: id};
            if (!run.pending.some(p => p.callId === callId)) run.pending.push({callId, name: modelName, args: structuredClone(args), approvalId: id});
            pause(this.store, run);
            return this.record(run, answer);
          }
          if (id !== approvalId) throw new Fault("APPROVAL_MISMATCH");
        } else if (approvalId) throw new Fault("UNEXPECTED_APPROVAL");
        const repeated = `${name}:${digest(args)}`;
        this.guard.tool(run, repeated);
        const prior = this.store.claim(run, callId, binding, approvalId);
        if (prior) answer = {...prior, name};
        else {
          claimed = true;
          const end = Math.min(Date.now() + descriptor.metadata.timeoutMs, run.resumedAt + run.limits.max_duration_ms - run.activeMs);
          let attempt = 0;
          for (;;) {
            try {
              this.policy(run, descriptor);
              this.guard.check(run);
              if (Date.now() >= end) throw new Fault("TIMEOUT");
              const output = await deadline(s => def.handler({args: structuredClone(args), context, signal: s, toolCallId: callId, idempotencyKey: `${run.id}:${callId}`}), end - Date.now(), signal);
              answer = result("OK", output); break;
            } catch (error) {
              if (error instanceof TransientFault && descriptor.metadata.idempotent && attempt < descriptor.metadata.maxRetries && Date.now() < end) {
                this.guard.tool(run, repeated, true); attempt++;
                this.store.event(run, "tool.retry", {tool_call_id: callId, attempt}); continue;
              }
              const code = error instanceof Fault ? error.code : "TOOL_FAILED";
              answer = result(["TIMEOUT", "CANCELLED"].includes(code) && descriptor.metadata.risk !== "read" ? "TIMEOUT_UNKNOWN" : code); break;
            }
          }
        }
      }
    } catch (error) { answer = result(error instanceof Fault ? error.code : "TOOL_FAILED"); }
    if (claimed) {
      try { this.store.finish(run, answer!); }
      catch { this.store.alert("CALL_JOURNAL_WRITE_FAILED"); /* executing journal prevents replay */ }
    }
    return this.record(run, answer!);
  }
  private record(run: Run, result: Result): Result { this.store.event(run, "tool.completed", result); this.store.audit(run, result); return result; }
}
