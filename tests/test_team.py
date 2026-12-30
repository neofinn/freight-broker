"""Runs the real SDK against a local stand-in for the Managed Agents API."""

import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from anthropic import AsyncAnthropic
from conftest import Desk

from freight_broker import team
from freight_broker.tools import build_tools

NOW = "2027-03-01T00:00:00Z"
FORBIDDEN = {"decide", "review", "save_customer", "save_carrier", "customer_accepted", "record_payment", "mark_sent",
             "resolve_issue", "cancel", "carrier_fell_off", "save_leads", "save_contacts", "won"}


class FakeApi:
    def __init__(self):
        self.requests, self.agents, self.history = [], {}, []
        self.changed = threading.Condition()
        self.drop_first_stream = True
        api = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def reply(self, body):
                data = json.dumps(body).encode()
                self.send_response(200)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["content-length"])))
                path = self.path.split("?")[0]
                api.requests.append((path, body))
                self.reply(api.post(path, body))

            def do_GET(self):
                path = self.path.split("?")[0]
                if path.endswith("/stream"):
                    self.stream()
                elif path.endswith("/events"):
                    self.reply({"data": list(api.history), "next_page": None})
                elif "/agents/" in path:
                    self.reply(api.agents[path.split("/")[-1]])
                else:
                    self.reply({"id": "sesn_1", "type": "session", "status": "running"})

            def stream(self):
                self.send_response(200)
                self.send_header("content-type", "text/event-stream")
                self.end_headers()
                self.wfile.flush()
                if api.drop_first_stream:
                    api.drop_first_stream = False
                    return
                sent = len(api.history)
                try:
                    while True:
                        with api.changed:
                            api.changed.wait_for(lambda: len(api.history) > sent, timeout=0.2)
                            fresh, sent = api.history[sent:], len(api.history)
                        for event in fresh:
                            self.wfile.write(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n".encode())
                        self.wfile.write(b": ping\n\n")
                        self.wfile.flush()
                except OSError:
                    pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def emit(self, kind, **fields):
        with self.changed:
            event = {"id": f"sevt_{len(self.history)}", "type": kind, "processed_at": NOW, **fields}
            self.history.append(event)
            self.changed.notify_all()
        return event

    def idle(self, reason):
        extra = {"event_ids": []} if reason == "requires_action" else {}
        self.emit("session.status_idle", stop_reason={"type": reason, **extra})

    def say(self, text):
        self.emit("agent.message", content=[{"type": "text", "text": text}])

    def ask(self, text):
        event = self.emit("user.message", content=[{"type": "text", "text": text}])
        self.emit("agent.custom_tool_use", name="view_load", input={"load_id": 99}, evaluated_permission="allow")
        self.idle("requires_action")
        return event

    def post(self, path, body):
        if path.endswith("/environments"):
            return {"id": "env_1", "type": "environment"}
        if "/agents" in path:
            known = path.split("/")[-1]
            ident = known if known in self.agents else f"agent_{len(self.agents)}"
            version = self.agents.get(ident, {"version": 0})["version"] + 1
            self.agents[ident] = {"id": ident, "version": version, "name": body["name"]}
            return self.agents[ident]
        if path.endswith("/sessions"):
            self.ask(body["initial_events"][0]["content"][0]["text"])
            return {"id": "sesn_1", "type": "session", "status": "running"}
        event = body["events"][0]
        if event["type"] == "user.message":
            return {"data": [self.ask(event["content"][0]["text"])]}
        self.emit(**{"kind": event["type"]}, **{k: v for k, v in event.items() if k != "type"})
        self.say(f"Tool said: {event['content'][0]['text']}")
        self.idle("end_turn")
        return {"data": []}


@pytest.fixture
def api():
    fake = FakeApi()
    yield fake
    fake.server.shutdown()


def test_no_agent_can_commit_the_firm():
    tools = build_tools(Desk().office)
    assert not FORBIDDEN & tools.keys()
    used = {name for role in [team.LEAD, *team.SPECIALISTS.values()] for name in role["tools"]}
    assert used == tools.keys()
    for role in [team.LEAD, *team.SPECIALISTS.values()]:
        assert len(set(role["tools"])) == len(role["tools"])


def test_tool_errors_reach_the_agent():
    tools = build_tools(Desk().office)
    with pytest.raises(Exception, match="There is no load 5"):
        asyncio.run(tools["view_load"].call({"load_id": 5}))
    with pytest.raises(ValueError):
        asyncio.run(tools["view_load"].call({"load_id": "five"}))


def test_set_up_creates_once_then_updates(api, tmp_path):
    tools, path = build_tools(Desk().office), tmp_path / "team.json"

    async def go():
        async with AsyncAnthropic(api_key="test", base_url=api.url) as client:
            first = await team.set_up(client, tools, path, True)
            assert await team.set_up(client, tools, path, True) == first

    asyncio.run(go())
    assert len(api.agents) == 8
    lead = api.requests[-1][1]
    assert lead["version"] == 1
    roster = lead["multiagent"]["subagents"]["predefined_agents"]
    assert len(roster) == 7 and all(entry["version"] == 2 for entry in roster)


def test_only_the_researcher_gets_the_web():
    tools = build_tools(Desk().office)
    for key, role in {**team.SPECIALISTS, "lead": team.LEAD}.items():
        kinds = [tool["type"] for tool in team.agent_settings(role, tools, web=True)["tools"]]
        assert ("agent_toolset_20260401" in kinds) == (key == "lead_researcher")
        assert "agent_toolset_20260401" not in [t["type"] for t in team.agent_settings(role, tools)["tools"]]


def test_work_runs_tools_and_survives_a_dropped_stream(api):
    tools, ids, said = build_tools(Desk().office), {"environment_id": "env_1", "agents": {"lead": "agent_x"}}, []

    async def go():
        async with AsyncAnthropic(api_key="test", base_url=api.url) as client:
            session = await team.work(client, tools, ids, "Hello", 10, say=said.append)
            await team.work(client, tools, ids, "Hello", 10, session, say=said.append)

    asyncio.run(asyncio.wait_for(go(), 60))
    assert said == ["Tool said: There is no load 99"] * 2
    created = next(body for path, body in api.requests if path.endswith("/sessions"))
    assert created["budget"]["max_list_cost"] == {"amount": "1000", "currency": "USD"}
    results = [e for p, b in api.requests if p.endswith("/events") for e in b["events"] if "result" in e["type"]]
    assert len(results) == 2 and all(r["is_error"] for r in results)
