import base64
import hashlib
import hmac
import json
import time

import httpx
import pytest

from salesbot.freight import desk
from salesbot.tools import ToolError, execute_action, quo

from .test_freight import add, clock, ready, sent  # noqa: F401
from .test_webapp import make_client

KEY = "whsec_" + base64.b64encode(b"a signing secret").decode()


class Quo:
    """Stands in for api.quo.com."""

    def __init__(self):
        self.numbers = [{"id": "PN1", "name": "Sales", "phoneNumber": "+14045550000"}]
        self.hooks, self.messages, self.refuse = [], [], None

    def __call__(self, request):
        assert request.headers["authorization"] == "k" and request.headers["quo-api-version"] == "2026-03-30"
        if self.refuse:
            return httpx.Response(self.refuse[0], json={"title": self.refuse[1], "message": "why"})
        call = (request.method, request.url.path)
        body = json.loads(request.content) if request.content else {}
        if call == ("GET", "/phone-numbers"):
            return httpx.Response(200, json={"data": self.numbers, "nextCursor": None})
        if call == ("POST", "/messages"):
            self.messages.append(body)
            return httpx.Response(202, json={"data": {"id": "AC1"}})
        if call == ("GET", "/webhooks"):
            return httpx.Response(200, json={"data": self.hooks})
        if call == ("POST", "/webhooks"):
            if "message.optedout" in body["events"]:
                return httpx.Response(400, json={"title": "Bad Request", "message": "events"})
            hook = body | {"id": str(len(self.hooks) + 1), "status": "enabled"}
            self.hooks.append(hook)
            return httpx.Response(201, json={"data": hook | {"key": KEY}})
        if request.method == "DELETE":
            self.hooks = [h for h in self.hooks if h["id"] != request.url.path.split("/")[-1]]
            return httpx.Response(204)
        raise AssertionError(call)


@pytest.fixture
def server(monkeypatch):
    fake, real = Quo(), httpx.AsyncClient
    monkeypatch.setattr(quo.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(fake), **kw))
    return fake


@pytest.fixture
async def linked(ready, server):  # noqa: F811
    ready.settings.quo_api_key, ready.settings.public_url = "k", "https://ops.example.com/"
    await quo.connect(ready.settings, ready.store)
    return ready


def delivery(kind, resource, context, number="d1", key=KEY, at=None):
    raw = json.dumps({"type": kind, "data": {"resource": resource, "context": context}}).encode()
    stamp = str(int(at or time.time()))
    mac = hmac.new(base64.b64decode(key[6:]), f"{number}.{stamp}.".encode() + raw, hashlib.sha256).digest()
    return {"webhook-id": number, "webhook-timestamp": stamp, "webhook-signature": f"v1,bad v1,{base64.b64encode(mac).decode()}"}, raw


def call(status="answered", direction="outgoing", duration=130):
    return {"id": "AC2", "status": status, "direction": direction, "duration": duration}


THEM = {"participants": {"external": ["+14045550100"], "workspace": ["+14045550000"]}}


async def notes(team, lead_id):
    return [(h["channel"], h["outcome"], h["note"]) for h in await desk.history(team.store, lead_id)]


async def test_texts_go_out_from_the_right_number(linked, server):
    lead = await add(linked)
    done = await execute_action(linked.settings, linked.store, "sms", {"to": "(404) 555-0100", "body": "Hi"})
    assert server.messages == [{"content": "Hi", "from": "PN1", "to": ["+14045550100"]}] and "+14045550100" in done
    assert await notes(linked, lead) == [("other", "sent", "Text: Hi")]
    server.numbers.append({"id": "PN2", "name": "Ops", "phoneNumber": "+14045550001"})
    with pytest.raises(ToolError, match="Choose the number"):
        await quo.send(linked.settings, {"to": "+14045550100", "body": "x"})
    linked.settings.quo_number = "404-555-0001"
    await quo.send(linked.settings, {"to": "+14045550100", "body": "x"})
    assert server.messages[-1]["from"] == "PN2"
    server.refuse = (402, "Not Enough Credits")
    with pytest.raises(ToolError, match="402. Not Enough Credits"):
        await quo.send(linked.settings, {"to": "+14045550100", "body": "x"})
    with pytest.raises(ToolError, match="not a phone number"):
        quo.e164("555-0100")


async def test_one_webhook_and_it_is_removed_again(linked, server):
    assert [h["url"] for h in server.hooks] == ["https://ops.example.com/hooks/quo"]
    await quo.connect(linked.settings, linked.store)
    assert [h["id"] for h in server.hooks] == ["1"]
    await quo.disconnect(linked.settings, linked.store)
    assert server.hooks == [] and not await quo.receive(linked.store, *delivery("message.received", {}, {}))


async def test_only_signed_new_deliveries_count(linked):
    lead = await add(linked)
    context = {"senderIdentifier": "+14045550100"}
    for bad in (delivery("message.received", {"text": "a"}, context, key="whsec_" + base64.b64encode(b"x").decode()),
                delivery("message.received", {"text": "a"}, context, at=time.time() - 400), ({}, b"{}")):
        assert not await quo.receive(linked.store, *bad)
    headers, raw = delivery("message.received", {"text": "a"}, context)
    assert not await quo.receive(linked.store, headers, raw + b" ")
    assert await notes(linked, lead) == []
    for _ in range(2):
        assert await quo.receive(linked.store, *delivery("message.received", {"text": "Send me a rate"}, context))
    assert await notes(linked, lead) == [("other", "replied", "Text from them: Send me a rate")]
    assert [r["lead_id"] for r in await desk.due(linked.store)] == [lead]


async def test_stop_ends_all_contact(linked):
    lead = await add(linked)
    await quo.receive(linked.store, *delivery("message.received", {"text": "Stop."}, {"senderIdentifier": "+14045550100"}))
    assert await linked.store.opted_out("404 555 0100") and (await desk.prospect(linked.store, lead))["status"] == "lost"
    await quo.receive(linked.store, *delivery("message.optedout", {"phoneNumber": "+14045550199", "optedOut": True}, {}, "d2"))
    assert await linked.store.opted_out("+14045550199")


async def test_calls_are_logged_once(linked):
    lead = await add(linked)
    await quo.receive(linked.store, *delivery("call.completed", call(), THEM))
    assert await notes(linked, lead) == [("call", "called", "Called, 2 min")]
    await desk.log(linked.store, lead, "call", "interested", "10 loads a week")
    assert await notes(linked, lead) == [("call", "interested", "10 loads a week")]
    await quo.receive(linked.store, *delivery("call.summary.completed", {"callId": "AC2", "summary": ["Ships reefers."], "nextSteps": ["Quote Atlanta."]}, THEM, "d2"))
    row = await desk.prospect(linked.store, lead)
    assert "Ships reefers. Next: Quote Atlanta." in row["notes"] and row["status"] == "qualified"
    await quo.receive(linked.store, *delivery("message.received", {"text": "ok"}, {"senderIdentifier": "+14045550100"}, "d3"))
    assert (await desk.prospect(linked.store, lead))["status"] == "qualified"


async def test_unanswered_call_moves_the_plan_once(linked):
    lead = await add(linked)
    await quo.receive(linked.store, *delivery("call.completed", call("unanswered", duration=None), THEM))
    after = await desk.prospect(linked.store, lead)
    await desk.log(linked.store, lead, "call", "voicemail", "left a message")
    assert await notes(linked, lead) == [("call", "voicemail", "left a message")]
    await quo.receive(linked.store, *delivery("call.completed", call("unanswered", duration=None), THEM, "d2"))
    again = await desk.prospect(linked.store, lead)
    assert (again["step"], again["next_due"]) == (after["step"], after["next_due"]) and len(await notes(linked, lead)) == 1


async def test_they_called_us(linked):
    lead = await add(linked)
    await quo.receive(linked.store, *delivery("call.completed", call("unanswered", "incoming", None), THEM))
    await quo.receive(linked.store, *delivery("call.voicemail.completed", {"direction": "incoming", "transcript": "Call me"}, THEM, "d2"))
    assert {n[2] for n in await notes(linked, lead)} == {"Missed call from them", "Voicemail from them: Call me"}
    stranger = {"participants": {"external": ["+12125550100"]}}
    assert await quo.receive(linked.store, *delivery("call.completed", call(), stranger, "d3"))


def test_settings_connect_quo(tmp_path, server):
    with make_client(tmp_path)[0] as client:
        client.put("/api/connections", json={"public_url": "https://ops.example.com"})
        saved = client.put("/api/connections", json={"quo_api_key": "k"}).json()
        assert saved["quo"]["ok"] and len(server.hooks) == 1
        assert client.get("/api/status").json()["quo"] is True
        headers, raw = delivery("message.received", {"text": "a"}, {"senderIdentifier": "+1"})
        assert client.post("/hooks/quo", content=raw, headers=headers).status_code == 200
        assert client.post("/hooks/quo", content=raw + b" ", headers=headers).status_code == 401
        client.put("/api/connections", json={"quo_api_key": None})
        assert server.hooks == []
