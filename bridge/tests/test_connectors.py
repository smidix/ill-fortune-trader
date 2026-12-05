"""External assistants (Grok etc.) over remote MCP: secret token, scoped tools, rules unchanged."""
import json

from tests.test_ai import _route_mcp_through, env  # noqa: F401  (fixture)
from app import main, mcp_server

KEY = "k" * 40
H = {"Authorization": f"Bearer {KEY}"}


def test_connector_lifecycle_and_scopes(env, monkeypatch):  # noqa: F811
    c, _, _ = env
    # tool calls go through the bridge's own API with the scoped token set on the thread
    def call(method, path, body=None, query=None, timeout=30):
        r = c.request(method, path, json=body, params=query, headers={"Authorization": f"Bearer {mcp_server._local.key}"})
        d = r.json()
        if r.status_code >= 400:
            raise mcp_server.ToolError(d.get("message") or d.get("detail"), d.get("error"))
        return d
    monkeypatch.setattr(mcp_server, "call", call)

    made = c.post("/ai/external", json={"label": "Grok", "trading": False}, headers=H).json()
    tok = made["token"]
    assert "hash" not in made["connector"]
    rpc = lambda m, p=None, mid=1: c.post("/mcp/remote", json={"jsonrpc": "2.0", "id": mid, "method": m, "params": p or {}},  # noqa: E731
                                          headers={**H, "X-Connector-Token": tok})
    assert rpc("initialize", {"protocolVersion": "2025-06-18"}).json()["result"]["serverInfo"]["name"] == "trader"
    names = {t["name"] for t in rpc("tools/list").json()["result"]["tools"]}
    assert "get_overview" in names and "place_order" not in names  # read-only connector
    r = rpc("tools/call", {"name": "get_price", "arguments": {"symbol": "XAUUSD"}}).json()["result"]
    assert not r["isError"] and "bid" in json.loads(r["content"][0]["text"])
    # notifications get 202, unknown token 401
    n = c.post("/mcp/remote", json={"jsonrpc": "2.0", "method": "notifications/initialized"}, headers={**H, "X-Connector-Token": tok})
    assert n.status_code == 202
    assert c.post("/mcp/remote", json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
                  headers={**H, "X-Connector-Token": "ext_wrong"}).status_code == 401
    # trading needs the connector switch AND the global "AI får handla"
    cid = made["connector"]["id"]
    c.patch(f"/ai/external/{cid}", json={"trading": True}, headers=H)
    c.put("/ai/settings", json={"allow_trading": True}, headers=H)
    assert "place_order" in {t["name"] for t in rpc("tools/list").json()["result"]["tools"]}
    # the rules still apply: an order without SL is refused by the bridge
    r = rpc("tools/call", {"name": "place_order", "arguments": {"symbol": "XAUUSD", "side": "buy", "volume": 0.01}}).json()["result"]
    assert r["isError"]
    listed = c.get("/ai/external", headers=H).json()["connectors"][0]
    assert listed["calls"] >= 2 and listed["last_used"]
    c.delete(f"/ai/external/{cid}", headers=H)
    assert rpc("ping").status_code == 401
