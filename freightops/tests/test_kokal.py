"""The built-in CRM and TMS. The full test runs the real ones: KOKAL_DIR=folder with crm/ and tms/ (npm ci done)."""

import os
import re
import socket
import time

import pytest
from fastapi.testclient import TestClient

from salesbot.agents import Team
from salesbot.config import Settings
from salesbot.freight import desk
from salesbot.kokal import ABSOLUTE, Kokal, company
from salesbot.llm import LLMGateway
from salesbot.store import Store
from salesbot.webapp import create_app

from .conftest import FakeProvider
from .test_freight import shipper

KOKAL_DIR = os.environ.get("KOKAL_DIR", "")


def free_ports(n=3):
    sockets = [socket.socket() for _ in range(n)]
    for s in sockets:
        s.bind(("127.0.0.1", 0))
    ports = tuple(s.getsockname()[1] for s in sockets)
    for s in sockets:
        s.close()
    return ports


def make(tmp_path, kokal_dir):
    settings = Settings(default_model="fake:test", data_dir=str(tmp_path), web_token="s3cret", kokal_dir=kokal_dir,
                        public_url="https://ops.example")
    gateway = LLMGateway(settings)
    gateway.register(FakeProvider())
    store = Store(":memory:")
    kokal = Kokal(settings, store, free_ports())
    return TestClient(create_app(Team(settings, store, gateway), kokal), follow_redirects=False), store, kokal


def test_without_them_nothing_changes(tmp_path):
    client, _, _ = make(tmp_path, "")
    with client:
        client.cookies.set("salesbot_token", "s3cret")
        assert client.get("/api/status").json()["manage"] is False
        assert client.get("/crm/").status_code == 404


def test_everything_but_the_public_links_needs_the_login(tmp_path, monkeypatch):
    monkeypatch.setattr(Kokal, "start", lambda self: None)
    client, _, _ = make(tmp_path, "/nowhere")
    token = "a" * 24
    with client:
        assert "Access token" in client.get("/crm/").text and "Access token" in client.get("/tms/").text
        for path in ("/crm/api/contacts", "/tms/api/loads", "/tms/print/invoice/1", "/tms/api/integrations/crm", "/crm/app.js",
                     f"/crm/u/{token}%2f..%2f..%2fapi/contacts", "/tms/rc/%2e%2e%2fapi%2floads"):
            assert client.get(path).status_code == 401, path
        assert client.post("/crm/api/contacts", json={}).status_code == 401
        for path in (f"/crm/t/o/{token}.gif", f"/crm/t/c/{token}?u=x", f"/crm/u/{token}", "/tms/rc/abcdefghijklmnop"):
            assert client.get(path).status_code == 503, path  # let through; nothing is running in this test


def test_addresses_move_under_the_section():
    page = b'''<script src="/app.js"></script><a href="/print/bol/1"> fetch(`/api${url}`) GET('/tms') href="#/loads" "/apiary"'''
    assert ABSOLUTE.sub(rb"\1/tms/", page) == (
        b'''<script src="/tms/app.js"></script><a href="/tms/print/bol/1"> fetch(`/tms/api${url}`) GET('/tms') href="#/loads" "/apiary"''')


async def test_canadians_without_consent_reach_the_crm_without_their_email(team):
    lead = await desk.add(team.store, shipper("MAPLE MILLS LTD", country="CA", state="ON", email="a@maple.example"))
    row = await desk.prospect(team.store, lead)
    assert company(row)["email"] == "" and "phone them" in company(row)["notes"]
    await desk.update(team.store, lead, contact="Ann Lee", email_basis="gave_it_to_us", email_source="Ann, by phone")
    sent = company(await desk.prospect(team.store, lead))
    assert sent["email"] == "a@maple.example" and sent["contact"] == "Ann Lee" and sent["location"] == "Atlanta, ON, Canada"


@pytest.mark.skipif(not KOKAL_DIR, reason="set KOKAL_DIR to run the real CRM and TMS")
def test_the_real_crm_and_tms(tmp_path):
    client, store, kokal = make(tmp_path, KOKAL_DIR)
    with client:
        client.cookies.set("salesbot_token", "s3cret")
        run = client.portal.call

        def wait(check, seconds=40):
            end = time.time() + seconds
            while time.time() < end:
                if result := check():
                    return result
                time.sleep(0.3)
            raise AssertionError("Timed out")

        wait(lambda: client.get("/crm/api/tms").status_code == 200 and client.get("/crm/api/tms").json()["connected"])
        # Both start empty, with nothing from any other Kokal.
        assert client.get("/crm/api/companies").json()["total"] == 0
        assert client.get("/tms/api/customers").json() == [] and not client.get("/tms/api/loads").json()
        for name in ("crm", "tms"):
            page = client.get(f"/{name}/").text
            assert f'src="/{name}/app.js"' in page and f'href="/{name}/styles.css"' in page
            script = client.get(f"/{name}/app.js")
            assert f"`/{name}/api${{url}}" in script.text and "javascript" in script.headers["content-type"]
            assert client.get(f"/{name}/styles.css").status_code == 200

        won = run(desk.add, store, shipper())
        stopped = run(desk.add, store, shipper("STOP CO", email="x@stop.example"))
        no_email = run(desk.add, store, shipper("NO EMAIL INC", email=""))
        run(kokal.sync)
        companies = {c["name"]: c for c in client.get("/crm/api/companies").json()["items"]}
        assert set(companies) == {"HILLTOP FOODS LLC", "STOP CO", "NO EMAIL INC"}
        assert companies["HILLTOP FOODS LLC"]["domain"] == "hilltop.example" and companies["HILLTOP FOODS LLC"]["stage"] == "lead"
        assert client.get("/tms/api/customers").json() == []

        # What someone edits in the CRM stays; the rest follows the sales desk.
        hill = companies["HILLTOP FOODS LLC"]["id"]
        client.patch(f"/crm/api/companies/{hill}", json={"phone": "999"})

        async def learned():
            await desk.update(store, won, contact="Sam Dock", lanes="Atlanta to Miami", phone="4045550111")

        run(learned)
        run(kokal.sync)
        after = client.get(f"/crm/api/companies/{hill}").json()
        assert after["phone"] == "999" and "Atlanta to Miami" in after["notes"] and after["contacts"][0]["full_name"] == "Sam Dock"

        # A win becomes an account in the CRM and a customer in the TMS.
        run(desk.log, store, won, "call", "won")
        run(kokal.sync)
        customers = wait(lambda: client.get("/tms/api/customers").json())
        assert [c["name"] for c in customers] == ["HILLTOP FOODS LLC"]
        link = wait(lambda: client.get(f"/crm/api/companies/{hill}/tms").json()["url"])
        assert re.fullmatch(r"/tms/#/customers/\d+", link)

        # A win recorded in the CRM closes the prospect here.
        client.post(f"/crm/api/companies/{companies['NO EMAIL INC']['id']}/convert", json={})
        run(kokal.sync)
        assert run(desk.prospect, store, no_email)["status"] == "won"

        # Opting out works in both directions.
        async def stop():
            await desk.opt_out(store, lead_id=stopped)

        run(stop)
        client.post("/crm/api/suppressions", json={"emails": "bye@other.example"})
        run(kokal.sync)
        assert "x@stop.example" in [s["email"] for s in client.get("/crm/api/suppressions").json()]
        assert run(store.opted_out, "bye@other.example")
        assert client.get("/crm/api/companies").json()["total"] == 3  # nothing doubled
