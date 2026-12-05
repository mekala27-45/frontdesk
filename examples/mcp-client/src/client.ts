import { Client } from "@modelcontextprotocol/client";
import { StdioClientTransport } from "@modelcontextprotocol/client/stdio";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const exampleDir = dirname(fileURLToPath(import.meta.url));
const repoRoot = resolve(exampleDir, "../../..");
const command = process.env.FRONTDESK_MCP_COMMAND ?? "uv";
const args = process.env.FRONTDESK_MCP_ARGS_JSON
  ? (JSON.parse(process.env.FRONTDESK_MCP_ARGS_JSON) as string[])
  : ["run", "python", "-m", "scripts.mcp_stdio_demo"];
const demoConfirm = process.env.FRONTDESK_MCP_DEMO_CONFIRM === "1";

const env: Record<string, string> = {};
for (const name of [
  "PATH",
  "HOME",
  "DATABASE_URL",
  "FRONTDESK_MCP_CLINIC_ID",
  "FRONTDESK_MCP_OWNER_ID",
  "FRONTDESK_MCP_CONVERSATION_ID",
  "FRONTDESK_MCP_ENABLE_WRITES",
]) {
  const value = process.env[name];
  if (value) env[name] = value;
}

const client = new Client(
  { name: "frontdesk-typescript-client", version: "0.1.0" },
  { capabilities: { elicitation: { form: {} } } },
);
client.setRequestHandler("elicitation/create", async (request) => {
  if (!demoConfirm) {
    return { action: "decline" as const };
  }
  console.error(request.params.message);
  return { action: "accept" as const, content: { ok: true } };
});
const transport = new StdioClientTransport({ command, args, cwd: repoRoot, env });

try {
  await client.connect(transport);
  const { tools } = await client.listTools();
  const { resources } = await client.listResources();
  const { resourceTemplates } = await client.listResourceTemplates();
  const { prompts } = await client.listPrompts();
  const catalog = await client.readResource({ uri: "frontdesk://clinic/catalog" });
  const prompt = await client.getPrompt({
    name: "plan_booking",
    arguments: { service_name: "Routine visit", preferred_time: "morning" },
  });
  const availability = await client.callTool({ name: "check_availability", arguments: {} });
  const slotId = (
    availability.structuredContent as { slots: Array<{ slot_id: string }> }
  ).slots[0].slot_id;
  const booked = await client.callTool({
    name: "book_slot",
    arguments: { slot_id: slotId, idempotency_key: "demo-book-0001" },
  });
  const replay = await client.callTool({
    name: "book_slot",
    arguments: { slot_id: slotId, idempotency_key: "demo-book-0001" },
  });
  const bookings = await client.callTool({ name: "get_my_bookings", arguments: {} });
  console.log(
    JSON.stringify(
      {
        tools: tools.map((tool) => tool.name),
        resources: resources.map((resource) => resource.uri),
        resourceTemplates: resourceTemplates.map((template) => template.uriTemplate),
        prompts: prompts.map((item) => item.name),
        catalog: JSON.parse((catalog.contents[0] as { text: string }).text),
        prompt: (prompt.messages[0].content as { text: string }).text,
        availability: availability.structuredContent,
        booked: booked.structuredContent,
        replay: replay.structuredContent,
        bookings: bookings.structuredContent,
      },
      null,
      2,
    ),
  );
} finally {
  await client.close();
}
