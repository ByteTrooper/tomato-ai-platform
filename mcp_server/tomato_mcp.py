"""A small MCP server over the Tomato gateway.

Speaks the Model Context Protocol over stdio: newline-delimited JSON-RPC 2.0.
No SDK and no dependencies, because the point of the bonus item is that a client
can ask the platform questions in plain language:

    "which team spent the most yesterday?"
    "ask the gateway what a circuit breaker does"
    "show me the last eval report"

Tools exposed:
  list_models    the routes the gateway will accept
  ask_gateway    one completion through the gateway, so the MCP client uses the
                 same budgets, guardrails and traces as any other caller
  team_spend     this team's spend, tokens and providers for the last 24 hours
  eval_report    the audited report for one eval run

Run it:
  TOMATO_BASE_URL=https://tomato-ai-platform.onrender.com TOMATO_API_KEY=tmt_... \\
    python mcp_server/tomato_mcp.py
Self test, no network and no key:
  python mcp_server/tomato_mcp.py --selftest
"""
import json
import os
import sys
import urllib.error
import urllib.request

PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "tomato-gateway", "version": "1.0.0"}

BASE_URL = os.getenv("TOMATO_BASE_URL", "https://tomato-ai-platform.onrender.com").rstrip("/")
API_KEY = os.getenv("TOMATO_API_KEY", "")

TOOLS = [
    {
        "name": "list_models",
        "description": "List the models and routes this gateway accepts.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "ask_gateway",
        "description": "Send one prompt through the Tomato gateway. The answer comes back with the "
                       "provider that served it, the cost in rupees and the request id, and the call "
                       "is traced and budgeted like any other.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "prompt": {"type": "string", "description": "What to ask."},
                "model": {"type": "string", "description": "Model or 'auto'. Default auto."},
                "max_tokens": {"type": "integer", "description": "Cap on the reply length."},
            },
            "required": ["prompt"],
            "additionalProperties": False,
        },
    },
    {
        "name": "team_spend",
        "description": "Spend, tokens and request counts for this team over the last 24 hours, "
                       "with a per-provider breakdown.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "eval_report",
        "description": "The audited report for one eval run. Refuses with 409 if any number in the "
                       "run cannot be traced back to the code that computed it.",
        "inputSchema": {
            "type": "object",
            "properties": {"run_id": {"type": "string", "description": "The eval run id."}},
            "required": ["run_id"],
            "additionalProperties": False,
        },
    },
]


class GatewayError(Exception):
    pass


def _http(method, path, payload=None):
    """The only place that talks to the network, so the self test can replace it."""
    if not API_KEY:
        raise GatewayError("TOMATO_API_KEY is not set")
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(BASE_URL + path, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    req.add_header("Authorization", "Bearer " + API_KEY)
    try:
        with urllib.request.urlopen(req, timeout=90) as r:
            return json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")
        raise GatewayError("gateway answered %s: %s" % (exc.code, body[:400])) from exc
    except urllib.error.URLError as exc:
        raise GatewayError("cannot reach the gateway: %s" % exc) from exc


def call_tool(name, arguments):
    arguments = arguments or {}
    if name == "list_models":
        return _http("GET", "/v1/models")
    if name == "ask_gateway":
        prompt = (arguments.get("prompt") or "").strip()
        if not prompt:
            raise GatewayError("prompt is required")
        payload = {"model": arguments.get("model") or "auto",
                   "messages": [{"role": "user", "content": prompt}]}
        if arguments.get("max_tokens"):
            payload["max_tokens"] = int(arguments["max_tokens"])
        reply = _http("POST", "/v1/chat/completions", payload)
        content = (((reply.get("choices") or [{}])[0].get("message") or {}).get("content")) or ""
        meta = reply.get("x_tomato") or {}
        return {"answer": content, "provider": meta.get("provider"), "model": meta.get("model"),
                "cost_inr": meta.get("cost_inr"), "request_id": meta.get("request_id"),
                "cache": meta.get("cache")}
    if name == "team_spend":
        return _http("GET", "/v1/dashboard")
    if name == "eval_report":
        run_id = (arguments.get("run_id") or "").strip()
        if not run_id:
            raise GatewayError("run_id is required")
        return _http("GET", "/v1/evals/runs/" + run_id + "/report")
    raise GatewayError("unknown tool: %s" % name)


def handle(message):
    """One JSON-RPC message in, one response out (or None for notifications)."""
    method = message.get("method")
    msg_id = message.get("id")
    if method == "initialize":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": SERVER_INFO}}
    if method == "notifications/initialized":
        return None
    if method == "ping":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {"tools": TOOLS}}
    if method == "tools/call":
        params = message.get("params") or {}
        name = params.get("name")
        try:
            result = call_tool(name, params.get("arguments"))
        except GatewayError as exc:
            return {"jsonrpc": "2.0", "id": msg_id, "result": {
                "content": [{"type": "text", "text": str(exc)}], "isError": True}}
        return {"jsonrpc": "2.0", "id": msg_id, "result": {
            "content": [{"type": "text", "text": json.dumps(result, indent=2)}], "isError": False}}
    return {"jsonrpc": "2.0", "id": msg_id,
            "error": {"code": -32601, "message": "method not found: %s" % method}}


def serve(stdin=sys.stdin, stdout=sys.stdout):
    for line in stdin:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except json.JSONDecodeError:
            stdout.write(json.dumps({"jsonrpc": "2.0", "id": None,
                                     "error": {"code": -32700, "message": "parse error"}}) + "\n")
            stdout.flush()
            continue
        response = handle(message)
        if response is not None:
            stdout.write(json.dumps(response) + "\n")
            stdout.flush()


def selftest():
    """Exercise the protocol without a network or a key."""
    global _http
    replies = {
        "/v1/models": {"data": [{"id": "auto"}, {"id": "openai/gpt-oss-120b"}]},
        "/v1/chat/completions": {"choices": [{"message": {"content": "A gateway routes and guards."}}],
                                 "x_tomato": {"provider": "groq", "model": "openai/gpt-oss-120b",
                                              "cost_inr": 0.001, "request_id": "req_test", "cache": "miss"}},
        "/v1/dashboard": {"requests": 3, "spend_inr": 0.01},
    }
    calls = []

    def fake_http(method, path, payload=None):
        calls.append((method, path))
        for key, value in replies.items():
            if path.startswith(key):
                return value
        raise GatewayError("no stub for %s" % path)

    _http = fake_http
    init = handle({"jsonrpc": "2.0", "id": 1, "method": "initialize"})
    assert init["result"]["protocolVersion"] == PROTOCOL_VERSION, init
    tools = handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})["result"]["tools"]
    assert {t["name"] for t in tools} == {"list_models", "ask_gateway", "team_spend", "eval_report"}
    listing = handle({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                      "params": {"name": "list_models", "arguments": {}}})
    assert not listing["result"]["isError"], listing
    assert "auto" in listing["result"]["content"][0]["text"]
    asked = handle({"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                    "params": {"name": "ask_gateway", "arguments": {"prompt": "what is a gateway"}}})
    assert "groq" in asked["result"]["content"][0]["text"], asked
    missing = handle({"jsonrpc": "2.0", "id": 5, "method": "tools/call",
                      "params": {"name": "ask_gateway", "arguments": {}}})
    assert missing["result"]["isError"], missing
    unknown = handle({"jsonrpc": "2.0", "id": 6, "method": "tools/call",
                      "params": {"name": "nope", "arguments": {}}})
    assert unknown["result"]["isError"], unknown
    bad_method = handle({"jsonrpc": "2.0", "id": 7, "method": "resources/list"})
    assert bad_method["error"]["code"] == -32601, bad_method
    print("selftest ok:", len(calls), "gateway calls,", len(tools), "tools")
    return 0


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        raise SystemExit(selftest())
    serve()
