#!/usr/bin/env node
import { closeSync, fstatSync, openSync, readFileSync } from "node:fs";
import { homedir } from "node:os";
import { join } from "node:path";
import { createInterface } from "node:readline";

const DEFAULT_URL = "https://console.fineludens.kr/api/mcp/xfp-lab";
const TOKEN_FILE = process.env.FPC_XFP_LAB_MCP_TOKEN_FILE || join(homedir(), ".config/fpc-xfp-lab/token");

function getEndpoint(raw) {
  const endpoint = new URL(raw);
  const loopback = ["127.0.0.1", "localhost", "[::1]"].includes(endpoint.hostname);
  if (endpoint.username || endpoint.password || (endpoint.protocol !== "https:" && !(loopback && endpoint.protocol === "http:"))) {
    throw new Error("xFP Lab MCP URL은 HTTPS 또는 로컬 개발 주소여야 합니다.");
  }
  return endpoint;
}

function readToken() {
  if (process.env.FPC_XFP_LAB_MCP_TOKEN) return process.env.FPC_XFP_LAB_MCP_TOKEN.trim();
  let fd;
  try {
    fd = openSync(TOKEN_FILE, "r");
    const info = fstatSync(fd);
    if (!info.isFile() || info.size > 4096 || (process.platform !== "win32" && (info.mode & 0o077))) return "";
    return readFileSync(fd, "utf8").trim();
  } catch {
    return "";
  } finally {
    if (fd !== undefined) closeSync(fd);
  }
}

const respond = (message) => process.stdout.write(`${JSON.stringify(message)}\n`);
const fail = (id, code, message) => respond({ jsonrpc: "2.0", id, error: { code, message } });

function start(endpoint) {
  let version;
  async function forward(request) {
    const hasReply = Object.hasOwn(request, "id");
    const error = (code, message) => { if (hasReply) fail(request.id, code, message); };
    const token = readToken();
    if (!token) return error(-32001, "Lab MCP 토큰이 필요합니다. FPC에서 발급하고 토큰 파일 권한을 600으로 설정해 주세요.");
    try {
      const headers = {
        Authorization: `Bearer ${token}`,
        "Content-Type": "application/json",
        Accept: "application/json, text/event-stream",
      };
      if (version && request.method !== "initialize") headers["MCP-Protocol-Version"] = version;
      const response = await fetch(endpoint, {
        method: "POST",
        headers,
        body: JSON.stringify(request),
        redirect: "error",
        signal: AbortSignal.timeout(120_000),
      });
      if (!hasReply) {
        await response.body?.cancel();
        return;
      }
      if (!response.ok) {
        await response.body?.cancel();
        if (response.status === 401 || response.status === 403) {
          return error(-32001, "FPC Lab 인증이 만료됐거나 권한이 없습니다. 관리자 화면에서 토큰을 다시 발급해 주세요.");
        }
        return error(-32003, `FPC Lab MCP 연결에 실패했습니다 (HTTP ${response.status}).`);
      }

      let reply;
      try {
        reply = await response.json();
      } catch {
        return error(-32004, "FPC Lab MCP 응답이 JSON 형식이 아닙니다.");
      }
      if (reply?.jsonrpc !== "2.0" || reply.id !== request.id || !("result" in reply || "error" in reply)) {
        return error(-32004, "FPC Lab MCP 응답이 요청과 일치하지 않습니다.");
      }
      if (request.method === "initialize" && typeof reply.result?.protocolVersion === "string") {
        version = reply.result.protocolVersion;
      }
      respond(reply);
    } catch {
      error(-32002, "FPC Lab MCP 서버에 연결하지 못했습니다.");
    }
  }

  const input = createInterface({ input: process.stdin, crlfDelay: Infinity });
  input.on("line", (line) => {
    if (!line.trim()) return;
    let request;
    try {
      request = JSON.parse(line);
    } catch {
      return fail(null, -32700, "JSON-RPC 요청을 해석할 수 없습니다.");
    }
    if (request?.jsonrpc !== "2.0" || typeof request.method !== "string") {
      return fail(request?.id ?? null, -32600, "유효한 MCP 요청을 보내 주세요.");
    }
    void forward(request);
  });
}

try {
  start(getEndpoint(process.env.FPC_XFP_LAB_MCP_URL || DEFAULT_URL));
} catch {
  process.stderr.write("[fpc_xfp_lab] FPC_XFP_LAB_MCP_URL에는 HTTPS 또는 로컬 개발 주소를 입력해 주세요.\n");
  process.exitCode = 1;
}
