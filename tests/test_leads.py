import struct
import zipfile

import pytest
from conftest import TODAY, Desk, day

from freight_broker import leads
from freight_broker.money import OfficeError


def refused(match):
    return pytest.raises(OfficeError, match=match)


def lead(name="Peak Foods Inc.", country="US", **changes):
    return {"name": name, "country": country, "volume": 5, "volume_unit": "shipments", "source": "test"} | changes


@pytest.fixture
def sales(desk):
    desk.office.save_leads([lead()])
    return desk


def contact(office, lead_id=1, email="ann@peak.example", basis="data_provider", source="Clay"):
    return office.add_contact(lead_id, "Ann", "Traffic Manager", email, "", basis, source)


def email(desk, person, subject="Your freight", body="Do you ship to Ohio?", lead_id=1):
    return desk.office.request_outreach(lead_id, person, subject, body)


def test_outreach_waits_for_approval_and_carries_the_legal_footer(sales):
    request = email(sales, contact(sales.office))
    assert sales.office.outbox() == [] and sales.office.lead(1)["status"] == "new"
    sales.approve(request)
    sent = sales.office.outbox()[0]
    assert sent["recipient"] == "ann@peak.example"
    for needed in ("Test Freight", "1 T St", "us@test.example", "advertisement", "reply STOP"):
        assert needed in sent["body"]
    assert sales.office.lead(1)["status"] == "contacted"


def test_canada_needs_consent(desk):
    desk.office.save_leads([lead("Maple Ltd", "CA")])
    bought = contact(desk.office)
    with refused("Canadian law needs consent"):
        email(desk, bought)
    with refused("needs the web page"):
        contact(desk.office, email="ship@maple.example", basis="published", source="their site")
    public = contact(desk.office, email="ship@maple.example", basis="published", source="https://maple.example/contact")
    assert "https://maple.example/contact" in email(desk, public)["summary"]


def test_a_canadian_address_at_a_us_lead_needs_consent_too(sales):
    with refused("Canadian law"):
        email(sales, contact(sales.office, email="ann@peak.ca"))


@pytest.mark.parametrize("stop", ["ann@peak.example", "peak.example", "@Peak.example"])
def test_opt_out_is_final(sales, stop):
    office = sales.office
    person = contact(office)
    other = contact(office, email="bob@mail.peak.example")
    sales.approve(email(sales, person))
    office.opt_out(stop, "asked")
    assert office.outbox() == []  # approved, not sent yet, and now dropped
    sales.now = TODAY.replace(day=20)
    with refused("asked not to be contacted"):
        email(sales, person)
    if "ann" not in stop:
        with refused("asked not to be contacted"):
            email(sales, other)


def test_opt_out_after_the_request_stops_the_approval(sales):
    request = email(sales, contact(sales.office))
    sales.office.opt_out("ann@peak.example", "asked")
    with refused("asked not to be contacted"):
        sales.approve(request)


def test_opt_out_does_not_touch_similar_domains(sales):
    sales.office.opt_out("notpeak.example", "asked")
    email(sales, contact(sales.office))


def test_emails_are_spaced_and_limited(sales):
    person = contact(sales.office)
    for number, when in enumerate((1, 6, 11)):
        sales.now = TODAY.replace(day=when)
        sales.approve(email(sales, person, body=f"Note {number}"))
        with refused("Already emailed 3|wait 5 days"):
            email(sales, person, body="again")
    sales.now = TODAY.replace(day=30)
    with refused("Already emailed 3 times"):
        email(sales, person)


def test_follow_ups_come_due(sales):
    sales.approve(email(sales, contact(sales.office)))
    assert sales.office.follow_ups() == []
    sales.now = TODAY.replace(day=6)
    assert [row["lead_id"] for row in sales.office.board()["leads_to_follow_up"]] == [1]
    sales.office.log_reply(1, "interested", "call me")
    assert sales.office.follow_ups() == []


@pytest.mark.parametrize("body", ["Hi [Name]", "Hi {{first_name}}", "Hi <first name>"])
def test_unfilled_templates_are_refused(sales, body):
    with refused("blank to fill in"):
        email(sales, contact(sales.office), body=body)


def test_uninterested_leads_and_missing_firm_address():
    desk = Desk(address="")
    desk.office.save_leads([lead()])
    person = contact(desk.office)
    with refused("mailing address"):
        email(desk, person)
    desk.office.log_reply(1, "not_interested", "no")
    with refused("marked not_interested"):
        email(desk, person)


def test_one_email_per_lead_at_a_time(sales):
    person = contact(sales.office)
    first = email(sales, person)
    assert email(sales, person)["approval_id"] == first["approval_id"]
    with refused("already waiting"):
        email(sales, person, body="different")


def test_same_company_is_one_lead(desk):
    assert desk.office.save_leads([lead("A & B Foods, Inc."), lead("A and B FOODS LTD")]) == (1, 1)
    desk.office.log_reply(1, "interested", "yes")
    desk.office.save_leads([lead("A & B Foods", volume=9)])
    assert desk.office.lead(1)["status"] == "interested" and desk.office.lead(1)["volume"] == 9


def test_contacts_csv(sales, tmp_path):
    path = tmp_path / "c.csv"
    path.write_text("Company,Name,Title,Email,Phone,Source\nPEAK FOODS,Ann,Buyer,ann@peak.example,,Clay\n"
                    "Nobody,Bob,,b@b.example,,Clay\nPeak Foods,Cy,,not-an-email,,Clay\n")
    saved, problems = sales.office.save_contacts(leads.read_csv(path))
    assert saved == 1 and len(problems) == 2


def test_platform_csv_counts_shipments_and_skips_forwarders(tmp_path):
    path = tmp_path / "e.csv"
    path.write_text("Consignee Name,Consignee Address,Product Description\nPeak Foods,1 A St,Frozen peas\n"
                    "PEAK FOODS,1 A St,Corn\nFast Freight Forwarding,2 B St,Toys\n")
    found = leads.from_csv(path, "ImportGenius")
    assert [(row["name"], row["volume"], row["products"]) for row in found] == [("Peak Foods", 2, "Frozen peas; Corn")]
    path.write_text("Vessel\nX\n")
    with refused("No company column"):
        leads.from_csv(path, "x")


def test_importyeti(monkeypatch):
    # Shapes copied from docs.importyeti.com for the two "companies" searches.
    row = {"key": "Ikea Supply", "doc_count": 40, "total_shipments": 90, "company_country_code": "US",
           "company_address": [{"key": "4104 Industrial Parkway Drive Lebec Ca 93243 United States", "doc_count": 3}],
           "company_website": [{"key": "ikea.com", "doc_count": 5}],
           "company_contact_info": {"emails": ["a@ikea.com", "x@forwarder.example"], "phone_numbers": ["1"]}}
    reply = {"requestCost": 0.2, "creditsRemaining": 9, "data": {"data": [row, row | {"company_country_code": "CN"}]}}
    asked = {}

    def fetch(url, headers=None):
        asked.update(url=url, headers=headers)
        return leads.json.dumps(reply).encode()

    monkeypatch.setattr(leads, "fetch", fetch)
    monkeypatch.delenv("IMPORTYETI_API_KEY", raising=False)
    with refused("IMPORTYETI_API_KEY"):
        leads.from_importyeti("import", "9403", None, 20, TODAY)
    monkeypatch.setenv("IMPORTYETI_API_KEY", "k")
    found, cost = leads.from_importyeti("import", "9403", "CA", 20, TODAY)
    assert "hs_code=9403%2A" in asked["url"] and asked["headers"]["IYApiKey"] == "k"
    assert [(f["name"], f["region"], f["volume"], f["emails"]) for f in found] == [("Ikea Supply", "CA", 40, ["a@ikea.com"])]
    assert "0.2 credits" in cost
    exporter = leads.importyeti_lead({
        "company_name": "Acme Inc", "company_address": ["2175 Nw 115Th Ave, Miami, Fl 33172, Us"], "total_shipments": 7,
        "company_country_code": "US", "company_contact_info_emails": ["o@acme.example"]}, "export")
    assert (exporter["region"], exporter["emails"]) == ("FL", ["o@acme.example"])


def sheet(path, rows):
    def record(kind, body):
        size, out = len(body), bytearray()
        while size > 127:
            out.append(size & 0x7F | 0x80)
            size >>= 7
        return bytes([kind]) + bytes(out) + bytes([size]) + body

    data = b""
    for row in rows:
        data += record(0, b"\0" * 8)
        for column, text in enumerate(row):
            data += record(62, struct.pack("<IIBI", column, 0, 0, len(text)) + text.encode("utf-16-le"))
    with zipfile.ZipFile(path, "w") as file:
        file.writestr("xl/worksheets/sheet1.bin", data)


def test_canada(tmp_path):
    sheet(tmp_path / leads.CANADA_PRODUCTS, [("HS6-SH6", "DESCRIPTION_ENG"), ("020714", "Frozen poultry cuts"),
                                             ("020713", "Fresh poultry cuts"), ("940360", "Wooden furniture")])
    head = ("HS6-SH6", "COMPANY-ENTREPRISE", "COUNTRY", "PROVINCE_ENG", "CITY-VILLE")
    sheet(tmp_path / leads.CANADA_IMPORTERS, [
        head, ("020714", "Small Co", "United States", "Ontario", "Guelph"),
        ("020714", "Big Co", "United States", "Ontario", "Toronto"),
        ("020713", "Big Co", "United States", "Ontario", "Toronto"),
        ("020714", "Sea Co", "China", "Ontario", "Toronto"),
        ("020714", "Quick Freight", "United States", "Ontario", "Toronto"),
        ("020714", "West Co", "United States", "British Columbia", "Surrey")])
    names = lambda *a: [row["name"] for row in leads.from_canada(tmp_path, *a)]
    assert names("0207", "ON", 10) == ["Big Co", "Small Co"]
    assert names("frozen poultry", None, 10) == ["Big Co", "Small Co", "West Co"]
    assert names("0207", None, 1) == ["Big Co"]
    with refused("No customs product"):
        names("zebra", None, 5)
