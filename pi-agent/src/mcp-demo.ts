import { Server } from "@modelcontextprotocol/sdk/server/index.js";
import { StdioServerTransport } from "@modelcontextprotocol/sdk/server/stdio.js";
import { CallToolRequestSchema, ListToolsRequestSchema } from "@modelcontextprotocol/sdk/types.js";

const server = new Server({name: "phase-two-demo", version: "1.0.0"}, {capabilities: {tools: {}}});
server.setRequestHandler(ListToolsRequestSchema, async () => ({tools: [{name: "query_order", description: "Query a synthetic demonstration order; contains no customer data.", inputSchema: {type: "object", properties: {order_id: {type: "string", pattern: "^ORD-[A-Z]-[0-9]{4,12}$"}}, required: ["order_id"], additionalProperties: false}}]}));
server.setRequestHandler(CallToolRequestSchema, async request => {
  const args = request.params.arguments ?? {};
  if (request.params.name !== "query_order" || Object.keys(args).length !== 1 || typeof args.order_id !== "string" || !/^ORD-[A-Z]-[0-9]{4,12}$/.test(args.order_id)) return {isError: true, content: [{type: "text", text: "INVALID_ARGUMENTS"}]};
  return {content: [{type: "text", text: JSON.stringify({order_id: args.order_id, status: "demo-ready"})}]};
});
await server.connect(new StdioServerTransport());
