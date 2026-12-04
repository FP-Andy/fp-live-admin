import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { once } from "node:events";
import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { createServer } from "node:http";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { createInterface } from "node:readline";
import test from "node:test";
import { fileURLToPath } from "node:url";

const script = fileURLToPath(new URL("./xfp-lab-mcp.mjs", import.meta.url));

test("bridges MCP requests and reloads a private Lab token without exposing it", { timeout: 10_000 }, async (t) => {
  const requests = [];
  const server = createServer(async (httpRequest, reply) => {
    const chunks = [];
    for await (const chunk of httpRequest) chunks.push(chunk);
    const request = JSON.parse(Buffer.concat(chunks).toString());
    requests.push({ path: httpRequest.url, headers: httpRequest.headers, request });
    if (request.method === "notifications/initialized") return reply.writeHead(202).end();
    if (request.method === "tools/call" && request.params.name === "save_xfp_lab_draft") {
      return reply.writeHead(401).end("secret response body");
    }
    if (request.method === "ping") return reply.writeHead(307, { Location: "/redirected" }).end();
    const result = {
      initialize: { protocolVersion: "2025-06-18" },
      "tools/list": { tools: [] },
      "tools/call": { content: [{ type: "text", text: "{}" }], structuredContent: { previewId: "preview" } },
    }[request.method];
    reply.writeHead(200, { "Content-Type": "application/json" });
    reply.end(JSON.stringify({ jsonrpc: "2.0", id: request.id, result }));
  });
  await new Promise((resolve, reject) => {
    server.once("error", reject);
    server.listen(0, "127.0.0.1", resolve);
  });
  t.after(() => server.close());

  const directory = mkdtempSync(join(tmpdir(), "fpc-xfp-lab-mcp-test-"));
  t.after(() => rmSync(directory, { recursive: true, force: true }));
  const token = join(directory, "token");
  writeFileSync(token, "test-secret", { mode: 0o600 });
  const child = spawn(process.execPath, [script], {
    env: { ...process.env, FPC_XFP_LAB_MCP_TOKEN: "", FPC_XFP_LAB_MCP_TOKEN_FILE: token,
      FPC_XFP_LAB_MCP_URL: `http://127.0.0.1:${server.address().port}/api/mcp/xfp-lab` },
  });
  t.after(() => child.kill());
  const lines = createInterface({ input: child.stdout })[Symbol.asyncIterator]();
  let errors = "";
  child.stderr.on("data", (chunk) => { errors += chunk; });
  const send = (method, id, params) => child.stdin.write(`${JSON.stringify({ jsonrpc: "2.0", id, method, params })}\n`);
  const read = async () => JSON.parse((await lines.next()).value);

  send("initialize", 1);
  assert.deepEqual(await read(), { jsonrpc: "2.0", id: 1, result: { protocolVersion: "2025-06-18" } });
  send("notifications/initialized");
  writeFileSync(token, "updated-secret");
  send("tools/list", "list");
  assert.deepEqual(await read(), { jsonrpc: "2.0", id: "list", result: { tools: [] } });
  send("tools/call", 3, { name: "preview_xfp_lab_draft", arguments: { baseVersionId: 12, requestIds: [496] } });
  assert.equal((await read()).result.structuredContent.previewId, "preview");
  send("tools/call", 4, { name: "save_xfp_lab_draft", arguments: { previewId: "preview", name: "test" } });
  const unauthorized = await read();
  assert.equal(unauthorized.error.code, -32001);
  assert.doesNotMatch(JSON.stringify(unauthorized), /secret/);
  send("ping", 5);
  assert.equal((await read()).error.code, -32002);
  const exited = once(child, "exit");
  child.stdin.end();
  assert.deepEqual(await exited, [0, null]);

  assert.equal(requests.find((row) => row.request.method === "initialize").headers.authorization, "Bearer test-secret");
  const listed = requests.find((row) => row.request.method === "tools/list");
  assert.equal(listed.headers.authorization, "Bearer updated-secret");
  assert.equal(listed.headers["mcp-protocol-version"], "2025-06-18");
  assert.deepEqual(requests.find((row) => row.request.id === 3).request.params.arguments, { baseVersionId: 12, requestIds: [496] });
  assert.ok(requests.some((row) => row.request.method === "notifications/initialized"));
  assert.ok(requests.every((row) => row.path === "/api/mcp/xfp-lab"));
  assert.equal(errors, "");
});
