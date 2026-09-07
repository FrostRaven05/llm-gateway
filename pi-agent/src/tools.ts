import { promises as fs } from "node:fs";
import path from "node:path";
import { spawn } from "node:child_process";
import { randomUUID } from "node:crypto";
import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { StdioClientTransport } from "@modelcontextprotocol/sdk/client/stdio.js";
import { StreamableHTTPClientTransport } from "@modelcontextprotocol/sdk/client/streamableHttp.js";
import { Fault, TransientFault, digest, type Args, type Definition, type Registry } from "./core.js";

const object = (properties: Args, required = Object.keys(properties)): Args => ({type: "object", properties, required, additionalProperties: false});
const str = {type: "string", minLength: 1};
const meta = (name: string, risk: "read" | "write" | "high", permission: string, idempotent = true) => ({internalName: name, risk, permissions: [permission], requiresConfirmation: risk !== "read", timeoutMs: 5000, maxRetries: 0, idempotent, source: "local" as const});

async function safePath(root: string, input: string): Promise<string> {
  if (path.isAbsolute(input) || input.includes(":")) throw new Fault("PATH_DENIED");
  const target = path.resolve(root, input);
  const rel = path.relative(root, target);
  if (!rel || rel.startsWith("..") || path.isAbsolute(rel)) throw new Fault("PATH_DENIED");
  const segments = rel.split(path.sep);
  if (segments.some(p => /[.\s]$/.test(p))) throw new Fault("PATH_DENIED");
  if (segments.some(p => /^(\.git|\.env.*|\.agent-state|node_modules|\.venv|\.python-deps)$/i.test(p))) throw new Fault("PATH_DENIED");
  let current = root;
  for (const segment of segments) {
    current = path.join(current, segment);
    try { if ((await fs.lstat(current)).isSymbolicLink()) throw new Fault("PATH_DENIED"); }
    catch (error) { if ((error as NodeJS.ErrnoException).code !== "ENOENT") throw error; }
  }
  return target;
}

export async function registerLocal(registry: Registry, rootInput: string, testCommand: { executable: string; args: string[] }) {
  const root = await fs.realpath(rootInput);
  const read = async (file: string) => { const stat = await fs.stat(file); if (!stat.isFile() || stat.size > 65536) throw new Fault("FILE_TOO_LARGE"); return fs.readFile(file, "utf8"); };
  const version = `1-${digest({root, testCommand}).slice(0, 12)}`;
  registry.register({version, metadata: meta("filesystem.read", "read", "files:read"), description: "Read a UTF-8 file inside the configured workspace (64 KiB maximum).", schema: object({path: str}), handler: async ({args}) => ({text: await read(await safePath(root, String(args.path)))})});
  registry.register({version, metadata: meta("filesystem.write", "write", "files:write"), description: "Write a UTF-8 file inside the workspace after human approval. Parent directory must exist.", schema: object({path: str, content: {type: "string", maxLength: 65536}}), handler: async ({args, signal}) => {
    const file = await safePath(root, String(args.path));
    const temp = `${file}.${randomUUID()}.tmp`;
    try {
      await fs.writeFile(temp, String(args.content), {encoding: "utf8", flag: "wx", signal});
      signal.throwIfAborted();
      await safePath(root, String(args.path));
      await fs.rename(temp, file);
      return {written: true, path: args.path};
    } finally { await fs.unlink(temp).catch(() => {}); }
  }});
  registry.register({version, metadata: meta("filesystem.edit", "write", "files:write", false), description: "Replace exactly one occurrence of old_text in a workspace file, after approval.", schema: object({path: str, old_text: str, new_text: {type: "string", maxLength: 65536}}), handler: async ({args, signal}) => {
    const file = await safePath(root, String(args.path)), content = await read(file), old = String(args.old_text);
    if (content.split(old).length !== 2) throw new Fault("EDIT_CONFLICT");
    signal.throwIfAborted();
    await fs.writeFile(file, content.replace(old, String(args.new_text)), {encoding: "utf8", signal});
    return {edited: true, path: args.path};
  }});
  registry.register({version, metadata: {...meta("bash", "high", "shell:test", false), timeoutMs: 30000}, description: "Run the server-configured test command in the workspace. Arbitrary shell commands are not accepted. Requires human approval.", schema: object({command: {type: "string", enum: ["test"]}}), handler: async ({signal}) => new Promise((resolve, reject) => {
    const child = spawn(testCommand.executable, testCommand.args, {cwd: root, shell: false, windowsHide: true, stdio: ["ignore", "pipe", "pipe"], env: {PATH: process.env.PATH, SystemRoot: process.env.SystemRoot, TEMP: process.env.TEMP, HOME: process.env.HOME, PYTHONPATH: process.env.PHASE2_TEST_PYTHONPATH}});
    let output = "";
    const stop = () => {
      if (process.platform === "win32" && child.pid) {
        const killer = spawn("taskkill", ["/PID", String(child.pid), "/T", "/F"], {windowsHide: true, stdio: "ignore"});
        killer.on("error", () => child.kill());
      } else child.kill("SIGKILL");
    };
    signal.addEventListener("abort", stop, {once: true});
    if (signal.aborted) stop();
    const collect = (data: Buffer) => { if (output.length < 16000) output += data.toString().slice(0, 16000 - output.length); };
    child.stdout.on("data", collect); child.stderr.on("data", collect);
    child.on("error", () => { signal.removeEventListener("abort", stop); reject(new Fault("PROCESS_FAILED")); });
    child.on("close", code => { signal.removeEventListener("abort", stop); resolve({exit_code: code, output}); });
  })});
}

async function responseJSON(response: Response): Promise<unknown> {
  if (!response.ok) throw new Fault("REMOTE_REJECTED");
  const reader = response.body?.getReader();
  if (!reader) throw new Fault("REMOTE_EMPTY");
  const chunks: Uint8Array[] = []; let length = 0;
  try { for (;;) { const {done, value} = await reader.read(); if (done) break; length += value.length; if (length > 262144) throw new Fault("REMOTE_TOO_LARGE"); chunks.push(value); } }
  finally { await reader.cancel().catch(() => {}); }
  return JSON.parse(Buffer.concat(chunks).toString());
}

export async function registerPython(registry: Registry, baseUrl: string, serviceToken: string) {
  const schema = await responseJSON(await fetch(`${baseUrl}/schema/order-status`, {signal: AbortSignal.timeout(5000), headers: {Authorization: `Bearer ${serviceToken}`}})) as Args;
  registry.register({version: `1-${digest({schema, baseUrl}).slice(0, 12)}`, description: "Get order status for the authenticated tenant.", schema, metadata: {...meta("order.get_status", "read", "orders:read"), source: "python", maxRetries: 1}, handler: async ({args, context, signal}) => {
    const response = await fetch(`${baseUrl}/orders/status`, {method: "POST", signal, headers: {"Content-Type": "application/json", Authorization: `Bearer ${serviceToken}`, "X-Tenant-ID": context.tenantId}, body: JSON.stringify(args)});
    if ([502, 503, 504].includes(response.status)) throw new TransientFault("REMOTE_TRANSIENT");
    return responseJSON(response);
  }});
}

export type McpConfig = { name: string; url?: string; tokenEnv?: string; command?: string; args?: string[]; env?: Record<string, string>; tools?: Record<string, {risk: "read" | "write" | "high"; permission: string; requiresConfirmation: boolean; idempotent: boolean}> };
export async function registerMcp(registry: Registry, config: McpConfig): Promise<Client> {
  if (!/^[a-z][a-z0-9-]*$/.test(config.name)) throw new Fault("INVALID_MCP_NAME");
  const client = new Client({name: "phase-two-governed-agent", version: "1.0.0"});
  const token = config.tokenEnv ? process.env[config.tokenEnv] : undefined;
  if (config.tokenEnv && !token) throw new Fault("MCP_TOKEN_MISSING");
  const transport = config.url ? new StreamableHTTPClientTransport(new URL(config.url), {requestInit: {headers: token ? {Authorization: `Bearer ${token}`} : {}}}) : new StdioClientTransport({command: config.command!, args: config.args, env: config.env, stderr: "pipe"});
  try {
    await client.connect(transport, {timeout: 5000});
    let cursor: string | undefined;
    const cursors = new Set<string>();
    let toolCount = 0;
    do {
      const page = await client.listTools({cursor}, {timeout: 5000});
      for (const tool of page.tools) {
        if (++toolCount > 128) throw new Fault("MCP_DISCOVERY_LIMIT");
        const rule = config.tools?.[tool.name];
        const metadata: Definition["metadata"] = {internalName: `mcp.${config.name}.${tool.name}`, source: "mcp", risk: rule?.risk ?? "high", permissions: [rule?.permission ?? `mcp:${config.name}:execute`], requiresConfirmation: rule?.requiresConfirmation ?? true, idempotent: rule?.idempotent ?? false, maxRetries: 0, timeoutMs: 5000};
        registry.register({version: `1-${digest({tool, url: config.url, command: config.command, args: config.args}).slice(0, 12)}`, metadata, description: tool.description ?? tool.name, schema: tool.inputSchema as Args, handler: async ({args, signal}) => {
          const result = await client.callTool({name: tool.name, arguments: args}, undefined, {signal, timeout: metadata.timeoutMs});
          if (result.isError) throw new Fault("MCP_TOOL_FAILED");
          return result;
        }});
      }
      cursor = page.nextCursor;
      if (cursor) { if (cursors.has(cursor) || cursors.size >= 20) throw new Fault("MCP_DISCOVERY_LIMIT"); cursors.add(cursor); }
    } while (cursor);
    return client;
  } catch (error) { await client.close().catch(() => {}); throw error; }
}
