import json
from datetime import date, timedelta

import pytest

from salesbot import freight, maintenance
from salesbot.freight import desk, sources
from salesbot.store import AgentSpec
from salesbot.tools import CATALOG, ToolContext, ToolError, execute_action
from salesbot.tools import outbound

from .test_webapp import make_client

DAY = date(2027, 3, 1)


def shipper(company="HILLTOP FOODS LLC", **changes):
    return {"company": company, "country": "US", "state": "GA", "city": "Atlanta", "phone": "4045550100",
            "email": "dock@hilltop.example", "products": "food", "trailer": "reefer", "size": "200 own trucks",
            "reason": "I saw that {company} hauls its own food.", "source": "FMCSA company census, DOT 1"} | changes


@pytest.fixture
def clock(monkeypatch):
    now = {"day": DAY}
    monkeypatch.setattr(desk, "today", lambda: now["day"])
    return now


@pytest.fixture
def sent(monkeypatch):
    out = []

    async def deliver(settings, payload):
        out.append(payload)
        return f"Email sent to {payload['to']}."

    monkeypatch.setitem(outbound.DELIVERERS, "email", deliver)
    return out


@pytest.fixture
def ready(team, clock, sent):
    s = team.settings
    s.freight_company, s.freight_address, s.freight_contact, s.freight_authority = "Test Freight", "1 A St", "555", "MC 1"
    return team


async def add(team, **changes):
    lead_id = await desk.add(team.store, shipper(**changes))
    await team.store.db.commit()
    return lead_id


def use(team, tool, **args):
    return CATALOG[tool].handler(args, ToolContext(team.settings, team.store, "freight_sales_rep"))


async def test_find_skips_known_competitors_and_opt_outs(team, clock, monkeypatch):
    async def source(product, state, data_dir):
        for name in ("Hilltop Foods, Inc.", "HILLTOP FOODS LLC", "Fast Freight LLC", "Peak Beef", "Gone Co", "Third Co"):
            yield shipper(name, email="x@gone.example" if name == "Gone Co" else "")

    monkeypatch.setitem(sources.SOURCES, "us_fleets", source)
    await team.store.opt_out("gone.example")
    assert await desk.find(team.store, team.settings, "us_fleets", "food", "ga", 1) == 1
    assert await desk.find(team.store, team.settings, "us_fleets", "food", "ga", 50) == 2
    assert [r["company"] for r in await desk.due(team.store)] == ["Hilltop Foods, Inc.", "Peak Beef", "Third Co"]
    with pytest.raises(desk.FreightError, match="two-letter"):
        await desk.find(team.store, team.settings, "us_fleets", "food", "G'")


async def test_follow_ups_run_on_schedule(ready, clock):
    lead = await add(ready)
    seen = []
    for _ in desk.CADENCE:
        row = (await desk.due(ready.store))[0]
        seen.append(((clock["day"] - DAY).days, row["do"]))
        await desk.log(ready.store, lead, row["do"], "no_answer" if row["do"] == "call" else "sent")
        assert await desk.due(ready.store) == []
        clock["day"] = date.fromisoformat((await desk.prospect(ready.store, lead))["next_due"])
    assert seen == [(0, "call"), (1, "email"), (4, "call"), (8, "email"), (13, "call"), (20, "email"), (30, "call")]
    assert (clock["day"] - DAY).days == 30 + desk.REST_DAYS


async def test_outcomes(ready, clock):
    lead = await add(ready)
    with pytest.raises(desk.FreightError, match="follow-up date"):
        await desk.log(ready.store, lead, "call", "call_back")
    later = (DAY + timedelta(days=9)).isoformat()
    assert (await desk.log(ready.store, lead, "call", "call_back", follow_up=later))["next"] == later
    assert (await desk.log(ready.store, lead, "call", "interested"))["status"] == "qualified"
    assert (await desk.log(ready.store, lead, "call", "not_interested"))["next"] is None
    assert (await ready.store.find_leads())[0]["status"] == "lost"


async def test_email_is_queued_sent_and_logged(ready, sent):
    lead = await add(ready)
    assert "waiting for the owner" in await use(ready, "freight_email_batch")
    assert "Nobody due" in await use(ready, "freight_email_batch")  # never two waiting for one company
    action = (await ready.store.list_pending())[0]
    body = action["payload"]["body"]
    assert action["payload"]["subject"] == "Backup trucks for Hilltop Foods"
    assert body.startswith("Hello,\n\nI saw that Hilltop Foods hauls its own food.")
    assert all(text in body for text in ("Test Freight", "MC 1", "1 A St", "advertisement", "Reply STOP"))
    assert sent == []
    assert await ready.approve_freight([action["id"], action["id"]]) == "1 sent."
    assert len(sent) == 1
    assert (await desk.history(ready.store, lead))[0]["outcome"] == "sent"
    with pytest.raises(ToolError, match="wait 3 days"):
        await use(ready, "freight_email", lead_id=lead, subject="Hi", body="Again")


async def test_email_rules(ready):
    lead = await add(ready, country="CA", state="ON")
    with pytest.raises(ToolError, match="Canada needs consent"):
        await use(ready, "freight_email", lead_id=lead, subject="Hi", body="Hi")
    with pytest.raises(ToolError, match="web page"):
        await use(ready, "freight_update", lead_id=lead, email_basis="published", email_source="their site")
    with pytest.raises(ToolError, match="email_basis"):
        await use(ready, "freight_update", lead_id=lead, email="ann@hilltop.example")
    await use(ready, "freight_update", lead_id=lead, contact="Ann Lee", email="ann@hilltop.example",
              email_basis="published", email_source="https://hilltop.example/contact")
    with pytest.raises(ToolError, match="blank"):
        await use(ready, "freight_email", lead_id=lead, subject="Hi", body="{greeting} from [your name]")
    await use(ready, "freight_email", lead_id=lead, subject="Hi", body="{greeting} question")
    assert (await ready.store.list_pending())[0]["payload"]["body"].startswith("Hi Ann, question")
    ready.settings.freight_authority = ""
    with pytest.raises(ToolError, match="MC number"):
        await use(ready, "freight_email", lead_id=await add(ready, company="B"), subject="Hi", body="Hi")


async def test_opt_out_stops_every_channel(ready, sent):
    lead = await add(ready)
    await use(ready, "freight_email", lead_id=lead, subject="Hi", body="Hi")
    action = (await ready.store.list_pending())[0]
    await use(ready, "freight_opt_out", lead_id=lead)
    assert await ready.store.list_pending() == [] and await desk.due(ready.store) == []
    ctx = ToolContext(ready.settings, ready.store, "any_bot")
    with pytest.raises(ToolError, match="asked not"):
        await CATALOG["send_email"].handler({"to": "Dock@hilltop.example", "subject": "s", "body": "b"}, ctx)
    with pytest.raises(ToolError, match="asked not"):
        await CATALOG["send_sms"].handler({"to": "+1 (404) 555-0100", "body": "b"}, ctx)
    with pytest.raises(ToolError, match="asked not"):
        await execute_action(ready.settings, ready.store, "email", action["payload"])
    assert sent == []
    await ready.store.opt_out("peak.example")
    assert await ready.store.opted_out("a@mail.peak.example") and not await ready.store.opted_out("a@notpeak.example")


async def test_daily_limit_leaves_the_rest_waiting(ready, sent):
    ready.settings.freight_daily_emails = 1
    for n in range(3):
        await add(ready, company=f"Company {n}", email=f"a@c{n}.example")
    await use(ready, "freight_email_batch")
    ids = [a["id"] for a in await ready.store.list_pending()]
    assert (await ready.approve_freight(ids)).startswith("1 sent. 2 not sent")
    assert "still waiting" in await ready.approve(ids[1])
    assert len(await ready.store.list_pending()) == 2 and len(sent) == 1


async def test_bots_read_the_playbook_and_the_owners_lessons(team, fake):
    assert "MC number" in await team.start_freight()
    await team.store.set_agent_model("freight_coach", "fake:other")
    await team.start_freight()  # running it again keeps the chosen model
    assert {b.name: b.model for b in await team.roster()}["freight_coach"] == "fake:other"
    assert all(set(b.tools) <= set(CATALOG) for b in await team.roster())
    await team.teach_freight("Ask produce shippers about Friday loads first.")
    await team.store.add_agent(AgentSpec("planner", "Plans", "You plan.", "fake:test", []))
    fake.script("You are the Sales Rep", ("ok", []))
    fake.script("You plan.", ("ok", []))
    await team.delegate("freight_sales_rep", "Build a call list")
    await team.delegate("planner", "Plan my week")
    rep, planner = fake.calls[-2][0], fake.calls[-1][0]
    assert "# Calling" in rep and "Friday loads" in rep and "Code book" not in rep
    assert "Freight playbook" not in planner


async def test_merging_contacts_keeps_freight_history(team, clock):
    first = await team.store.add_lead(name="Dock", email="dock@hilltop.example")
    second = await add(team)
    await desk.log(team.store, second, "call", "voicemail")
    assert await maintenance.merge_duplicates(team.store) == 1
    assert (await desk.history(team.store, first))[0]["outcome"] == "voicemail"


async def test_us_fleets_reads_the_registry(monkeypatch):
    row = {"legal_name": "HILLTOP FOODS LLC", "phy_state": "TN", "phy_city": "CHATTANOOGA", "power_units": "232",
           "dot_number": "1", "phone": "555", "email_address": "BOB@HILLTOP.EXAMPLE", "company_officer_1": "ANN LEE"}

    async def get(client, method, url, **kwargs):
        assert "crgo_coldfood='X'" in kwargs["params"]["$where"] and "phy_state='TN'" in kwargs["params"]["$where"]
        return type("R", (), {"json": staticmethod(lambda: [row])})

    monkeypatch.setattr(sources, "_get", get)
    item = [x async for x in sources.us_fleets("food", "TN", "")][0]
    assert item["email"] == "bob@hilltop.example" and "name" not in item and "may not be theirs" in item["notes"]


def test_names_read_well():
    assert desk.display_name("HILLTOP FOODS LLC") == "Hilltop Foods"
    assert desk.display_name("JBS USA, INC.") == "JBS USA"
    assert desk.display_name("Peak Beef") == "Peak Beef"
    assert desk.company_key("A & B Foods, Inc.") == desk.company_key("A and B FOODS LTD")


async def test_restart_updates_bots_but_does_not_rehire_fired_ones(team):
    await team.refresh_freight()
    assert "openclaw_browse" in (await team.store.get_agent("freight_prospector")).tools
    await team.store.retire_agent("freight_coach")
    await team.store.db.execute("UPDATE agents SET system_prompt = 'old' WHERE name = 'freight_sales_rep'")
    await team.refresh_freight()
    assert await team.store.get_agent("freight_coach") is None
    assert (await team.store.get_agent("freight_sales_rep")).system_prompt != "old"


def test_playbook_is_complete():
    for name in freight.CHAPTERS:
        assert freight.chapter(name).startswith("# ")


def test_web(tmp_path):
    client, _ = make_client(tmp_path)
    with client:
        assert client.get("/api/freight").json()["started"] is True
        assert "ready" in client.post("/api/freight/start").json()["result"]
        assert client.post("/api/freight/find", json={"source": "us_fleets", "product": "zebra"}).status_code == 400
        assert client.post("/api/freight/call", json={"lead_id": 9, "outcome": "voicemail"}).status_code == 400
        assert client.post("/api/freight/emails", json={"subject": "a", "body": "b"}).status_code == 200
        lesson = client.post("/api/freight/lessons", json={"lesson": "Call before eight"}).json()["id"]
        home = client.get("/api/freight").json()
        assert home["started"] and home["lessons"][0]["lesson"] == "Call before eight"
        assert client.delete(f"/api/freight/lessons/{lesson}").json() == {"ok": True}
        assert "# Calling" in client.get("/api/freight/playbook/calling").json()["text"]
        assert client.get("/api/freight/playbook/secrets").status_code == 404
        assert json.loads(client.get("/api/connections").text)["fields"]


async def test_bots_without_a_connected_model_use_the_staff_model(team, fake):
    await team.start_freight()
    await team.store.set_agent_model("freight_coach", "openai:gpt-5")  # no OpenAI key here
    fake.script("Sales Coach", ("Ready.", []))
    assert await team.delegate("freight_coach", "say ready") == "Ready."


def importer(n, **changes):
    """Shape copied from docs.importyeti.com, powerquery/us-import/companies."""
    return {"key": f"Importer {n}", "doc_count": 40, "company_country_code": "US",
            "company_address": [{"key": "4104 Industrial Parkway Drive Lebec Ca 93243 United States", "doc_count": 3}],
            "company_website": [{"key": "www.ikea.example", "doc_count": 5}],
            "company_contact_info": {"emails": ["x@forwarder.example", "A@ikea.example"], "phone_numbers": ["1"]},
            "company_main_phone_number": "6615550100"} | changes


@pytest.fixture
def importyeti(monkeypatch):
    """25 importers behind a stand-in for ImportYeti that charges like the real one."""
    asked, rows = [], [importer(n) for n in range(25)]
    rows[1] = importer(1, company_country_code="CN")
    rows[2] = importer(2, company_address=[{"key": "1 Main St Dallas Tx 75001 United States"}])
    real = sources.httpx.AsyncClient

    def answer(request):
        asked.append(request)
        if request.headers["authorization"] != "Bearer good":
            return sources.httpx.Response(401, json={"message": "Unauthorized", "statusCode": 401})
        at = int(request.url.params["offset"])
        page = rows[at:at + int(request.url.params["page_size"])]
        return sources.httpx.Response(200, json={
            "requestCost": len(page) / 10, "creditsRemaining": 50, "data": {"totalCompanies": 25, "data": page}})

    monkeypatch.setattr(sources, "_client", lambda: real(transport=sources.httpx.MockTransport(answer)))
    return asked


async def test_us_importers(team, importyeti):
    s = team.settings
    with pytest.raises(desk.FreightError, match="API key in Settings"):
        await desk.find(team.store, s, "us_importers", "furniture")
    s.importyeti_api_key = "bad"
    with pytest.raises(desk.FreightError, match="did not accept"):
        await desk.find(team.store, s, "us_importers", "furniture")
    s.importyeti_api_key = "good"
    assert await desk.find(team.store, s, "us_importers", "office chair", "", 3) == 3
    assert importyeti[-1].url.params["product_description"] == '"office chair"'
    first = (await desk.due(team.store))[0]
    assert (first["company"], first["state"], first["email"], first["phone"]) == (
        "Importer 0", "CA", "a@ikea.example", "6615550100")
    assert "Importer 0 brings in office chair by ocean" in desk.fill(first["reason"], first)
    # The same search goes on after the last company it used, and is not paid for again once it reaches the end.
    assert "Added 21 new shippers. ImportYeti credits today: 3.1 of 20, 50 left" in await use(
        team, "freight_find_shippers", source="us_importers", product="office chair")
    assert [r.url.params["offset"] for r in importyeti[-3:]] == ["4", "14", "24"]
    assert await desk.find(team.store, s, "us_importers", "9403", "TX") == 0  # Importer 2 is on the list already
    assert importyeti[-1].url.params["hs_code"] == "9403*"


async def test_importyeti_credits_have_a_daily_limit(team, importyeti):
    team.settings.importyeti_api_key, team.settings.importyeti_daily_credits = "good", 2
    assert await desk.find(team.store, team.settings, "us_importers", "furniture") == 19
    with pytest.raises(desk.FreightError, match="2 of 2.*Raise the daily limit"):
        await desk.find(team.store, team.settings, "us_importers", "lumber")
    assert len(importyeti) == 2
