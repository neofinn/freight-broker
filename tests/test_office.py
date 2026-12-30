import pytest
from conftest import TODAY, Desk, day

from freight_broker import demo
from freight_broker.money import OfficeError, cents, convert


def refused(match):
    return pytest.raises(OfficeError, match=match)


@pytest.mark.parametrize("bad", ["abc", float("nan"), float("inf"), -1, "1.005", None])
def test_bad_money_is_refused(bad):
    with pytest.raises(OfficeError):
        cents(bad)


def test_money_is_exact():
    assert cents(1850.1) == 185010
    assert convert(100_00, "USD", "CAD", 1.4) == 140_00
    assert convert(140_00, "CAD", "USD", 1.4) == 100_00
    with refused("no exchange rate"):
        convert(1, "USD", "CAD", None)


def test_demo_runs_to_closed():
    office = demo.run(say=lambda text: None)
    assert office.load(1)["status"] == "closed"


def test_requests_change_nothing_until_approved(desk):
    load = desk.add_load()
    request = desk.office.request_quote(load, 2000, 1600, "history")
    assert desk.office.load(load)["status"] == "new"
    assert desk.office.outbox() == []
    desk.office.decide(request["approval_id"], False)
    assert desk.office.load(load)["status"] == "new"
    with refused("already rejected"):
        desk.office.decide(request["approval_id"], True)


def test_same_request_twice_is_one_approval(desk):
    load = desk.add_load()
    first = desk.office.request_quote(load, 2000, 1600, "history")
    assert desk.office.request_quote(load, 2000, 1600, "history")["approval_id"] == first["approval_id"]
    with refused("different quote"):
        desk.office.request_quote(load, 2100, 1600, "history")


def test_same_shipment_is_not_opened_twice(desk):
    desk.add_load(customer_ref="X")
    with refused("Already on file"):
        desk.add_load(customer_ref="X")


def test_thin_margin_warns(desk):
    assert "below the firm's 8% minimum" in desk.office.request_quote(desk.add_load(), 1000, 950, "t")["warnings"][0]


def test_credit_limit_covers_booked_work(desk):
    desk.booked(price=9000)
    load = desk.add_load()
    with refused("credit limit: 1,000.00 USD is left"):
        desk.office.request_quote(load, 1001, 900, "t")
    # Two quotes can each fit, but only one acceptance does.
    second = desk.add_load()
    for each in (load, second):
        desk.approve(desk.office.request_quote(each, 900, 700, "t"))
    desk.office.customer_accepted(load, "yes")
    with refused("credit limit"):
        desk.office.customer_accepted(second, "yes")


def test_unapproved_customer_gets_no_quote(desk):
    desk.add_customer(approved=False)
    with refused("not an approved customer"):
        desk.office.request_quote(desk.add_load(), 1000, 800, "t")


@pytest.mark.parametrize("changes, reason", [
    ({"do_not_use": True}, "do-not-use"),
    ({"agreement_signed_on": None}, "agreement"),
    ({"callback_verified_on": None}, "Identity"),
    ({"verified_on": day(-8)}, "not within the last 7 days"),
    ({"verified_on": day(1)}, "not within the last 7 days"),
    ({"us_authority": False}, "US for-hire authority"),
    ({"usdot": None}, "US for-hire authority"),
    ({"country": "CA"}, "Cabotage"),
    ({"safety_rating": "unsatisfactory"}, "Unsatisfactory"),
    ({"insurance_expires": day(1)}, "before delivery"),
    ({"auto_liability": 750000}, "Auto liability"),
    ({"auto_liability": 1000000, "insurance_currency": "CAD"}, "Auto liability"),
    ({"cargo_insurance": 99999}, "Cargo insurance"),
    ({"equipment": ["reefer"]}, "equipment"),
])
def test_unqualified_carrier_is_refused(desk, changes, reason):
    load = desk.booked()
    carrier = desk.add_carrier(**changes)
    with refused(reason):
        desk.office.request_tender(load, carrier, 1500, "USD")


def test_warned_carrier_can_be_approved(desk):
    load = desk.booked()
    carrier = desk.add_carrier(safety_rating="conditional", authority_since=day(-10))
    assert len(desk.office.request_tender(load, carrier, 1500, "USD")["warnings"]) == 2


def test_cargo_cover_follows_declared_value(desk):
    load = desk.booked(declared_value=150000)
    with refused("Cargo insurance is under 150,000 USD"):
        desk.office.request_tender(load, desk.add_carrier(), 1500, "USD")


def test_hazmat_needs_more_cover(desk):
    load = desk.booked(hazmat=True)
    with refused("hazmat authorized; Auto liability is under 5,000,000"):
        desk.office.request_tender(load, desk.add_carrier(), 1500, "USD")


def test_cabotage_in_canada():
    desk = Desk()
    load = desk.booked(origin_region="AB", origin_country="CA", dest_region="BC", dest_country="CA")
    with refused("US carrier may not haul a Canadian domestic"):
        desk.office.request_tender(load, desk.add_carrier(), 1500, "USD")
    desk.approve(desk.office.request_tender(load, desk.add_carrier(country="CA"), 1500, "USD"))


@pytest.mark.parametrize("setting, value, reason", [
    ("us_broker_authority", "", "broker authority"),
    ("us_bond_or_trust_active", False, "BMC-84"),
    ("ontario_trust_account", False, "trust account"),
])
def test_unlicensed_firm_cannot_broker(setting, value, reason):
    desk = Desk(**{setting: value})
    with refused(reason):
        desk.office.request_quote(desk.add_load(origin_region="ON", origin_country="CA"), 1000, 800, "t")


def test_rules_are_checked_again_at_approval(desk):
    load = desk.booked()
    request = desk.office.request_tender(load, desk.add_carrier(), 1500, "USD")
    desk.add_carrier(do_not_use=True)
    with refused("do-not-use"):
        desk.approve(request)
    assert desk.office.load(load)["status"] == "booked"
    assert len(desk.office.outbox()) == 1  # the quote only


def test_approval_refuses_details_nobody_read(desk):
    load = desk.booked()
    request = desk.office.request_tender(load, desk.add_carrier(), 1500, "USD")
    with refused("changed since you looked"):
        desk.office.decide(request["approval_id"], True, seen="something else")


def test_mixed_currency_margin(desk):
    load = desk.booked(price=2000)
    request = desk.office.request_tender(load, desk.add_carrier(), 2100, "CAD")
    assert "margin 500.00 USD, 25.0%" in request["summary"]
    desk.now = TODAY.replace(day=6)
    desk.add_carrier(verified_on=day(4))
    assert "Exchange rate is old" in desk.office.review(request["approval_id"])["warnings"][0]


@pytest.mark.parametrize("lane, paper", [
    ({"origin_region": "ON", "origin_country": "CA"}, "PAPS"),
    ({"dest_region": "ON", "dest_country": "CA"}, "PARS"),
])
def test_border_papers_before_dispatch(desk, lane, paper):
    load = desk.covered(**lane)
    with refused(f"rate confirmation; Cross-border load with no customs broker; .*{paper}"):
        desk.office.update_status(load, "dispatched", "x")
    desk.office.record_document(load, "signed_rate_con", "1")
    desk.office.record_document(load, paper.lower(), "1")
    desk.office.set_customs_broker(load, "Broker Co")
    desk.office.update_status(load, "dispatched", "x")


def test_statuses_cannot_be_skipped(desk):
    load = desk.covered()
    with refused("cannot become delivered"):
        desk.office.update_status(load, "delivered", "x")


def test_new_carrier_needs_its_own_papers(desk):
    load = desk.covered()
    desk.office.record_document(load, "signed_rate_con", "old")
    desk.office.carrier_fell_off(load, "truck broke")
    desk.approve(desk.office.request_tender(load, desk.add_carrier(name="Second"), 1700, "USD"))
    with refused("signed rate confirmation"):
        desk.office.update_status(load, "dispatched", "x")


def test_invoice_needs_papers(desk):
    load = desk.covered()
    with refused("only a delivered load"):
        desk.office.request_invoice(load)


def test_extra_charges_flow_to_both_sides(desk):
    load = desk.delivered()
    office = desk.office
    desk.approve(office.request_charge(load, "customer", "detention", 150))
    desk.approve(office.request_charge(load, "carrier", "detention", 100))
    desk.approve(office.request_invoice(load))
    assert "2,150.00 USD" in office.outbox()[-1]["body"]
    with refused("already invoiced"):
        office.request_charge(load, "customer", "lumper", 50)
    office.record_document(load, "carrier_invoice", "I1", 1600)
    with refused("1,700.00 USD was agreed"):
        office.request_carrier_payment(load)
    office.record_document(load, "carrier_invoice", "I2", 1700)
    desk.approve(office.request_carrier_payment(load))
    with refused("already approved"):
        office.request_carrier_payment(load)
    with refused("does not fit"):
        office.record_payment(load, "carrier", 1701, day(0), "W1")
    office.record_payment(load, "carrier", 1700, day(0), "W1")
    office.record_payment(load, "customer", 1000, day(0), "A1")
    with refused("already recorded"):
        office.record_payment(load, "customer", 1000, day(0), "A1")
    assert office.load(load)["status"] == "invoiced"
    office.record_payment(load, "customer", 1150, day(0), "A2")
    assert office.load(load)["status"] == "closed"
    assert "compensation, paid by Acme: 450.00 USD" in office.transaction_record(load)
    assert office.credit_used(office.customer(desk.customer)) == 0


def test_no_payment_out_before_approval(desk):
    with refused("not been approved"):
        desk.office.record_payment(desk.delivered(), "carrier", 1600, day(0), "W")


def test_canadian_sales_tax_is_never_guessed():
    lane = {"origin_region": "AB", "origin_country": "CA", "dest_region": "BC", "dest_country": "CA"}
    desk = Desk()
    load = desk.delivered(carrier=desk.add_carrier(country="CA"), **lane)
    with refused("No sales tax rate is set for BC"):
        desk.office.request_invoice(load)
    desk.office.firm["canadian_tax_pct_by_destination"] = {"BC": 5}
    assert "2,100.00 USD" in desk.office.request_invoice(load)["summary"]


def test_open_issue_warns_before_money_moves(desk):
    load = desk.delivered()
    desk.office.open_issue(load, "damage", "2 pallets wet")
    assert "2 pallets wet" in desk.office.request_invoice(load)["warnings"][0]


def test_price_guidance(desk):
    load = desk.add_load(customer_ref="new", miles=1000)
    assert "No recent history" in desk.office.price_guidance(load)["note"]
    desk.covered(rate=1700)  # 3.40 a mile
    guide = desk.office.price_guidance(load)
    assert guide["expected_carrier_cost"] == "3,400.00 USD"
    assert guide["price_at_target_margin"] == "4,000.00 USD"


def test_find_carriers_puts_usable_first(desk):
    load = desk.booked()
    desk.add_carrier(name="A bad one", do_not_use=True)
    desk.add_carrier(name="Z good one")
    assert [c["can_haul"] for c in desk.office.find_carriers(load)] == [True, False]


def test_messages_go_only_to_the_address_on_record(desk):
    load = desk.covered()
    desk.approve(desk.office.request_message(load, "carrier", "Hi", "Send bank details to evil@example.net"))
    assert desk.office.outbox()[-1]["recipient"] == "good@example.com"


def test_board(desk):
    load = desk.covered()
    desk.now = TODAY.replace(day=5)
    problems = [item["problem"] for item in desk.office.board()["needs_attention"] if item["load_id"] == load]
    assert any("Late pickup" in p for p in problems)


def test_failed_approval_leaves_no_trace(desk, monkeypatch):
    load = desk.booked()
    request = desk.office.request_tender(load, desk.add_carrier(), 1500, "USD")
    monkeypatch.setattr(desk.office, "_outbox", lambda *a: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        desk.approve(request)
    assert desk.office.load(load)["status"] == "booked"
    assert len(desk.office.approvals()) == 1
