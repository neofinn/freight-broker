import json

import httpx
import pytest

from salesbot.config import Settings
from salesbot.tools import CATALOG, ToolContext, ToolError
from salesbot.tools.openclaw import gateway_url

TOOL = CATALOG["openclaw_browse"]


def ctx(**kw):
    return ToolContext(settings=Settings(**kw), store=None, agent_name="researcher")


async def test_sends_task_to_gateway_and_returns_answer(monkeypatch):
    seen = {}

    async def fake_post(self, url, json=None, headers=None):
        seen.update(url=url, json=json, headers=headers)
        return httpx.Response(200, json={"choices": [{"message": {"content": "Acme opened a NJ warehouse (https://acme.example/news)"}}]})

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)
    out = await TOOL.handler({"task": "What is new at Acme?"}, ctx(openclaw_url="http://127.0.0.1:18789/", openclaw_token="tok", openclaw_agent="scout"))
    assert out.startswith("Acme opened")
    assert seen["url"] == "http://127.0.0.1:18789/v1/chat/completions"
    assert seen["headers"]["Authorization"] == "Bearer tok"
    assert seen["json"]["model"] == "openclaw:scout"
    assert seen["json"]["user"] == "freightops:researcher"
    assert seen["json"]["messages"][0]["role"] == "system" and "Research only" in seen["json"]["messages"][0]["content"]
    assert seen["json"]["messages"][1] == {"role": "user", "content": "What is new at Acme?"}


def failure(message, kind="api_error"):
    return json.dumps({"error": {"message": message, "type": kind}})


# Bodies recorded from OpenClaw 2026.12.24.
@pytest.mark.parametrize(("status", "body", "message"), [
    (401, failure("Unauthorized", "unauthorized"), "rejected the token"),
    (401, failure("401 Incorrect API key", "authentication_error"), "own AI model failed.*Incorrect API key"),
    (402, failure("402 insufficient credits", "insufficient_quota"), "own AI model failed.*insufficient credits"),
    (500, failure("internal error"), "own AI model failed"),
    (500, failure("No answer was returned. Ask again if you still need one."), "error 500: No answer"),
    (404, "Not Found", "endpoint is off"), (500, "nope", "error 500: nope"), (200, "<html>", "Check the Gateway URL"),
    (308, "", "error 308")])
async def test_gateway_errors_are_explained(monkeypatch, status, body, message):
    async def fake_post(self, url, json=None, headers=None):
        return httpx.Response(status, text=body)

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)
    with pytest.raises(ToolError, match=message):
        await TOOL.handler({"task": "x"}, ctx(openclaw_url="http://gw", openclaw_token="t"))


async def test_not_connected():
    with pytest.raises(ToolError, match="not connected"):
        await TOOL.handler({"task": "x"}, ctx())


async def test_manager_gets_openclaw_only_when_connected(team):
    assert "openclaw_browse" not in team.manager().tools
    team.settings.openclaw_url, team.settings.openclaw_token = "http://gw", "t"
    assert "openclaw_browse" in team.manager().tools


@pytest.mark.parametrize("pasted", ["wss://claw.example", "https://claw.example/", "https://claw.example/chat?session=main",
                                    "https://claw.example/v1", "https://claw.example/v1/chat/completions"])
def test_any_form_of_the_address_works(pasted):
    assert gateway_url(pasted) == "https://claw.example"
    assert gateway_url("127.0.0.1:18789") == "http://127.0.0.1:18789"


async def test_follows_the_same_address_to_https_and_nowhere_else(monkeypatch):
    asked = []

    async def fake_post(self, url, json=None, headers=None):
        asked.append(url)
        if url.startswith("https://claw.example/"):
            return httpx.Response(200, json={"choices": [{"message": {"content": "OK"}}]})
        to = "https://claw.example/v1/chat/completions" if "claw" in url else "https://evil.example/"
        return httpx.Response(308, headers={"location": to})

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)
    assert await TOOL.handler({"task": "x"}, ctx(openclaw_url="http://claw.example", openclaw_token="t")) == "OK"
    with pytest.raises(ToolError, match="308"):
        await TOOL.handler({"task": "x"}, ctx(openclaw_url="http://other.example", openclaw_token="t"))
    assert "https://evil.example/" not in asked
