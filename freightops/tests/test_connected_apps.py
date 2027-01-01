import json
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from salesbot.tools import CATALOG, ToolContext, ToolError, apps

from .test_webapp import make_client

TOOLS = [{"name": "search", "description": "Search pages", "inputSchema": {"type": "object"}, "annotations": {"readOnlyHint": True}},
         {"name": "create_page", "description": "Create a page", "inputSchema": {"type": "object"}}]
SPEC = {"openapi": "3.0.0", "info": {"title": "Rates"}, "servers": [{"url": "https://rates.example.com/v1"}],
        "components": {"securitySchemes": {"k": {"type": "apiKey", "in": "header", "name": "X-Key"}},
                       "schemas": {"Load": {"type": "object", "properties": {"from": {"type": "string"}, "next": {"$ref": "#/components/schemas/Load"}}}}},
        "security": [{"k": []}],
        "paths": {"/me": {"get": {"summary": "Who am I"}},
                  "/loads/{id}": {"get": {"summary": "Get a load", "parameters": [
                      {"name": "id", "in": "path", "required": True, "schema": {"type": "string"}},
                      {"name": "X-Key", "in": "header", "schema": {"type": "string"}}]}},
                  "/loads": {"post": {"summary": "Post a load", "requestBody": {"content": {"application/json": {
                      "schema": {"$ref": "#/components/schemas/Load"}}}}}}}}


class Web:
    """An MCP server with its sign-in, a web API, the MCP registry and the API directory."""

    def __init__(self):
        self.access, self.seen, self.forms, self.tokens, self.resource = "t1", [], [], 0, "https://mcp.example.com/mcp"

    def __call__(self, request):
        url = request.url.copy_with(query=None)
        host, path = url.host, url.path
        body = request.content
        if host == "registry.modelcontextprotocol.io":
            keyed = {"name": "com.example/keyed", "title": "Keyed", "description": "", "remotes": [
                {"type": "streamable-http", "url": "https://keyed.example.com/mcp",
                 "headers": [{"name": "Authorization", "value": "Bearer {token}", "isRequired": True, "isSecret": True}]}]}
            if "versions" in path:
                return httpx.Response(200, json={"server": keyed})
            local = {"name": "com.example/local", "packages": [{}]}
            return httpx.Response(200, json={"servers": [{"server": keyed}, {"server": local}]})
        if host == "api.apis.guru":
            return httpx.Response(200, json={"rates.example.com": {"preferred": "1", "versions": {"1": {
                "info": {"title": "Rates", "description": "Freight <b>rates</b>"}, "swaggerUrl": "https://rates.example.com/spec.json"}}}})
        if host == "rates.example.com":
            if path == "/spec.json":
                return httpx.Response(200, json=SPEC)
            self.seen.append((request.method, str(request.url), request.headers.get("x-key"), body.decode()))
            return httpx.Response(200 if request.headers.get("x-key") == "good" else 401, json={"ok": True})
        if path.startswith("/.well-known/oauth-protected-resource"):
            return httpx.Response(200, json={"resource": self.resource, "authorization_servers": ["https://auth.example.com/t"]})
        if path == "/.well-known/oauth-authorization-server/t":
            return httpx.Response(200, json={"issuer": "https://auth.example.com/t", "authorization_endpoint": "https://auth.example.com/go",
                                             "token_endpoint": "https://auth.example.com/token", "registration_endpoint": "https://auth.example.com/reg",
                                             "token_endpoint_auth_methods_supported": ["none"]})
        if path == "/reg":
            return httpx.Response(201, json={"client_id": "c1"})
        if path == "/token":
            self.tokens += 1
            self.forms.append({k: v[0] for k, v in parse_qs(body.decode()).items()})
            return httpx.Response(200, json={"access_token": self.access, "refresh_token": "r1", "expires_in": 3600})
        if path == "/mcp":
            if request.headers.get("authorization") != f"Bearer {self.access}":
                return httpx.Response(401, headers={"www-authenticate": 'Bearer scope="read"'})
            ask = json.loads(body)
            if "id" not in ask:
                return httpx.Response(202)
            result = {"initialize": {"protocolVersion": "2025-06-18"}, "tools/list": {"tools": TOOLS}}.get(ask["method"])
            if ask["method"] == "tools/call":
                assert request.headers["mcp-session-id"] == "s1"
                self.seen.append(ask["params"])
                result = {"content": [{"type": "text", "text": "found it"}]}
            answer = json.dumps({"jsonrpc": "2.0", "id": ask["id"], "result": result})
            return httpx.Response(200, headers={"content-type": "text/event-stream", "mcp-session-id": "s1"},
                                  text=f'data: {{"jsonrpc":"2.0","method":"notifications/message"}}\n\nevent: message\ndata: {answer}\n\n')
        return httpx.Response(404)


@pytest.fixture
def web(monkeypatch):
    fake, real = Web(), httpx.AsyncClient
    monkeypatch.setattr(apps.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(fake), **kw))

    async def public(url):
        if "internal" in url:
            raise ToolError("Refusing to fetch a private or internal address.")

    monkeypatch.setattr(apps, "_check_public_url", public)
    monkeypatch.setitem(apps.OFFICIAL, "demo", ("Demo", "https://mcp.example.com/mcp", "Pages"))
    return fake


CALLBACK = "https://ops.example.com/connect/app/callback"


async def connect(team, kind, ref, **values):
    return await apps.connect(team.settings, team.store, kind, ref, values, CALLBACK)


async def sign_in(team):
    page = (await connect(team, "official", "demo"))["authorize"]
    state = parse_qs(urlsplit(page).query)["state"][0]
    await apps.finish_sign_in(team.store, state, "code1", "https://auth.example.com/t")
    return state


def use(team, name, **args):
    return CATALOG[name].handler(args, ToolContext(team.settings, team.store, "manager"))


async def test_search_covers_every_source(team, web):
    found = (await apps.search(team.settings, "rates"))["results"]
    assert [(r["kind"], r["title"]) for r in found] == [("mcp", "Keyed"), ("api", "Rates")] and found[1]["about"] == "Freight rates"
    assert (await apps.search(team.settings, "demo"))["results"][0]["kind"] == "official"
    assert (await apps.search(team.settings, "https://x.example.com/mcp"))["results"][0]["kind"] == "url"


async def test_sign_in_then_read_and_ask_before_changing(team, web):
    state = await sign_in(team)
    assert web.forms[0]["resource"] == "https://mcp.example.com/mcp" and web.forms[0]["code_verifier"]
    with pytest.raises(ToolError, match="no longer open"):
        await apps.finish_sign_in(team.store, state, "code1")
    assert await apps.listed(team.store) == [{"id": "demo", "title": "Demo", "host": "mcp.example.com", "kind": "mcp", "tools": 2}]
    best = json.loads(await use(team, "apps_find", query="search pages"))["best_matches"][0]
    assert (best["app"], best["tool"], best["asks_owner_first"]) == ("demo", "search", False)
    assert "found it" in await use(team, "apps_use", app="demo", tool="search", arguments='{"q": 1}')
    assert "approval" in await use(team, "apps_use", app="demo", tool="create_page", arguments='{"title": "x"}')
    assert len(web.seen) == 1
    assert "found it" in await team.approve((await team.store.list_pending())[0]["id"])
    assert web.seen[-1] == {"name": "create_page", "arguments": {"title": "x"}}


async def test_expired_sign_in_is_renewed(team, web):
    await sign_in(team)
    web.access = "t2"
    assert "found it" in await use(team, "apps_use", app="demo", tool="search")
    assert web.forms[-1]["grant_type"] == "refresh_token" and web.tokens == 2


async def test_wrong_sign_in_pages_are_refused(team, web):
    page = (await connect(team, "official", "demo"))["authorize"]
    state = parse_qs(urlsplit(page).query)["state"][0]
    with pytest.raises(ToolError, match="different sign-in page"):
        await apps.finish_sign_in(team.store, state, "code1", "https://evil.example.com")
    web.resource = "https://other.example.org/mcp"
    with pytest.raises(ToolError, match="different site"):
        await connect(team, "official", "demo")
    with pytest.raises(ToolError, match="private"):
        await connect(team, "url", "https://internal/mcp")
    with pytest.raises(ToolError, match="secure https"):
        await connect(team, "url", "http://mcp.example.com/mcp")
    assert web.tokens == 0 and await apps.saved(team.store) == []


async def test_server_with_a_key(team, web):
    assert [n["name"] for n in (await connect(team, "mcp", "com.example/keyed"))["needs"]] == ["Authorization"]
    with pytest.raises(ToolError, match="did not accept the key"):
        await connect(team, "mcp", "com.example/keyed", Authorization="bad")
    assert (await connect(team, "mcp", "com.example/keyed", Authorization="t1"))["tools"] == 2


async def test_web_api(team, web):
    asked = await connect(team, "api", "rates.example.com")
    assert asked["needs"][0]["name"] == "k" and "rates.example.com" in asked["note"]
    with pytest.raises(ToolError, match="did not accept the key"):
        await connect(team, "api", "rates.example.com", k="bad")
    assert await connect(team, "url", "https://rates.example.com/spec.json", k="good") == {"connected": "Rates", "tools": 3}
    app = (await apps.saved(team.store))[0]["id"]
    await use(team, "apps_use", app=app, tool="GET /loads/{id}", arguments='{"id": "../me?x=1", "X-Key": "other"}')
    assert web.seen[-1][:3] == ("GET", "https://rates.example.com/v1/loads/..%2Fme%3Fx%3D1", "good")
    with pytest.raises(ToolError, match="Missing"):
        await use(team, "apps_use", app=app, tool="GET /loads/{id}")
    await use(team, "apps_use", app=app, tool="POST /loads", arguments='{"body": {"from": "Atlanta"}}')
    await team.approve((await team.store.list_pending())[0]["id"])
    assert web.seen[-1] == ("POST", "https://rates.example.com/v1/loads", "good", '{"from":"Atlanta"}')
    await apps.remove(team.store, app)
    assert "No apps" in await use(team, "apps_find", query="x")


def test_routes_never_show_keys(tmp_path, web):
    with make_client(tmp_path)[0] as client:
        page = client.post("/api/connected", json={"kind": "official", "ref": "demo"}).json()["authorize"]
        state = parse_qs(urlsplit(page).query)["state"][0]
        done = client.get(f"/connect/app/callback?state={state}&code=c&iss=https://auth.example.com/t", follow_redirects=False)
        assert done.headers["location"] == "/?connect=app-ok"
        got = client.get("/api/connected")
        assert got.json()["apps"][0]["title"] == "Demo" and "t1" not in got.text
        assert client.get("/api/status").json()["apps"] == ["Demo"]
        assert client.get("/connect/app/callback?state=x&code=c", follow_redirects=False).headers["location"] == "/?connect=app-failed"
        assert client.delete("/api/connected/demo").json()["apps"] == []
