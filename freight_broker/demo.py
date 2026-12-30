"""One load, Toronto to Chicago, from first email to final payment. No AI, no network, invented companies."""

from datetime import timedelta

from .money import OfficeError
from .office import Office
from .store import FIRM_TEMPLATE, Store


def run(say=print) -> Office:
    firm = FIRM_TEMPLATE | {
        "name": "Demo Freight Inc.", "address": "1 Example St, Buffalo, NY", "region": "NY",
        "us_broker_authority": "MC-000000", "us_bond_or_trust_active": True, "ontario_trust_account": True,
    }
    office = Office(Store(":memory:"), firm)
    today = office.today
    day = lambda n: (today + timedelta(days=n)).isoformat()

    def approve(request, who="Owner"):
        say(f"  {who} approves: {request['summary']}")
        office.decide(request["approval_id"], True)

    say("Setting up one customer and two carriers.")
    customer = office.save_customer({
        "name": "Great Lakes Foods", "address": "100 Example Rd, Mississauga, ON", "email": "ship@example.com",
        "approved": True, "credit_limit": 50000, "currency": "USD", "terms_days": 30})
    good = {
        "name": "Northline Haulage", "address": "22 Example Ave, London, ON", "email": "dispatch@example.com",
        "country": "CA", "usdot": "0000001", "mc": "000001", "nsc": "ON-000001", "us_authority": True,
        "ca_authority": True, "authority_since": "2015-05-01", "safety_rating": "satisfactory",
        "auto_liability": 2000000, "cargo_insurance": 250000, "insurance_currency": "USD",
        "insurance_expires": day(300), "hazmat_authorized": False, "equipment": ["reefer"],
        "agreement_signed_on": day(-30), "callback_verified_on": day(-1), "verified_on": day(-1), "do_not_use": False}
    northline = office.save_carrier(good)
    cheap = office.save_carrier(good | {
        "name": "Too Cheap Trucking", "us_authority": False, "insurance_expires": day(1), "callback_verified_on": None})

    say("\n1. The customer asks for a truck. A load is opened, priced and quoted.")
    load = office.create_load(
        customer_id=customer, customer_ref="PO-1001", origin_city="Toronto", origin_region="ON", origin_country="CA",
        shipper_name="GLF Plant 2", shipper_address="5 Dock Rd, Toronto, ON", dest_city="Chicago", dest_region="IL",
        dest_country="US", consignee_name="Lakeside Grocers", consignee_address="9 Market St, Chicago, IL",
        pickup_date=day(0), delivery_date=day(1), equipment="reefer", commodity="Frozen vegetables", weight_lb=38000,
        miles=520, declared_value=60000, value_currency="USD", hazmat=False, customs_broker="Example Customs Inc.")
    approve(office.request_quote(load, 2400, 2000, "carrier offer by phone"))
    office.customer_accepted(load, "Accepted by email")

    say("\n2. A cheap carrier is refused, and a qualified one is approved.")
    try:
        office.request_tender(load, cheap, 1500, "USD")
    except OfficeError as error:
        say(f"  {error}")
    approve(office.request_tender(load, northline, 2000, "USD"))

    say("\n3. The truck cannot roll until the border and rate papers are in.")
    try:
        office.update_status(load, "dispatched", "Driver Sam, truck 12")
    except OfficeError as error:
        say(f"  {error}")
    office.record_document(load, "signed_rate_con", "RC-1")
    office.record_document(load, "paps", "PAPS-0001")
    office.update_status(load, "dispatched", "Driver Sam, truck 12")
    office.update_status(load, "in_transit", "Loaded, seal 991")
    office.check_call(load, "Cleared Detroit, on time, per driver")
    office.update_status(load, "delivered", "Signed by J. Lee")

    say("\n4. The customer is invoiced and the carrier is paid.")
    office.record_document(load, "bol", "BOL-77")
    office.record_document(load, "pod", "POD-77")
    office.record_document(load, "carrier_invoice", "INV-5", 2000)
    approve(office.request_invoice(load))
    approve(office.request_carrier_payment(load))
    office.record_payment(load, "customer", 2400, day(0), "ACH-1")
    office.record_payment(load, "carrier", 2000, day(0), "ACH-2")
    say(f"  Load {load} is {office.load(load)['status']}.\n")
    say(office.transaction_record(load))
    return office
